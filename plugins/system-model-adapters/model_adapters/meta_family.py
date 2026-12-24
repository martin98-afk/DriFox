# -*- coding: utf-8 -*-
"""Meta 协议适配器 — Meta Model API 只提供 Responses API。

匹配口径：provider_name 为 "Meta" / "Meta (OAuth)" 或 API_URL 含 api.meta.ai
（codefox 命名端点预设 meta 的 apiStyle = responses）。
优先级 2，高于 openai-family 的兜底 1，低于 deepseek/codex 的 3。
"""

from __future__ import annotations

from typing import Any, Dict

from app.plugins.contracts.model_adapter import ProtocolFlags


class MetaFamilyAdapter:
    id = "meta-family"

    def matches(self, llm_config: Dict[str, Any]) -> int:
        cfg = llm_config or {}
        if str(cfg.get("provider_name", "") or "") in ("Meta", "Meta (OAuth)"):
            return 2
        url = str(cfg.get("API_URL", "") or "").lower()
        return 2 if "api.meta.ai" in url else 0

    def protocol_flags(self, llm_config: Dict[str, Any]) -> ProtocolFlags:
        return ProtocolFlags(use_responses_api=True, protocol="responses")


def register(registry):
    """系统插件注册入口 — 由 runtime_component_loader.scan_roots 调用。"""
    registry.register(MetaFamilyAdapter())
