# -*- coding: utf-8 -*-
"""默认循环策略 — 系统插件实现（id="default"）。

- repetitive_loop_detected → 连续相同调用和结果先提醒，到阈值后拦截原样重放
- tool_calls_found        → CONTINUE
- stop_hook_injected      → CONTINUE（Stop hook 续命一轮）
- 其它                   → STOP
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from drifox_zero.sdk import LoopDecision, LoopState


class DefaultLoopPolicy:
    """默认主智能体策略，正常推进不限制总轮数。"""

    id = "default"
    scope = "main"

    def should_continue(self, state: LoopState) -> LoopDecision:
        if state.repetitive_loop_detected:
            try:
                limit = int(os.getenv("DRIFOX_MAX_STALLED_ROUNDS", "8"))
            except ValueError:
                limit = 8
            if limit < 0:
                limit = 8
            if limit and state.unchanged_tool_rounds >= max(3, limit):
                return LoopDecision.REDIRECT
            if limit and state.unchanged_tool_rounds in (3, 5):
                return LoopDecision.WARN
            return LoopDecision.CONTINUE
        if state.tool_calls_found:
            return LoopDecision.CONTINUE
        if state.stop_hook_injected:
            return LoopDecision.CONTINUE  # 现状：Stop hook 续命一轮
        return LoopDecision.STOP

    def max_rounds(self, llm_config: Dict[str, Any]) -> Optional[int]:
        """默认不限轮数（现状 while 无上限）；配置键可设上限"""
        try:
            v = llm_config.get("最大循环轮数") if llm_config else None
            return int(v) if v else None
        except (TypeError, ValueError):
            return None


def register(registry):
    """系统插件注册入口 — 被 runtime_component_loader.scan_roots 调用。

    source 由 loader 的 _RegistryProxy 强制为 "plugin:system"，
    本函数不显式传入，保持与 tools/providers 插件约定一致。
    """
    registry["runtime.policy.register"](DefaultLoopPolicy())
