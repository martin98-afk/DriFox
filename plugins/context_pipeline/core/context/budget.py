# -*- coding: utf-8 -*-
"""上下文预算与用量（只读）。

历史压缩器退役后留下的只读能力：两个函数都不修改消息、不触发任何有损操作。
调用方：消息构建（builder）、worker 轮询（context_updated 圆环分母）、
gateway `/status`、UI 用量快照。

预算口径与退役前的 HistoryCompactor.get_budget 完全一致，不要随手改：
    预算 = 上下文窗口 - 输出预留，下限 500
    输出预留：常规 min(800, max_output_tokens)；o1/o3 模型取 max_output_tokens（上限 32000）
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from loguru import logger

from ...dependencies import base_tokens
from ...dependencies import model_capabilities_api
resolve_context_limit = model_capabilities_api.resolve_context_limit
resolve_max_output_tokens = model_capabilities_api.resolve_max_output_tokens

MIN_CONTEXT_BUDGET = 500
DEFAULT_OUTPUT_RESERVE = 800
REASONING_OUTPUT_RESERVE = 32000

# 推理模型（o1/o3 系列）需要更大的输出预留
_REASONING_MODEL_MARKS = ("o1", "o3")


def resolve_context_budget(llm_config: Optional[Dict[str, Any]] = None) -> int:
    """可用上下文预算（token）。

    Args:
        llm_config: 模型配置；不传按无配置处理（走模型能力兜底）
    """
    cfg = llm_config or {}
    from ...registries.context_policy_registry import ContextPolicyRegistry

    resolver = ContextPolicyRegistry.get_instance().get_budget_resolver()
    if getattr(resolver, "request_projection", False) and resolver is not None:
        try:
            window = resolver.resolve(cfg).window_tokens
            if window:
                return window
        except Exception as exc:
            logger.warning(f"[Context] 有效窗口解析失败，使用内置预算: {exc}")
    context_limit = resolve_context_limit(cfg)
    max_output_tokens = resolve_max_output_tokens(cfg)

    model_name = str(cfg.get("model", "")).lower()
    reserved = min(DEFAULT_OUTPUT_RESERVE, max_output_tokens)
    if any(mark in model_name for mark in _REASONING_MODEL_MARKS):
        reserved = min(max_output_tokens, REASONING_OUTPUT_RESERVE)

    return max(MIN_CONTEXT_BUDGET, context_limit - reserved)


class ContextBudgetError(RuntimeError):
    """无法同时容纳必要指令和请求时停止发送。"""


def check_request_budget(
    messages: List[Dict], tools: Optional[List[Dict]], config: Dict, *, strict: bool = False
) -> int | None:
    """投影策略在序列化后复核实际发送内容，内置策略仍只记录诊断。"""
    try:
        model = str(config.get("模型名称") or config.get("model") or "gpt-4")
        used = base_tokens.count_messages_tokens(messages, model=model, tools=tools)
        budget = resolve_context_budget(config)
        if any(config.get(k) for k in ("最大输出", "最大新Token", "max_tokens", "max_output_tokens")):
            budget = min(budget, max(0, resolve_context_limit(config) - resolve_max_output_tokens(config)))
        if used > budget:
            if strict:
                raise ContextBudgetError(
                    f"[上下文超限] 最终输入约 {used} Token，可用 {budget}。请减少附件、工具或输出预留。"
                )
            logger.warning(f"[Context] 本次请求估算输入 {used} tokens，超过预留输出后的预算 {budget}（{model}）")
        return used
    except ContextBudgetError:
        raise
    except Exception as exc:
        if strict:
            raise ContextBudgetError("[上下文] 无法核对请求用量，已停止发送。") from exc
        logger.debug(f"[Context] 发送前预算估算失败: {exc}")


def compute_usage(messages: List[Dict[str, Any]], budget: int) -> Dict[str, Any]:
    """用量统计：{used_tokens, budget_tokens, percent}（不修改 messages）。"""
    used_tokens = base_tokens.count_messages_tokens(messages)
    budget_tokens = max(1, budget)
    percent = max(0, min(100, int((used_tokens / budget_tokens) * 100)))
    return {
        "used_tokens": used_tokens,
        "budget_tokens": budget_tokens,
        "percent": percent,
    }


def empty_compaction_state() -> Dict[str, Any]:
    """空压缩状态。

    `compaction_state` 仍是会话持久化 schema 的一部分（UI 读 `state["active"]`
    决定是否显示「已压缩」标记）。压缩器退役后恒为空态，字段结构保持不变。
    """
    return {
        "active": False,
        "source": "history",
        "kind": "structured",
        "original_count": 0,
        "summarized_count": 0,
        "kept_count": 0,
        "summary_count": 0,
        "note": "",
    }
