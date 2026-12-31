# -*- coding: utf-8 -*-
"""极简循环策略 — 对应 DSH「极简模式」：单轮完成，无工具迭代、无续命。

策略通过 register 发布。使用方按策略 ID 选择 minimal 或恢复 default，
无需导入会话引擎内部的策略注册表。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from drifox_zero.sdk import LoopDecision, LoopState


class MinimalLoopPolicy:
    """极简策略：无论工具调用/注入，一律单轮即停（主智能体域）"""

    id = "minimal"
    scope = "main"

    def should_continue(self, state: LoopState) -> LoopDecision:
        return LoopDecision.STOP

    def max_rounds(self, llm_config: Dict[str, Any]) -> Optional[int]:
        return 1


def register(registry):
    registry["runtime.policy.register"](MinimalLoopPolicy())
