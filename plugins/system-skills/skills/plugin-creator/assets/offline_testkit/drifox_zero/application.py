"""引导、运行时依赖和 SDK 静态契约。实现与入口由随包插件自己发布。"""

from __future__ import annotations

import json
import sys
from functools import lru_cache, partial
from pathlib import Path
from weakref import ref

from drifox_zero.capabilities.bootstrap import ensure_runtime
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.references import notification as notification, submit as _submit
from drifox_zero.distribution import bundled, extension_bindings, implementations, root
from drifox_zero.loaders._source_file import read_source


def exports(source, *names: str, **aliases: str):
    """接口只允许逐项导出。调用者没有访问实现模块或自行追加成员的入口。"""
    members = {name: name for name in names}
    members.update(aliases)
    if not members or any(not key.isidentifier() or key.startswith("_") for key in members):
        raise ValueError(f"无效的服务接口 {tuple(members)}")

    def lookup(member):
        return getattr(source, members[member])

    return lookup


@lru_cache(maxsize=256)
def _in_engine(origin):
    return bool(origin) and Path(origin).resolve().is_relative_to(Path(__file__).resolve().parent)


def _require_engine(frame):
    if _consumer(frame):
        raise PermissionError("只有引擎内部可以调用分发扩展点")


def _consumer(frame) -> str:
    return _module_owner(frame.f_globals)


def _module_owner(namespace) -> str:
    module = namespace.get("__name__", "")
    parts = module.split(".")
    loaded = sys.modules.get(module)
    if loaded is None or vars(loaded) is not namespace:
        raise PermissionError("只有已加载的内核和随包服务插件可以绑定运行时依赖")
    if parts[0] == "drifox_zero" and _in_engine(namespace.get("__file__")):
        return ""
    if len(parts) < 3 or parts[0] != "plugins" or parts[1] not in bundled():
        raise PermissionError(f"{module} 无权访问随包服务")
    name = parts[1]
    if not Path(namespace["__file__"]).resolve().is_relative_to((root() / "plugins" / name).resolve()):
        raise PermissionError(f"运行时依赖来源与插件目录不一致 {module}")
    return name


def _distribution_grants(name: str, source: bytes) -> frozenset[str]:
    manifest = json.loads(source)
    grants = manifest.get("capabilities") if isinstance(manifest, dict) else None
    if not isinstance(grants, list) or manifest.get("name") != name or not all(isinstance(cid, str) for cid in grants):
        raise PermissionError(f"{name} 未声明可用的服务")
    return frozenset(grants)


def _grants(name: str):
    if name in bundled():
        # 重扫后只认经过可信路径校验和撤权处理的本代策略；启动清单仅用于首次装配。
        policy = CapabilityRegistry.get_instance()._runtime_policies.get(name)
        return policy if policy is not None else bundled()[name]["capabilities"]
    path = (root() / "plugins").resolve() / name / ".drifox-plugin/plugin.json"
    # 仅首次绑定和重新授权时读取。等长覆盖、保留时间戳和符号链接都不能复用旧许可。
    if path.resolve(strict=True) != path:
        raise PermissionError(f"非分发插件清单 {path}")
    source = read_source(path, 256 * 1024 + 1)
    if len(source) > 256 * 1024:
        raise PermissionError(f"分发插件清单过大 {path}")
    return _distribution_grants(name, source)


def _resolve(cid: str, name: str = ""):
    ensure_runtime()
    registry = CapabilityRegistry.get_instance()
    if name:
        if name in registry._service_disabled:
            raise PermissionError(f"{name} 已停用")
        if cid not in _grants(name):
            raise PermissionError(f"{name} 未声明运行时依赖 {cid}")
    return registry.build_pool(host=None, surface="runtime", plugin=name, declared={cid})[cid]


def service(cid: str):
    """取本次调用的能力。已取得的操作在发布者替换、停用或调用方卸载后失效。"""
    return _resolve(cid, _consumer(sys._getframe(1)))


class _Link:
    """长期依赖只保存能力 ID 和消费身份，下一次使用时跟随最新的池。"""

    __slots__ = ("_name", "_cid", "_registry", "_pool")

    def __init__(self, cid: str, name: str):
        self._name = name
        self._cid = cid
        self._registry = self._pool = None

    def _permitted(self):
        return not self._name or self._cid in _grants(self._name)

    def _bind(self):
        reg = CapabilityRegistry.get_instance()
        pool = self._pool
        if self._name and self._name in reg._service_disabled:
            raise PermissionError(f"{self._name} 已停用")
        if (
            self._registry is not reg._bootstrap_token
            or pool is None
            or (pool._scope and (pool._scope.closed or pool._scope.grant is not pool._grant))
        ):
            ensure_runtime()
            if not self._permitted():
                raise PermissionError(f"{self._name} 未声明运行时依赖 {self._cid}")
            pool = reg.build_pool(host=None, surface="runtime", plugin=self._name, declared={self._cid})
            self._pool, self._registry = pool, reg._bootstrap_token
        return pool

    def __call__(self, *args, **kwargs):
        return self._bind()[self._cid](*args, **kwargs)

    def __getattr__(self, key):
        if key.startswith("_"):
            raise AttributeError(key)
        try:
            return self(key)
        except KeyError:
            raise AttributeError(f"{self._cid} 未发布 {key}") from None


def owns_service(operation):
    """按已安装的目录判定权威提供者，无需先调用服务或等待对端绑定。"""
    if not isinstance(operation, _Link) or not operation._permitted():
        raise PermissionError("未声明的服务")
    node = CapabilityRegistry.get_instance().process_pool
    return node is None or not node.imports(operation._cid, "runtime")


def needs_forwarding(listener):
    """同一事件总线内的通知已由本地订阅送达，只有跨连接的监听者需要转发。"""
    from .capabilities.references import RemoteCall

    return isinstance(listener, RemoteCall)


def submit(operation, done, /, *args, **kwargs):
    """异步提交已绑定的操作，保持能力池的授权和调用顺序。"""
    if isinstance(operation, _Link):
        operation = operation._bind()[operation._cid]
    _submit(operation, done, *args, **kwargs)


class _ScopedLink(_Link):
    """组件可跟随提供者换代，但已卸载的调用方不能通过同名新实例重新取池。"""

    __slots__ = ("_module", "_restore")

    def __init__(self, cid, name, scope, *, module=None):
        super().__init__(cid, name)
        self._module = ref(module) if module is not None else None
        self._restore = vars(module).get("__drifox_service_restore__") if module is not None else None
        reg = CapabilityRegistry.get_instance()
        with reg._lock:
            self._registry = reg._bootstrap_token
            # 先绑定此刻的权限上限，首次调用之前发生的撤权也不能漏掉。实现仍按需创建。
            if scope is None or scope.closed or scope.plugin != name:
                raise PermissionError("服务调用方已失效或来源不符")
            if scope in reg._trials or reg._scopes.get((name, scope.surface)) is scope:
                self._pool = reg._build_pool_locked("runtime", None, name, {cid}, False, scope)
            else:
                self._pool = reg.runtime_pool(scope, name, "runtime", None, declared={cid})

    def _bind(self):
        reg = CapabilityRegistry.get_instance()
        if self._registry is not reg._bootstrap_token or self._name in reg._service_disabled:
            raise PermissionError("服务调用方已失效")
        pool = self._pool
        if self._module is not None:
            module = self._module()
            if module is None or sys.modules.get(module.__name__) is not module:
                raise PermissionError("服务调用模块已卸载")
            # 仅允许加载器显式恢复的原模块重新登记，卸载到移除模块之间不能按名称复活。
            restored = vars(module).get("__drifox_service_restore__")
            if pool._scope.closed and restored is not self._restore:
                if not self._permitted():
                    raise PermissionError(f"{self._name} 未声明运行时依赖 {self._cid}")
                with reg._lock:
                    if sys.modules.get(module.__name__) is not module:
                        raise PermissionError("服务调用模块已卸载")
                    scope = reg.scope_for(self._name, pool._scope.surface)
                    pool = reg._build_pool_locked("runtime", None, self._name, {self._cid}, False, scope)
                    self._pool, self._restore = pool, restored
        if pool._scope.closed:
            raise PermissionError("服务调用方已卸载")
        ensure_runtime()
        return pool


def link(cid: str):
    """声明随包插件的惰性依赖。绑定本身不触发业务导入，允许两个服务互相订阅。"""
    return _Link(cid, _consumer(sys._getframe(1)))


class _Contract(_Link):
    """以契约名消费随包服务。实现仍归原插件，卸载、替换和授权由同一个池管理。"""

    __slots__ = ("_role",)

    def __init__(self, role, name):
        super().__init__("", name)
        self._role = role
        if not self._permitted():
            raise PermissionError(f"{name} 未声明契约 {role}")

    def _permitted(self):
        consumer = bundled().get(self._name, {}).get("system_services", {})
        return self._role in consumer.get("uses", ())

    def _resolve(self):
        reg = CapabilityRegistry.get_instance()
        if self._name in reg._service_disabled:
            raise PermissionError(f"{self._name} 已停用")
        bindings = [cid for owner, cid in implementations(self._role) if owner not in reg._service_disabled]
        if len(bindings) > 1:
            raise RuntimeError(f"契约 {self._role} 同时存在多个实现 {bindings}")
        if not bindings:
            return None
        if bindings[0] != self._cid:
            self._pool = None
            self._cid = bindings[0]
        pool = self._bind()
        return pool[self._cid] if self._cid in pool else None

    def __bool__(self):
        return self._resolve() is not None

    def __call__(self, *args, **kwargs):
        callback = self._resolve()
        if callback is None:
            raise LookupError(f"没有可用的契约实现 {self._role}")
        return callback(*args, **kwargs)


def contribute_all(component: str, role: str, submit):
    """管理插件仅收到带来源的提交，Zero 为每个有权贡献的实现建立独立登记事务。"""
    from drifox_zero.loaders.registration import contribute, registrations

    name = _consumer(sys._getframe(1))
    manager, spec = registrations()[component]
    if name != manager or role not in bundled()[name]["system_services"].get("uses", ()):
        raise PermissionError(f"{name} 无权收集 {component} 的契约 {role}")
    ensure_runtime()
    registry = CapabilityRegistry.get_instance()
    if name in registry._service_disabled:
        raise PermissionError(f"{name} 已停用")
    for owner, cid in implementations(role):
        if owner in registry._service_disabled or spec["capability"] not in _grants(owner):
            continue
        pool = registry.build_pool(host=None, surface="runtime", plugin=name, declared={cid})
        if cid in pool:
            scope = registry.scope_for(owner, "runtime")
            contribute(component, scope, pool[cid], partial(submit, owner))


def operations():
    """为受信管理插件绑定清单中声明的下游契约。实现始终在调用时解析。"""
    owner = _consumer(sys._getframe(1))
    roles = bundled()[owner]["system_services"].get("uses", ())
    targets = {role: _Contract(role, owner) for role in roles}

    def operation(role):
        target = targets[role]

        def invoke(*args, **kwargs):
            return target(*args, **kwargs)

        return invoke

    @lru_cache(maxsize=None)
    def factory(role):
        target = targets[role]

        def provide(host, ctx=None):
            return target(host, ctx)

        return provide

    return operation, factory


def optional(role: str):
    """绑定清单 uses 中声明的可选契约。实现缺席时布尔值为假，不能绕过调用方的停用。"""
    return _Contract(role, _consumer(sys._getframe(1)))


def extension(role: str):
    """可选的部署适配点。不要求独立引擎存在任何实现。"""
    _require_engine(sys._getframe(1))
    bindings = extension_bindings(role)
    if len(bindings) > 1:
        raise RuntimeError(f"扩展点 {role} 有多个实现 {[cid for _, cid in bindings]}")
    return _resolve(bindings[0][1]) if bindings else None


def launch(mode: str, *args, **kwargs):
    """启动指定入口。入口名称和处理服务均由已配置的分发插件声明。"""
    entries = []
    for owner, info in bundled().items():
        routes = info["system_services"].get("entries", {})
        if mode in routes:
            entries.append(f"service.{owner}:{routes[mode]}")
    if not entries:
        # 分发可提供统一入口解析器。独立分发的精确入口仍可单独启动。
        for owner, info in bundled().items():
            if action := info["system_services"].get("entry_router"):
                entries.append(f"service.{owner}:{action}")
        args = (mode, *args)
    if len(entries) != 1:
        raise RuntimeError(f"启动模式 {mode} 需要唯一的入口插件，实际为 {entries}")
    for name, info in bundled().items():
        if info["system_services"].get("initialize"):
            _resolve(f"service.{name}:initialize")()
    from contextlib import ExitStack

    with ExitStack() as lifetime:
        for name, info in bundled().items():
            if start := info["system_services"].get("launch_scopes", {}).get(mode):
                lifetime.enter_context(_resolve(f"service.{name}:{start}")())
        return _resolve(entries[0])(*args, **kwargs)
