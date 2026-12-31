# -*- coding: utf-8 -*-
"""内置预算解析器（id="builtin"）— 合并 HistoryCompactor.get_budget 与
ContextBudgetAllocator._allocate_history_budget 的计算，产出 (budget, target_tokens)。

budget         = 历史消息可用 token（上下文上限 − 输出预留 − 系统提示挤压）
target_tokens  = budget * target_ratio，cascade 达标线（used <= 此值即停）

实现本体随 system-context 插件分发（策略归插件）；插件不在时 pipeline
用常数级兜底（见 ContextPipeline._fallback_budget），不复刻本文件策略。
"""

from __future__ import annotations

from collections import OrderedDict
from hashlib import md5
from sys import getsizeof
from threading import Lock
from typing import Any, Dict

from drifox_zero.sdk import cfg_ratio, count_messages_tokens
from drifox_zero.sdk import resolve_context_limit, resolve_max_output_tokens
from drifox_zero.sdk import BudgetResult

SYSTEM_PROMPT_RESERVE_RATIO = 0.15
MIN_HISTORY_BUDGET_RATIO = 0.60


class BuiltInBudgetResolver:
    """内置预算解析器（id="builtin"）"""

    id = "builtin"
    # 设置页细项行展示名与副标题（component_items 走 AST 静态读取，仅支持字面量）
    label = "内置预算计算"
    description = "按模型上下文上限、输出预留与系统提示占比计算历史消息 token 预算，逐层压缩到达标线即停"

    def __init__(self) -> None:
        self._system_tokens_cache: "OrderedDict[str, int]" = OrderedDict()
        # 只保留一份有大小上限的提示。只比较对象地址和长度会在地址复用时命中旧值。
        self._st_fast: tuple[str, int] | None = None
        self._lock = Lock()

    def resolve(self, llm_config: Dict[str, Any], system_content: str = "") -> BudgetResult:
        llm_config = llm_config or {}
        try:
            context_limit = resolve_context_limit(llm_config)
            max_output = resolve_max_output_tokens(llm_config)
        except Exception:
            context_limit, max_output = 128000, 4096

        model_name = str(llm_config.get("model", "")).lower()
        # O1/O3 需要更大的输出预留
        reserved = min(800, max_output)
        if "o1" in model_name or "o3" in model_name:
            reserved = min(max_output, 32000)
        total_budget = max(500, context_limit - reserved)

        # 系统提示占比挤压历史预算（同 _allocate_history_budget）
        if system_content:
            system_tokens = self._cached_system_tokens(system_content)
            system_ratio = system_tokens / max(total_budget, 1)
            history_budget = (
                int(total_budget * (1 - system_ratio))
                if system_ratio > SYSTEM_PROMPT_RESERVE_RATIO
                else int(total_budget * MIN_HISTORY_BUDGET_RATIO)
            )
        else:
            history_budget = int(total_budget * MIN_HISTORY_BUDGET_RATIO)
        history_budget = max(500, history_budget)

        target_ratio = cfg_ratio("target_ratio", 0.6)
        return BudgetResult(budget=history_budget, target_tokens=max(1, int(history_budget * target_ratio)))

    def _cached_system_tokens(self, content: str) -> int:
        fast = self._st_fast
        if fast is not None and fast[0] == content:
            return fast[1]
        key = md5(content.encode("utf-8")).hexdigest()
        tokens = self._system_tokens_cache.get(key)
        if tokens is None:
            try:
                tokens = count_messages_tokens([{"role": "system", "content": content}])
            except Exception:
                tokens = 0
        # 计量留在锁外。并发回填可能已淘汰旧键，先写入再调整 LRU。
        with self._lock:
            self._system_tokens_cache[key] = tokens
            self._system_tokens_cache.move_to_end(key)
            if len(self._system_tokens_cache) > 64:
                self._system_tokens_cache.popitem(last=False)
            self._st_fast = (content, tokens) if getsizeof(content) <= 256 * 1024 else None
        return tokens


def register(registry):
    """系统插件注册入口 — 被 runtime_component_loader.scan_roots 调用。"""
    registry["context.budget.register"](BuiltInBudgetResolver())
