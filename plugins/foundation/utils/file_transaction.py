"""共享 JSON 存储的进程间互斥和同目录原子替换。"""

from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
import threading
import time

_held = threading.local()


@contextmanager
def exclusive(path: Path):
    # 迁移和保存可能在同一线程重入。不同实例、热重载与其他进程由 OS 锁串行化。
    held = vars(_held).setdefault("paths", set())
    if path in held:
        yield
        return
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 65
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("等待文件写入锁超时") from None
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        held.add(path)
        try:
            yield
        finally:
            held.remove(path)
    finally:
        os.close(fd)


def replace_bytes(path: Path, payload: bytes) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def stamp(path):
    try:
        stat = path.stat()
        return (path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        return None
