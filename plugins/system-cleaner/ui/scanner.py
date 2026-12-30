# -*- coding: utf-8 -*-
"""数据层 — 缓存目录扫描 + 大小计算 + 异步 Workers

设计约束（闭包）：
- 不导入 plugins.conversation_engine.core 或 plugins.qt_frontend.widgets 内部的任何模块
- 所有文件操作通过 os/shutil/stdlib 完成
"""

import ctypes
import os
import re
import shutil
import stat
import sys
import traceback
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional

from PyQt5.QtCore import QObject, pyqtSignal

# Windows 下从 GUI 进程调用控制台程序会弹黑框，需显式隐藏子进程控制台窗口

# ── 路径常量 ──────────────────────────────────────────────


def _drifox_dir() -> Path:
    """获取应用数据目录（与 plugins.foundation.utils.utils.get_app_data_dir 保持一致）

    开发环境: 当前目录/.drifox
    PyInstaller打包: ~/.drifox（用户 home 目录，可写）
    macOS .app: ~/Library/Application Support/Drifox/.drifox
    """
    if override := os.environ.get("DRIFOX_DATA_DIR"):
        return Path(override)
    if not hasattr(sys, "_MEIPASS") and not getattr(sys, "frozen", False):
        return Path(".drifox")
    if sys.platform == "darwin":
        try:
            from AppKit import NSApplicationSupportDirectory, NSFileManager, NSUserDomainMask

            paths = NSFileManager.defaultManager().URLsForDirectory_inDomains_(
                NSApplicationSupportDirectory, NSUserDomainMask
            )
            if paths:
                app_support_path = paths[0].fileSystemRepresentation().decode("utf-8")
                app_support = Path(app_support_path) / "Drifox"
                app_support.mkdir(parents=True, exist_ok=True)
                return app_support / ".drifox"
        except Exception:
            pass
    return Path.home() / ".drifox"


# ── 缓存类型定义 ──────────────────────────────────────────


class CleanerItem(NamedTuple):
    """可清理项定义"""

    cid: str
    icon: str  # icons.py 里的 SVG 图标键（线性风格，替代 emoji）
    label: str
    rel_path: str
    dir_mode: bool  # 保留兼容：旧版二选一统计模式，现已统一递归，不再分支
    default_checked: bool = True
    tip: str = ""


CACHE_DEFS: List[CleanerItem] = [
    # 清除任一备份都会丢失恢复能力，需由用户主动选择。
    CleanerItem(
        "edits",
        "copy",
        "编辑类备份",
        "backups/edits",
        True,
        False,
        "AI 修改文件前的自动备份，可用于回滚；清掉后旧编辑无法撤销",
    ),
    CleanerItem(
        "deletes",
        "trash",
        "删除类备份",
        "backups/deletes",
        True,
        False,
        "AI 删除文件前的自动备份（垃圾箱），误删后唯一恢复手段，建议保留",
    ),
    CleanerItem("logs", "file", "日志文件", "logs", False, True, "运行日志，排查问题时有用"),
    CleanerItem("cache", "database", "应用缓存", "cache", True, False, "可重建的离线缓存"),
    CleanerItem("screenshots", "camera", "截图文件", "screenshots", False, False, "删除本地截图，历史消息中的图片可能无法打开"),
    CleanerItem("archived", "archive", "归档会话", "archived", False, False, "删除后无法从「已归档」恢复对话"),
    CleanerItem("share_sessions", "upload", "分享会话文件", "share/sessions", False, False),
    CleanerItem("projects", "wrench", "工具执行结果", "projects", True, False, "清除后，历史会话将无法读取已保存的完整工具输出"),
]


# ── 实用函数 ──────────────────────────────────────────────


def _format_size(n: int) -> str:
    """格式化字节大小，如 1234567 → '1.2 MB'"""
    if n < 0:
        return "N/A"
    if n >= 1073741824:
        return f"{n / 1073741824:.1f} GB"
    if n >= 1048576:
        return f"{n / 1048576:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _item_dirs(root: Path, item: CleanerItem):
    """扫描和清理共用相同范围，跳过指向其他目录的链接。"""
    directory = root
    for part in Path(item.rel_path).parts:
        directory /= part
        if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
            return
    if item.cid != "projects":
        yield directory
        return
    # projects 还存放其他会话数据。仅处理持久化器写入的 tool-results。
    for session in directory.iterdir():
        if session.is_symlink() or session.is_junction() or not session.is_dir():
            continue
        results = session / "tool-results"
        if results.is_dir() and not results.is_symlink() and not results.is_junction():
            yield results


def _calc_dir_size(path: Path, dir_mode: bool) -> int:
    """计算目录大小（含全部直接文件与子目录，递归统计）

    dir_mode 保留兼容：旧实现按模式二选一（只统计子目录或只统计直接文件），
    会漏算另一半内容；现在统一递归统计全部内容。
    """
    if not path.exists():
        return 0
    return _walk_dir_size(path)


def _walk_dir_size(path: Path) -> int:
    """递归计算目录总大小（迭代式 scandir，栈替代递归）

    Windows 上 entry.stat() 的 size 信息由目录枚举直接携带，
    相比 os.walk + os.path.getsize（每文件额外一次系统调用）快数倍。
    """
    total = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


# macOS libproc 句柄与 rusage_info_v4 结构（仅 darwin 使用，懒加载缓存）
_LIBPROC: Optional[ctypes.CDLL] = None


class _RUsageInfoV4(ctypes.Structure):
    """macOS proc_pid_rusage(RUSAGE_INFO_V4) 返回结构（字段布局来自 libproc.h）"""

    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_user_time_max", ctypes.c_uint64),
        ("ri_system_time_max", ctypes.c_uint64),
        ("ri_pkg_idle_wkups_max", ctypes.c_uint64),
        ("ri_interrupt_wkups_max", ctypes.c_uint64),
        ("ri_pageins_max", ctypes.c_uint64),
        ("ri_wired_size_max", ctypes.c_uint64),
        ("ri_resident_size_max", ctypes.c_uint64),
        ("ri_phys_footprint_max", ctypes.c_uint64),
        ("ri_proc_flags", ctypes.c_uint64),
        ("ri_average_dram_purgeable", ctypes.c_uint64),
        ("ri_average_compressed", ctypes.c_uint64),
        ("ri_diskio_bytesread", ctypes.c_uint64),
        ("ri_diskio_byteswritten", ctypes.c_uint64),
        ("ri_idle_wkups", ctypes.c_uint64),
        ("ri_idle_wkups_max", ctypes.c_uint64),
        ("ri_counters", ctypes.c_uint64 * 6),
        # 实测(2026-11-09)：现代 macOS 内核对 RUSAGE_INFO_V4 实际写入 >208 字节，
        # 按旧 libproc.h 布局给足 208B 会被越界写坏堆(调用即返回正常、之后
        # 任意 gc/free 段错误)。加尾垫到 512B，读取字段(off 72)不受影响。
        ("_tail_pad", ctypes.c_uint64 * 32),
    ]


def _get_process_memory() -> Optional[int]:
    """获取当前进程内存占用（字节）。

    macOS 返回 phys_footprint（与活动监视器「内存」列同口径），
    Windows/Linux 返回 RSS。

    为什么 macOS 不能用 RSS（2026-11-09 实测）：libmalloc 释放内存走
    madvise(MADV_FREE_REUSABLE) 惰性回收，归还的页面进入内核 FREE 池后
    仍计入 resident_size——分配 200MB 再全部释放，footprint 从 212.9MB
    落回 9.8MB，而 RSS 恒为 224.0MB 纹丝不动。「释放内存」按钮的前后
    数字都基于本函数，读 RSS 用户永远看不到下降，误以为清理无效。
    """
    if sys.platform == "darwin":
        mem = _mac_phys_footprint()
        if mem is not None:
            return mem
    try:
        import psutil

        return psutil.Process(os.getpid()).memory_info().rss
    except Exception:
        return None


def _mac_phys_footprint() -> Optional[int]:
    """macOS：proc_pid_rusage 读 phys_footprint（真实物理占用，字节）。失败返 None。"""
    global _LIBPROC
    try:
        if _LIBPROC is None:
            _LIBPROC = ctypes.CDLL("/usr/lib/libproc.dylib")
            _LIBPROC.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            _LIBPROC.proc_pid_rusage.restype = ctypes.c_int
        ri = _RUsageInfoV4()
        if _LIBPROC.proc_pid_rusage(os.getpid(), 4, ctypes.byref(ri)) != 0:
            return None
        return int(ri.ri_phys_footprint)
    except Exception:
        return None


def _rmtree_force(path: Path) -> bool:
    """强制删除目录树（含只读文件）

    git clone 生成的 .git/objects/pack/* 默认带只读属性，Windows 上裸
    shutil.rmtree 会因 WinError 5 静默失败（ignore_errors 吞掉异常，目录
    原样残留——install_tmp 里 170+ 个历史安装残留的根因）。onexc 回调先
    chmod 清除只读位再重试删除。

    Returns:
        True 全部删除成功；False 有残留（如 .pyd/.dll 被进程占用）
    """
    if not path.exists():
        return True

    def _onerror(func, failed_path, excinfo):
        try:
            os.chmod(failed_path, stat.S_IWRITE)
            func(failed_path)
        except OSError:
            pass

    try:
        shutil.rmtree(path, onexc=_onerror)
        return True
    except Exception:
        return False


def _delete_cache(path: Path, dir_mode: bool):
    """清空缓存目录全部内容（直接文件删除 + 子目录递归删除），目录本身保留

    dir_mode 保留兼容：旧实现按模式二选一（只删子目录或只删直接文件），
    导致另一半内容（cache 下直接文件 / logs 下子目录）永远清不掉。
    """
    if not path.exists():
        return
    try:
        for entry in path.iterdir():
            try:
                if entry.is_symlink() or entry.is_junction():
                    continue
                if entry.is_dir():
                    _rmtree_force(entry)
                else:
                    entry.unlink()
            except (OSError, PermissionError):
                pass
    except (OSError, PermissionError):
        pass


def _release_memory_light():
    """第一阶段：清理各类进程内缓存（无原生风险）。

    链路：
    1. 清理 DriFox 全局 LRU 缓存（HTML 渲染/token 估算/grep 编译等）
    2. 清理 Qt QPixmapCache
    3. 清理 importlib 缓存
    4. 清理 re 正则编译缓存 + linecache 行缓存
    """
    # ── 1. DriFox 内部 LRU 缓存 ──
    try:
        from drifox_zero.sdk import caps_for

        purge = caps_for("cache.purge")
        if purge is not None:
            purge()
    except Exception:
        pass

    # ── 2. Qt 像素图缓存 ──
    try:
        from PyQt5.QtGui import QPixmapCache

        QPixmapCache.clear()
    except Exception:
        pass

    # ── 3. importlib 缓存（模块查找缓存） ──
    try:
        import importlib

        importlib.invalidate_caches()
    except Exception:
        pass

    # ── 4. re 正则 + linecache 行缓存 ──
    try:
        import re

        re.purge()
    except Exception:
        pass
    try:
        import linecache

        linecache.clearcache()
    except Exception:
        pass


def _release_memory_deep_core() -> int:
    """在 Qt 主线程回收 Python 对象并释放空闲工作集。"""
    import ctypes
    import gc
    import sys as _sys

    collected = gc.collect(2)

    # 工作集修剪（崩溃修复见 _release_memory_deep 的步骤 6 注释）
    try:
        if _sys.platform == "win32":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            h = kernel32.GetCurrentProcess()
            kernel32.SetProcessWorkingSetSize(h, ctypes.c_size_t(-1).value, ctypes.c_size_t(-1).value)
        elif _sys.platform == "linux":
            libc = ctypes.CDLL("libc.so.6", use_last_error=True)
            libc.malloc_trim(0)
        elif _sys.platform == "darwin":
            # macOS free list 兜底（原理见 _release_memory_deep 步骤 6 注释）
            libc = ctypes.CDLL(None)
            libc.malloc_default_zone.restype = ctypes.c_void_p
            libc.malloc_zone_pressure_relief.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            libc.malloc_zone_pressure_relief(libc.malloc_default_zone(), 0)
    except Exception:
        pass

    return collected


# ── 扫描工作器 ──────────────────────────────────────────


class _ScanWorker(QObject):
    """后台扫描所有缓存目录大小"""

    finished = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(self, drifox_dir: Path):
        super().__init__()
        self._drifox_dir = drifox_dir
        self._cancelled = False

    def cancel(self):
        """协作式取消：置位后 run() 在下一个目录边界快速退出，不发 finished"""
        self._cancelled = True

    def run(self):
        try:
            sizes: Dict[str, int] = {}
            for item in CACHE_DEFS:
                if self._cancelled:
                    return
                sizes[item.cid] = 0
                for folder in _item_dirs(self._drifox_dir, item):
                    if self._cancelled:
                        return
                    sizes[item.cid] += _calc_dir_size(folder, item.dir_mode)
            if self._cancelled:
                return
            self.finished.emit(sizes)
        except Exception as e:
            self.error.emit(f"{e}\n{traceback.format_exc()}")


# ── 清理工作器 ──────────────────────────────────────────


class _CleanWorker(QObject):
    """后台执行文件删除"""

    progress = pyqtSignal(str)
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, drifox_dir: Path, targets: List[CleanerItem]):
        super().__init__()
        self._drifox_dir = drifox_dir
        self._targets = targets

    def run(self):
        try:
            freed: Dict[str, int] = {}
            for item in self._targets:
                self.progress.emit(item.label)
                freed[item.cid] = 0
                for folder in _item_dirs(self._drifox_dir, item):
                    before = _calc_dir_size(folder, item.dir_mode)
                    _delete_cache(folder, item.dir_mode)
                    after = _calc_dir_size(folder, item.dir_mode)
                    freed[item.cid] += max(0, before - after)
            self.finished.emit(freed)
        except Exception as e:
            self.error.emit(f"{e}\n{traceback.format_exc()}")
