"""按入口装配随包插件。普通插件的服务由其能力池发布，无法登记宿主上下文工厂。"""

from __future__ import annotations

import importlib.util
from contextlib import ExitStack
from functools import lru_cache
from threading import RLock
from types import ModuleType

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.registry import CapabilityRegistry, _ProviderBatch
from drifox_zero.distribution import bundled, read_system, root, runtime_contracts, surfaces
from drifox_zero.loaders._entrypoint import check_health, execute_entry
from drifox_zero.loaders._source_file import read_source

_lock = RLock()
_READY: dict[str, object] = {}


class SystemServices:
    """受信发布端只写当前批次。普通能力在消费池内按 host 与调用方授权延迟求值。"""

    def __init__(self, plugin: str, surface: str):
        self.plugin = plugin
        self.surface = surface
        self.batch = _ProviderBatch()
        self._submission = None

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

    def local_interfaces(self, register):
        if self._submission is None:
            raise PermissionError("模块接口只能在登记事务中发布")
        return self._submission.local_interfaces(self.plugin, register)

    def interface(self, action, factory):
        """只导出具名成员。每一代只初始化一次，工厂不得返回完整实现模块。"""
        if not callable(factory):
            raise TypeError("接口工厂必须可调用")
        resolve = None

        def member(name):
            nonlocal resolve
            # 绝大多数接口在本代未被读取。只缓存成功创建的解析器，不为每项分配缓存包装器。
            if resolve is None:
                lookup = factory()
                if not callable(lookup):
                    raise TypeError("接口工厂必须返回成员查询函数")
                resolve = lookup
            return resolve(name)

        self.provide(action, member)

    def provide(self, action, callback):
        """进程组装只在 runtime 入口取用。其他入口的清单即便声明同名 ID 也不能取得。"""
        cid = f"service.{self.plugin}:{action}"
        if self.surface != "runtime" or catalog.service_owner(cid) != self.plugin or not callable(callback):
            raise ValueError(f"非法运行时服务 {cid}")
        if (cid, self.surface) in self.batch.entries:
            raise ValueError(f"重复的运行时服务 {cid}")
        declaration = bundled().get(self.plugin, {}).get("system_services", {})
        if declaration.get("contract_only"):
            if action not in declaration.get("implements", {}).values():
                raise ValueError(f"{cid} 需要声明实现契约")

            def bind(_host, ctx):
                consumer = bundled().get(ctx.plugin, {})
                if cid not in runtime_contracts(ctx.plugin, consumer):
                    raise PermissionError(f"{ctx.plugin} 无权直连 {cid}")
                return callback

            self.batch.register(cid, bind, surface=self.surface, owner=self.plugin)
        else:
            self.batch.register(cid, lambda _: callback, surface=self.surface, owner=self.plugin)
        # 只保留声明过的服务操作。注册工厂需要临时事务，不能在提交后用空宿主调用。
        self.batch.entries[cid, self.surface].turn_action = callback


class ServiceContractError(ValueError):
    """合法的 Python 入口漏掉了已在使用的分发契约。"""

    def __init__(self, surface, cid, alias=""):
        self.surface = surface
        self.cid = cid
        super().__init__(f"{surface} 入口缺少 {cid}" + (f" 的原绑定 {alias}" if alias else ""))


def _required_runtime(name, cid, registry):
    # 只有出现缺项才检查消费者。沿用当前生效的授权，允许先迁移调用方、再撤掉旧服务。
    manifests = bundled()
    for consumer, info in manifests.items():
        if consumer in registry._service_disabled:
            continue
        if cid in registry._runtime_policies.get(consumer, info.get("capabilities", ())):
            return True
    declarations = manifests[name]["system_services"]
    action = cid.partition(":")[2]
    return (
        action == declarations.get("refresh")
        or action == declarations.get("entry_router")
        or (action == "initialize" and bool(declarations.get("initialize")))
        or action in declarations.get("extensions", {}).values()
        or action in declarations.get("entries", {}).values()
        or action in declarations.get("implements", {}).values()
        or any(binding.partition(".")[0] == action for binding in declarations.get("sdk", {}).values())
    )


def _check_contracts(registry, updates):
    # 只比较已成功发布的固定契约。动态服务仍可按需撤回，显式停用不受此检查影响。
    for group, batch in updates.items():
        previous = registry._service_batches.get(group)
        if previous is None:
            continue
        name, surface = group
        for cid, _ in previous.entries.keys() - batch.entries.keys():
            if catalog.OWNERS.get(cid) == name or (surface == "runtime" and _required_runtime(name, cid, registry)):
                raise ServiceContractError(surface, cid)
        for key, (cid, _) in previous.aliases.items():
            binding = batch.aliases.get(key)
            if catalog.OWNERS.get(cid) == name and (not binding or binding[0] != cid):
                raise ServiceContractError(surface, cid, key[0])


@lru_cache(maxsize=12)
def _compile_entry(source, filename):
    # 缓存只保留代码，不复用模块、服务、闭包或授权。按实际字节匹配同秒、同长度的覆盖保存。
    return compile(source, filename, "exec", dont_inherit=True)


def _entry(name: str, candidate=None) -> ModuleType:
    directory = root() / "plugins" / name
    read_system(directory)
    source = directory / "services/__init__.py"
    spec = importlib.util.spec_from_file_location(f"plugins.{name}.services", source)
    if spec is None:
        raise ImportError(str(source))
    module = importlib.util.module_from_spec(spec)
    # 不依赖 mtime 的秒级精度。入口既不覆盖已发布模块，也不在试载时对外执行注册。
    if candidate is None:
        data = read_source(source)
        code = (_compile_entry if len(data) <= 64 * 1024 else _compile_entry.__wrapped__)(data, str(source))
    else:
        code = candidate.entry_code
        if code is None or code.co_filename != str(source) or read_source(source) != candidate.source:
            raise RuntimeError(f"{name} 服务入口已改变，放弃本次试载")
    execute_entry(code, module)
    if not callable(getattr(module, "register_system", None)):
        raise TypeError(f"系统插件 {name} 缺少 register_system")
    return module


def _prepare(module, name, surface, batches=None):
    context = SystemServices(name, surface)
    spec = bundled().get(name, {}).get("system_services", {})
    if spec.get("contract_only"):
        from .contributions import contribute

        contribute(module, context, batches or {}, CapabilityRegistry.get_instance())
    else:
        from .contributions import publish_services

        publish_services(module, context)
        if (
            surface == "runtime"
            and (port := spec.get("registration_port"))
            and (port, surface) not in context.batch.entries
        ):
            raise ServiceContractError(surface, port)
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
        # 同一候选事务先装配管理插件，再把未公开的注册能力交给实现插件。
        manifests = bundled() if surface != "default" else {}
        for name in sorted(manifests, key=lambda p: bool(manifests[p]["system_services"].get("contract_only"))):
            if name in registry._service_disabled:
                continue
            module = registry._service_modules.get(name) or _entry(name)
            modules[name] = module
            updates[name, surface] = _prepare(module, name, surface, updates)
        registry.replace_services(updates, generation=generation, cleanup=cleanup)
        registry._service_modules.update(modules)
        _READY[surface] = generation


def ensure_registered(surface: str) -> None:
    if surface not in surfaces() or surface == "runtime":
        raise ValueError(f"未知 surface: {surface}")
    _ensure(surface)


def ensure_runtime() -> None:
    _ensure("runtime")


def reload_system(name: str, *, enabled: bool = True, _candidate=None, _entry_only=False) -> bool:
    """只替换这一插件已启动的入口。失败保留旧批次，停用后 ensure 不会偷偷补回。"""
    registry = CapabilityRegistry.get_instance()
    with ExitStack() as cleanup, _lock:
        if name not in bundled() and name not in registry._service_modules:
            return False
        generation = registry._bootstrap_token
        prior = registry._service_modules.get(name)
        module = _entry(name, _candidate) if enabled else None
        updates = {
            (name, side): _prepare(module, name, side) if module is not None else None
            for side, token in _READY.items()
            if token is generation
        }
        if _candidate is not None:
            if read_source(root() / "plugins" / name / "services/__init__.py") != _candidate.source:
                raise RuntimeError(f"{name} 注册期间入口再次保存，放弃本次发布")
        with registry._lock:
            if registry._service_modules.get(name) is not prior:
                raise RuntimeError(f"{name} 注册期间服务已换代")
            if enabled:
                _check_contracts(registry, updates)
            from drifox_zero import turns

            # 仅用 pin/release 的调用方没有会话快照。入口增量必须在提交时再次验证，
            # 保留所有已启动面的绑定，避免同一回合观察到不同版本或意外断开旧订阅。
            if enabled and _entry_only and bundled()[name]["system_services"].get("turn_bound"):
                if not turns.versioned_owners():
                    if _candidate is None or not _candidate.extension:
                        raise RuntimeError("回合期间入口再次保存")
                    for group, update in updates.items():
                        old = registry._service_batches.get(group)
                        if old is not None and update is not None:
                            if old.entries.keys() - update.entries.keys():
                                raise RuntimeError("回合期间不能移除已有服务")
                            update.entries.update(old.entries)
                            update.aliases.update(old.aliases)
            previous = registry._service_batches.get((name, "runtime"))
            batch = updates.get((name, "runtime"))
            if (
                previous is not None
                and batch is not None
                and _entry_only
                and _candidate is not None
                and _candidate.extension
                and turns.has_sessions()
            ):
                batch.entries.update(previous.entries)
            probe = module is not None and "__drifox_health__" in vars(module)
            before = {key: registry._service_batches.get(key) for key in updates} if probe else {}
            disabled = name in registry._service_disabled
            registry.replace_services(
                updates, generation=generation, cleanup=cleanup, retain_identical=_entry_only and _candidate is not None
            )
            if module is not None:
                registry._service_modules[name] = module
                registry._service_disabled.discard(name)
                if probe:
                    # 仅受信的同步自检可观察已切换的真实表。依赖回调和其它线程尚未看到候选。
                    try:
                        check_health(module)
                    except BaseException:
                        cleanup.pop_all()
                        registry.replace_services(before, generation=generation, cleanup=ExitStack())
                        if prior is None:
                            registry._service_modules.pop(name, None)
                        else:
                            registry._service_modules[name] = prior
                        if disabled:
                            registry._service_disabled.add(name)
                        raise
            else:
                registry._service_modules.pop(name, None)
                registry._service_disabled.add(name)
            if previous is not None and turns.has_sessions():
                for key, entry in previous.entries.items():
                    current = registry._entries.get(key)
                    if current is None:
                        turns.invalidate(entry)
                    elif current is not entry and entry.turn_action is not None:
                        turns.advance(entry, current, entry.turn_action)
    return True


def reset_bootstrap() -> None:
    """清空加载标记。下一次请求只从仍启用的系统插件取声明。"""
    with _lock:
        _READY.clear()
