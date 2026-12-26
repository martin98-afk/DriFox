"""对齐 Codex ModelInfo 的有效窗口和自动压缩线。两者均相对原始窗口计算。"""

from __future__ import annotations

from typing import Any

from app.plugins.contracts.context_policy import BudgetResult
from app.plugins.contracts.plugin_config import PluginConfigValues
from app.plugins.sdk import caps_for, count_messages_tokens, resolve_context_limit, resolve_max_output_tokens


DEFAULT_COMPACT_PERCENT = 60


class CodexBudgetResolver:
    id = "codex"
    label = "上下文窗口预算"
    description = "按模型原始窗口分别计算有效容量与自动压缩线，扣除系统提示、工具声明和显式输出预留"
    request_projection = True
    required_tiers = ("codex_compact", "codex_normalize")

    def snapshot_key(self) -> tuple:
        """配置变更后，未追加消息也要重新投影 UI 用量。"""
        read = caps_for("plugin.config.read", plugin="system-context", surface="tool")
        config = PluginConfigValues(read() if read else {})
        return (
            self.id,
            config.get_int("codex_effective_percent", 95),
            config.get_int("codex_auto_compact_limit", 0),
            config.get_int("codex_tool_history_tokens", 65536),
            config.get("codex_compact_unit", "auto"),
            config.get_int("codex_compact_reserve_percent", 25),
            config.get_int("codex_recent_tokens", 24000),
            config.get_int("codex_user_tokens", 20000),
            config.get_int("codex_summary_tokens", 2048),
            config.get_int("codex_summary_parts", 3),
            config.get("codex_summary_model", ""),
            config.get("codex_summary_backup_model", ""),
            str(config.get("codex_model_summary", False)).lower() in ("1", "true", "yes", "on"),
        )

    def resolve(self, llm_config: dict[str, Any], system_content: str = "") -> BudgetResult:
        read = caps_for("plugin.config.read", plugin="system-context", surface="tool")
        config = PluginConfigValues(read() if read else {})
        return self.resolve_config(llm_config, system_content, config)

    @staticmethod
    def resolve_config(llm_config, system_content, values):
        config = PluginConfigValues(values)
        window = resolve_context_limit(llm_config)
        percent = min(100, max(1, config.get_int("codex_effective_percent", 95)))
        effective = max(1, window * percent // 100)
        # 服务商显式声明了本次输出长度时，不能超订模型总窗口。
        if any(llm_config.get(k) for k in ("最大输出", "最大新Token", "max_tokens", "max_output_tokens")):
            effective = min(effective, max(1, window - resolve_max_output_tokens(llm_config)))
        limit = config.get_int("codex_auto_compact_limit", DEFAULT_COMPACT_PERCENT)
        unit = config.get("codex_compact_unit", "auto")
        if limit > 0 and (unit == "percent" or (unit == "auto" and limit <= 100)):
            limit = max(1, window * min(limit, 100) // 100)
        maximum = max(1, window * 9 // 10)
        default_limit = max(1, window * DEFAULT_COMPACT_PERCENT // 100)
        trigger = min(effective, maximum, limit if limit > 0 else default_limit)
        overhead = count_messages_tokens([{"role": "system", "content": system_content}]) if system_content else 0
        return BudgetResult(max(0, effective - overhead), max(0, trigger - overhead), window_tokens=effective, compact_tokens=trigger)


def register(registry):
    registry.register(CodexBudgetResolver())
