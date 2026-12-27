"""独立服务组件。候选代通过注册检查后，撤销旧代，再激活新代依赖。"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import logging
import sys
import threading
from pathlib import Path

from drifox_zero.capabilities.bootstrap import ensure_registered, ensure_runtime, reload_system
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.distribution import bundled, inactive_services, primary_surface, trusted_path
from drifox_zero.kernel import plugin_inactive
from drifox_zero.loaders._ast_guard import contains_sys_modules_mutation
from drifox_zero.loaders._entrypoint import call_entry, execute_entry
from drifox_zero.loaders._source_file import read_source

logger = logging.getLogger(__name__)


class _Source(importlib.machinery.SourceFileLoader):
    def __init__(self, fullname, path, plugin, scope):
        super().__init__(fullname, str(path))
        self.plugin = plugin
        self.scope = scope

    def exec_module(self, module):
        if self.scope.closed:
            raise ImportError("服务组件已卸载")
        requested = Path(self.path)
        path = requested.resolve(strict=True)
        if requested.is_symlink() or not path.is_relative_to(self.plugin.path.resolve() / "services"):
            raise ImportError("服务入口超出插件目录")
        # 遵循 Python 源文件的编码声明，检查和编译共用同一份文本。
        source = importlib.util.decode_source(read_source(path))
        if contains_sys_modules_mutation(source, self.plugin.manifest.get("module_prefixes") or (), self.plugin.path):
            raise ImportError(f"服务组件不允许修改未声明的模块 {path.name}")
        vars(module)["__drifox_runtime_scope__"] = self.scope
        code = compile(source, str(path), "exec", dont_inherit=True)
        if self.scope.closed:
            raise ImportError("服务组件已卸载")
        execute_entry(code, module)
        if self.scope.closed:
            raise ImportError("服务组件已卸载")


class _Packages:
    """每个入口有独立包名。子模块也重新读源码，避免同秒等长保存命中旧字节码。"""

    loaded = {}
    _lock = threading.RLock()

    @classmethod
    def find_spec(cls, fullname, path=None, target=None):
        entry = cls.loaded.get(fullname.partition(".")[0])
        if entry is None:
            return None
        plugin, scope, modules = entry
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is not None:
            # 记录私有包下的每次导入，包括隐式命名空间和运行中才加载的子模块。
            # 保存实际加载规格，避免迟到的清理摘掉同名替换项。
            if isinstance(spec.loader, importlib.machinery.SourceFileLoader):
                spec.loader = _Source(fullname, spec.origin, plugin, scope)
            else:
                # 命名空间目录和非源码加载器也必须留在本插件的服务目录内。
                base = plugin.path.resolve() / "services"
                origins = (spec.origin,) if spec.origin else spec.submodule_search_locations or ()
                if any(not Path(origin).resolve(strict=True).is_relative_to(base) for origin in origins):
                    raise ImportError("服务子模块超出插件目录")
            with cls._lock:
                if scope.closed or cls.loaded.get(fullname.partition(".")[0]) is not entry:
                    raise ImportError("服务组件已卸载")
                modules[fullname] = spec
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
        modules = {key: spec}

        def release():
            with cls._lock:
                cls.loaded.pop(key, None)
                if not cls.loaded and cls in sys.meta_path:
                    sys.meta_path.remove(cls)
            # 不在包表锁内释放模块，析构器可能重新导入。
            for name, owned in reversed(modules.items()):
                current = sys.modules.get(name)
                if isinstance(current, type(sys)) and vars(current).get("__spec__") is owned:
                    if sys.modules.get(name) is current:
                        sys.modules.pop(name, None)

        with cls._lock:
            # 卸载先发生时，登记会直接失败，不能遗留 finder 和半初始化的入口。
            scope.on_dispose(release)
            if cls not in sys.meta_path:
                sys.meta_path.insert(0, cls)
            cls.loaded[key] = plugin, scope, modules
            sys.modules[key] = module
        loader.exec_module(module)
        return module


def _unload(reg, name):
    from drifox_zero.capabilities.services import prepare_swap

    with reg._lock:
        scope = reg._service_scopes.pop(name, None)
        if scope is None:
            return
        scope.closed = True
        reg._runtime_scopes.discard(scope)
        commit = prepare_swap(reg, (scope,), ())
        notify = commit()
    try:
        notify()
    finally:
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
        from copy import deepcopy
        from weakref import ref

        ctx = Context(pool=pool)
        # 插件可以保留和修改收到的配置，不能反向改写用于下一次比对的清单。
        args = [deepcopy(plugin.manifest["config"])] if "config" in plugin.manifest else []
        fork = ctx.plugin(module, *args, name=plugin.name)
        if standalone and args:
            scope.config_fork = ref(fork)
    elif callable(getattr(module, "register_services", None)):
        call_entry(module.register_services, pool)
    else:
        raise TypeError(f"{plugin.name} 缺少 apply 或 register_services 入口")


def _load_batch(reg, plugins, *, standalone=False, remove=(), owner=None):
    """先验证所有候选入口，再一次性切换作用域。失败时之前的实例继续工作。"""
    from drifox_zero.capabilities.services import prepare_swap

    if not standalone:
        ensure_registered(primary_surface())
    candidates = {}
    plugins = tuple(plugins)
    changing = set(remove) | {plugin.name for plugin in plugins}
    with reg._lock:
        generation = reg._bootstrap_token
        # 单插件更新只取目标的前代。多插件更新保留原始注册顺序，以便逆序释放。
        if len(changing) == 1:
            name = next(iter(changing))
            previous = {name: scope} if (scope := reg._service_scopes.get(name)) is not None else {}
        else:
            previous = {name: scope for name, scope in reg._service_scopes.items() if name in changing}
    try:
        for plugin in plugins:
            if plugin.name in candidates:
                raise ValueError(f"重复的服务入口 {plugin.name}")
            scope = candidates[plugin.name] = PluginScope(plugin.name, "services")
            scope.pending_setups = {}
            _stage(reg, plugin, scope, standalone=standalone)
        with reg._lock:
            if owner is not None and owner.closed:
                raise RuntimeError("试载时管理器已关闭")
            if reg._bootstrap_token is not generation:
                raise RuntimeError("试载时注册表已重置")
            for name in changing:
                prior = previous.get(name)
                candidate = candidates.get(name)
                if reg._service_scopes.get(name) is not prior or (candidate and candidate.closed):
                    raise RuntimeError(f"{name} 在试载期间已被替换或卸载")
            retired = list(reversed(previous.values()))
            commit = prepare_swap(reg, retired, candidates.values())
            notify = commit()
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
    try:
        notify()
    finally:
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


def reload_services(name: str, plugin, *, manager=None, source_paths: tuple[Path, ...] = ()) -> bool:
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
        if enabled and is_loaded(name):
            from drifox_zero.loaders.live_source import refresh

            return refresh(name, plugin.path, source_paths)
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
    from drifox_zero.loaders.live_source import clear

    clear()
