from typing import Any, Dict, Optional
from ..contracts.loop_policy import LoopDecision, LoopState


class BuiltInDefaultLoopPolicy:
    """内置兜底循环策略 — 行为与 plugins/system-loop-policies/loop_policies/default.py 子集等价。

    差异：不实现 final_summary_prompt（子智能体用，主链路不调）。
    子智能体域缺插件时仍由本兜底顶替，子智能体的 max_rounds 上限由调用方配置补。
    """

    id = "__builtin__"
    scope = "main"  # 仅主智能体域兜底；子智能体域仍由 system 插件提供

    def should_continue(self, state: LoopState) -> LoopDecision:
        # 与 DefaultLoopPolicy 一致：tool_calls_found / stop_hook_injected 续循环；其余停
        if getattr(state, "tool_calls_found", False):
            return LoopDecision.CONTINUE
        if getattr(state, "stop_hook_injected", False):
            return LoopDecision.CONTINUE
        if getattr(state, "repetitive_loop_detected", False):
            return LoopDecision.CONTINUE
        return LoopDecision.STOP

    def max_rounds(self, llm_config: Dict[str, Any]) -> Optional[int]:
        # 现状 while 无上限——返回 None（不限）
        try:
            v = (llm_config or {}).get("最大循环轮数")
            return int(v) if v else None
        except TypeError, ValueError:
            return None

    def final_summary_prompt(self) -> str:
        return ""
