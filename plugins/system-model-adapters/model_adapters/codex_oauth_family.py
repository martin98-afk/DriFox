# -*- coding: utf-8 -*-
"""OpenAI Codex (OAuth) 协议适配器 — ChatGPT backend 只提供 Responses API。

匹配口径：provider_name 为 "OpenAI Codex (OAuth)" 或 API_URL 含
chatgpt.com/backend-api/codex —— 这类配置必须走 /codex/responses。
优先级 3，高于 openai-family 的兜底 1。
"""

from __future__ import annotations

from typing import Any, Dict

from app.plugins.contracts.model_adapter import ProtocolFlags


class CodexOAuthFamilyAdapter:
    id = "codex-oauth-family"

    def matches(self, llm_config: Dict[str, Any]) -> int:
        cfg = llm_config or {}
        if str(cfg.get("provider_name", "") or "") == "OpenAI Codex (OAuth)":
            return 3
        url = str(cfg.get("API_URL", "") or "").lower()
        return 3 if "chatgpt.com/backend-api/codex" in url else 0

    def protocol_flags(self, llm_config: Dict[str, Any]) -> ProtocolFlags:
        # codex_backend 标记给 openai_responses transport：ChatGPT Codex 后端强制 store=False，
        # 且 reasoning.effort 不接受 "none"（关闭思考时降级为 "low"）。2026-12-25 实测。
        return ProtocolFlags(
            use_responses_api=True,
            protocol="responses",
            extra={"codex_backend": True},
        )


def register(registry):
    """系统插件注册入口 — 由 runtime_component_loader.scan_roots 调用。"""
    registry.register(CodexOAuthFamilyAdapter())
