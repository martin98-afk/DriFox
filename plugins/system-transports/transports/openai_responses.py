# -*- coding: utf-8 -*-
"""OpenAI Responses API 协议传输器 — 系统插件实现（id="openai_responses"）。

职责边界（与 openai_chat 同一层契约，2026-11-07 Phase 3 从 运行时 搬出）：
- 请求组装：input / instructions / tools / reasoning（effort + summary）/
  max_output_tokens / 认证头
- 请求发出：OpenAI SDK ``responses.create(stream=True)``
- 响应归一：Responses 流事件 → StreamEvent（reasoning_delta / content_delta /
  tool_call_begin / tool_args_delta / tool_call_done / usage / finish）
- 错误映射：classify_error 与 chat/completions 同口径（tool_order / missing_args）

不负责：状态机驱动（属 StreamEventSink）、重试/取消/消息缓存（属 worker）。

关键协议事实（2026-11-07 实测）：
- 思考摘要必须显式 ``reasoning.summary="auto"``，不传则服务端只给
  reasoning_tokens 计数，一个 reasoning delta 都不发。
- 工具参数的增量事件只带 ``item_id``；工具结果消息要求的 ``tool_call_id`` 是
  ``call_id``（两者不同），故本模块在流内维护 item_id → call_id 映射（局部
  变量，不落实例，遵守 ProtocolTransport 无状态纪律）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlsplit

import httpx
from drifox_zero.sdk import (
    StreamEvent,
    StreamInterruptedError,
    build_openai_client,
    cache_read_tokens,
    current_request,
    messages_to_responses_input,
    normalize_reasoning_effort,
    require_stream_finish,
    resolve_model_capabilities,
    tools_to_responses,
    use,
)

model_adapter_registry = use("service.model_service:model_adapter_registry")

# 各网关的思考增量事件名（官方 + 中转兼容）
_SUMMARY_EVENTS = (
    "response.reasoning_summary_text.delta",
    "response.reasoning_summary_text.done",
    "response.reasoning_summary_part.delta",
    "response.reasoning_summary_part.done",
)

# 流内 error/failed 事件的「瞬态故障」标记：这类错误 HTTP 层是 200，SDK 不会抛
# APIError，只能靠事件里的 code/message 识别。命中即标记 retryable，交 worker
# 按网络类错误退避重试；未命中（如 invalid_prompt / context_length_exceeded）
# 保持不可重试，避免对确定性失败做无意义重试。
_TRANSIENT_ERROR_CODE_MARKERS = (
    "upstream",
    "server_error",
    "internal_error",
    "overload",
    "rate_limit",
    "timeout",
    "unavailable",
    "service_busy",
)
_TRANSIENT_ERROR_MESSAGE_MARKERS = (
    "temporarily unavailable",
    "try again",
    "overloaded",
    "timed out",
    "rate limit",
    "server error",
    "internal error",
)


def _is_transient_stream_error(code: Any, message: Any) -> bool:
    """流内错误是否属服务端瞬态故障（值得 worker 退避重试）。"""
    code_l = str(code or "").lower()
    if any(marker in code_l for marker in _TRANSIENT_ERROR_CODE_MARKERS):
        return True
    msg_l = str(message or "").lower()
    return any(marker in msg_l for marker in _TRANSIENT_ERROR_MESSAGE_MARKERS)


def _ev_get(obj: Any, key: str, default: Any = None) -> Any:
    """事件/条目取值：SDK 给 pydantic 对象，部分网关给 dict。"""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _usage_dict(usage: Any) -> Dict[str, Any]:
    """Responses usage（input/output_tokens）→ chat 口径（prompt/completion_tokens）。

    sink 的 usage 分支与缓存命中率追踪器都按 chat 口径读，这里做唯一转换点。
    """
    if not usage:
        return {}
    prompt = int(_ev_get(usage, "input_tokens", 0) or 0)
    completion = int(_ev_get(usage, "output_tokens", 0) or 0)
    total = int(_ev_get(usage, "total_tokens", 0) or 0) or (prompt + completion)
    result: Dict[str, Any] = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}
    if (amount := _ev_get(usage, "cost_usd", None)) is not None:
        result["cost_usd"] = amount
    # Responses 的 input_tokens 已包含缓存读取量。映射明细即可，不再加到总量。
    cached = cache_read_tokens(usage)
    if cached is not None:
        result["prompt_tokens_details"] = {"cached_tokens": int(cached)}
    return result


def _uses_developer_prefix(model: str, url: str, codex_backend: bool) -> bool:
    # GPT-6.2 起，顶层 instructions 排在 input 之后，无法复用。
    # https://developers.openai.com/api/docs/guides/prompt-caching
    version = re.match(r"^gpt-([0-9]{1,3})(?:\.([0-9]{1,3}))?(?:-|$)", model.strip().lower())
    if not version or (int(version[1]), int(version[2] or 0)) < (6, 2):
        return False
    return codex_backend or urlsplit(url).hostname == "api.openai.com"


class _SummaryStream:
    """每条响应独立跟踪摘要小节。快照只补齐尚未发出的尾部，不回放已有增量。"""

    def __init__(self) -> None:
        self.output_ids: dict[int, str] = {}
        self.parts: dict[tuple[str, int], list[str]] = {}
        self.last: tuple[str, int] | None = None
        self.newlines = 0

    def emit(
        self, item_id: str, output_index: int | None, index: int, text: str, *, snapshot: bool
    ) -> Iterator[StreamEvent]:
        if not isinstance(text, str) or not text:
            return
        # 中转可能先给 output_index，后续才补 item_id。认领一次，避免多个输出共用匿名段。
        fallback = f"output:{output_index}"
        if output_index is not None:
            if item_id:
                self.output_ids[output_index] = item_id
            else:
                item_id = self.output_ids.get(output_index, fallback)
        key = (item_id, index)
        if item_id and key not in self.parts:
            previous = (fallback, index)
            anonymous = self.parts.get(("", index))
            if previous not in self.parts and snapshot and anonymous and text.startswith("".join(anonymous)):
                previous = ("", index)
            if previous in self.parts:
                self.parts[key] = self.parts.pop(previous)
                if self.last == previous:
                    self.last = key
        chunks = self.parts.setdefault(key, [])
        if snapshot and chunks:
            sent = "".join(chunks)
            if not text.startswith(sent) or self.last != key:
                return
            text = text[len(sent) :]
            if not text:
                return
        prefix = ""
        if self.last is not None and self.last != key:
            leading = len(text) - len(text.lstrip("\n"))
            prefix = "\n" * max(0, 2 - self.newlines - leading)
        chunks.append(text)
        self.last = key
        self.newlines = len(text) - len(text.rstrip("\n"))
        yield StreamEvent(type="reasoning_delta", text=prefix + text)

    def complete(self, item: Any, output_index: Any) -> Iterator[StreamEvent]:
        if _ev_get(item, "type") != "reasoning":
            return
        item_id = str(_ev_get(item, "id") or "")
        for index, part in enumerate(_ev_get(item, "summary") or ()):
            yield from self.emit(item_id, output_index, index, _ev_get(part, "text", ""), snapshot=True)


class _OutputText:
    """按输出项和正文段记录已交付的文本，兼容只给最终快照的网关。"""

    def __init__(self) -> None:
        self.parts: dict[tuple[int | str | None, int], list[str]] = {}
        self.ids: dict[int, str] = {}
        self.last: tuple[int | str | None, int] | None = None
        self.last_position: tuple[int, int] | None = None

    def bind(self, item_id: str, output_index: int | None) -> None:
        if item_id and output_index is not None:
            self.ids[output_index] = item_id

    def emit(
        self, item_id: str, output_index: int | None, index: int, text: str, *, snapshot: bool
    ) -> Iterator[StreamEvent]:
        if not isinstance(text, str) or not text:
            return
        self.bind(item_id, output_index)
        identity = item_id or (self.ids.get(output_index) if output_index is not None else None)
        key = (identity or output_index, index)
        # 兼容先传索引或匿名增量，结束快照才给出 ID。每段只能被认领一次。
        if key[0] is not None and key not in self.parts:
            previous = (output_index, index)
            if previous not in self.parts:
                previous = (None, index)
            if previous in self.parts:
                self.parts[key] = self.parts.pop(previous)
                if self.last == previous:
                    self.last = key
        pieces = self.parts.setdefault(key, [])
        if snapshot:
            prefix = "".join(pieces)
            if not text.startswith(prefix):
                raise StreamInterruptedError("模型最终正文与已接收的增量不一致，已保留已显示的内容。")
            text = text[len(prefix) :]
            if not text:
                return
        position = (output_index, index) if output_index is not None else None
        if (pieces and self.last != key) or (position and self.last_position and position < self.last_position):
            raise StreamInterruptedError("模型正文分段顺序异常，无法按原顺序补全已显示的内容。")
        pieces.append(text)
        self.last = key
        if position:
            self.last_position = position
        yield StreamEvent(type="content_delta", text=text)

    @staticmethod
    def part_text(part: Any) -> str:
        # 拒答也是面向用户的回复，与普通正文共用按段补齐和去重逻辑。
        kind = _ev_get(part, "type")
        if kind == "refusal":
            return _ev_get(part, "refusal") or ""
        return (_ev_get(part, "text") or "") if kind == "output_text" else ""

    def complete(self, item: Any, output_index: int | None) -> Iterator[StreamEvent]:
        if _ev_get(item, "type") != "message":
            return
        item_id = str(_ev_get(item, "id") or "")
        for index, part in enumerate(_ev_get(item, "content") or ()):
            yield from self.emit(item_id, output_index, index, self.part_text(part), snapshot=True)


class _EventStream:
    """StreamEvent 迭代器 + close()（worker 的 _finish_stream_response 会调 close）"""

    def __init__(self, events: Iterator[StreamEvent], response: Any) -> None:
        self._events = events
        self._response = response

    def __iter__(self) -> Iterator[StreamEvent]:
        return self._events

    def close(self) -> None:
        try:
            if self._response is not None:
                self._response.close()
        except Exception:
            pass


class OpenAIResponsesTransport:
    """Responses API 传输器（请求组装 + SDK 流 + 事件归一）"""

    id = "openai_responses"
    supports_input_capture = True
    supports_streaming = True
    display_name = "Responses API"

    # ---------- 请求发出（ProtocolTransport 契约） ----------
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
        """序列化 → responses.create(stream=True) → 事件流。

        ``api_messages`` 是 chat 形态，本协议用不到：responses 需要
        input_items + instructions，故始终从内部格式 ``messages`` 重新序列化。
        """
        if client is None:
            client = build_openai_client(
                api_key=str(llm_config.get("API_KEY", "") or ""),
                base_url=str(llm_config.get("API_URL", "") or ""),
                timeout=120.0,
            )
        caps = resolve_model_capabilities(llm_config)
        input_items, instructions = messages_to_responses_input(
            messages, bool(caps.get("supports_vision", True)), flags=self._protocol_flags(llm_config)
        )
        kwargs = self.build_request_kwargs(llm_config, input_items, instructions, tools, auth_headers, cap_max_tokens)
        # 等响应头阶段的读超时：worker 注入的 client 默认 read=600s，服务端
        # 不回响应头时 create() 会静默卡到 600s（重试计数停在上一 attempt）。
        # 与 worker 首字空闲阈值（180s）同源，流开始后由看门狗兜底。
        control = current_request()
        if control and "reasoning.summary" in control.unsupported:
            (kwargs.get("reasoning") or {}).pop("summary", None)

        turn = getattr(control, "transport_session", None)
        if turn:
            if getattr(turn, "cache_key", None):
                kwargs.setdefault("prompt_cache_key", turn.cache_key)
            kwargs["input"] = turn.prepare_images(kwargs["input"], control)

        def send():
            if turn:
                response = turn.responses(
                    kwargs, control, (lambda: request_observer(kwargs)) if request_observer is not None else None
                )
                if response is not None:
                    return response
            if control:
                control.claim()
            limit = min(180.0, control.remaining()) if control else 180.0
            kwargs["timeout"] = httpx.Timeout(limit, connect=min(60.0, limit))
            if request_observer is not None:
                request_observer(kwargs)
            if turn and turn.image_mode:
                return client.responses.create(**kwargs, extra_body={"image": {"context_compression": turn.image_mode}})
            return client.responses.create(**kwargs)

        try:
            response = send()
        except Exception as exc:
            # 仅参数明确被拒时降级，超时/鉴权失败不能因错误详情包含 reasoning 而补发。
            lowered = str(exc).lower()
            reasoning = kwargs.get("reasoning") or {}
            rejected = getattr(exc, "status_code", None) in (400, 422) or lowered.startswith("400 ")
            if not (rejected and reasoning.get("summary") and ("summary" in lowered or "reasoning" in lowered)):
                raise
            if control and control.sent >= control.limit:
                raise
            reasoning.pop("summary", None)
            if control:
                control.unsupported.add("reasoning.summary")
            response = send()
        return _EventStream(iter(require_stream_finish(self.to_events(response))), response)

    @staticmethod
    def _protocol_flags(llm_config: Dict[str, Any]) -> Any:
        """adapter 解析出的 ProtocolFlags（reasoning 回传等协议开关）。

        transport 是通用通道，不知道 provider 差异；由 ModelAdapter 单一来源判定
        （DeepSeek 家族置 replay_reasoning_text=True）。未注册/异常时返回 None，
        序列化器按默认 flags（全关）处理，保持旧行为。
        """
        try:


            adapter = model_adapter_registry.ModelAdapterRegistry.get_instance().resolve(llm_config or {})
            if adapter is not None:
                return adapter.protocol_flags(llm_config or {})
        except Exception:
            pass
        return None

    @staticmethod
    def _is_codex_backend(llm_config: Dict[str, Any]) -> bool:
        """是否属于 ChatGPT Codex 订阅后端（chatgpt.com/backend-api/codex）。

        仅该来源要求 store=False 且不支持 reasoning.effort="none"；
        走通用 openai_responses 的 OpenAI 官方/中转端点不受此约束。
        """
        adapter = OpenAIResponsesTransport._protocol_flags(llm_config)
        extra = getattr(adapter, "extra", None) if adapter is not None else None
        if isinstance(extra, dict) and extra.get("codex_backend"):
            return True
        # 兼容 adapter 尚未加载（如注册表未初始化的裸调用路径）：与 CodexOAuthFamilyAdapter.matches 同判据
        if str(llm_config.get("provider_name", "") or "") == "OpenAI Codex (OAuth)":
            return True
        return "chatgpt.com/backend-api/codex" in str(llm_config.get("API_URL", "") or "").lower()

    def prewarm_options(self, config, cap):
        # 不发送会话、工具或用户指令。正式请求的选项不一致时沿用连接并完整发送。
        options = self.build_request_kwargs(config, [], None, None, None, cap)
        options.pop("input")
        options.pop("stream")
        if self._is_codex_backend(config):
            options["instructions"] = "Follow the developer message."
        return options

    def build_request_kwargs(
        self,
        llm_config: Dict[str, Any],
        input_items: List[Dict[str, Any]],
        instructions: Optional[str],
        tools: Optional[List[Dict[str, Any]]],
        auth_headers: Optional[Dict[str, str]],
        cap_max_tokens: Any = None,
    ) -> Dict[str, Any]:
        """llm_config + 序列化产物 → responses.create 参数。"""
        model = str(llm_config.get("模型名称", "") or "")
        kwargs: Dict[str, Any] = {"model": model, "input": input_items, "stream": True}
        codex_backend = self._is_codex_backend(llm_config)
        if codex_backend:
            # ChatGPT Codex 后端硬校验：缺 store=False 返回 400 "Store must be set to false"
            kwargs["store"] = False
        if instructions and _uses_developer_prefix(model, str(llm_config.get("API_URL") or ""), codex_backend):
            # 仅调整本次协议副本，历史、预算和工具调用顺序不变。订阅端保留非空的指令字段。
            developer = {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": instructions}],
            }
            kwargs["input"] = [developer, *input_items]
            if codex_backend:
                kwargs["instructions"] = "Follow the developer message."
        elif instructions:
            kwargs["instructions"] = instructions
        if tools:
            kwargs["tools"] = tools_to_responses(tools)
        reasoning = self._reasoning_kwargs(llm_config)
        if reasoning and codex_backend and reasoning.get("effort") == "none":
            # 实测 gpt-6.x / gpt-6.3-astra 均不支持 effort="none"（400 unsupported_value），
            # 最低支持档为 low；关闭思考时降级为 low 而不是报 400。
            reasoning["effort"] = "low"
        if reasoning:
            kwargs["reasoning"] = reasoning
        max_output = llm_config.get("最大输出")
        # 空串是未填写的存量值，视为未设置（发出会被网关判为非法 max_output_tokens）
        if max_output not in (None, ""):
            kwargs["max_output_tokens"] = cap_max_tokens(model, max_output) if callable(cap_max_tokens) else max_output
        for key in ("prompt_cache_key", "prompt_cache_retention"):
            if llm_config.get(key):
                kwargs[key] = llm_config[key]
        if auth_headers:
            kwargs["extra_headers"] = dict(auth_headers)
        return kwargs

    @staticmethod
    def _reasoning_kwargs(llm_config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """思考模式 → reasoning 参数。

        summary 必须显式给：OpenAI 语义是「不 opt in 就不返回思考摘要」，
        缺这一项时服务端只回 reasoning_tokens 计数（UI 无思考流）。
        """
        thinking = llm_config.get("思考模式")
        if thinking is True:
            caps = resolve_model_capabilities(llm_config)
            effort = normalize_reasoning_effort(
                llm_config.get("思考等级", "medium"), caps.get("reasoning_effort_values")
            )
            return {"effort": effort, "summary": "auto"}
        if thinking is False:
            return {"effort": "none"}
        return None

    # ---------- 响应归一（纯形状转换，零 worker 状态） ----------
    def to_events(self, response: Any) -> Iterator[StreamEvent]:
        """Responses 流事件 → StreamEvent。"""
        call_ids: dict[str, str] = {}
        calls_by_index: dict[int, str] = {}
        done_ids: set[str] = set()
        summaries = _SummaryStream()
        body = _OutputText()
        arguments_by_call: dict[str, str] = {}
        names_by_call: dict[str, str] = {}
        initial_arguments: dict[str, str] = {}

        def resolve_call(item_id, index):
            # 精确 ID 优先。部分兼容端点只返回 output_index，0 也是有效序号。
            return call_ids.get(item_id) or calls_by_index.get(index) or item_id

        def finish_call(item, index=None):
            if _ev_get(item, "type") != "function_call":
                return
            item_id = str(_ev_get(item, "id") or "")
            call_id = str(_ev_get(item, "call_id") or resolve_call(item_id, index))
            if not call_id or call_id in done_ids:
                return
            # 结束条目优先，其次为参数结束事件。首包参数只在没有增量时使用。
            arguments = _ev_get(item, "arguments") or arguments_by_call.get(call_id) or initial_arguments.get(call_id)
            if not arguments:
                return
            done_ids.add(call_id)
            yield StreamEvent(
                type="tool_call_done",
                tool_call_id=call_id,
                name=str(_ev_get(item, "name") or names_by_call.get(call_id, "")),
                arguments=str(arguments),
            )

        for event in response:
            etype = str(_ev_get(event, "type", "") or "")

            if etype in ("response.reasoning_text.delta", "response.reasoning.delta"):
                piece = _ev_get(event, "delta", "") or ""
                if piece:
                    yield StreamEvent(type="reasoning_delta", text=piece)
                continue

            if etype in _SUMMARY_EVENTS:
                item_id = str(_ev_get(event, "item_id") or "")
                output_index = _ev_get(event, "output_index")
                index = _ev_get(event, "summary_index") or 0
                done = etype.endswith(".done")
                source = _ev_get(event, "part") if etype == "response.reasoning_summary_part.done" else event
                text = _ev_get(source, "text" if done else "delta", "")
                yield from summaries.emit(item_id, output_index, index, text, snapshot=done)
                continue

            if etype in (
                "response.output_text.delta",
                "response.output_text.done",
                "response.refusal.delta",
                "response.refusal.done",
                "response.content_part.done",
            ):
                done = etype.endswith(".done")
                if etype == "response.content_part.done":
                    text = body.part_text(_ev_get(event, "part"))
                elif done:
                    text = _ev_get(event, "refusal" if etype == "response.refusal.done" else "text")
                else:
                    text = _ev_get(event, "delta")
                yield from body.emit(
                    str(_ev_get(event, "item_id") or ""),
                    _ev_get(event, "output_index"),
                    _ev_get(event, "content_index") or 0,
                    text,
                    snapshot=done,
                )
                continue

            if etype == "response.output_item.added":
                item = _ev_get(event, "item", None) or {}
                if _ev_get(item, "type") == "message":
                    body.bind(str(_ev_get(item, "id") or ""), _ev_get(event, "output_index"))
                if _ev_get(item, "type") == "function_call":
                    item_id = str(_ev_get(item, "id") or "")
                    call_id = str(_ev_get(item, "call_id") or item_id)
                    name = str(_ev_get(item, "name") or "")
                    index = _ev_get(event, "output_index")
                    if not call_id:
                        continue
                    if item_id:
                        call_ids[item_id] = call_id
                    if isinstance(index, int) and index >= 0:
                        calls_by_index[index] = call_id
                    if initial := _ev_get(item, "arguments"):
                        initial_arguments[call_id] = str(initial)
                    if name:
                        names_by_call[call_id] = name
                        yield StreamEvent(
                            type="tool_call_begin",
                            tool_call_id=call_id,
                            name=name,
                            index=index if isinstance(index, int) else -1,
                        )
                continue

            if etype in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
                item_id = str(_ev_get(event, "item_id") or "")
                call_id = resolve_call(item_id, _ev_get(event, "output_index"))
                if not call_id or call_id in done_ids:
                    continue
                if etype.endswith(".done"):
                    if arguments := _ev_get(event, "arguments"):
                        arguments_by_call[call_id] = str(arguments)
                elif piece := _ev_get(event, "delta"):
                    initial_arguments.pop(call_id, None)
                    yield StreamEvent(type="tool_args_delta", tool_call_id=call_id, text=piece)
                continue

            if etype == "response.output_item.done":
                item = _ev_get(event, "item", None) or {}
                yield from summaries.complete(item, _ev_get(event, "output_index"))
                yield from body.complete(item, _ev_get(event, "output_index"))
                yield from finish_call(item, _ev_get(event, "output_index"))
                continue

            if etype in ("response.completed", "response.incomplete", "response.cancelled"):
                resp = _ev_get(event, "response", None) or {}
                for output_index, item in enumerate(_ev_get(resp, "output") or ()):
                    yield from summaries.complete(item, output_index)
                    yield from body.complete(item, output_index)
                    yield from finish_call(item, output_index)
                # 部分服务在最终 output 中不再重复工具条目。
                for call_id in names_by_call:
                    yield from finish_call({"type": "function_call", "call_id": call_id})
                if turn := getattr(current_request(), "transport_session", None):
                    turn.observe_image_mode(_ev_get(_ev_get(resp, "image"), "context_compression"))
                usage = _usage_dict(_ev_get(resp, "usage", None))
                if usage:
                    yield StreamEvent(type="usage", usage=usage)
                reason = "stop"
                if etype == "response.cancelled":
                    reason = "cancelled"
                elif etype == "response.incomplete":
                    detail = _ev_get(_ev_get(resp, "incomplete_details"), "reason")
                    reason = "content_filter" if detail == "content_filter" else "length"
                yield StreamEvent(type="finish", finish_reason=reason)
                continue

            if etype in ("response.failed", "error"):
                err = _ev_get(event, "error", None)
                if err is None:
                    err = _ev_get(_ev_get(event, "response", None) or {}, "error", None) or event
                if isinstance(err, dict):
                    message = err.get("message", "")
                    code = err.get("code", "")
                else:
                    message = _ev_get(err, "message", "") or str(err or "")
                    code = _ev_get(err, "code", "") or ""
                raise StreamInterruptedError(
                    f"模型响应失败: {message} ({code})",
                    retryable=_is_transient_stream_error(code, message),
                )

    # ---------- 错误映射（与 chat/completions 同口径） ----------
    def classify_error(self, error_str: str) -> Optional[str]:
        lowered = (error_str or "").lower()
        if "2013" in lowered or "tool call result does not follow tool call" in lowered:
            return "tool_order"
        if "missing required arguments" in lowered or "missing a required argument" in lowered:
            return "missing_args"
        return None


def register(registry):
    """插件注册入口（transports 组件，runtime_component_loader 扫描调用）"""
    registry["model.transport.register"](OpenAIResponsesTransport())
