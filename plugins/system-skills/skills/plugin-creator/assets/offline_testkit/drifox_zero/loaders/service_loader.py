"""独立服务组件。候选代通过注册检查后，撤销旧代，再激活新代依赖。"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import logging
import sys
import threading
from collections import defaultdict
from pathlib import Path

from drifox_zero.capabilities.bootstrap import ensure_registered, ensure_runtime, reload_system
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.distribution import bundled, inactive_services, primary_surface, trusted_path
from drifox_zero.kernel import plugin_inactive
from drifox_zero.loaders._ast_guard import contains_sys_modules_mutation
from drifox_zero.loaders._entrypoint import call_entry, execute_entry

logger = logging.getLogger(__name__)

_pending = defaultdict(set)
_events_lock = threading.Lock()


def note_changes(name, events):
    """监听线程只记录文件名。主线程一次性取出防抖窗口内的所有修改。"""
    if name in bundled():
        with _events_lock:
            _pending[name].update(Path(path) for _, path in events)


class _Source(importlib.machinery.SourceFileLoader):
    def __init__(self, fullname, path, plugin, scope):
        super().__init__(fullname, str(path))
        self.plugin = plugin
        self.scope = scope

    def exec_module(self, module):
        if self.scope.closed:
            raise ImportError("服务组件已卸载")
        path = Path(self.path).resolve(strict=True)
        if not path.is_relative_to(self.plugin.path.resolve() / "services"):
            raise ImportError("服务入口超出插件目录")
        source = path.read_bytes()
        if contains_sys_modules_mutation(
            source.decode("utf-8-sig"), self.plugin.manifest.get("module_prefixes") or (), self.plugin.path
        ):
            raise ImportError(f"服务组件不允许修改未声明的模块 {path.name}")
        module.__drifox_runtime_scope__ = self.scope
        execute_entry(compile(source, str(path), "exec", dont_inherit=True), module)


class _Packages:
    """每个入口有独立包名。子模块也重新读源码，避免同秒等长保存命中旧字节码。"""

    loaded = {}

    @classmethod
    def find_spec(cls, fullname, path=None, target=None):
        entry = cls.loaded.get(fullname.partition(".")[0])
        if entry is None:
            return None
        plugin, scope = entry
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is not None and isinstance(spec.loader, importlib.machinery.SourceFileLoader):
            spec.loader = _Source(fullname, spec.origin, plugin, scope)
        return spec

    @classmethod
    def stage(cls, plugin, scope):
        key = f"_drifox_services_{scope.generation}"
        path = plugin.path / "services" / "__init__.py"
        loader = _Source(key, path, plugin, scope)
        spec = importlib.util.spec_from_file_location(key, path, loader=loader)
        if spec is None:
            raise ImportError(str(path))
        module = importlib.util.module_from_spec(spec)
        if cls not in sys.meta_path:
            sys.meta_path.insert(0, cls)
        cls.loaded[key] = plugin, scope
        sys.modules[key] = module

        def release():
            cls.loaded.pop(key, None)
            for name in tuple(sys.modules):
                if name == key or name.startswith(key + "."):
                    sys.modules.pop(name, None)
            if not cls.loaded and cls in sys.meta_path:
                sys.meta_path.remove(cls)

        scope.on_dispose(release)
        loader.exec_module(module)
        return module


def _unload(reg, name):
    with reg._lock:
        scope = reg._service_scopes.pop(name, None)
        if scope is not None:
            scope.closed = True
            reg._runtime_scopes.discard(scope)
    if scope is not None:
        scope.close()


def _stage(reg, plugin, scope, *, standalone):
    from drifox_zero.capabilities.catalog import expand
    from drifox_zero.context import Context

    options = {}
    if standalone:
        options["declared"] = expand(plugin.manifest.get("capabilities", []))
    surface = "default" if standalone else primary_surface()
    pool = reg.runtime_pool(scope, plugin.name, surface, None, **options)
    module = _Packages.stage(plugin, scope)
    if hasattr(module, "apply"):
        ctx = Context(pool=pool)
        args = [plugin.manifest["config"]] if "config" in plugin.manifest else []
        ctx.plugin(module, *args, name=plugin.name)
    elif callable(getattr(module, "register_services", None)):
        call_entry(module.register_services, pool)
    else:
        raise TypeError(f"{plugin.name} 缺少 apply 或 register_services 入口")


def _load_batch(reg, plugins, *, standalone=False, remove=()):
    """先验证所有候选入口，再一次性切换作用域。失败时之前的实例继续工作。"""
    if not standalone:
        ensure_registered(primary_surface())
    candidates = {}
    with reg._lock:
        generation = reg._bootstrap_token
        previous = reg._service_scopes.copy()
    try:
        for plugin in plugins:
            if plugin.name in candidates:
                raise ValueError(f"重复的服务入口 {plugin.name}")
            scope = candidates[plugin.name] = PluginScope(plugin.name, "services")
            scope.pending_setups = {}
            _stage(reg, plugin, scope, standalone=standalone)
        with reg._lock:
            if reg._bootstrap_token is not generation:
                raise RuntimeError("试载时注册表已重置")
            changing = set(remove) | candidates.keys()
            for name in changing:
                prior = previous.get(name)
                candidate = candidates.get(name)
                if reg._service_scopes.get(name) is not prior or (candidate and candidate.closed):
                    raise RuntimeError(f"{name} 在试载期间已被替换或卸载")
                if candidate is not None:
                    for key in candidate.service_keys or ():
                        if key in reg._entries and (prior is None or key not in (prior.service_keys or ())):
                            raise RuntimeError(f"服务 {key[0]} 已被占用")
            retired = [scope for name, scope in reversed(previous.items()) if name in changing]
            for scope in retired:
                scope.closed = True
                reg._runtime_scopes.discard(scope)
                reg._service_scopes.pop(scope.plugin, None)
            reg._service_scopes.update(candidates)
    except BaseException:
        with reg._lock:
            reg._runtime_scopes.difference_update(candidates.values())
        for scope in reversed(candidates.values()):
            scope.close()
        raise
    for scope in retired:
        scope.close()
    for scope in candidates.values():
        reg._start_published_effects(scope)
    return True


def _load(reg, plugin, *, standalone=False):
    return _load_batch(reg, [plugin], standalone=standalone)


def is_loaded(name: str) -> bool:
    reg = CapabilityRegistry.get_instance()
    with reg._lock:
        scope = reg._service_scopes.get(name)
        return name in reg._service_modules or bool(scope and not scope.closed)


def reload_services(name: str, plugin, *, manager=None) -> bool:
    """组件停用、清单移除和插件删除走相同的撤销路径。"""
    from drifox_zero.manager import get_manager

    if name in inactive_services():
        return True
    manager = manager or get_manager()
    reg = CapabilityRegistry.get_instance()
    enabled = (
        plugin is not None
        and not plugin_inactive(plugin)
        and plugin.has_component("services")
        and manager.is_component_enabled(name, "services")
    )
    if name in bundled() or name in reg._service_modules:
        if enabled and (plugin.name != plugin.path.name or not trusted_path(plugin.path) or not plugin.is_system):
            raise PermissionError(f"非分发目录不能替换 {name} 的系统服务")
        with _events_lock:
            paths = _pending.pop(name, set())
        if enabled and is_loaded(name):
            from drifox_zero.loaders.live_source import refresh

            return refresh(name, plugin.path, paths, lambda: reload_system(name))
        return reload_system(name, enabled=enabled)
    if not enabled:
        _unload(reg, name)
        return True
    return _load(reg, plugin)


def start_services(manager, *, force=False) -> bool:
    """按插件顺序启动。注入可以先于发布，后到的服务会唤醒等待者。"""
    ensure_runtime()
    reg = CapabilityRegistry.get_instance()
    plugins = {p.name: p for p in manager.iter_load_order() if p.has_component("services")}
    success = True
    for name in tuple(reg._service_scopes):
        if name not in plugins:
            _unload(reg, name)
    for name, plugin in plugins.items():
        enabled = not plugin_inactive(plugin) and manager.is_component_enabled(name, "services")
        runtime = getattr(plugin, "runtime", None)
        if not force and enabled == is_loaded(name):
            if enabled and runtime is not None:
                runtime.observe("services")
            continue
        token = runtime.begin("services") if runtime is not None and enabled else None
        error = ""
        try:
            ok = reload_services(name, plugin, manager=manager)
        except (Exception, SystemExit) as exc:
            ok = False
            error = type(exc).__name__
            logger.exception("[Services] 加载 %s 失败，保留其上一代服务", name)
        if not ok:
            success = False
        if runtime is not None:
            if enabled:
                runtime.finish("services", token, ok, error=error, retained=not ok and is_loaded(name))
            else:
                runtime.retire("services", "" if ok else error or "服务卸载失败")
    return success


def stop_services() -> None:
    reg = CapabilityRegistry.get_instance()
    for name in reversed(tuple(reg._service_scopes)):
        _unload(reg, name)
    with _events_lock:
        _pending.clear()
    from drifox_zero.loaders.live_source import clear

    clear()
