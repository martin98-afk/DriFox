"""平面服务包的事务内快照。导入复用同一批已核实的字节，提交前逐个复读。"""

import os
from dataclasses import dataclass
from pathlib import Path

from ._service_code import revision
from ._source_file import read_source

_LIMIT = 256 * 1024
_ENTRY = "__init__.py"


def _members(folder):
    # 限制目录枚举成本。嵌套包、链接、原生扩展和大目录沿用完整发现与导入。
    with os.scandir(folder) as listing:
        names = []
        for index, item in enumerate(listing):
            if index >= 128:
                return None
            if item.name == "__pycache__" and item.is_dir(follow_symlinks=False):
                if os.name == "nt" and Path(item.path).is_junction():
                    return None
                # 只忽略普通字节码，目录内新增 Python 源文件仍须回到完整扫描。
                with os.scandir(item.path) as cache:
                    for n, child in enumerate(cache):
                        if n >= 128 or not child.name.endswith(".pyc") or not child.is_file(follow_symlinks=False):
                            return None
                continue
            if not item.is_file(follow_symlinks=False):
                return None
            if item.name.endswith(".py"):
                if len(names) >= 64:
                    return None
                names.append(item.name)
            elif not item.name.endswith((".json", ".txt", ".md", ".yaml", ".yml", ".toml")):
                return None
    return names if _ENTRY in names else None


@dataclass(slots=True, frozen=True)
class FlatSnapshot:
    entry: Path
    manifest: Path
    raw: bytes
    source: bytes
    digest: bytes
    children: dict[Path, tuple[bytes, bytes]] | None
    size: int

    @classmethod
    def capture(cls, folder: Path, remaining: int):
        services = folder / "services"
        entry = services / _ENTRY
        manifest = folder / ".drifox-plugin/plugin.json"
        try:
            if folder.is_symlink() or services.is_symlink() or manifest.parent.is_symlink():
                return None
            names = _members(services)
            if not names:
                return None
            raw = read_source(manifest, _LIMIT + 1, confined=True)
            if len(raw) > _LIMIT:
                raise ValueError(f"服务清单太大 {folder.name}")
            source = read_source(entry, _LIMIT + 1, confined=True)
            size = len(source) + len(raw)
            if len(source) > _LIMIT or size > remaining:
                return None
            children = None
            if len(names) > 1:
                children = {}
                for name in sorted(names):
                    if name == _ENTRY:
                        continue
                    path = services / name
                    limit = min(_LIMIT, remaining - size)
                    data = read_source(path, limit + 1, confined=True)
                    if len(data) > limit:
                        return None
                    children[path] = (data, revision(data))
                    size += len(data)
        except FileNotFoundError, NotADirectoryError:
            return None
        return cls(entry, manifest, raw, source, revision(source), children, size)

    def verify(self, name):
        # 同秒等长保存仍核对内容。新增非源码文件不改变服务版本。
        folder = self.entry.parent
        if (
            read_source(self.manifest, len(self.raw) + 1, confined=True) != self.raw
            or read_source(self.entry, len(self.source) + 1, confined=True) != self.source
        ):
            raise RuntimeError(f"{name} 注册期间清单或源码已改变，放弃本次发布")
        if self.children:
            for path, (data, _) in self.children.items():
                if read_source(path, len(data) + 1, confined=True) != data:
                    raise RuntimeError(f"{name} 注册期间源码已改变，放弃本次发布")
        # 已逐个复核所有原文件，仍需发现新加入的模块。
        names = _members(folder)
        if names is not None and not self.children and len(names) == 1:
            return
        expected = {self.entry}
        if self.children:
            expected.update(self.children)
        current = set(folder.rglob("*.py")) if names is None else {folder / item for item in names}
        if current != expected:
            raise RuntimeError(f"{name} 注册期间源码已改变，放弃本次发布")
