# -*- coding: utf-8 -*-
"""上下文策略注册表 — tier 与预算解析器按槽位注册，供 ContextPipeline 消费。

规则：
- register_tier：同 order 后注册者覆盖先注册者（热更新换新版自然生效）；
  不同 order 按序插入。内置 tier 由 plugins/system-context 系统插件提供。
- 零注册时 resolve_chain 返回空链 → 语义「不做任何上下文管理」= 全量发送，
  不抛错（与 StorageRegistry 的 noop 兜底不同，此处不改写入语义，仅打 warning）。
- 热重载经 unregister_source("plugin:<name>") 精准清理（watcher 分派）。
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, replace
from typing import Any, Dict, List, Optional, Tuple

from drifox_zero import turns

from loguru import logger

from ..contracts.context_policy import ContextBudgetResolver, ContextTier


@dataclass(frozen=True)
class PipelineLayout:
    resolver: str = ""
    order: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()

    @classmethod
    def load(cls):
        from ..dependencies import plugin_config_store

        raw = plugin_config_store.PluginConfigStore().get("system-context", "context_pipeline_layout", "")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError, TypeError:
                raw = {}
        if not isinstance(raw, dict):
            return cls()

        def keys(field):
            values = raw.get(field)
            return tuple(dict.fromkeys(k for k in values if isinstance(k, str))) if isinstance(values, list) else ()

        return cls(str(raw.get("resolver") or ""), keys("order"), keys("excluded"))


@dataclass(frozen=True)
class PipelinePlan:
    resolver: Any
    chain: list
    reason: str
    inactive: dict[str, str]
    tiers: dict
    resolvers: dict
    missing_tiers: dict[str, list[str]]


def component_snapshot_key(component):
    """预算或处理层未提供稳定可哈希值时，只让本次投影跳过缓存。"""
    try:
        getter = getattr(component, "snapshot_key", None)
        value = getter() if callable(getter) else None
        hash(value)
        return value
    except Exception:
        return object()


def tier_snapshot_key(chain: list) -> tuple:
    """插件热重载、顺序或处理参数改变时让历史和用量缓存同时失效。"""
    return tuple((tier.id, id(tier), component_snapshot_key(tier)) for tier in chain)


def ordered_tiers(chain, order):
    """保留手动顺序，自动步骤按阶段、顺序插到首个更晚阶段之前。"""
    remaining = {tier.id: tier for tier in chain}
    manual = [remaining.pop(key) for key in order if key in remaining]
    if not remaining:
        return manual
    automatic = sorted(remaining.values(), key=lambda item: (getattr(item, "pipeline_phase", 0), item.order))
    if not manual:
        return automatic
    # 手动步骤的阶段不要求递增。逐个消耗较早的自动步骤，避免每次从头查找插入位置。
    ordered = []
    index = 0
    for tier in manual:
        phase = getattr(tier, "pipeline_phase", 0)
        while index < len(automatic) and getattr(automatic[index], "pipeline_phase", 0) < phase:
            ordered.append(automatic[index])
            index += 1
        ordered.append(tier)
    ordered.extend(automatic[index:])
    return ordered


class ContextPolicyRegistry:
    reload_fields = ("_tiers", "_resolvers", "_layout")

    def __init__(self) -> None:
        self._tiers: Dict[str, Tuple[ContextTier, str]] = {}  # id -> (tier, source)
        self._resolvers: Dict[str, Tuple[ContextBudgetResolver, str]] = {}
        # 显式指定优先。默认按当前已注册的预算和处理层自动组合。
        self._layout = PipelineLayout()
        self._lock = threading.Lock()

    def register(self, item: Any, source: str = "") -> None:
        """loader 代理统一入口：按形状分派到 register_tier / register_budget_resolver。

        runtime_component_loader 的 _RegistryProxy.register 只会调 registry.register，
        故此处提供兜底分派；插件代码也可直接调 register_tier / register_budget_resolver。
        """
        if hasattr(item, "order"):
            self.register_tier(item, source)
        elif hasattr(item, "resolve"):
            self.register_budget_resolver(item, source)
        else:
            logger.warning(f"[ContextPolicyRegistry] 未知组件形状，忽略: {type(item).__name__}")

    def register_tier(self, tier: ContextTier, source: str = "") -> None:
        with self._lock:
            prev = self._tiers.get(tier.id)
            self._tiers[tier.id] = (tier, source)
        if prev is not None and prev[1] != source:
            logger.info(f"[ContextPolicyRegistry] tier '{tier.id}' 由 {prev[1] or '内置'} 切换为 {source or '内置'}")

    def register_budget_resolver(self, resolver: ContextBudgetResolver, source: str = "") -> None:
        with self._lock:
            self._resolvers[resolver.id] = (resolver, source)

    def unregister_source(self, source: str) -> None:
        with self._lock:
            for k in [k for k, (_t, s) in self._tiers.items() if s == source]:
                del self._tiers[k]
            for k in [k for k, (_r, s) in self._resolvers.items() if s == source]:
                del self._resolvers[k]

    def unregister_tiers(self, source: str) -> None:
        with self._lock:
            self._tiers = {k: v for k, v in self._tiers.items() if v[1] != source}

    def unregister_resolvers(self, source: str) -> None:
        with self._lock:
            self._resolvers = {k: v for k, v in self._resolvers.items() if v[1] != source}

    @turns.reader
    def resolve_chain(self, stage: str) -> List[ContextTier]:
        """按 order 升序返回该 stage 生效的 tier 链。"""
        return self.resolve_policy(stage)[1]

    @turns.reader
    def resolve_policy(self, stage: str) -> tuple[Optional[ContextBudgetResolver], list[ContextTier]]:
        """同一次快照选定预算和各层。只在选中对应策略时替代声明过的内置层。"""
        plan = self.describe(stage)
        return plan.resolver, plan.chain

    @property
    @turns.reader
    def layout(self) -> PipelineLayout:
        with self._lock:
            return self._layout

    def apply_layout(self, layout: PipelineLayout) -> bool:
        from ..dependencies import plugin_config_store

        serialized = json.dumps(asdict(layout), ensure_ascii=False)
        if not plugin_config_store.PluginConfigStore().set_values(
            "system-context", {"context_pipeline_layout": serialized}
        ):
            return False
        with self._lock:
            self._layout = layout
        return True

    @turns.reader
    def describe(self, stage: str, layout: PipelineLayout | None = None) -> PipelinePlan:
        with self._lock:
            tiers = self._tiers.copy()
            resolvers = self._resolvers.copy()
            layout = layout or self._layout
        selected = layout.resolver
        missing = {
            key: [k for k in getattr(r, "required_tiers", ()) if k not in tiers or k in layout.excluded]
            for key, (r, _) in resolvers.items()
        }
        available = {key: r for key, (r, _) in resolvers.items() if not missing[key]}
        projections = [r for r in available.values() if getattr(r, "request_projection", False)]
        resolver = available.get(selected)
        reason = "手动选择"
        if not selected and len(projections) == 1:
            resolver = projections[0]
            reason = "自动选择完整的请求策略"
        if resolver is None:
            resolver = available.get("builtin") or next(
                (r for r in available.values() if not getattr(r, "request_projection", False)), None
            )
            if selected:
                reason = f"{selected} 不可用，已回退"
            elif len(projections) > 1:
                reason = "多个请求策略冲突，已回退，请指定策略"
            else:
                reason = "使用默认预算" if resolver else "无可用预算插件，使用兜底预算"
        for key, deps in missing.items():
            if deps:
                reason += f" · {key} 缺少 {', '.join(deps)}"
        active = resolver.id if resolver else ""
        inactive = {}
        candidates = []
        explicit = set(layout.order)
        for key, (tier, _) in tiers.items():
            if stage not in tier.stages:
                continue
            if key in layout.excluded:
                inactive[key] = "已移出"
            elif key not in explicit and not getattr(tier, "default_enabled", True):
                inactive[key] = "可选步骤"
            elif key not in explicit and getattr(tier, "resolver_id", active) != active:
                inactive[key] = f"需要 {getattr(tier, 'resolver_id', '')} 策略"
            else:
                candidates.append(tier)
        if not any(getattr(tier, "manages_history", False) for tier in candidates):
            for tier in candidates:
                if getattr(tier, "requires_history", False):
                    inactive[tier.id] = "请先启用会话历史压缩"
        for tier in candidates:
            if tier.id in inactive:
                continue
            for key in getattr(tier, "replaces", ()):
                if key in tiers and stage in tiers[key][0].stages and key not in inactive and key not in explicit:
                    inactive[key] = f"由 {tier.id} 替代"
        chain = ordered_tiers([t for t in candidates if t.id not in inactive], layout.order)
        return PipelinePlan(resolver, chain, reason, inactive, tiers, resolvers, missing)

    @turns.reader
    def get_budget_resolver(self) -> Optional[ContextBudgetResolver]:
        return self.describe("send").resolver

    @turns.reader
    def projects_requests(self) -> bool:
        """整次请求（包括工具续轮）由激活的上下文插件投影。"""
        return bool(getattr(self.get_budget_resolver(), "request_projection", False))

    def set_active_resolver(self, resolver_id: str) -> bool:
        with self._lock:
            if not resolver_id or resolver_id in self._resolvers:
                self._layout = replace(self._layout, resolver=resolver_id)
                return True
            return False

    @turns.reader
    def tiers(self) -> Dict[str, ContextTier]:
        with self._lock:
            return {k: v[0] for k, v in self._tiers.items()}

    @staticmethod
    def get_instance() -> "ContextPolicyRegistry":
        global _instance
        if _instance is not None:
            return _instance
        with _instance_lock:
            if _instance is None:
                registry = ContextPolicyRegistry()
                registry._layout = PipelineLayout.load()
                _instance = registry
            return _instance


_instance: Optional[ContextPolicyRegistry] = None
_instance_lock = threading.Lock()
