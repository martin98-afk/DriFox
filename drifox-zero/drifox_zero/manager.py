"""独立引擎的目录管理器。每个实例拥有自己的注册表，部署方可另外发布管理接口。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .capabilities.catalog import service_owner
from .context import Context
from .loaders.service_loader import _load_batch, _unload
from .plugin_deps import declared_of, evaluate, topo_order


@dataclass
class PluginInfo:
    name: str
    path: Path
    manifest: dict
    disabled_by_user: bool = False
    blocked_reason: str = ""
    revision: bytes = b""

    @property
    def load_blocked(self):
        return bool(self.blocked_reason)

    @property
    def version(self):
        return self.manifest.get("version", "0.0.0")

    def has_component(self, component):
        return component == "services" and self.manifest.get("components", {}).get(component, True)


class PluginManager:
    """发现并加载 <root>/<name>/services/__init__.py，支持精确更新和幂等释放。"""

    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory).resolve() if directory is not None else None
        self.ctx = Context()
        self._plugins: dict[str, PluginInfo] = {}
        self._disabled = set()
        self._initialized = False
        self.ctx.on_dispose(self._shutdown)

    def get_plugin(self, name):
        return self._plugins.get(name)

    def is_initialized(self):
        return self._initialized

    def is_component_enabled(self, name, component):
        plugin = self._plugins.get(name)
        return bool(
            plugin and plugin.has_component(component) and not plugin.disabled_by_user and not plugin.load_blocked
        )

    def iter_load_order(self):
        deps = {name: declared_of(info) for name, info in self._plugins.items()}
        for name in topo_order(self._plugins, deps):
            yield self._plugins[name]

    def _read(self, name: str):
        if self.ctx.closed:
            raise RuntimeError("管理器已关闭")
        if self.directory is None:
            raise RuntimeError("未指定插件目录")
        if not name or service_owner(f"service.{name}:check") != name:
            raise ValueError(f"非法插件名 {name}")
        path = self.directory / name
        manifest = path / ".drifox-plugin/plugin.json"
        if not path.is_dir() or not manifest.is_file() or not (path / "services/__init__.py").is_file():
            return None
        if path.is_symlink() or not manifest.resolve().is_relative_to(path) or (path / "services").is_symlink():
            raise ValueError(f"插件路径超出指定目录 {name}")
        if manifest.stat().st_size > 256 * 1024:
            raise ValueError(f"服务清单太大 {name}")
        info = json.loads(manifest.read_bytes())
        if not isinstance(info, dict) or info.get("name") != name or "system_services" in info:
            raise ValueError(f"无效的普通插件清单 {name}")
        caps, components = info.get("capabilities", []), info.get("components", {})
        if not isinstance(caps, list) or not all(isinstance(item, str) and item.strip() for item in caps):
            raise ValueError(f"能力声明格式有误 {name}")
        if not isinstance(components, dict) or not isinstance(components.get("services", True), bool):
            raise ValueError(f"组件声明格式有误 {name}")
        # 同秒等长保存也需要重载。只读取本插件的 Python 文件，不执行扫描到的模块。
        revision = hashlib.blake2b(digest_size=16)
        for file in sorted((path / "services").rglob("*.py")):
            if file.is_symlink() or not file.resolve().is_relative_to(path / "services"):
                raise ValueError(f"服务源码不在插件目录内 {file}")
            revision.update(file.relative_to(path).as_posix().encode())
            revision.update(hashlib.blake2b(file.read_bytes(), digest_size=16).digest())
        return PluginInfo(name, path, info, disabled_by_user=name in self._disabled, revision=revision.digest())

    def _sync(self, plugins, changed):
        if self.ctx.closed:
            raise RuntimeError("管理器已关闭")
        reasons = evaluate(plugins, disabled=self._disabled)
        reg = self.ctx.registry
        enabled = {
            name
            for name, info in plugins.items()
            if name not in reasons and not info.disabled_by_user and info.has_component("services")
        }
        active = set(reg._service_scopes)
        order = topo_order(plugins, {name: declared_of(info) for name, info in plugins.items()})
        stage = [plugins[name] for name in order if name in enabled and (name in changed or name not in active)]
        if stage or active - enabled:
            _load_batch(reg, stage, standalone=True, remove=active - enabled)
        self._plugins = plugins
        for name, info in plugins.items():
            info.blocked_reason = reasons.get(name, "")
        self._initialized = True

    def start(self):
        """首次发现及加载，后续调用仅更新代码、清单或依赖发生变化的插件。"""
        if self.directory is None:
            raise RuntimeError("未指定插件目录")
        plugins = {}
        for file in sorted(self.directory.glob("*/services/__init__.py")):
            if info := self._read(file.parent.parent.name):
                plugins[info.name] = info
        changed = {
            name
            for name, plugin in plugins.items()
            if (old := self._plugins.get(name)) is None
            or plugin.manifest != old.manifest
            or plugin.revision != old.revision
        }
        self._sync(plugins, changed)
        return self.ctx

    def reload(self, name: str):
        plugins = self._plugins.copy()
        if info := self._read(name):
            plugins[name] = info
        else:
            plugins.pop(name, None)
        self._sync(plugins, [name])
        return info

    def unload(self, name: str):
        self._disabled.add(name)
        plugins = self._plugins.copy()
        plugins.pop(name, None)
        self._sync(plugins, [])

    def enable(self, name: str):
        disabled = name in self._disabled
        self._disabled.discard(name)
        try:
            return self.reload(name)
        except BaseException:
            if disabled:
                self._disabled.add(name)
            raise

    def _shutdown(self):
        # start() 交出的根上下文与管理器共用生命周期，任一入口关闭均释放动态模块。
        for name in reversed(tuple(self.ctx.registry._service_scopes)):
            _unload(self.ctx.registry, name)
        self._plugins.clear()
        self._initialized = False

    def close(self):
        self.ctx.dispose()


@cache
def _standalone():
    return PluginManager()


def get_manager():
    """仅供使用进程默认注册表的加载器查询。"""
    import sys

    from .application import _require_engine, extension

    _require_engine(sys._getframe(1))
    provider = extension("manager")
    return provider() if provider else _standalone()
