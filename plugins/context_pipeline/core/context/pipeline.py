# -*- coding: utf-8 -*-
"""上下文 cascade 编排器 — 三个 stage 共用同一条降级链。

编排规则（spec §4.6）：
  1. 按 order 升序跑，trigger 不过则跳过
  2. 每跑一层重新度量，used <= target_tokens 即 break（达标即停）
  3. 连续 TIER_FAILURE_LIMIT 次无收益 → 熔断该层（本轮后续跳过）
  4. tier 抛错 → 记录 TierStat(skipped=True) 并继续下一层，不阻断发送
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from .view import ContextView, TierStat
from ...dependencies import model_capabilities_api
resolve_context_limit = model_capabilities_api.resolve_context_limit
from ...contracts.context_policy import (
    CACHE_INVALIDATE,
    STAGE_INGEST,
    STAGE_SEND,
    STAGE_UI,
    TIER_FAILURE_LIMIT,
    ContextTier,
)


def _resolve_registry():
    from ...registries.context_policy_registry import ContextPolicyRegistry

    return ContextPolicyRegistry.get_instance()

# 「tier 链为空」在 P0-1 后是 send/ui 的常态（历史不裁剪），只有真·插件未加载才告警。
# 模块级 once：真故障时也只告警一次，避免每次投影刷屏。
_EMPTY_CHAIN_WARNED = False


class ContextPipeline:
    """上下文 cascade 编排器（无状态，可随时实例化）"""

    def __init__(self, registry=None) -> None:
        # registry 可注入（测试 / 隔离场景）；不传则用全局单例
        self._registry = registry

    @property
    def _reg(self):
        return self._registry if self._registry is not None else _resolve_registry()

    # ---------- 三个 stage 入口 ----------

    def ingest_tool_results(
        self,
        tool_results: List[Dict[str, Any]],
        llm_config: Dict[str, Any],
        session_id: str = "",
    ) -> List[Dict[str, Any]]:
        """ingest stage：工具结果入库前（允许落盘副作用）。"""
        # 兼容旧第三方 tier 的 setter；内置 tier 从本次 view 读取归属。
        resolver, chain = self._policy(STAGE_INGEST)
        for tier in chain:
            set_sid = getattr(tier, "set_session_id", None)
            if callable(set_sid):
                try:
                    set_sid(session_id)
                except Exception as e:
                    logger.warning(f"[Context] tier '{tier.id}' set_session_id 失败: {e}")
        view = self._build_view(tool_results, llm_config, STAGE_INGEST, resolver=resolver)
        view.session_id = session_id
        view = self.run(view, chain)
        # 将首次入库时的工具文本定稿；旧会话没有此标记，沿用已有投影。
        return [{**m, "_context_ingested": True} if m.get("role") == "tool" else m for m in view.messages]

    def filter_request(self, messages, config, *, projected=False):
        """覆盖完整请求（包括系统提示及工具续轮），复用实际启用的步骤。"""
        chain = [
            tier for tier in self._chain(STAGE_SEND)
            if getattr(tier, "required_filter", False) or (not projected and getattr(tier, "on_request", False))
        ]
        result = messages
        if chain:
            view = ContextView(messages=list(messages), llm_config=config, stage=STAGE_SEND)
            result = self.run(view, chain).messages
        if any(m.get("_tool_projection") for m in result):
            from ...dependencies import runtime_audit_api
            active_turn = runtime_audit_api.active_turn

            projector = getattr(active_turn.get(), "project_messages", None)
            if projector:
                result = projector(None, result)
        return messages if result == messages else result

    def project_for_send(
        self,
        messages: List[Dict[str, Any]],
        llm_config: Dict[str, Any],
        system_content: str = "",
        state: Optional[Dict[str, Any]] = None,
        cache: Optional[Dict[str, Any]] = None,
        *,
        tools_tokens: int = 0,
        reported_tokens: int | None = None,
        summary_text: str = "",
    ) -> ContextView:
        """send stage：组装发给 LLM 的上下文（禁止副作用）。"""
        resolver, chain = self._policy(STAGE_SEND)
        view = self._build_view(messages, llm_config, STAGE_SEND, system_content, resolver, tools_tokens, reported_tokens)
        view.summary_text = summary_text
        if state:
            view.compaction_state = state
        if cache:
            view.compaction_cache = cache
        return self.run(view, chain)

    def project_for_ui(
        self,
        messages: List[Dict[str, Any]],
        llm_config: Dict[str, Any],
        system_content: str = "",
        *,
        cache: Optional[Dict[str, Any]] = None,
        tools_tokens: int = 0,
        reported_tokens: int | None = None,
        replay_only: bool = False,
    ) -> ContextView:
        """ui stage：UI 用量估算（禁止副作用，只读）。"""
        resolver, chain = self._policy(STAGE_UI)
        view = self._build_view(messages, llm_config, STAGE_UI, system_content, resolver, tools_tokens, reported_tokens)
        view.compaction_cache = cache or {}
        view.replay_only = replay_only
        return self.run(view, chain)

    # ---------- 核心 cascade ----------

    def run(self, view: ContextView, chain: list[ContextTier] | None = None) -> ContextView:
        target_reached = False
        previous_checkpoint = view.compaction_cache
        if chain is None:
            chain = self._chain(view.stage)
        last_history = max((i for i, t in enumerate(chain) if getattr(t, "manages_history", False)), default=-1)
        for index, tier in enumerate(chain):
            view.history_pending = index < last_history
            if target_reached and not getattr(tier, "per_message", False) and not getattr(tier, "manages_history", False):
                continue
            if not self._allow(tier, view):
                continue
            try:
                if not tier.should_apply(view):
                    continue
            except Exception as e:
                if getattr(tier, "required_filter", False):
                    raise RuntimeError("发送前检查失败，已中止请求") from None
                logger.warning(f"[Context] tier '{tier.id}' trigger 抛错，跳过: {e}")
                continue

            before = view.used_tokens
            # 允许用户把检查步骤移到压缩之后，但分段摘要与检查点只能读取已检查的副本。
            if getattr(tier, "manages_history", False):
                guards = [
                    t
                    for t in chain[index + 1 :]
                    if getattr(t, "required_filter", False) and not getattr(t, "manages_history", False)
                ]
                if guards:
                    guard_view = ContextView(messages=list(view.messages), llm_config=view.llm_config, stage=view.stage)
                    checked = self.run(guard_view, guards)
                    if checked.messages != view.messages:
                        view.replace_messages(checked.messages)
            try:
                outcome = tier.apply(view)
            except Exception as e:
                if getattr(tier, "required_filter", False):
                    raise RuntimeError("发送前检查失败，已中止请求") from None
                logger.exception(f"[Context] tier '{tier.id}' 执行抛错，跳过: {e}")
                view.record(
                    TierStat(
                        tier_id=tier.id,
                        label=getattr(tier, "label", tier.id),
                        before_tokens=before,
                        after_tokens=before,
                        note=f"抛错跳过: {e}",
                        cache_impact=getattr(tier, "cache_impact", ""),
                        skipped=True,
                    )
                )
                continue

            if not outcome.applied or outcome.messages is None:
                continue

            if getattr(tier, "manages_history", False) and outcome.checkpoint:
                view.history_before_compaction = view.messages
            view.replace_messages(outcome.messages)
            if outcome.checkpoint is not None:
                view.compaction_cache = outcome.checkpoint
                view.compaction_state = dict(outcome.checkpoint.get("state") or {})
            if outcome.summary_request is not None:
                view.summary_request = outcome.summary_request
            after = view.used_tokens
            from ...dependencies import runtime_audit_api
            active_turn = runtime_audit_api.active_turn

            if audit := getattr(active_turn.get(), "audit", None):
                audit.tier(view.stage, tier.id, before, after)
            # [#R6] saved 统一增量口径：before/after 均为 view 的 #I3 增量刷新值
            # （O(changed)），差值即本层真实节省。原 outcome.saved_tokens 需 tier
            # 全量 count_messages_tokens(result)（N=800 档整表遍历三处，已删）；
            # 且 token_estimator ratio 表现行全 1.00 → 整表口径与逐条 Σper 口径
            # 严格恒等，before-after 与原全量计算数学等价。TierStat 三数字
            # （before/after/saved）自此同口径自洽，熔断判定语义不变。
            saved = max(0, before - after)
            view.record(
                TierStat(
                    tier_id=tier.id,
                    label=getattr(tier, "label", tier.id),
                    before_tokens=before,
                    after_tokens=after,
                    saved_tokens=saved,
                    cache_impact=getattr(tier, "cache_impact", ""),
                    note=outcome.note,
                )
            )

            # 入库针对本批新结果执行各层自身阈值，整批 token 达标不能跳过落盘。
            if view.stage == STAGE_INGEST:
                continue
            if view.used_tokens <= view.target_tokens:
                # 旧会话的逐条投影必须与追加的历史长度无关，否则续轮会改写旧前缀。
                target_reached = True
                continue

            if saved <= 0:
                n = view.note_failure(tier.id)
                if n >= TIER_FAILURE_LIMIT:
                    logger.warning(f"[Context] tier '{tier.id}' 连续 {n} 次无收益，本轮后续跳过（熔断）")
                    break
            else:
                view.clear_failure(tier.id)
        view.history_pending = False
        # 重放旧检查点不要改写首次压缩的审计信息，否则续轮会误判投影变化、丢弃 API 计量。
        if view.compaction_cache is not previous_checkpoint and view.compaction_cache.get("active") and view.stats:
            # 仅保存可读审计信息，不保存消息正文。这样消息卡片可以解释本次
            # 压缩由哪些 tier 完成，同时不会把原始工具输出重复写入会话。
            checkpoint = dict(view.compaction_cache)
            checkpoint["pipeline_stats"] = [
                {
                    "tier_id": stat.tier_id,
                    "label": stat.label,
                    "before_tokens": stat.before_tokens,
                    "after_tokens": stat.after_tokens,
                    "saved_tokens": stat.saved_tokens,
                    "cache_impact": stat.cache_impact,
                    "note": stat.note,
                    "skipped": stat.skipped,
                }
                for stat in view.stats
            ]
            view.compaction_cache = checkpoint
        return view

    # ---------- 内部 ----------

    @staticmethod
    def _allow(tier: ContextTier, view: ContextView) -> bool:
        """缓存门控：破坏前缀的层按预算或历史策略声明的压缩线放行。

        除管理历史的策略外，常态（used <= budget）只跑前缀安全层，
        prompt cache 不被无谓打掉；超预算（used > budget）才允许有损层介入，
        此时不压就发不出去。紧急层可自行读 view.hard_limit（模型窗口）做更强判定。
        """
        if getattr(tier, "cache_impact", "") != CACHE_INVALIDATE:
            return True
        # 声明自动压缩的策略有独立触发线。已有检查点必须在每次请求中重放，避免旧前缀复活。
        if getattr(tier, "manages_history", False):
            used = view.reported_tokens if view.reported_tokens is not None else view.used_tokens
            if view.compaction_cache.get("active") or used >= view.target_tokens or view.used_tokens >= view.budget:
                return True
            # 允许历史策略另设工具迭代预算。预览重放只展示已生效的检查点。
            early = getattr(tier, "should_compact_early", None)
            if view.replay_only or not callable(early):
                return False
            try:
                return bool(early(view))
            except Exception:
                logger.exception(f"[Context] tier '{tier.id}' 提前压缩检查失败，保留原触发线")
                return False
        return view.used_tokens > view.budget

    def _fallback_budget(self, llm_config: Dict[str, Any]) -> Tuple[int, int]:
        """常数级兜底预算（registry 无 resolver / 解析抛错时）。

        只保留「上下文 − 输出预留」与固定达标比，不复刻插件内的
        系统提示挤压等策略 —— 插件在时策略归插件，插件不在时够用即可。
        """
        try:
            ctx = resolve_context_limit(llm_config or {})
        except Exception:
            ctx = 128000
        budget = max(500, ctx - 4096)
        return budget, max(1, int(budget * 0.6))

    def _chain(self, stage: str) -> List[ContextTier]:
        return self._policy(stage)[1]

    def _policy(self, stage: str):
        global _EMPTY_CHAIN_WARNED
        try:
            resolver, chain = self._reg.resolve_policy(stage)
        except Exception as e:
            logger.warning(f"[Context] 注册解析失败，按空链处理: {e}")
            return None, []
        # 空链分两种：某 stage 无适用 tier（P0-1 后 send/ui 的常态）vs 真·插件未加载。
        # 只有后者告警，且模块级 once 防刷屏（每次投影都会走这里）。
        if (
            not chain
            and self._registry is None
            and not _EMPTY_CHAIN_WARNED
            and not self._reg.tiers()
        ):
            _EMPTY_CHAIN_WARNED = True
            logger.warning("[Context] 未加载 system-context 插件，上下文降级链为空（全量发送）")
        return resolver, chain

    def _build_view(
        self,
        messages: List[Dict[str, Any]],
        llm_config: Dict[str, Any],
        stage: str,
        system_content: str = "",
        resolver=None,
        tools_tokens: int = 0,
        reported_tokens: int | None = None,
    ) -> ContextView:
        if resolver is not None:
            try:
                result = resolver.resolve(llm_config or {}, system_content)
                budget, target = result.budget, result.target_tokens
                window = getattr(result, "window_tokens", None)
                if window is not None:
                    budget = max(0, budget - tools_tokens)
                    target = max(0, target - tools_tokens)
                    if reported_tokens is not None:
                        reported_tokens = max(0, reported_tokens - (window - budget))
            except Exception as e:
                logger.warning(f"[Context] 预算解析失败，回退常数兜底: {e}")
                budget, target = self._fallback_budget(llm_config)
        else:
            budget, target = self._fallback_budget(llm_config)
        return ContextView(
            messages=list(messages),
            budget=budget,
            target_tokens=target,
            llm_config=llm_config or {},
            stage=stage,
            hard_limit=self._hard_limit(llm_config),
            reported_tokens=reported_tokens,
        )

    @staticmethod
    def _hard_limit(llm_config: Dict[str, Any]) -> int:
        """模型窗口硬上限（紧急层判据）；解析失败返回 0 表示未知。"""
        try:
            return max(1, resolve_context_limit(llm_config or {}))
        except Exception:
            return 0
