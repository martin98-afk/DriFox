"""目录服务试载。只把候选表交给本批已获授权的注入回调，提交前不唤醒外部订阅。"""

from collections import ChainMap
from copy import copy

from ..capabilities.catalog import service_owner
from ..capabilities.scope import TrialSetups


class ServiceSetups(TrialSetups):
    def __init__(self):
        super().__init__()
        self.injections = []
        self.health = None
        self.async_setup = None


def prepare_injections(registry, previous, candidates):
    """同步执行就绪的 Context 入口。原始 pool.inject 及 effect 保持提交后启动。"""
    if not any(scope.pending_setups.injections for scope in candidates.values()):
        return None
    with registry._lock:
        changes = {key: None for scope in previous.values() for key in scope.publications or ()}
        view = ChainMap(changes, registry._entries)
    prepared = []

    def collect(scope):
        for key, publication in (scope.publications or {}).items():
            changes[key] = publication.batch.entries[key]
            publication.trial_entries = view

    with registry._lock:
        for scope in candidates.values():
            collect(scope)
    # 目录排序只包含清单依赖。优先试载提供方，未就绪或循环等待的入口仍交给正常订阅。
    while True:
        pending = [
            (scope, effect)
            for scope in candidates.values()
            for effect in scope.pending_setups.injections
            if not effect.closed and effect.bindings is None
        ]
        owners = {scope.plugin for scope, _ in pending}
        pending.sort(key=lambda pair: any(service_owner(cid) in owners for cid in pair[1].ids))
        progress = False
        for scope, effect in pending:
            if effect.closed:
                continue
            with registry._lock:
                pool = effect.pool
                ids = tuple(cid for cid in effect.ids if pool.status(cid) in ("available", "unavailable"))
                desired = tuple((cid, view.get((cid, pool._surface))) for cid in ids)
                available = {cid: entry for cid, entry in desired if entry is not None}
                if not all(cid in available for cid in effect.required):
                    continue
                if progress and any(service_owner(cid) in owners and entry is None for cid, entry in desired):
                    continue
                # 单独的取值缓存，沿用调用者授权、作用域及撤权检查。
                trial = copy(pool)
                trial._providers = available
                trial._values = {}
                trial._allowed_set = frozenset(available)
                trial._spec = None
                trial._surface_version = registry._surface_versions.get(pool._surface, 0)
            values = {cid: trial[cid] for cid in available}
            effect._bind(values, tuple(available.items()))
            if effect.bindings is None or effect.closed:
                raise RuntimeError("试载期间依赖已失效")
            pending_setups = scope.pending_setups
            if (setup := pending_setups.async_setup) is not None:
                pending_setups.async_setup = None
                yield setup
            prepared.append((effect, desired))
            with registry._lock:
                collect(scope)
            progress = True
        if not progress:
            break

    def validate():
        for effect, desired in prepared:
            pool = effect.pool
            for cid, entry in desired:
                if (
                    effect.closed
                    or effect.scope.closed
                    or view.get((cid, pool._surface)) is not entry
                    or pool.status(cid) not in ("available", "unavailable")
                ):
                    raise RuntimeError(f"试载期间依赖 {cid} 已失效")

    return validate
