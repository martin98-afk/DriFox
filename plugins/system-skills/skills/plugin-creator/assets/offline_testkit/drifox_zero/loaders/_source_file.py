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
