"""能力依赖的局部生命周期。只在注册表锁内选取绑定，锁外调用插件。"""

from __future__ import annotations

import inspect
import logging
import threading
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from functools import partial
from typing import Any
from weakref import ref

from drifox_zero.capabilities.pool import CapabilityPool
from drifox_zero.capabilities.scope import CleanupStack
from drifox_zero.contracts.capabilities import InjectedCapabilities, InjectionHandle

logger = logging.getLogger(__name__)

Cleanup = Callable[[], object]
Setup = Callable[[InjectedCapabilities], Cleanup | None] | Callable[[InjectedCapabilities, tuple], Cleanup | None]

_deferred = threading.local()


@contextmanager
def defer_injections():
    """嵌套加载共用队列。最外层加载锁释放后，只启动仍有效的依赖。"""
    if getattr(_deferred, "pending", None) is not None:
        yield
        return
    pending = _deferred.pending = []
    try:
        yield
    finally:
        del _deferred.pending
        for plugin, callback in pending:
            try:
                callback()
            except Exception:
                logger.exception(f"[Capability] {plugin} 注册后更新依赖失败")


def after_deferred_injections(plugin: str, callback: Callable[[], None]) -> None:
    """在同批已排队依赖激活后、加载锁释放时检查提交结果。"""
    if (queue := getattr(_deferred, "pending", None)) is not None:
        queue.append((plugin, callback))
    else:
        callback()


def defer_activation(effect) -> bool:
    """注册表锁内调用。依赖与服务在组件试载提交后才生效。"""
    pending = effect.scope.pending_setups
    if pending is not None:
        pending[effect._activate] = None
        return True
    if (queue := getattr(_deferred, "pending", None)) is not None:
        queue.append((effect.plugin, effect._activate))
        return True
    return False


def refresh_services(registry, effects, *, withdrawing=False) -> None:
    """用当前线程的显式栈传播服务变化。下游通知和上游收尾都在锁外执行。"""
    if not effects:
        return
    if (queue := getattr(_deferred, "pending", None)) is not None:
        queue.append(("service", lambda: refresh_services(registry, effects, withdrawing=withdrawing)))
        return
    state = registry._loading
    if (stack := getattr(state, "service_stack", None)) is not None:
        if withdrawing:
            # 先沿栈向下清理，再在同层提供方全部处理完后重新绑定。否则可选依赖
            # 逐个撤销时会反复启动，甚至读到仍在表中但上游已失效的派生服务。
            pending = state.service_pending
            for effect in effects:
                if isinstance(effect, _Injection) and (len(effect.ids) > 1 or not effect.required):
                    pending[effect] = None
            stack.extend(reversed(effects))
        else:
            # 同层多个提供者可能汇入同一个消费方。先等同层发布完成，再核对一次。
            state.service_pending.update(effects)
        return
    stack = state.service_stack = list(reversed(effects))
    pending = state.service_pending = {}
    visits = {}
    try:
        if len(stack) > 1:
            # 同时监听源及其派生服务的功能可能先于提供者登记。先清理它的旧资源，
            # 本轮其它提供者处理完毕后再取值，避免短暂使用降级结果或混合代际。
            for effect in effects:
                if isinstance(effect, _Injection) and len(effect.ids) > 1 and effect.has_service_input:
                    pending[effect] = None
        while stack or pending:
            if not stack:
                stack.extend(reversed(pending))
                pending.clear()
            item = stack.pop()
            try:
                if callable(item):
                    item()  # 下游释放后再继续上游清理
                else:
                    visits[item] = visits.get(item, 0) + 1
                    # 多个不同依赖各自上下线一次属于正常传播，不应按单项反馈循环处理。
                    if isinstance(item, _Injection) and visits[item] > max(16, 2 * len(item.ids)):
                        logger.error(f"[Capability] {item.plugin} 服务依赖反复触发，停止该功能")
                        item.dispose()
                    else:
                        item.refresh()
            except Exception:
                logger.exception("[Capability] 更新服务依赖失败，继续处理其它功能")
    finally:
        del state.service_stack, state.service_pending


def _ids(names: Iterable[str]) -> dict[str, None]:
    ids = (names,) if isinstance(names, str) else tuple(names)
    if not all(isinstance(cid, str) and cid for cid in ids):
        raise ValueError("能力 ID 必须是非空字符串")
    return dict.fromkeys(ids)


def _dependencies(required: Iterable[str], optional: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """复用去重时的有序字典，必需项优先，保留各自的声明顺序。"""
    ids = _ids(required)
    extras = _ids(optional)
    if ids and extras:
        return tuple(ids), tuple(cid for cid in extras if cid not in ids)
    return tuple(ids), tuple(extras)


def inject(
    pool: CapabilityPool, required: Iterable[str], setup: Setup, *, optional: Iterable[str] = (), _context: bool = False
) -> InjectionHandle:
    """登记一个依赖项集合。缺少实现时等待，权限或入口有误则立即拒绝。"""
    if pool._scope is None:
        raise RuntimeError("只有绑定插件的能力池能登记依赖")
    if not callable(setup):
        raise TypeError("setup 必须可调用")
    ids, extras = _dependencies(required, optional)
    if not ids and not extras:
        raise ValueError("至少需要一个有效的能力 ID")
    effect = _Injection(pool, ids, extras, setup, context_setup=_context)
    effect.start()
    return _Handle(effect)


class _Handle:
    """保留旧的 stop() 调用习惯，不让外部持有的句柄延长插件和宿主的寿命。"""

    def __init__(self, effect: _Injection) -> None:
        self._ref = ref(effect)

    def __call__(self) -> None:
        if effect := self._ref():
            effect.dispose()

    def snapshot(self) -> dict[str, Any]:
        if effect := self._ref():
            return effect.snapshot()
        return {"status": "disposed"}

    def reconfigure(self, pool, required, optional):
        effect = self._ref()
        if effect is None:
            raise RuntimeError("依赖已释放")
        effect.reconfigure(pool, required, optional)

    def retry(self) -> bool:
        effect = self._ref()
        return effect is not None and effect.refresh(retry=True)


class _Injection:
    def __init__(
        self,
        pool: CapabilityPool,
        ids: tuple[str, ...],
        optional: tuple[str, ...],
        setup: Callable[..., Cleanup | None],
        *,
        context_setup: bool = False,
    ) -> None:
        self.context_setup = context_setup
        self.pool = pool
        assert pool._scope is not None
        self.scope = pool._scope
        self.plugin = pool._plugin
        self.registry = pool._registry
        self.required = ids
        self.ids = ids + optional
        self.setup = setup
        self.bindings: tuple | None = None
        self.cleanup: Cleanup | None = None
        self.withdraw: Cleanup | None = None
        self.running = self.dirty = self.closed = False
        self.error_type = ""
        self._post: Callable[[Callable[[], None]], bool] | None = None

    def snapshot(self) -> dict[str, Any]:
        with self.registry._lock:
            if self.closed or self.scope.closed:
                return {"status": "disposed"}
            if self not in self.scope.effects:
                status = "pending"
            elif self.running:
                status = "updating"
            elif self.error_type:
                status = "failed"
            else:
                status = "active" if self.bindings is not None else "waiting"
            allowed = self.pool._allowed()
            return {
                "plugin": self.plugin,
                "surface": self.pool._surface,
                "status": status,
                "required": list(self.required),
                "optional": list(self.ids[len(self.required) :]),
                "missing": [cid for cid in self.required if cid not in allowed],
                "error_type": self.error_type,
            }

    def start(self) -> None:
        from drifox_zero.distribution import surfaces

        if any(surfaces().get(side, {}).get("main_thread") for side in (self.pool._surface, self.scope.surface)):
            if threading.current_thread() is not threading.main_thread():
                raise RuntimeError("此入口要求在主线程登记")
            from drifox_zero.application import extension

            dispatcher = extension("dispatcher")
            if dispatcher:
                self._post = dispatcher()
        with self.registry._lock:
            visible = []
            for index, cid in enumerate(self.ids):
                status = self.pool.status(cid)
                if status not in ("available", "unavailable"):
                    if index >= len(self.required) and status in ("undeclared", "restricted"):
                        continue
                    raise self.pool._denied(cid)
                visible.append(cid)
            self.ids = tuple(visible)
            self.has_service_input = any(cid.startswith("service.") for cid in visible)
            self.dispose = self.pool.on_dispose(self._close)
            if defer_activation(self):
                pending = self.scope.pending_setups
                if self.context_setup and hasattr(pending, "injections"):
                    pending.injections.append(self)
                return
        self._activate(initial=True)

    def reconfigure(self, pool, required, optional):
        """在同一作用域内原子更新订阅索引，锁外处理实际发生变化的绑定。"""
        required, extras = _dependencies(required, optional)
        with self.registry._lock:
            if self.closed or self.scope.closed or self.running or self.scope.pending_setups is not None:
                raise RuntimeError("依赖正在切换或已释放")
            if pool._scope is not self.scope or pool._surface != self.pool._surface:
                raise PermissionError("不能跨作用域修改依赖")
            visible = []
            for index, cid in enumerate(required + extras):
                status = pool.status(cid)
                if status not in ("available", "unavailable"):
                    if index >= len(required) and status in ("undeclared", "restricted"):
                        continue
                    raise pool._denied(cid)
                visible.append(cid)
            old, new = set(self.ids), set(visible)
            for cid in old - new:
                key = (cid, pool._surface)
                group = self.registry._effects[key]
                group.pop(self, None)
                if not group:
                    del self.registry._effects[key]
            for cid in new - old:
                self.registry._effects.setdefault((cid, pool._surface), {})[self] = None
            self.pool, self.required = pool, required
            self.ids = tuple(visible)
            self.has_service_input = any(cid.startswith("service.") for cid in visible)
            if self.bindings is not None and old == new:
                by_id = dict(self.bindings)
                self.bindings = tuple((cid, by_id[cid]) for cid in visible if cid in by_id)
        self.refresh()

    def _activate(self, *, initial: bool = False) -> None:
        with self.registry._lock:
            if self.closed or self.scope.closed:
                return
            self.scope.effects[self] = None
            for cid in self.ids:
                self.registry._effects.setdefault((cid, self.pool._surface), {})[self] = None
            self.running = self.dirty = True
        try:
            # 直接登记保留同步抛错契约。延迟启动时调用者已经拿到句柄，失败可局部重试。
            self._drain(initial=initial)
        except BaseException:
            # 同步登记被中断时，调用方还没有拿到可释放订阅的句柄。
            if initial:
                self.dispose()
            raise

    def _close(self) -> None:
        with self.registry._lock:
            self.closed = True
            self.scope.effects.pop(self, None)
            pending = self.scope.pending_setups
            if pending is not None:
                pending.pop(self._activate, None)
                if self.bindings is None:
                    return
            for cid in self.ids:
                key = (cid, self.pool._surface)
                group = self.registry._effects.get(key)
                if group is None:
                    continue
                group.pop(self, None)
                if not group:
                    del self.registry._effects[key]
        self.refresh()

    def refresh(self, *, retry: bool = False) -> bool:
        # 多次变更合并为一次核对，setup 或 cleanup 反向更改注册时不递归调用。
        with self.registry._lock:
            if retry and (not self.error_type or self.running or self.closed or self.scope.closed):
                return False
            self.dirty = True
            if self.running:
                return True
            self.running = True
        if self._post and threading.current_thread() is not threading.main_thread():
            # 调度器切换时可能拒收或抛错。释放运行标志，允许主线程重试或下一次变更唤醒。
            try:
                if self._post(self._drain):
                    return True
                failure = "DispatchError"
            except Exception as exc:
                failure = type(exc).__name__
            with self.registry._lock:
                self.running = False
                self.error_type = failure
            logger.warning(f"[Capability] {self.plugin} 主线程派发失败，等待重试 ({failure})")
            return False
        else:
            self._drain()
        return True

    def _drain(self, *, initial: bool = False) -> None:
        for _ in range(16):
            with self.registry._lock:
                if not self.dirty:
                    self.running = False
                    return
                self.dirty = False
                self.error_type = ""
            try:
                if self._update():
                    return  # 等待更下游的依赖先结束，期间 running 仍为 True。
            except BaseException as exc:
                # 取消或中断仍需向外传播，先解除更新标志，允许已有订阅重试。
                propagate = initial or not isinstance(exc, Exception)
                with self.registry._lock:
                    self.error_type = type(exc).__name__
                    if propagate:
                        self.running = False
                if propagate:
                    raise
                logger.exception(f"[Capability] {self.plugin} 初始化依赖 {self.ids} 失败")
        # 插件每次启动都替换自己的依赖时，终止反馈循环，避免占满事件线程。
        logger.error(f"[Capability] {self.plugin} 反复更改自身依赖 {self.ids}，停止该功能")
        self.dispose()
        self._stop()
        with self.registry._lock:
            self.running = False

    def _resume(self) -> None:
        self._stop()
        self._drain()

    def _stop(self) -> None:
        withdraw, self.withdraw = self.withdraw, None
        if withdraw is not None:
            withdraw()
        previous, self.cleanup = self.cleanup, None
        self.bindings = None
        if previous is not None:
            try:
                previous()
            except Exception:
                logger.exception(f"[Capability] {self.plugin} 清理依赖 {self.ids} 失败")

    def _create_branch(self, ready, desired, activation, *ids):
        from drifox_zero.capabilities.pool import CapabilityDenied

        # ready 是可变字典，授权只认宿主留存的整轮快照。未请求的依赖也可能刚刚换代。
        with self.registry._lock:
            if self.closed or self.dirty or self.scope.closed or ready._branch is None:
                raise RuntimeError("依赖绑定已过期")
            expected = dict(desired)
            allowed = self.pool._allowed()
            for cid in ids:
                if cid not in expected:
                    raise CapabilityDenied(self.plugin, cid, set(expected), reason="restricted")
            for cid in self.ids:
                current = self.pool._providers.get(cid) if cid in allowed else None
                if current is not expected.get(cid):
                    raise CapabilityDenied(self.plugin, cid, set(), reason="replaced")
            child = self.pool.branch(*ids)
            try:
                activation.on_dispose(child.close)
            except BaseException:
                child.close()
                raise
            return child

    def _update(self) -> bool | None:
        """返回 True 仅表示已将本次清理和后续核对移到服务通知栈。"""
        pending = getattr(self.registry._loading, "service_pending", ())
        if self.bindings is None and self in pending:
            # 已清理或尚未启动。等本轮撤销结束再构造池，避免每撤一项都重建整张依赖表。
            return
        with self.registry._lock:
            pool = self.pool
            allowed = pool._allowed()
            # 单项必需依赖是高频路径，直接记录注册对象，不为可选依赖构建临时集合。
            single = len(self.ids) == len(self.required) == 1
            if single:
                cid = self.ids[0]
                denied = cid not in allowed and pool.status(cid) != "unavailable"
                desired = ((cid, pool._providers[cid]),) if not self.closed and cid in allowed else None
            else:
                missing = denied = False
                for cid in self.required:
                    if cid not in allowed:
                        missing = True
                        if pool.status(cid) != "unavailable":
                            denied = True
                            break
                desired = None
                if not self.closed and not self.scope.closed and not missing:
                    desired = tuple((cid, pool._providers[cid]) for cid in self.ids if cid in allowed)
            providers = pool._providers
        if denied and not self.closed:
            self.dispose()
        if self.bindings == desired:
            return
        if self.withdraw is not None and (stack := getattr(self.registry._loading, "service_stack", None)) is not None:
            withdraw, self.withdraw = self.withdraw, None
            self.dirty = True
            stack.append(self._resume)
            withdraw()
            return True
        self._stop()
        if desired is None or self.dirty or self.closed or self in pending:
            return
        # 上面已经预检全部必需项。逐项取值仍经过惰性构造和权限检查，
        # 在下面一次性核对整份依赖快照（含可选项），避免重复执行 require 的整批检查。
        if single:
            key = self.ids[0]
            values = {key: pool[key]}
        else:
            values = {cid: pool[cid] for cid, _ in desired}
        with self.registry._lock:
            if self.dirty or self.closed or self.scope.closed:
                return
            # 回调可能重入宿主，或后台的通知尚未送达。本次不得混入前后两代实现。
            allowed = pool._allowed()
            # 共享实现表只读。未换表时每个值仍来自同一次注册，换表后才逐项核对。
            if pool._providers is not providers:
                current = tuple((cid, pool._providers[cid]) for cid in self.ids if cid in allowed)
                if current != desired or any(
                    cid not in pool._values or pool._values[cid] is not value for cid, value in values.items()
                ):
                    self.dirty = True
                    return
        self._bind(values, desired)

    def _bind(self, values, desired):
        # 每次启动独占清理栈。setup 分步申请资源时，后一步失败不能遗留前面的订阅。
        activation = CleanupStack(self.plugin)
        try:
            ready = InjectedCapabilities(values, activation.on_dispose)
            exports = ready._exports = {}
            ready._branch = partial(self._create_branch, ready, desired, activation)
            # 独立 Context 在子作用域内发布服务，也必须沿用这次绑定，不能按名称重取新一代。
            dependencies = desired
            if len(desired) != len(self.ids):
                dependencies += tuple((cid, None) for cid in self.ids if cid not in values)
            try:
                cleanup = self.setup(ready, dependencies) if self.context_setup else self.setup(ready)
            except SystemExit as exc:
                raise RuntimeError("插件初始化依赖时请求退出") from exc
            finally:
                ready._branch = ready._exports = None
            if cleanup is not None:
                if inspect.iscoroutine(cleanup):
                    cleanup.close()
                    raise TypeError("setup 应返回同步清理函数或 None")
                try:
                    activation.on_dispose(cleanup)
                except TypeError as exc:
                    raise TypeError("setup 应返回同步清理函数或 None") from exc
            if self.context_setup and ready._withdraw is not None:
                self.withdraw = ready._withdraw
            if exports:
                from drifox_zero.capabilities.services import publish_derived

                if self.closed or self.dirty or self.scope.closed:
                    activation.close()
                    return

                # 缺少可选项也是本次结果的前提。提供方已上线、通知未到时，不能发布旧的降级结果。
                self.withdraw = publish_derived(self.pool, exports, dependencies)
                if self.withdraw is None:
                    # 可选项在两次通知间上线又下线时，下一次 desired 可能完全相同。
                    # 未发布就不能记成已绑定，否则相等判断会跳过恢复。
                    activation.close()
                    return
        except BaseException:
            activation.close()
            raise
        self.bindings, self.cleanup = desired, activation.close


class BoundResource:
    """宿主已创建的资源随授权或实现失效而关闭，不会自行重建。"""

    __slots__ = ("plugin", "_registry", "_key", "_check", "_cleanup", "_scope", "close", "__weakref__")

    def __init__(self, ctx, cap_id: str, cleanup: Cleanup):
        self.plugin = ctx.plugin
        self._registry = ctx.registry
        self._key = (cap_id, ctx.surface)
        self._check = getattr(ctx, "check_access", None)
        self._cleanup = cleanup
        self._scope = getattr(ctx, "scope", None) or ctx.registry.scope_for(ctx.plugin, ctx.surface)
        with self._registry._lock:
            if self._check:
                self._check()
            self.close = self._scope.on_dispose(self._release)
            if self._check:
                self._scope.effects[self] = None
                self._registry._effects.setdefault(self._key, {})[self] = None

    def refresh(self):
        if self._check is None:
            return
        try:
            self._check()
        except PermissionError:
            self.close()

    def _release(self):
        with self._registry._lock:
            self._scope.effects.pop(self, None)
            group = self._registry._effects.get(self._key)
            if group is not None:
                group.pop(self, None)
                if not group:
                    del self._registry._effects[self._key]
        self._cleanup()
