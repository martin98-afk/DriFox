"""插件清单文件签名。Windows 优先按路径取变更时间，避免逐文件打开句柄。"""

import ctypes
import os
import stat


class _FileStatBasicInformation(ctypes.Structure):
    """对应 Windows SDK winnt.h 中的 FILE_STAT_BASIC_INFORMATION。"""

    _fields_ = [
        ("file_id", ctypes.c_int64),
        ("created", ctypes.c_int64),
        ("accessed", ctypes.c_int64),
        ("modified", ctypes.c_int64),
        ("changed", ctypes.c_int64),
        ("allocated", ctypes.c_int64),
        ("size", ctypes.c_int64),
        ("attributes", ctypes.c_uint32),
        ("reparse_tag", ctypes.c_uint32),
        ("links", ctypes.c_uint32),
        ("device_type", ctypes.c_uint32),
        ("device_characteristics", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32),
        ("volume", ctypes.c_uint64),
        ("id128", ctypes.c_ubyte * 16),
    ]


_FILE_STAT_BASIC_BY_NAME = 3
_EPOCH_TICKS = 116444736000000000
_query = None
if os.name == "nt":
    _query = getattr(ctypes.WinDLL("kernel32", use_last_error=True), "GetFileInformationByName", None)
if _query is not None:
    _query.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.POINTER(_FileStatBasicInformation), ctypes.c_uint32]
    _query.restype = ctypes.c_int


def manifest_stamp(path: str) -> tuple[int, int, int, int, int] | None:
    if _query is not None:
        info = _FileStatBasicInformation()
        if _query(path, _FILE_STAT_BASIC_BY_NAME, ctypes.byref(info), ctypes.sizeof(info)):
            if info.changed and not info.attributes & (
                stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY
            ):
                if os.path.islink(os.path.dirname(path)):
                    return None
                return (
                    info.volume,
                    int.from_bytes(info.id128, "little") or info.file_id,
                    info.size,
                    (info.modified - _EPOCH_TICKS) * 100,
                    (info.changed - _EPOCH_TICKS) * 100,
                )
        elif ctypes.get_last_error() in (2, 3):
            return None

    # 较早的系统上，路径查询的 ctime 是创建时间，句柄查询才返回变更时间。
    st = os.lstat(path)
    if os.path.islink(os.path.dirname(path)):
        return None
    if os.name == "nt" and stat.S_ISREG(st.st_mode):
        with open(path, "rb", buffering=0) as manifest:
            st = os.fstat(manifest.fileno())
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
