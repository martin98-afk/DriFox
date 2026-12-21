"""Optional bridge for DriFox's existing EngineSession contract.

The import is deliberately duck-typed. fox-runtime remains installable without
the DriFox application and without PyQt. The bridge is useful during migration,
while new integrations should implement :class:`fox_runtime.ports.ModelPort`
directly.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..context_audit import ContextProjection, build_ledger
from ..models import AssistantResponse, Message, ModelRequest, ToolCall


class DrifoxTurnPort:
    """Expose an existing DriFox EngineSession as a model port.

    DriFox's session already owns its worker and tool loop. This adapter is for
    migration and one-shot use. It intentionally sends no tool schema because
    the wrapped session is the execution owner. A future native DriFox model
    port can move tool execution fully into Fox Runtime.
    """

    def __init__(self, engine_session: Any) -> None:
        self.engine_session = engine_session

    async def complete(self, request: ModelRequest, *, cancel_event: Any) -> AssistantResponse:
        if cancel_event.is_set():
            return AssistantResponse(content="")
        messages = [message.to_dict() for message in request.messages]
        result = await asyncio.to_thread(
            self.engine_session.turn,
            messages=messages,
            tools=request.tools,
            timeout=float(request.metadata.get("timeout", 300.0)),
            auto_history=False,
        )
        if getattr(result, "cancelled", False):
            cancel_event.set()
        raw_messages = list(getattr(result, "messages", []) or [])
        assistant = next((item for item in reversed(raw_messages) if item.get("role") == "assistant"), None)
        if assistant is None:
            return AssistantResponse(content=getattr(result, "text", "") or "")
        calls = []
        for item in assistant.get("tool_calls") or []:
            if not isinstance(item, dict):
                continue
            function_value = item.get("function")
            function = function_value if isinstance(function_value, dict) else {}
            calls.append(
                ToolCall(
                    str(item.get("id", "")),
                    str(function.get("name", item.get("name", ""))),
                    _parse_arguments(function.get("arguments", item.get("arguments", {}))),
                )
            )
        return AssistantResponse(content=assistant.get("content", getattr(result, "text", "")), tool_calls=calls)


class DrifoxContextPort:
    """Adapt DriFox's three-stage ContextPipeline to the Fox port."""

    def __init__(self, pipeline: Any, llm_config: Any) -> None:
        self.pipeline = pipeline
        self.llm_config = llm_config

    def project(self, messages, *, stage: str, metadata):
        before = list(messages)
        raw = [message.to_dict() for message in before]
        raw_config = self.llm_config() if callable(self.llm_config) else self.llm_config
        config = dict(raw_config or {}) if isinstance(raw_config, dict) else {}
        if stage == "send":
            view = self.pipeline.project_for_send(raw, config)
            raw = view.messages
        elif stage == "ui":
            view = self.pipeline.project_for_ui(raw, config)
            raw = view.messages
        elif stage == "ingest":
            raw = self.pipeline.ingest_tool_results(raw, config, str(metadata.get("session_id", "")))
        projected = [Message.from_dict(value) for value in raw]
        ledger = build_ledger(
            before,
            projected,
            session_id=str(metadata.get("session_id", "")),
            stage=stage,
            policy_id="drifox-context-pipeline",
            model=str(config.get("model", "")),
        )
        return ContextProjection(projected, ledger)


def _parse_arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        import json

        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {"raw": value}
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    return {"value": value}

