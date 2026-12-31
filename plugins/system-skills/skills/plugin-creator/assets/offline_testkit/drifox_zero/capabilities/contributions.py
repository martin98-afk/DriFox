"""随包实现只从本次装配池取得管理插件公开的注册方法。候选服务随批次原子提交。"""

import sys
from functools import partial
from importlib import import_module
from threading import get_ident

from drifox_zero.distribution import bundled
from drifox_zero.loaders._entrypoint import call_entry


def local_module_path(source):
    if type(source) is not str or not source.startswith("."):
        raise ValueError("接口需要插件内相对模块")
    path = source[2:] if source.startswith("..") else source[1:]
    if not all(map(str.isidentifier, path.split("."))):
        raise ValueError(f"无效的插件内模块 {source!r}")
    return source


class _Submission:
    def __init__(self, services):
        self.services = services
        self.thread = get_ident()

    def check(self, plugin):
        if self.thread != get_ident() or self.services is None or self.services.plugin != plugin:
            raise PermissionError("无效的实现注册事务")

    def local_interfaces(self, plugin, register, interface=None):
        """相对路径只能基于当前登记事务的随包插件，查找成员时才加载实现。"""
        from drifox_zero.application import _module_owner, exports

        self.check(plugin)
        package = f"plugins.{plugin}.services"
        module = sys.modules.get(f"{package}.api")
        if (
            module is None
            or vars(module).get("register") is not register
            or getattr(register, "__globals__", None) is not vars(module)
            or _module_owner(vars(module)) != plugin
        ):
            raise PermissionError("只能从本插件的接口入口登记模块")

        def load(source, /, *names, **aliases):
            return exports(import_module(source, package), *names, **aliases)

        def publish_module(action, source, /, *names, **aliases):
            self.check(plugin)
            submit = self.services.interface if interface is None else interface
            submit(action, partial(load, local_module_path(source), *names, **aliases))

        return publish_module


def publish_services(module, services):
    """管理插件的局部模块接口也只允许在当前同步登记事务中发布。"""
    transaction = services._submission = _Submission(services)
    try:
        call_entry(module.register_system, services)
    finally:
        transaction.services = services._submission = None


class _Registrar:
    """每个入口仅允许提交归属本领域且在实现清单声明的操作。"""

    def __init__(self, transaction, plugin, actions):
        self._transaction = transaction
        self._plugin = plugin
        self._remaining = set(actions)

    def _submit(self, action, callback, interface):
        self._transaction.check(self._plugin)
        if action not in self._remaining:
            raise PermissionError(f"未声明或已提交的契约操作 {action}")
        services = self._transaction.services
        (services.interface if interface else services.provide)(action, callback)
        self._remaining.remove(action)

    def local_interfaces(self, register):
        return self._transaction.local_interfaces(self._plugin, register, self.interface)

    def interface(self, action, factory):
        self._submit(action, factory, True)

    def provide(self, action, callback):
        self._submit(action, callback, False)


def publish_contracts(services, cid):
    """领域归属由管理插件的 uses 声明。该能力只在受信实现的试载事务内有效。"""
    if services.surface != "runtime":
        return
    spec = bundled()[services.plugin]["system_services"]
    if spec["registration_port"] != cid or "entry_only" not in spec["provides"][cid]["flags"]:
        raise ValueError(f"注册入口不匹配 {cid}")
    roles = frozenset(spec["uses"])

    def provider(transaction, ctx):
        if type(transaction) is not _Submission:
            raise PermissionError("实现注册只能在装配事务中使用")
        transaction.check(ctx.plugin)
        impl = bundled()[ctx.plugin]
        actions = {action for role, action in impl["system_services"]["implements"].items() if role in roles}
        if not actions or cid not in impl["capabilities"]:
            raise PermissionError(f"{ctx.plugin} 无权注册 {cid}")

        def register(declare):
            transaction.check(ctx.plugin)
            writer = _Registrar(transaction, ctx.plugin, actions)
            call_entry(declare, writer)
            if writer._remaining:
                raise ValueError(f"{ctx.plugin} 缺少契约操作 {sorted(writer._remaining)}")

        return register

    services.register(cid, provider)


def required_registration_ports(name):
    """已装配的实现契约所必需的登记入口。运行时不可通过清单编辑删掉其中一部分。"""
    manifests = bundled()
    spec = manifests.get(name, {}).get("system_services", {})
    if not spec.get("contract_only"):
        return frozenset()
    roles = set(spec.get("implements", ()))
    return frozenset(
        owner["registration_port"]
        for info in manifests.values()
        if (owner := info["system_services"]).get("registration_port") and roles.intersection(owner["uses"])
    )


def contribute(module, services, batches, registry):
    from .pool import CapabilityPool

    if services.surface != "runtime":
        return
    manifest = bundled()[services.plugin]
    roles = manifest["system_services"]["implements"]
    grants = registry._runtime_policies.get(services.plugin, manifest["capabilities"])
    providers = {}
    covered = set()
    for name, info in bundled().items():
        owner = info["system_services"]
        port = owner.get("registration_port")
        if not port:
            continue
        overlap = set(roles).intersection(owner["uses"])
        if not overlap:
            continue
        if port not in grants or overlap & covered:
            raise PermissionError(f"{services.plugin} 无法登记契约 {port}")
        group = (name, "runtime")
        batch = batches.get(group, registry._service_batches.get(group))
        entry = batch.entries.get((port, "runtime")) if batch else None
        if entry is None or entry.owner != name:
            raise LookupError(f"领域注册能力不可用 {port}")
        providers[port] = entry.provider
        covered.update(overlap)
    if not covered or covered != set(roles):
        raise LookupError(f"{services.plugin} 没有管理插件接收契约 {sorted(set(roles) - covered)}")
    transaction = _Submission(services)
    try:
        pool = CapabilityPool(
            plugin=services.plugin,
            surface="runtime",
            host=transaction,
            declared=frozenset(providers),
            providers=providers,
            ungated=frozenset(),
        )
        call_entry(module.register_system, pool)
        missing = {
            action
            for action in roles.values()
            if (f"service.{services.plugin}:{action}", "runtime") not in services.batch.entries
        }
        if missing:
            raise ValueError(f"{services.plugin} 未登记 {sorted(missing)}")
    finally:
        transaction.services = None
