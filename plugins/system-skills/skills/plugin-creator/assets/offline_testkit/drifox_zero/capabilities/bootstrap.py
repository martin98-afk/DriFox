"""按入口装配随包插件。普通插件的服务由其能力池发布，无法登记宿主上下文工厂。"""

from __future__ import annotations

import importlib.util
from contextlib import ExitStack
from functools import cache
from threading import RLock
from types import ModuleType

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.registry import CapabilityRegistry, _ProviderBatch
from drifox_zero.distribution import bundled, read_system, root, surfaces
from drifox_zero.loaders._entrypoint import call_entry, execute_entry

_lock = RLock()
_READY: dict[str, object] = {}


class SystemServices:
    """受信发布端只写当前批次。普通能力在消费池内按 host 与调用方授权延迟求值。"""

    def __init__(self, plugin: str, surface: str):
        self.plugin = plugin
        self.surface = surface
        self.batch = _ProviderBatch()

    def register(self, cap_id, provider, *, surface=None, legacy_key="", owner=None):
        surface = surface or self.surface
        spec = catalog.get(cap_id)
        if surface != self.surface or spec is None or surface not in spec.surfaces:
            raise ValueError(f"{self.plugin} 无法在 {self.surface} 提供 {cap_id}")
        if cap_id.startswith("service.") and catalog.service_owner(cap_id) != self.plugin:
            raise PermissionError(f"只能发布 service.{self.plugin}: 下的服务")
        if catalog.OWNERS.get(cap_id, self.plugin) != self.plugin:
            raise PermissionError(f"{self.plugin} 无权替换 {cap_id}")
        if not callable(provider):
            raise TypeError("provider 必须可调用")
        if (legacy_key or cap_id, surface) in (self.batch.aliases if legacy_key else self.batch.entries):
            raise ValueError(f"{self.plugin} 重复注册 {legacy_key or cap_id}")
        self.batch.register(cap_id, provider, surface=surface, owner=self.plugin, legacy_key=legacy_key)

    def interface(self, action, factory):
        """只导出具名成员。每一代只初始化一次，工厂不得返回完整实现模块。"""
        resolve = cache(factory)

        def member(name):
            return resolve()(name)

        self.provide(action, member)

    def provide(self, action, callback):
        """进程组装只在 runtime 入口取用。其他入口的清单即便声明同名 ID 也不能取得。"""
        cid = f"service.{self.plugin}:{action}"
        if self.surface != "runtime" or catalog.service_owner(cid) != self.plugin or not callable(callback):
            raise ValueError(f"非法运行时服务 {cid}")
        if (cid, self.surface) in self.batch.entries:
            raise ValueError(f"重复的运行时服务 {cid}")
        self.batch.register(cid, lambda _: callback, surface=self.surface, owner=self.plugin)


def _entry(name: str) -> ModuleType:
    directory = root() / "plugins" / name
    read_system(directory)
    source = directory / "services/__init__.py"
    spec = importlib.util.spec_from_file_location(f"plugins.{name}.services", source)
    if spec is None:
        raise ImportError(str(source))
    module = importlib.util.module_from_spec(spec)
    # 不依赖 mtime 的秒级精度。入口既不覆盖已发布模块，也不在试载时对外执行注册。
    execute_entry(compile(source.read_bytes(), str(source), "exec", dont_inherit=True), module)
    if not callable(getattr(module, "register_system", None)):
        raise TypeError(f"系统插件 {name} 缺少 register_system")
    return module


def _prepare(module, name, surface):
    context = SystemServices(name, surface)
    call_entry(module.register_system, context)
    return context.batch


def _ensure(surface: str) -> None:
    registry = CapabilityRegistry.get_instance()
    if _READY.get(surface) is registry._bootstrap_token:
        return
    with ExitStack() as cleanup, _lock:
        generation = registry._bootstrap_token
        if _READY.get(surface) is generation:
            return
        modules, updates = {}, {}
        for name in bundled() if surface != "default" else ():
            if name in registry._service_disabled:
                continue
            module = registry._service_modules.get(name) or _entry(name)
            modules[name] = module
            updates[name, surface] = _prepare(module, name, surface)
        registry.replace_services(updates, generation=generation, cleanup=cleanup)
        registry._service_modules.update(modules)
        _READY[surface] = generation


def ensure_registered(surface: str) -> None:
    if surface not in surfaces() or surface == "runtime":
        raise ValueError(f"未知 surface: {surface}")
    _ensure(surface)


def ensure_runtime() -> None:
    _ensure("runtime")


def reload_system(name: str, *, enabled: bool = True) -> bool:
    """只替换这一插件已启动的入口。失败保留旧批次，停用后 ensure 不会偷偷补回。"""
    registry = CapabilityRegistry.get_instance()
    with ExitStack() as cleanup, _lock:
        if name not in bundled() and name not in registry._service_modules:
            return False
        generation = registry._bootstrap_token
        module = _entry(name) if enabled else None
        updates = {
            (name, side): _prepare(module, name, side) if module is not None else None
            for side, token in _READY.items()
            if token is generation
        }
        registry.replace_services(updates, generation=generation, cleanup=cleanup)
        if module is not None:
            registry._service_modules[name] = module
            registry._service_disabled.discard(name)
        else:
            registry._service_modules.pop(name, None)
            registry._service_disabled.add(name)
    return True


def reset_bootstrap() -> None:
    """清空加载标记。下一次请求只从仍启用的系统插件取声明。"""
    with _lock:
        _READY.clear()
