"""同一数据目录的桌面执行进程共同维护正常退出标记。锁由操作系统随进程释放。"""

import os
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


def _open(path):
    return os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)


def _try_lock(fd):
    if os.name == "nt":
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
    else:
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


class WriterLifetime:
    def __init__(self, data_dir):
        self.data = Path(data_dir).resolve()
        # 旧安装数据迁移可能替换 data，本目录位于相邻位置，锁文件不随迁移丢失。
        self.directory = self.data.with_name(f".{self.data.name}.backend-writers")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / f"{uuid4().hex}.lease"
        self.marker = self.data / "clean_shutdown.flag"
        self.fd = None

    @contextmanager
    def _guard(self):
        # 持有 guard 时才创建、扫描或删除 lease，固定文件不能 unlink。
        fd = _open(self.directory / "guard.lock")
        try:
            deadline = time.monotonic() + 40
            while not _try_lock(fd):
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待执行进程存储状态锁超时")
                time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    def _others(self):
        active, stale = [], []
        for path in self.directory.glob("*.lease"):
            if path == self.path:
                continue
            fd = _open(path)
            try:
                (stale if _try_lock(fd) else active).append(path)
            finally:
                os.close(fd)
        return active, stale

    def start(self, migrate):
        with self._guard():
            active, stale = self._others()
            if active or stale:
                # 有存活或异常退出的执行进程，不允许跳过完整性检查。
                self.marker.unlink(missing_ok=True)
            if not active:
                # 此次启动将重新检查数据库，才能开始新的正常退出周期。
                for path in stale:
                    path.unlink(missing_ok=True)
            self.fd = _open(self.path)
            if not _try_lock(self.fd):
                raise RuntimeError("无法取得执行进程存储租约")
            # 串行化迁移，避免两个首次启动同时覆盖同一目标。
            migrate()
            if active or stale:
                # 旧安装目录复制也可能带入旧标记。
                self.marker.unlink(missing_ok=True)

    def finish(self, flush):
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            with self._guard():
                active, stale = self._others()
                may_mark = not active and not stale
                # 即使本进程是最后一名，也不能沿用旧标记掩盖本轮提交异常。
                self.marker.unlink(missing_ok=True)
                if flush is not None and flush(may_mark):
                    # Windows 必须先关闭文件句柄才能删除；guard 防止其他进程抢占。
                    os.close(fd)
                    fd = None
                    self.path.unlink(missing_ok=True)
                # 启动或提交失败保留租约文件。后来者取得锁即知道上代未正常退出。
        finally:
            if fd is not None:
                os.close(fd)
