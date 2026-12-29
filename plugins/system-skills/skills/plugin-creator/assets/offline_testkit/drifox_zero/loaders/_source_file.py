"""同步和预处理路径共用的源码读取。"""

import os
import stat
from pathlib import Path


_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _final_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    _final_path.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    _final_path.restype = wintypes.DWORD

    def _check_open_path(fd: int, path: Path) -> None:
        # 从当前文件句柄读规范路径，避免 resolve() 重开文件，也能发现父目录被换成联接。
        # 普通盘符路径以外的命名空间和超长路径仍走 pathlib 的完整规范化。
        buffer = ctypes.create_unicode_buffer(512)
        length = _final_path(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
        if not length:
            raise ctypes.WinError(ctypes.get_last_error())
        actual = buffer.value if length < len(buffer) else ""
        if actual.startswith("\\\\?\\") and actual[5:7] == ":\\":
            if str(path) == actual[4:] or path == Path(actual[4:]) or path == Path(actual):
                return
        elif path.resolve(strict=True) == path:
            return
        raise PermissionError(f"服务路径包含链接 {path.name}")


def read_source(path: Path, limit: int = -1, *, confined: bool = False, private: bool = False) -> bytes:
    """拒绝链接和设备。保存期间若路径被替换，不把前后两份文件当作同一版。"""
    no_links = getattr(os, "O_NOFOLLOW_ANY", 0) if confined else 0
    if confined and os.name != "nt" and not no_links and path.resolve(strict=True) != path:
        raise PermissionError(f"服务路径包含链接 {path.name}")
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise PermissionError(f"只能加载普通源码文件 {path.name}")
    fd = os.open(path, _OPEN_FLAGS | (no_links or _NOFOLLOW))
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise PermissionError(f"读取时源码位置已改变 {path.name}")
        if confined and os.name == "nt":
            _check_open_path(fd, path)
        if private and opened.st_nlink != 1:
            raise PermissionError(f"隔离服务文件不能有其它硬链接 {path.name}")
        size = min(limit, opened.st_size) if limit >= 0 else opened.st_size
        if size <= 256 * 1024 + 1 and (limit >= 0 or size > 0):
            # UI 子模块与热更新快照常读完整文件。小文件直接从已验证的句柄读取，
            # 避免每次创建 BufferedReader。上限允许时多探一个字节，检测并发增长。
            source = os.read(fd, size + 1 if limit < 0 or limit > size else size)
            if len(source) > size:
                raise OSError(f"服务文件长度已改变 {path.name}")
            if len(source) < size:
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    source += stream.read(size - len(source))
                if len(source) != size:
                    raise OSError(f"服务文件读取不完整 {path.name}")
        else:
            with os.fdopen(fd, "rb", closefd=False) as stream:
                source = stream.read(limit)
        after = path.lstat()
        # POSIX 的 lstat 已包含同一 inode 的变更时间。Windows 的路径时间与句柄
        # 时间语义不同，必须从同一句柄再次查询。两条路径均检查读后路径身份。
        current = after if os.name == "posix" else os.fstat(fd)
        if (
            (private and current.st_nlink != 1)
            or not os.path.samestat(opened, after)
            or opened.st_mtime_ns != after.st_mtime_ns
            or opened.st_size != after.st_size
            or opened.st_ctime_ns != current.st_ctime_ns
        ):
            raise OSError(f"读取期间源码仍在保存 {path.name}")
    finally:
        os.close(fd)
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
