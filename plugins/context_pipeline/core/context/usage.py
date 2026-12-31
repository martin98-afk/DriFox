# -*- coding: utf-8 -*-
"""钩子、IM 和前端共享上下文用量。优先使用引擎投影和 API 计量。

原始工具结果可能远长于实际请求，钩子仅在拿不到快照时才按原始消息估算。
"""

from collections import OrderedDict
from threading import RLock
from typing import Any, Dict, Optional, Tuple

from loguru import logger

_UNIFIED_STORE_MAX = 64


class _SnapshotStore(OrderedDict):
    """hooks 和 UI 均刷新最近使用顺序，避免查到条目后、移动前被另一线程淘汰。"""

    _lock = RLock()

    def get(self, key, default=None):
        with self._lock:
            cached = super().get(key)
            if cached is None:
                return default
            self.move_to_end(key)
            return cached

    def store(self, key: tuple, snapshot: Dict) -> None:
        with self._lock:
            self[key] = snapshot
            self.move_to_end(key)
            if len(self) > _UNIFIED_STORE_MAX:
                self.popitem(last=False)


_unified_snap_store = _SnapshotStore()
_store_snapshot = _unified_snap_store.store


def _unified_snapshot_key(
    session,
    llm_config: Optional[Dict],
    backend=None,
    api_prompt_tokens: int = 0,
    from_api=None,
    budget_tokens: Optional[int] = None,
    ratio: Optional[float] = None,
    api_message_count: Optional[int] = None,
    tools_key: Any = None,
) -> tuple:
    """合并 hooks/UI 的失效来源，同一份策略和会话引擎快照用于预算及工具键。"""
    from ...registries.context_policy_registry import ContextPolicyRegistry, component_snapshot_key, tier_snapshot_key

    msgs = getattr(session, "messages", None) or []
    sid = str(getattr(session, "session_id", "") or "")
    config = llm_config or {}
    model = str(config.get("模型名称") or config.get("model") or "gpt-4o")
    if ratio is None:
        try:
            from ...dependencies import provider_profile_api

            ratio = provider_profile_api.resolve_token_ratio(config, model)
        except Exception:
            ratio = 1.0

    policy = ContextPolicyRegistry.get_instance().describe("ui")
    resolver = policy.resolver
    if budget_tokens is None and getattr(resolver, "request_projection", False):
        try:
            result = resolver.resolve(config, str(getattr(session, "system_prompt", "") or ""))
            budget_tokens = max(0, int(result.window_tokens or result.budget)) or None
        except Exception:
            budget_tokens = None
    if backend is not None and (budget_tokens is None or tools_key is None):
        try:
            runner_getter = getattr(backend, "session_runner", None)
            runner = runner_getter(sid) if sid and callable(runner_getter) else None
            engine = getattr(runner, "engine", None) or getattr(backend, "chat_engine", None)
        except Exception:
            engine = None
        if budget_tokens is None:
            try:
                cb = getattr(getattr(engine, "_conversation_core", None), "context_builder", None)
                if cb is not None:
                    budget_tokens = int(cb.get_context_budget(llm_config))
            except Exception:
                budget_tokens = None
        if tools_key is None:
            try:
                get_tools_key = getattr(engine, "_tools_snapshot_key", None)
                if callable(get_tools_key):
                    tools_key = get_tools_key(sid)
            except Exception:
                tools_key = None
    if api_message_count is None:
        api_message_count = int(getattr(session, "last_api_message_count", 0) or 0)
    return (
        (id(resolver), tier_snapshot_key(policy.chain)),
        component_snapshot_key(resolver),
        id(getattr(session, "compaction_cache", None)),
        sid,
        id(session),
        int(getattr(session, "_messages_version", 0) or 0),
        len(msgs),
        id(msgs[-1]) if msgs else 0,
        model,
        ratio,
        budget_tokens or 0,
        int(api_prompt_tokens or 0),
        from_api,
        int(api_message_count or 0),
        tools_key,
        # 校准因子（多槽 LRU 必需）：calibration 学习写回 session 但不 bump
        # 消息版本，不进键会让旧条目在 LRU 中复活、返回校准前的旧估算
        # （test_calibration_learned_and_applied 抓到）。
        float(getattr(session, "token_calibration", 0) or 0),
        str(getattr(session, "token_calibration_model", "") or ""),
        hash(str(getattr(session, "system_prompt", "") or "")),
    )


def _snapshot_counts(snapshot):
    if snapshot:
        # Hook 需要包含未发送增量的预测量，界面显示最近一次实测输入。
        used = int(snapshot.get("projected_tokens", snapshot.get("used_tokens", 0)) or 0)
        budget = int(snapshot.get("budget_tokens", 0) or 0)
        if used > 0 and budget > 0:
            return used, budget
    return None


def snapshot_usage_for_hooks(
    backend,
    session=None,
    llm_config: Optional[Dict] = None,
) -> Tuple[int, int]:
    """与上下文圆环共用已投影消息、工具定义及窗口预算，任一结果为 0 表示不可用。"""
    try:
        if session is None and hasattr(backend, "get_current_session"):
            session = backend.get_current_session()
        if session is None or not getattr(session, "messages", None):
            return 0, 0

        if llm_config is None:
            getter = getattr(backend, "_get_model_config", None)
            if callable(getter):
                llm_config = getter() or {}  # type: ignore[assignment]
        llm_config = llm_config or {}

        api_tokens = int(getattr(session, "last_api_prompt_tokens", 0) or 0)
        api_message_count = int(getattr(session, "last_api_message_count", 0) or 0)
        from_api = getattr(session, "last_api_prompt_from_usage", None)
        key = _unified_snapshot_key(
            session,
            llm_config,
            backend=backend,
            api_prompt_tokens=api_tokens,
            from_api=from_api,
            api_message_count=api_message_count,
        )
        if counts := _snapshot_counts(_unified_snap_store.get(key)):
            return counts

        getter = getattr(backend, "get_context_usage_snapshot", None)
        if callable(getter):
            snap = getter(
                session,
                llm_config,
                api_prompt_tokens=api_tokens,
                api_message_count=api_message_count,
                # 旧记录的 None 表示来源未知，仍按可用处理。
                from_api=from_api,
            )
            if isinstance(snap, dict) and (counts := _snapshot_counts(snap)):
                _store_snapshot(key, snap)
                return counts
    except Exception as e:
        logger.warning(f"[ContextUsage] hook 快照口径失败，回退本地估算: {e}")

    # 回退：旧本地全量估算（原始消息不截断 + 完整窗口 limit）
    return _legacy_estimate(session, llm_config)


def session_usage(backend, session, config: dict) -> dict:
    """IM 和独立前端共享会话用量，不把压缩前的完整历史当作当前输入。"""
    from .budget import resolve_context_budget

    prompt = session.last_api_prompt_tokens
    count = session.last_api_message_count or 0
    measured = session.last_api_prompt_from_usage
    snapshot = {}
    if session.messages:
        snapshot = backend.get_context_usage_snapshot(
            session, config, api_prompt_tokens=prompt, api_message_count=count, from_api=measured
        )
    if snapshot:
        used, budget = snapshot["used_tokens"], snapshot["budget_tokens"]
        state = snapshot.get("compaction") or {}
    else:
        # 重启后还没有会话引擎。只重放已有检查点，不生成新摘要。
        from .pipeline import ContextPipeline

        budget = resolve_context_budget(config)
        state = session.compaction_state
        if count > len(session.messages):
            # 历史已撤回，旧请求的计量边界不再适用。运行中引擎会自行校验在途历史。
            prompt, measured = 0, None
        if prompt and measured is not False:
            used = prompt
        elif session.messages:
            view = ContextPipeline().project_for_ui(
                session.get_context_messages(), config, cache=session.compaction_cache, replay_only=True
            )
            used, state = view.used_tokens, view.compaction_state or {}
        else:
            used = 0
    return {
        "used_tokens": used,
        "budget_tokens": budget,
        "percent": min(100, max(0, used * 100 // max(1, budget))),
        "prompt_tokens": prompt,
        "from_api": measured,
        "compaction": {
            "active": bool(state.get("active")),
            **{k: state[k] for k in ("trigger", "summarized_count", "kept_count", "summary_method") if k in state},
        },
    }


def _legacy_estimate(session, llm_config: Optional[Dict] = None) -> Tuple[int, int]:
    """旧口径兜底：count_messages_tokens(全量) + resolve_context_limit"""
    try:
        from ...dependencies import base_tokens, provider_profile_api

        config = llm_config or {}
        model = str(config.get("模型名称") or config.get("model") or "gpt-4")
        token_count = base_tokens.count_messages_tokens(
            session.messages,
            model=model,
            ratio=provider_profile_api.resolve_token_ratio(config, model),
        )
    except Exception:
        return 0, 0

    token_limit = 0
    try:
        from ...dependencies import model_capabilities_api

        token_limit = model_capabilities_api.resolve_context_limit(config)
    except Exception:
        pass
    return token_count, token_limit
