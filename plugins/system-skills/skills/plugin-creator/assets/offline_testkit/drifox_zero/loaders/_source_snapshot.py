"""热更新和回合隔离共用的不可变源码快照。每个模块可独立解压。"""

import zlib
from compression import zstd
from dataclasses import dataclass
from hashlib import sha256
from tempfile import TemporaryFile
from threading import Lock
from typing import BinaryIO

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def pack_source(source: bytes) -> bytes:
    return zstd.compress(source, 2)


class SnapshotStore:
    """每轮扫描共用一个临时文件，最后一个快照释放时自动关闭。小文件和热更新仍留在内存。"""

    def __init__(self):
        self._file: BinaryIO | None = None
        self._lock = Lock()
        self._failed = False

    def store(self, packed: bytes) -> Snapshot:
        if len(packed) < 2048 or self._failed:
            return packed
        try:
            with self._lock:
                if self._file is None:
                    # 只使用原句柄，绝不按文件名重新打开。无缓冲写入失败时保留原始快照。
                    self._file = TemporaryFile(mode="w+b", buffering=0)
                offset = self._file.seek(0, 2)
                if self._file.write(packed) != len(packed):
                    raise OSError("写入源码快照不完整")
            return _Stored(self, offset, len(packed), sha256(packed).digest())
        except OSError:
            self._failed = True
            return packed

    def read(self, offset: int, size: int) -> bytes:
        with self._lock:
            assert self._file is not None
            self._file.seek(offset)
            return self._file.read(size)

    def __del__(self):
        if self._file is not None:
            self._file.close()


@dataclass(frozen=True, slots=True)
class _Stored:
    store: SnapshotStore
    offset: int
    size: int
    digest: bytes

    def __len__(self) -> int:
        return self.size

    def load(self) -> bytes:
        packed = self.store.read(self.offset, self.size)
        if len(packed) != self.size or sha256(packed).digest() != self.digest:
            raise OSError("源码快照损坏")
        return packed


type Snapshot = bytes | _Stored


def unpack_source(snapshot: Snapshot) -> bytes:
    if isinstance(snapshot, _Stored):
        snapshot = snapshot.load()
    # 已在运行中的监听器和预编译任务仍可能持有上一种格式。
    if snapshot.startswith(_ZSTD_MAGIC):
        return zstd.decompress(snapshot)
    return zlib.decompress(snapshot)


def matches_source(snapshot: Snapshot, source: bytes) -> bool:
    if isinstance(snapshot, _Stored):
        snapshot = snapshot.load()
    if snapshot.startswith(_ZSTD_MAGIC):
        size = zstd.get_frame_info(snapshot).decompressed_size
        if size is not None and size != len(source):
            return False
    return unpack_source(snapshot) == source
