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

import threading
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from app.plugins.contracts.context_policy import ContextBudgetResolver, ContextTier


class ContextPolicyRegistry:
    reload_fields = ("_tiers", "_resolvers", "_active_resolver")

    def __init__(self) -> None:
        self._tiers: Dict[str, Tuple[ContextTier, str]] = {}  # id -> (tier, source)
        self._resolvers: Dict[str, Tuple[ContextBudgetResolver, str]] = {}
        # 显式 set_active_resolver 优先。未指定时跟随插件设置，避免热重载改变选择。
        self._active_resolver: str = ""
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
            logger.info(
                f"[ContextPolicyRegistry] tier '{tier.id}' 由 {prev[1] or '内置'} 切换为 {source or '内置'}"
            )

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

    def resolve_chain(self, stage: str) -> List[ContextTier]:
        """按 order 升序返回该 stage 生效的 tier 链。"""
        return self.resolve_policy(stage)[1]

    def resolve_policy(self, stage: str) -> tuple[Optional[ContextBudgetResolver], list[ContextTier]]:
        """同一次快照选定预算和各层。只在选中对应策略时替代声明过的内置层。"""
        resolver, items = self._snapshot()
        active = resolver.id if resolver else ""
        chain = [
            tier
            for tier, _ in items.values()
            if stage in tier.stages and getattr(tier, "resolver_id", active) == active
        ]
        replaced = {key for tier in chain for key in getattr(tier, "replaces", ())}
        return resolver, sorted((tier for tier in chain if tier.id not in replaced), key=lambda tier: tier.order)

    def _snapshot(self):
        with self._lock:
            tiers = self._tiers.copy()
            resolvers = self._resolvers.copy()
            selected = self._active_resolver
        # 配置读取可能触发文件 I/O，不能在注册锁内调用。
        if not selected and any(getattr(r, "request_projection", False) for r, _ in resolvers.values()):
            from app.core.context.config import cfg

            selected = str(cfg("context_pipeline", "builtin"))
        item = resolvers.get(selected or "builtin")
        if item is not None and not all(key in tiers for key in getattr(item[0], "required_tiers", ())):
            item = None
        if item is None:
            # 选择项未加载/停用时，绝不能意外启用另一条有损流水线。
            item = resolvers.get("builtin") or next(
                (entry for entry in resolvers.values() if not getattr(entry[0], "request_projection", False)), None
            )
        return (item[0] if item else None), tiers

    def get_budget_resolver(self) -> Optional[ContextBudgetResolver]:
        return self._snapshot()[0]

    def projects_requests(self) -> bool:
        """整次请求（包括工具续轮）由激活的上下文插件投影。"""
        return bool(getattr(self.get_budget_resolver(), "request_projection", False))

    def set_active_resolver(self, resolver_id: str) -> bool:
        with self._lock:
            if resolver_id in self._resolvers:
                self._active_resolver = resolver_id
                return True
            return False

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
                _instance = ContextPolicyRegistry()
            return _instance


_instance: Optional[ContextPolicyRegistry] = None
_instance_lock = threading.Lock()
