"""将单个组件的登记权限绑定到本次加载事务。插件只能提交自己的实现。"""

from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from threading import get_ident

from drifox_zero.distribution import bundled

from ._entrypoint import call_entry


@lru_cache(maxsize=1)
def registrations():
    result = {}
    capabilities = set()
    for owner, manifest in bundled().items():
        services = manifest["system_services"]
        for component, spec in services.get("registrations", {}).items():
            capability = spec["capability"]
            if component in result or component not in services["components"]:
                raise ValueError(f"{owner} 不能接管组件 {component}")
            info = services["provides"][capability]
            if capability in capabilities or "entry_only" not in info.get("flags", ()):
                raise ValueError(f"{owner} 需要独立的入口注册能力 {capability}")
            capabilities.add(capability)
            if info["surfaces"] != ["runtime"]:
                raise ValueError(f"{capability} 只能在组件注册期间使用")
            result[component] = (owner, spec)
    return result


@dataclass(slots=True)
class _Transaction:
    component: str
    scope: object
    submit: object
    thread: int


def publish(services):
    """管理插件声明登记能力。来源、写入目标和有效期均由加载事务决定。"""
    if services.surface != "runtime":
        return
    for component, (owner, spec) in registrations().items():
        if services.plugin == owner:
            services.register(spec["capability"], _provider(component))


def _provider(component):
    def bind(host, ctx):
        if (
            type(host) is not _Transaction
            or host.component != component
            or host.scope is not ctx.scope
            or host.scope.plugin != ctx.plugin
        ):
            raise PermissionError(f"{component} 需要对应的插件加载事务")

        def register(*args, **kwargs):
            if host.submit is None or host.scope.closed or host.thread != get_ident():
                raise PermissionError("插件注册事务已结束")
            if ctx.check_access:
                ctx.check_access()
            return host.submit(*args, **kwargs)

        return register

    return bind


class _Entry(Mapping):
    """新入口使用 pool[capability]，已有 register 调用同样受事务约束。"""

    __slots__ = ("__capability", "__register", "__component")

    def __init__(self, component, capability, register):
        self.__component = component
        self.__capability = capability
        self.__register = register

    def __iter__(self):
        yield self.__capability

    def __len__(self):
        return 1

    def __getitem__(self, capability):
        if capability != self.__capability:
            raise KeyError(capability)
        return self.__register

    def register(self, *args, **kwargs):
        return self.__register(*args, **kwargs)

    def __getattr__(self, name):
        if name == registrations()[self.__component][1].get("alias"):
            return self.__register
        raise AttributeError(name)


def contribute(component, scope, callback, submit):
    """一个组件入口只获授本类登记操作。执行返回后立即回收，异常交给加载器回滚。"""
    from drifox_zero.capabilities.bootstrap import ensure_runtime
    from drifox_zero.capabilities.registry import CapabilityRegistry

    ensure_runtime()
    _, spec = registrations()[component]
    cap = spec["capability"]
    transaction = _Transaction(component, scope, submit, get_ident())
    try:
        # 此池仅含当前组件的写入口，不继承插件的模型、文件、网络或其他运行时授权。
        pool = CapabilityRegistry.get_instance().runtime_pool(
            scope, scope.plugin, "runtime", transaction, declared={cap}
        )
        call_entry(callback, _Entry(component, cap, pool[cap]))
    finally:
        transaction.submit = None
