"""带工具的单次模型调用。协议、鉴权、连接复用、流读取重试归模型服务。"""

import base64
import json
from contextlib import ExitStack
from dataclasses import replace
from typing import Any
from uuid import uuid4

import httpx
from loguru import logger

from ..contracts.message_serializer import SerializeContext
from ..contracts.model_adapter import ProtocolFlags
from ..contracts.request_control import MAX_SENDS, RequestControl, network_cause, proxy_fingerprint
from ..core.modelmeta.model_capabilities import resolve_model_capabilities
from ..core.modelmeta.provider_profile import resolve_extra_headers
from ..dependencies import extensions_components, http_client, model_http, pipeline_api
from ..registries.model_adapter_registry import ModelAdapterRegistry
from ..registries.serializer_registry import SerializerRegistry
from ..registries.transport_registry import TransportRegistry
from . import error_handler, protocol_dispatch
from .model_exchange import cap_output_tokens


def protocol_flags(config, *, required=True):
    registry = ModelAdapterRegistry.get_instance()
    adapter = registry.resolve(config)
    if adapter is None and not registry.adapters():
        extensions_components.persistent_loader("model_adapters").scan_roots()
        adapter = registry.resolve(config)
    if adapter is not None:
        return adapter.protocol_flags(config)
    if required:
        raise RuntimeError("未注册任何 ModelAdapter 插件，请确认 system-model-adapters 已启用")
    return ProtocolFlags()


def serialize(config, messages, *, vision=True, flags=None):
    flags = flags or protocol_flags(config)
    ctx = SerializeContext(supports_vision=vision, flags=replace(flags, use_responses_api=False))
    return SerializerRegistry.get_instance().resolve(flags.serializer_id).serialize(messages, ctx)


def _transport(config, flags):
    target = protocol_dispatch.resolve_transport_target(config, flags)
    if target is not None and not isinstance(target, str):
        return target
    transport = TransportRegistry.get_instance().resolve(target)
    if transport is None or (target and transport.id != target):
        raise ValueError("所选模型的传输插件未加载")
    return transport


def _headers(config, session_id):
    headers = {}
    if config.get("认证方式") == "bce":
        key = config.get("API_KEY") or ""
        headers["Authorization"] = "Basic " + base64.b64encode(f"{key}:{key}".encode()).decode()
    headers.update(resolve_extra_headers(config, session_id) or {})
    return headers


def _client(config, transport, timeout):
    if getattr(transport, "native_http_client", False) is True:
        return model_http.build_model_http_client()
    return http_client.build_openai_client(
        api_key=str(config.get("API_KEY") or "").strip(), base_url=config.get("API_URL") or None, timeout=timeout
    )


def stream(config, messages, tools, session_id, token):
    """独立会话的增量输出。已投递的文本不可通过重新发送请求重复生成。"""
    flags = protocol_flags(config, required=False)
    transport = _transport(config, flags)
    projected = pipeline_api.ContextPipeline().project_for_send(messages, config).messages
    api = None
    if transport.id != "openai_responses":
        vision = bool(resolve_model_capabilities(config).get("supports_vision", True))
        api = serialize(config, projected, vision=vision, flags=flags).messages
    token.check()
    with ExitStack() as stack:
        client = token.track(stack, _client(config, transport, 120))
        response = transport.create_stream(
            llm_config=config,
            messages=projected,
            tools=tools or None,
            auth_headers=_headers(config, session_id) or None,
            api_messages=api,
            client=client,
        )
        token.track(stack, response)
        for event in response:
            token.check()
            yield event


class ToolRequest:
    """每个委派任务持有一个通道。重连、凭据或路由改变时丢弃旧连接。"""

    def __init__(self):
        self._client = self._key = None

    def close(self):
        client, self._client, self._key = self._client, None, None
        if client is not None:
            try:
                client.close()
            except Exception:
                logger.warning("关闭模型连接失败")

    def bind(self, config, session_id, cancelled):
        if "cloudcode-pa.googleapis.com" in str(config.get("API_URL") or ""):
            raise RuntimeError("子代理暂不支持 Gemini OAuth（Code Assist）协议")
        self.config = config
        self.cancelled = cancelled
        self.transport = _transport(config, protocol_flags(config))
        self.headers = _headers(config, session_id)
        return self

    def _connect(self, reconnect=False):
        key = (self.transport, self.config.get("API_URL"), self.config.get("API_KEY"), proxy_fingerprint())
        if reconnect or self._key != key:
            self.close()
        if self._client is None:
            self._client = _client(self.config, self.transport, httpx.Timeout(600.0, connect=60.0))
            self._key = key
        return self._client

    def _cap(self, model, value):
        return cap_output_tokens(model, value, self.config)

    def summarize(self, request):
        from .request import collect_summary

        return collect_summary(
            request,
            self.config,
            self.transport,
            self.cancelled,
            raise_on_failure=True,
            auth_headers=self.headers or None,
            client=self._connect(),
            cap_max_tokens=self._cap,
        )

    def consume(self, messages, tools, aggregate, on_retry, on_start):
        def receive():
            on_start()
            events = self.transport.create_stream(
                self.config,
                messages,
                tools=tools,
                auth_headers=self.headers or None,
                api_messages=messages,
                client=self._connect(control.reconnecting),
                cap_max_tokens=self._cap,
            )
            try:
                return aggregate(events)
            finally:
                if callable(close := getattr(events, "close", None)):
                    try:
                        close()
                    except Exception:
                        logger.warning("关闭模型流失败")

        def retry(err, attempt, limit, wait_time):
            control.reconnecting = isinstance(network_cause(err), (httpx.TransportError, ConnectionError))
            remaining = control.remaining_retries(err, limit - attempt)
            on_retry(err, attempt, attempt - 1 + remaining, wait_time)

        with RequestControl(self.cancelled).activate() as control:
            return error_handler.create_api_call_with_retry(
                self._client,
                receive,
                max_retries=MAX_SENDS,
                retry_delay=5.0,
                cancel_check=control.cancelled,
                on_retry=retry,
            )


class Calls:
    """兼容仅首块携带 ID、后续只带 index 和一次性交付完整参数的传输器。"""

    def __init__(self):
        self._rows: dict[str, dict[str, Any]] = {}
        self.indices = {}
        self._pieces = {}

    @property
    def rows(self):
        # 只在消费调用时合并分片。读取中间状态后仍可继续追加或由完整参数覆盖。
        for key, parts in self._pieces.items():
            self._rows[key]["function"]["arguments"] = "".join(parts)
        self._pieces.clear()
        return self._rows

    def add(self, event):
        key = event.tool_call_id or self.indices.get(event.index)
        if not key:
            key = uuid4().hex
        self.indices[event.index] = key
        row = self._rows.get(key)
        if row is None:
            self._rows[key] = dict(id=key, type="function", function=dict(name="", arguments=""))
            row = self._rows[key]
        if event.name:
            row["function"]["name"] = event.name
        if event.thought_signature:
            row["thought_signature"] = event.thought_signature
        if event.type == "tool_args_delta":
            parts = self._pieces.get(key)
            if parts is None:
                parts = self._pieces[key] = [row["function"]["arguments"]]
            parts.append(event.text)
        elif event.type == "tool_call_done" and event.arguments:
            self._pieces.pop(key, None)
            row["function"]["arguments"] = event.arguments


class ToolStream:
    """为独立会话还原运行时标准消息中缺少的供应商签名。"""

    def __init__(self):
        self._signatures = {}

    @classmethod
    def for_session(cls):
        # 独立会话会固定注册表版本，必须在进入回合前完成首次加载，避免整轮看到空表。
        for component in ("model_adapters", "transports", "serializers"):
            extensions_components.warmup_component(component, wait_done=True)
        return cls()

    def complete(self, messages, open_stream, on_text, on_reasoning):
        if self._signatures:
            for message in messages:
                for call in message.get("tool_calls") or ():
                    if signature := self._signatures.get(call["id"]):
                        call["thought_signature"] = signature
        return _collect(open_stream(messages), on_text, on_reasoning, self._signatures)


def _collect(events, on_text, on_reasoning, signatures):
    calls = Calls()
    content, reasoning = [], []
    usage = {}
    for event in events:
        if event.type == "content_delta":
            content.append(event.text)
            on_text(event.text)
        elif event.type == "reasoning_delta":
            reasoning.append(event.text)
            on_reasoning(event.text)
        elif event.type == "usage":
            usage = event.usage or {}
        elif event.type.startswith("tool_"):
            calls.add(event)
        elif event.type == "finish" and event.finish_reason in ("length", "content_filter", "incomplete"):
            raise ValueError("回复被服务商截断或过滤")
    parsed = []
    for row in calls.rows.values():
        fn = row["function"]
        args = fn["arguments"] or {}
        if isinstance(args, str):
            args = json.loads(args)
        if not isinstance(args, dict):
            raise ValueError("工具参数必须为对象")
        parsed.append(dict(id=row["id"], name=fn["name"], arguments=args))
        if signature := row.get("thought_signature"):
            signatures[row["id"]] = signature
    return dict(text="".join(content), reasoning="".join(reasoning), usage=usage, calls=parsed)
