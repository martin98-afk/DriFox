"""同步和预处理路径共用的源码读取。"""

import os
import stat
from pathlib import Path


def read_source(path: Path, limit: int = -1) -> bytes:
    """拒绝链接和设备。保存期间若路径被替换，不把前后两份文件当作同一版。"""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise PermissionError(f"只能加载普通源码文件 {path.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise PermissionError(f"读取时源码位置已改变 {path.name}")
        source = stream.read(limit)
        after = path.lstat()
        if (
            not os.path.samestat(opened, after)
            or opened.st_mtime_ns != after.st_mtime_ns
            or opened.st_size != after.st_size
            or opened.st_ctime_ns != after.st_ctime_ns
        ):
            raise OSError(f"读取期间源码仍在保存 {path.name}")
    return source


def read_entry_text(path: Path) -> str:
    """工具与 UI 入口按同一规则读取。保留 UTF-8 和通用换行语义。"""
    if path.parent.is_symlink():
        raise PermissionError(f"入口目录不能是符号链接 {path.parent.name}")
    return read_source(path).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def read_manifest_bytes(path: Path) -> bytes:
    """发现与入口复核使用相同的文件身份检查和大小限制。"""
    if path.parent.is_symlink():
        raise PermissionError("插件清单目录不能是符号链接")
    try:
        raw = read_source(path, 256 * 1024 + 1)
    except PermissionError as exc:
        raise PermissionError("无法核实插件清单是原始普通文件") from exc
    if len(raw) > 256 * 1024:
        raise ValueError("清单文件超过上限 256KB，拒载")
    return raw
