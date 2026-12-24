# -*- coding: utf-8 -*-
"""ChatGPT Codex 订阅专用 Responses transport。"""
from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional

import httpx

from app.plugins.contracts.stream_sink import StreamEvent, StreamInterruptedError
from app.plugins.sdk import (
    build_openai_client,
    messages_to_responses_input,
    normalize_reasoning_effort,
    resolve_model_capabilities,
    tools_to_responses,
)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _usage(usage: Any) -> Dict[str, int]:
    if not usage:
        return {}
    prompt = int(_get(usage, "input_tokens", 0) or 0)
    completion = int(_get(usage, "output_tokens", 0) or 0)
    total = int(_get(usage, "total_tokens", 0) or 0) or prompt + completion
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


class _EventStream:
    def __init__(self, events: Iterator[StreamEvent], response: Any) -> None:
        self._events = events
        self._response = response

    def __iter__(self) -> Iterator[StreamEvent]:
        return self._events

    def close(self) -> None:
        try:
            self._response.close()
        except Exception:
            pass


class CodexResponsesTransport:
    """Codex 订阅端点传输器：Responses 请求 + Codex 必需的无状态响应配置。"""

    id = "codex_responses"
    supports_streaming = True
    supports_input_capture = True
    display_name = "ChatGPT Codex"

    def create_stream(
        self,
        llm_config: Dict[str, Any],
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        auth_headers: Optional[Dict[str, str]] = None,
        api_messages: Optional[List[Dict[str, Any]]] = None,
        client: Any = None,
        cap_max_tokens: Any = None,
        request_observer=None,
    ) -> Any:
        if client is None:
            client = build_openai_client(
                api_key=str(llm_config.get("API_KEY", "") or ""),
                base_url=str(llm_config.get("API_URL", "") or ""),
                timeout=120.0,
            )

        caps = resolve_model_capabilities(llm_config)
        input_items, instructions = messages_to_responses_input(
            messages, bool(caps.get("supports_vision", True))
        )
        kwargs = self.build_request_kwargs(
            llm_config, input_items, instructions, tools, auth_headers, cap_max_tokens
        )
        kwargs["timeout"] = httpx.Timeout(180.0, connect=60.0)
        if request_observer is not None:
            request_observer(kwargs)
        response = client.responses.create(**kwargs)
        return _EventStream(self.to_events(response), response)

    @staticmethod
    def build_request_kwargs(
        llm_config: Dict[str, Any],
        input_items: List[Dict[str, Any]],
        instructions: Optional[str],
        tools: Optional[List[Dict[str, Any]]],
        auth_headers: Optional[Dict[str, str]],
        cap_max_tokens: Any = None,
    ) -> Dict[str, Any]:
        model = str(llm_config.get("模型名称", "") or "")
        kwargs: Dict[str, Any] = {
            "model": model,
            "input": input_items,
            "stream": True,
            # Codex backend 不支持持久化 Responses；显式关闭。
            "store": False,
        }
        if instructions:
            kwargs["instructions"] = instructions
        if tools:
            kwargs["tools"] = tools_to_responses(tools)
        thinking = llm_config.get("思考模式")
        if thinking is True:
            caps = resolve_model_capabilities(llm_config)
            kwargs["reasoning"] = {
                "effort": normalize_reasoning_effort(
                    llm_config.get("思考等级", "medium"), caps.get("reasoning_effort_values")
                ),
                "summary": "auto",
            }
        elif thinking is False:
            kwargs["reasoning"] = {"effort": "none"}
        max_output = llm_config.get("最大输出")
        if max_output is not None:
            kwargs["max_output_tokens"] = (
                cap_max_tokens(model, max_output) if callable(cap_max_tokens) else max_output
            )
        if auth_headers:
            kwargs["extra_headers"] = dict(auth_headers)
        return kwargs

    @staticmethod
    def to_events(response: Any) -> Iterator[StreamEvent]:
        call_ids: Dict[str, str] = {}
        done_ids = set()
        for event in response:
            event_type = str(_get(event, "type", "") or "")
            if event_type in (
                "response.reasoning_summary_text.delta",
                "response.reasoning_text.delta",
                "response.reasoning.delta",
                "response.reasoning_summary_part.delta",
            ):
                text = _get(event, "delta", "") or ""
                if text:
                    yield StreamEvent(type="reasoning_delta", text=text)
            elif event_type == "response.output_text.delta":
                text = _get(event, "delta", "") or ""
                if text:
                    yield StreamEvent(type="content_delta", text=text)
            elif event_type == "response.output_item.added":
                item = _get(event, "item", {}) or {}
                if _get(item, "type") == "function_call":
                    item_id = str(_get(item, "id", "") or "")
                    call_id = str(_get(item, "call_id", "") or item_id)
                    call_ids[item_id] = call_id
                    name = str(_get(item, "name", "") or "")
                    if call_id and name:
                        yield StreamEvent(
                            type="tool_call_begin",
                            tool_call_id=call_id,
                            name=name,
                            index=int(_get(event, "output_index", -1) or -1),
                        )
            elif event_type == "response.function_call_arguments.delta":
                item_id = str(_get(event, "item_id", "") or "")
                text = _get(event, "delta", "") or ""
                call_id = call_ids.get(item_id, item_id)
                if text and call_id:
                    yield StreamEvent(type="tool_args_delta", tool_call_id=call_id, text=text)
            elif event_type == "response.output_item.done":
                item = _get(event, "item", {}) or {}
                if _get(item, "type") == "function_call":
                    item_id = str(_get(item, "id", "") or "")
                    call_id = str(_get(item, "call_id", "") or call_ids.get(item_id, item_id))
                    if call_id and call_id not in done_ids:
                        done_ids.add(call_id)
                        yield StreamEvent(
                            type="tool_call_done",
                            tool_call_id=call_id,
                            name=str(_get(item, "name", "") or ""),
                            arguments=str(_get(item, "arguments", "") or ""),
                        )
            elif event_type in ("response.completed", "response.incomplete"):
                result = _get(event, "response", {}) or {}
                usage = _usage(_get(result, "usage"))
                if usage:
                    yield StreamEvent(type="usage", usage=usage)
                yield StreamEvent(
                    type="finish",
                    finish_reason="length" if event_type == "response.incomplete" else "stop",
                )
            elif event_type in ("response.failed", "error"):
                error = _get(event, "error", None)
                if error is None:
                    error = _get(_get(event, "response", {}) or {}, "error", None)
                message = _get(error, "message", "") or str(error or "")
                code = _get(error, "code", "") or ""
                retryable = any(
                    marker in f"{code} {message}".lower()
                    for marker in ("upstream", "server_error", "internal_error", "overload", "timeout", "unavailable", "rate_limit")
                )
                raise StreamInterruptedError(
                    f"模型响应失败: {message} ({code})", retryable=retryable
                )

    @staticmethod
    def classify_error(error_str: str) -> Optional[str]:
        lowered = (error_str or "").lower()
        if "2013" in lowered or "tool call result does not follow tool call" in lowered:
            return "tool_order"
        if "missing required arguments" in lowered or "missing a required argument" in lowered:
            return "missing_args"
        return None


def register(registry):
    registry.register(CodexResponsesTransport())
