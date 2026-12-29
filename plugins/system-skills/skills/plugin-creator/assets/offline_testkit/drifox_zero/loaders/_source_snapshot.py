"""热更新和回合隔离共用的不可变源码快照。每个模块可独立解压。"""

import zlib
from compression import zstd

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def pack_source(source: bytes) -> bytes:
    return zstd.compress(source, 2)


def unpack_source(snapshot: bytes) -> bytes:
    # 已在运行中的监听器和预编译任务仍可能持有上一种格式。
    if snapshot.startswith(_ZSTD_MAGIC):
        return zstd.decompress(snapshot)
    return zlib.decompress(snapshot)


def matches_source(snapshot: bytes, source: bytes) -> bool:
    if snapshot.startswith(_ZSTD_MAGIC):
        size = zstd.get_frame_info(snapshot).decompressed_size
        if size is not None and size != len(source):
            return False
    return unpack_source(snapshot) == source
