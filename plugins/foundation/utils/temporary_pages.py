"""临时页目录归属与崩溃清理。调用方只能指定窗口标识，不能传入文件路径。"""

import os
import re
import sys
import tempfile
import threading
from pathlib import Path

from loguru import logger

from . import app_paths


def _root():
    root = app_paths.get_app_data_dir().absolute() / "tmp-sessions"
    if root.is_symlink() or root.is_junction():
        raise ValueError("临时页目录不能是链接")
    return root


def _directory(window_id):
    if not isinstance(window_id, str) or not re.fullmatch(r"win_[A-Za-z0-9_-]+", window_id):
        raise ValueError("无效的临时窗口编号")
    path = _root() / window_id
    if path.is_symlink() or path.is_junction():
        raise ValueError("临时页工作目录不能是链接")
    return path


def _temp_owner_dir():
    path = _root() / ".owners"
    if path.is_symlink() or path.is_junction():
        raise ValueError("临时页归属目录不能是链接")
    return path


def open_page(window_id):
    path = _directory(window_id)
    register(window_id)
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def release(window_id):
    import json
    import shutil

    path = _directory(window_id)
    with _temp_owner_write_lock:
        owner = _temp_owner_dir() / f"{window_id}.json"
        if owner.is_symlink() or not owner.is_file():
            return False
        if json.loads(owner.read_text(encoding="utf-8")).get("pid") != os.getpid():
            return False
        if window_id not in _live_temp_window_ids:
            return False
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        if path.exists():
            return False
        _live_temp_window_ids.discard(window_id)
        owner.unlink(missing_ok=True)
        return True


# ── 临时页归属：psutil 首次调用后台预热 ─────────────────────────
# macOS 首次 psutil.Process(...).create_time() 会冷初始化解进程信息（实测
# 55~156ms，栈 psutil._psosx._get_kinfo_proc），不得在 UI 线程调用。
_self_create_time: float | None = None
_self_create_time_lock = threading.Lock()
_temp_owner_pending_windows: set[str] = set()
_temp_owner_write_lock = threading.Lock()
_temp_owner_warmup_thread: threading.Thread | None = None
# 本进程正在使用/刚创建临时页目录的窗口 id：启动清扫后台并发时保护
_live_temp_window_ids: set[str] = set()


def _atomic_write_text(path: Path, text: str) -> None:
    """同目录临时文件 + os.replace 原子替换（防并发读方读到半写 json）；失败清理临时文件。"""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _prepare_temp_owner_create_time(window_id: str) -> float | None:
    """返回已缓存的进程启动时间；未就绪时登记 window_id 并启动后台预热。"""
    global _temp_owner_warmup_thread
    thread = None
    with _self_create_time_lock:
        value = _self_create_time
        if value is None:
            _temp_owner_pending_windows.add(window_id)
            if _temp_owner_warmup_thread is None:
                thread = threading.Thread(
                    target=_fill_temp_owner_create_time,
                    name="temp-owner-create-time",
                    daemon=True,
                )
                _temp_owner_warmup_thread = thread
    if thread is not None:
        thread.start()
    return value


def _fill_temp_owner_create_time() -> None:
    """后台线程：取本进程启动时间并回填待补写的归属文件（仅文件系统，不碰 Qt）。"""
    global _self_create_time, _temp_owner_warmup_thread
    try:
        import psutil

        value = float(psutil.Process(os.getpid()).create_time())
    except Exception:
        value = 0.0
    with _self_create_time_lock:
        _self_create_time = value
        pending = list(_temp_owner_pending_windows)
        _temp_owner_pending_windows.clear()
        _temp_owner_warmup_thread = None
    if not pending or value <= 0.0:
        return
    try:
        import json

        owner_dir = _temp_owner_dir()
        with _temp_owner_write_lock:
            for window_id in pending:
                path = owner_dir / f"{window_id}.json"
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if int(data.get("pid") or 0) != os.getpid():
                    continue
                data["create_time"] = value
                _atomic_write_text(path, json.dumps(data))
    except Exception:
        pass


def register(window_id: str) -> None:
    """登记临时页目录归属：pid + 进程启动时间

    单实例开关默认关闭，多开/调试时另一进程的首窗清扫会遍历
    tmp-sessions —— 没有归属信息就只能盲删，正在用的临时页目录
    会被清空。psutil 不可用时 create_time 记 0（仅按 pid 判活）。

    UI 线程只先落 pid（psutil 首次调用阻塞 55~156ms）；create_time 未就绪时
    由后台线程算好后回填（见 _fill_temp_owner_create_time）。
    """
    _directory(window_id)
    _live_temp_window_ids.add(window_id)
    try:
        import json
        import time

        pid = os.getpid()
        owner_dir = _temp_owner_dir()
        owner_dir.mkdir(parents=True, exist_ok=True)
        with _temp_owner_write_lock:
            marker = owner_dir / f"{window_id}.json"
            if marker.is_symlink():
                raise ValueError("归属记录不能是链接")
            if marker.is_file():
                owner = json.loads(marker.read_text(encoding="utf-8")).get("pid")
                if owner and owner != pid:
                    raise ValueError("临时页已由其他进程登记")
            create_time = _prepare_temp_owner_create_time(window_id)
            payload = {
                "pid": pid,
                "create_time": float(create_time or 0.0),
                "ts": time.time(),
            }
            _atomic_write_text(owner_dir / f"{window_id}.json", json.dumps(payload))
    except Exception:
        _live_temp_window_ids.discard(window_id)
        raise

def _pid_alive(pid: int, expect_create: float = 0.0) -> bool:
    """进程是否仍存活；给 expect_create 时同时比对启动时间（防 pid 复用）

    Windows 上不得用 os.kill(pid, 0) 判活：CPython 的 nt 实现把它
    当 TerminateProcess，会直接杀掉目标进程。
    """
    if not pid or pid <= 0:
        return False
    try:
        import psutil

        if not psutil.pid_exists(pid):
            return False
        if not expect_create:
            return True
        return abs(float(psutil.Process(pid).create_time()) - expect_create) <= 2.0
    except Exception:
        pass
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True  # 无法判定 → 保守保留
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except Exception:
        return True  # 无法判定 → 保守保留，宁留残留不误删

def _temp_owner_alive(window_id: str) -> bool:
    """临时页目录的归属进程是否仍存活（无归属文件 → False）"""
    try:
        import json

        owner_file = _temp_owner_dir() / f"{window_id}.json"
        if owner_file.is_symlink():
            return True
        if not owner_file.is_file():
            return False
        data = json.loads(owner_file.read_text(encoding="utf-8"))
        return _pid_alive(int(data.get("pid") or 0), float(data.get("create_time") or 0.0))
    except Exception:
        return True  # 归属未知，保守保留


def _rmtree_force(path) -> bool:
    """删除目录树（清只读位重试），返回是否彻底删除

    git 对象默认带只读属性，Windows 上裸 rmtree 会 WinError 5 静默失败，
    只留下 .git/objects 空壳 —— 历史清扫日志报「已删除 N 个」而目录仍在
    的根因。
    """
    import shutil
    import stat as _stat

    def _retry(func, failed_path, _excinfo):
        try:
            if os.path.islink(failed_path) or os.path.isjunction(failed_path):
                return
            os.chmod(failed_path, _stat.S_IWRITE)
            func(failed_path)
        except OSError:
            pass

    try:
        shutil.rmtree(path, onexc=_retry)
        return not os.path.exists(path)
    except Exception:
        return False

def cleanup_orphans(skip_ids: set[str] | None = None):
    """启动清扫：删除归属进程已死的临时页残留目录

    临时页目录本应随窗口关闭删除；崩溃/强杀会残留。归属文件
    （.owners/<window_id>.json）记录的进程仍存活时跳过：单实例默认
    关闭，另一个实例启动时不得清空本实例正在用的临时工作目录。
    skip_ids: 调用方进程自己的窗口 id（后台清扫与本进程新建临时页并发时保护）；
    本进程已登记的临时页窗口（_live_temp_window_ids）自动并入跳过集合。
    """
    try:
        skip = set(skip_ids or ())
        skip.update(_live_temp_window_ids)
        base = _root()
        if not base.is_dir():
            return
        removed = 0
        kept = 0
        failed = 0
        for child in list(base.iterdir()):
            if not re.fullmatch(r"win_[A-Za-z0-9_-]+", child.name) or child.is_symlink() or child.is_junction() or not child.is_dir():
                continue
            if child.name in skip or child.name in _live_temp_window_ids or _temp_owner_alive(child.name):
                kept += 1
                continue
            if _rmtree_force(child):
                removed += 1
            else:
                failed += 1
        # 清孤儿归属文件 + 空 .owners 目录
        owner_dir = _temp_owner_dir()
        if owner_dir.is_dir():
            for owner_file in list(owner_dir.iterdir()):
                if (re.fullmatch(r"win_[A-Za-z0-9_-]+", owner_file.stem) and owner_file.suffix == ".json" and owner_file.stem not in _live_temp_window_ids and not (base / owner_file.stem).is_dir() and not _temp_owner_alive(owner_file.stem)):
                    try:
                        owner_file.unlink()
                    except OSError:
                        pass
            try:
                if not any(owner_dir.iterdir()):
                    owner_dir.rmdir()
            except OSError:
                pass
        if removed or kept or failed:
            logger.info(
                f"[MainWidget] 启动清扫：删除 {removed} 个临时页残留目录"
                + (f"，保留 {kept} 个存活页（归属进程在跑）" if kept else "")
                + (f"，{failed} 个删除失败（文件被占用）" if failed else "")
            )
    except Exception as e:
        logger.warning(f"[MainWidget] 启动清扫临时页目录失败: {e}")
