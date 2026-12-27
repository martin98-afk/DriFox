"""小型目录服务的单次读取快照。仅在当前更新事务内持有，不跨版本缓存磁盘授权。"""

import os
from dataclasses import dataclass
from pathlib import Path

from ._service_code import revision
from ._source_file import read_source

_LIMIT = 256 * 1024
_ENTRY = "__init__.py"


def _single(folder):
    with os.scandir(folder) as listing:
        first = next(listing, None)
        return first is not None and first.name == _ENTRY and next(listing, None) is None


@dataclass(slots=True, frozen=True)
class SingleEntry:
    entry: Path
    manifest: Path
    raw: bytes
    source: bytes
    digest: bytes

    @classmethod
    def capture(cls, folder: Path):
        """目录增删、链接、进程组件和多文件包交回完整发现流程。"""
        services = folder / "services"
        entry = services / _ENTRY
        manifest = folder / ".drifox-plugin/plugin.json"
        try:
            if (
                folder.is_symlink()
                or services.is_symlink()
                or manifest.parent.is_symlink()
                or not _single(services)
                or entry.is_symlink()
            ):
                return None
            raw = read_source(manifest, _LIMIT + 1, confined=True)
            if len(raw) > _LIMIT:
                raise ValueError(f"服务清单太大 {folder.name}")
            source = read_source(entry, _LIMIT + 1, confined=True)
            if len(source) > _LIMIT:
                return None
        except FileNotFoundError, NotADirectoryError:
            return None
        return cls(entry, manifest, raw, source, revision(source))

    def verify(self, name):
        # 即便路径、mtime、文件大小全相同也复读内容。复核新增源码，允许无关数据发生变化。
        if (
            read_source(self.manifest, len(self.raw) + 1, confined=True) != self.raw
            or read_source(self.entry, len(self.source) + 1, confined=True) != self.source
            or (not _single(self.entry.parent) and list(self.entry.parent.rglob("*.py")) != [self.entry])
        ):
            raise RuntimeError(f"{name} 注册期间清单或源码已改变，放弃本次发布")
