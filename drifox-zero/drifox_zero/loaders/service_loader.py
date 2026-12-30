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
from drifox_zero.loaders import _service_code
from drifox_zero.loaders._entrypoint import call_entry, execute_entry
from drifox_zero.loaders._source_file import read_source

from ._trial import ServiceSetups, prepare_injections

logger = logging.getLogger(__name__)


class _Source(importlib.machinery.SourceFileLoader):
    def __init__(self, fullname, path, plugin, scope):
        super().__init__(fullname, str(path))
        self.plugin = plugin
        self.scope = scope

    def exec_module(self, module):
        self._execute(module, None)

    def _execute(self, module, snapshot):
        if self.scope.closed:
            raise ImportError("服务组件已卸载")
        digest = None
        if snapshot is None:
            requested = Path(self.path)
            captured = getattr(self.scope, "_service_children", None)
            if captured and requested in captured:
                path = requested
                raw, digest = captured[path]
            else:
                path = requested.resolve(strict=True)
                if requested.is_symlink() or not path.is_relative_to(self.plugin.path.resolve() / "services"):
                    raise ImportError("服务入口超出插件目录")
                raw = read_source(path)
        else:
            if self.path != str(snapshot.entry):
                raise ImportError("试载路径与发现时不一致")
            requested = path = snapshot.entry
            raw, digest = snapshot.source, snapshot.digest
            if snapshot.children:
                from types import MappingProxyType

                self.scope._service_children = MappingProxyType(snapshot.children)
        # 遵循 Python 源文件的编码声明，检查和编译共用同一份文本。
        # 无编码声明、BOM 与 CR 的常规 UTF-8 入口可直接解码。
        if b"#" not in raw and b"\r" not in raw and not raw.startswith(b"\xef\xbb\xbf"):
            text = raw.decode("utf-8")
        else:
            text = importlib.util.decode_source(raw)
        code = _service_code.checked_code(path, text, self.plugin)
        if code is None:
            raise ImportError(f"服务源码未能生成代码对象 {path.name}")
        # 试载结束后不跟踪延迟导入，避免把整包源码挂在长寿命的作用域上。
        inputs = getattr(self.scope, "_service_inputs", None)
        if inputs is not None:
            inputs[requested] = path, digest or _service_code.revision(raw)
        vars(module)["__drifox_runtime_scope__"] = self.scope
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
        spec = None
        captured = getattr(scope, "_service_children", None)
        if captured and fullname.count(".") == 1 and type(path) is list and len(path) == 1:
            # 仅在未改动的私有包路径中复用完整的平面目录索引。其余导入按标准查找规则处理。
            child = fullname.partition(".")[2]
            if child.isidentifier() and path[0] == str(plugin.path / "services"):
                candidate = plugin.path / "services" / (child + ".py")
                if candidate in captured:
                    spec = importlib.util.spec_from_file_location(fullname, candidate)
        if spec is None:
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
    def stage(cls, plugin, scope, *, snapshot=None):
        key = f"_drifox_services_{scope.generation}"
        path = snapshot.entry if snapshot is not None else plugin.path / "services" / "__init__.py"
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
        loader._execute(module, snapshot)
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


def _stage(reg, plugin, scope, *, standalone, surface, runtime=None, snapshot=None):
    from drifox_zero.capabilities.catalog import expand
    from drifox_zero.context import Context

    options = {}
    if standalone:
        options["declared"] = expand(plugin.manifest.get("capabilities", []))
    pool = reg.runtime_pool(scope, plugin.name, surface, None, **options)
    if "service_process" in plugin.manifest:
        from .process_service import stage

        stage(plugin, pool, scope, runtime=runtime)
        return
    module = _Packages.stage(plugin, scope) if snapshot is None else _Packages.stage(plugin, scope, snapshot=snapshot)
    if runtime is not None and runtime.stage(module, scope, pool, plugin):
        return
    if hasattr(module, "apply"):
        from copy import deepcopy
        from weakref import ref

        ctx = Context(pool=pool)
        # 插件可以保留和修改收到的配置，不能反向改写用于下一次比对的清单。
        args = [deepcopy(plugin.manifest["config"])] if "config" in plugin.manifest else []
        fork = ctx.plugin(module, *args, name=plugin.name)
        if standalone and (fork.required or fork.optional):
            from ..capabilities.catalog import service_owner

            scope.inject_owners = {service_owner(ctx._id(key)) for key in (*fork.required, *fork.optional)}
        if standalone and args:
            scope.config_fork = ref(fork)
    elif callable(getattr(module, "register_services", None)):
        call_entry(module.register_services, pool)
    else:
        raise TypeError(f"{plugin.name} 缺少 apply 或 register_services 入口")
    from ._entrypoint import check_health

    if scope.pending_setups.health is not None:
        return
    if scope.pending_setups.injections:
        scope.pending_setups.health = lambda: check_health(module)
    else:
        check_health(module)


def _load_batch(reg, plugins, *, standalone=False, remove=(), owner=None, current=None, snapshots=None):
    steps = _batch_steps(
        reg, plugins, standalone=standalone, remove=remove, owner=owner, current=current, snapshots=snapshots
    )
    try:
        next(steps)
    except StopIteration as result:
        return result.value
    steps.close()
    raise RuntimeError("异步服务请使用 start_async 或 reload_async")


def _batch_steps(reg, plugins, *, standalone=False, remove=(), owner=None, current=None, runtime=None, snapshots=None):
    """先验证所有候选入口，再一次性切换作用域。失败时之前的实例继续工作。"""
    from drifox_zero.capabilities.services import prepare_swap

    if standalone:
        surface = owner.surface if owner is not None else "default"
    else:
        surface = primary_surface()
        ensure_registered(surface)
    snapshots = runtime.snapshots if runtime is not None else snapshots or {}
    candidates = {}
    plugins = tuple(plugins)
    changing = set(remove) | {plugin.name for plugin in plugins}
    if current is not None and not all(current(plugin, "services") for plugin in plugins):
        raise RuntimeError("服务试载前插件或授权已改变")
    reuse = None
    with reg._lock:
        generation = reg._bootstrap_token
        # 单插件更新只取目标的前代。多插件更新保留原始注册顺序，以便逆序释放。
        if len(changing) == 1:
            name = next(iter(changing))
            previous = {name: scope} if (scope := reg._service_scopes.get(name)) is not None else {}
        else:
            previous = {name: scope for name, scope in reg._service_scopes.items() if name in changing}
        for plugin in plugins:
            worker = getattr(previous.get(plugin.name), "worker", None)
            if worker is not None and getattr(worker, "sandbox", ""):
                spec = plugin.manifest.get("service_process")
                if not isinstance(spec, dict) or spec.get("sandbox") != worker.sandbox:
                    raise PermissionError("不能在线取消服务资源限制")
            if worker is not None and getattr(worker, "stdio", None) is not None:
                spec = plugin.manifest.get("service_process")
                if not isinstance(spec, dict) or spec.get("stdio") != worker.manifest["service_process"]["stdio"]:
                    raise PermissionError("不能在线切换外部服务运行时或入口")
            if worker is not None and "service_process" not in plugin.manifest:
                raise PermissionError("不能在线将独立服务降为进程内插件")
            if (
                worker is not None
                and len(plugins) == 1
                and not remove
                and worker.path == plugin.path
                and worker.manifest == plugin.manifest
            ):
                # 相同授权和契约保留代理。导入期间消费者仍可调用原进程，不会触发依赖重绑。
                reuse = worker
    if reuse is not None:
        if runtime is None:
            if getattr(reuse, "stdio", None):
                reuse.reload(plugins[0])
            else:
                reuse.reload()
        else:
            # 等待试载时不得持有注册表锁。失败会中止目录版本提交，保留原代理和旧服务。
            yield lambda: runtime.reload_process(reuse, plugins[0])
        return True
    try:
        for plugin in plugins:
            if plugin.name in candidates:
                raise ValueError(f"重复的服务入口 {plugin.name}")
            scope = candidates[plugin.name] = PluginScope(plugin.name, "services")
            scope.pending_setups = ServiceSetups()
            scope._service_inputs = {}
            _stage(
                reg,
                plugin,
                scope,
                standalone=standalone,
                surface=surface,
                runtime=runtime,
                snapshot=snapshots.get(plugin.name),
            )
            if (setup := scope.pending_setups.async_setup) is not None:
                scope.pending_setups.async_setup = None
                yield setup
        validate = yield from prepare_injections(reg, previous, candidates)
        for scope in candidates.values():
            if (check := scope.pending_setups.health) is not None:
                if runtime is None:
                    check()
                else:
                    yield check
        if runtime is not None and runtime.needs_scan(candidates):
            yield runtime.recheck
        # 整批注册、健康检查完成后统一复核。后一个插件也可能改写先前入口或子模块。
        for plugin in plugins:
            scope = candidates[plugin.name]
            inputs, scope._service_inputs = scope._service_inputs, None
            snapshot = snapshots.get(plugin.name)
            if snapshot is not None:
                scope._service_children = None
                snapshot.verify(plugin.name)
                if snapshot.children:
                    for child, (_, digest) in snapshot.children.items():
                        seen = inputs.pop(child, None)
                        if seen is not None and seen != (child, digest):
                            raise RuntimeError(f"{plugin.name} 子模块快照已失效")
                if inputs.pop(snapshot.entry, None) != (snapshot.entry, snapshot.digest):
                    raise RuntimeError(f"{plugin.name} 入口快照已失效")
            for requested, (path, digest) in inputs.items():
                if (
                    requested.is_symlink()
                    or requested.resolve(strict=True) != path
                    or _service_code.revision(read_source(path)) != digest
                ):
                    raise RuntimeError(f"{plugin.name} 注册期间服务源码已改变，放弃本次发布")
            if current is not None and not current(plugin, "services"):
                raise RuntimeError(f"{plugin.name} 注册期间插件或授权已改变，放弃本次发布")
            if getattr(plugin, "_manifest_revision", None):
                if current is None and not plugin.manifest_matches_disk():
                    raise RuntimeError(f"{plugin.name} 注册期间清单已改变，放弃本次发布")
                scope._service_revision = plugin._manifest_revision
                scope._service_sources = {path: digest for path, digest in inputs.values()}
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
            if validate is not None:
                validate()
            retired = list(reversed(previous.values()))
            commit = prepare_swap(reg, retired, candidates.values())
            notify = commit()
            for scope in retired:
                scope.closed = True
                reg._runtime_scopes.discard(scope)
                reg._service_scopes.pop(scope.plugin, None)
            reg._service_scopes.update(candidates)
            released = [scope.pending_setups.seal() for scope in candidates.values()]
        del released
    except BaseException:
        with reg._lock:
            reg._runtime_scopes.difference_update(candidates.values())
        for scope in reversed(candidates.values()):
            scope._service_inputs = scope._service_children = None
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


def defer_source_reload(plugin, resume) -> bool:
    """只合并原目录、同一清单的源码保存。授权或来源改变时必须立即处理。"""
    revision = getattr(plugin, "_manifest_revision", None)
    if not revision:
        return False
    reg = CapabilityRegistry.get_instance()
    with reg._lock:
        scope = reg._service_scopes.get(plugin.name)
        if scope is None or getattr(scope, "_service_revision", None) != revision or not scope._reload_holds:
            return False
        sources = scope._service_sources
    root = plugin.path.resolve() / "services"
    if not sources or not all(path.is_relative_to(root) for path in sources):
        return False
    return scope.defer_reload(resume)


def active_sources(plugin):
    """监听线程只借用已提交代的路径和摘要。锁忙、来源或清单不明时保留通知。"""
    reg = CapabilityRegistry.get_instance()
    if not reg._lock.acquire(blocking=False):
        return None
    try:
        scope = reg._service_scopes.get(plugin.name)
        if scope is None or scope.closed or not getattr(scope, "_service_revision", None):
            return None
        if scope._service_revision == plugin._manifest_revision:
            return scope._service_sources
    finally:
        reg._lock.release()
    return None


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
    if reg.process_pool is not None and not reg.process_pool.owns_services(name):
        return True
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
    return _load_batch(reg, [plugin], current=getattr(manager, "component_is_current", None))


def start_services(manager, *, force=False) -> bool:
    """同步入口与桌面分片入口共享完全相同的装配顺序。"""
    steps = service_startup_steps(manager, force=force)
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


def service_startup_steps(manager, *, force=False):
    """仅在完整的单个插件事务之间交还控制权，不跨帧持有事务或锁。"""
    ensure_runtime()
    yield None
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
        yield None
    return success


def stop_services() -> None:
    reg = CapabilityRegistry.get_instance()
    for name in reversed(tuple(reg._service_scopes)):
        _unload(reg, name)
    from drifox_zero.loaders.live_source import clear

    clear()
