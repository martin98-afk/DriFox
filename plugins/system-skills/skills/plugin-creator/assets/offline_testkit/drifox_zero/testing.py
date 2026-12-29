"""插件开发测试工具，仅依赖标准库。隔离注册表和生命周期，不隔离受测代码的系统权限。"""

from __future__ import annotations

import json
from pathlib import Path

from .distribution import primary_surface, surfaces
from .loaders._source_file import read_manifest_bytes


def _manifest(path: Path) -> dict:
    data = json.loads(read_manifest_bytes(path / ".drifox-plugin/plugin.json").decode("utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"].strip():
        raise ValueError("缺少有效的插件名")
    return data


def make_context(plugin_dir, *, surface, values, registry=None):
    """values 是插件取到的最终值。两个插件传入同一个 registry 即可测试跨插件服务。"""
    from .capabilities import catalog
    from .capabilities.registry import CapabilityRegistry

    manifest = _manifest(Path(plugin_dir))
    raw = manifest.get("capabilities")
    if "capabilities" in manifest and (not isinstance(raw, list) or not all(isinstance(s, str) for s in raw)):
        raise ValueError("capabilities 必须是数组")
    unknown = catalog.unknown_declared(raw)
    if unknown:
        raise ValueError(f"未知能力：{unknown}")
    declared = catalog.expand(raw or []) if raw is not None or int(manifest.get("api_version", 1)) >= 2 else None
    if registry is None:
        registry = CapabilityRegistry()
    _register(registry, surface, values)
    pool = registry.build_pool(plugin=manifest["name"], surface=surface, host=None, declared=declared)
    return {"capabilities": pool}


def _register(registry, surface, values):
    from .capabilities import catalog

    pending = {}
    for cap_id, value in values.items():
        spec = catalog.get(cap_id)
        if spec is None:
            raise ValueError(f"未知能力：{cap_id}")
        if surface not in spec.surfaces:
            raise ValueError(f"{cap_id} 不适用于 {surface}")
        if spec.value_style == "factory" and not callable(value):
            raise TypeError(f"{cap_id} 需要可调用的测试替身")
        pending[cap_id] = _provider(value)
    for cap_id, provider in pending.items():
        registry.register(cap_id, provider, surface=surface)


def _provider(value):
    def provide(host):
        return value

    return provide


class PluginTestRuntime:
    """只加载指定的普通服务插件，不扫描兄弟目录。使用 with 自动卸载和撤销句柄。"""

    def __init__(self, plugin_dir, *, values=None, surface=None, dependencies=()):
        from .manager import PluginManager, _uses_stdio

        directory = Path(plugin_dir).resolve(strict=True)
        self.name = directory.name
        self.dependencies = []
        for dependency in dependencies:
            path = Path(dependency).resolve(strict=True)
            if path.parent != directory.parent or path == directory or path.name in self.dependencies:
                raise ValueError("前置插件必须是不同的同级目录")
            manifest = _manifest(path)
            if (
                manifest["name"] != path.name
                or "system_services" in manifest
                or (not _uses_stdio(manifest) and not (path / "services/__init__.py").is_file())
            ):
                raise ValueError("前置插件必须是名称与目录一致的普通服务插件")
            self.dependencies.append(path.name)
        surface = surface or primary_surface()
        if surface not in surfaces():
            raise ValueError(f"未知入口 {surface}")
        self.manager = PluginManager(directory.parent, surface=surface)
        self.registry = self.manager.ctx.registry
        _register(self.registry, surface, values or {})

    def __enter__(self):
        try:
            self.reload_dependencies()
            self.reload()
        except BaseException:
            self.close()
            raise
        return self

    def reload_dependencies(self):
        """按指定顺序加载前置插件，用真实入口验证上游换代，不扫描其他目录。"""
        for name in self.dependencies:
            self._load(name)
            self.probe_process(name)
            if any(item["status"] != "active" for item in self.registry.dependency_snapshot(name)["bindings"]):
                raise RuntimeError(f"前置插件依赖未满足 {name}")

    def _load(self, name):
        info = self.manager.reload(name)
        if info is None or not info.has_component("services"):
            raise ValueError("试载需要普通插件的 services/__init__.py 入口或 service_process.stdio 声明")
        if info.load_blocked:
            raise RuntimeError(f"插件依赖未满足 {info.blocked_reason}")

    def reload(self):
        self._load(self.name)
        return self.services

    def probe_process(self, name=None):
        """等待独立进程的真实注册和健康检查。普通服务已经在发布前执行了检查。"""
        scope = self.registry._service_scopes[name or self.name]
        if worker := getattr(scope, "worker", None):
            return worker.probe()
        return None

    @property
    def services(self) -> list[str]:
        published = self.registry.dependency_snapshot(self.name)["services"]
        return sorted(item["id"] for item in published if item["surface"] == self.manager.ctx.surface)

    @property
    def bindings(self) -> list[dict]:
        return self.registry.dependency_snapshot(self.name)["bindings"]

    def __getitem__(self, cid: str):
        return self.manager.ctx[cid]

    def close(self):
        try:
            self.manager.close()
        finally:
            self.registry.clear()

    def __exit__(self, *exc):
        self.close()
