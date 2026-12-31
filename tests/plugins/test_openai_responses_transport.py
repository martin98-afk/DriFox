# -*- coding: utf-8 -*-
"""openai_responses transport 单测：Responses 流事件 → StreamEvent 形状转换。

插件目录非包，按路径 importlib 加载（对齐运行时真实加载方式）。
覆盖：
1. 思考摘要 / 正文增量
2. 工具调用三段（begin 用 call_id、args 增量只带 item_id、done 带完整 arguments）
3. usage 归一为 chat 口径 + finish
4. failed 事件抛 StreamInterruptedError
5. 请求参数：reasoning.summary 必带、tools 扁平化、max_output_tokens 钳制
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.model_backend.contracts.stream_sink import StreamInterruptedError

_PLUGIN = Path(__file__).resolve().parent.parent.parent / "plugins" / "system-transports"
_MODULE_PATH = _PLUGIN / "transports" / "openai_responses.py"


def _load():
    spec = importlib.util.spec_from_file_location("openai_responses_transport_test", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod():
    return _load()


@pytest.fixture(scope="module")
def transport(mod):
    return mod.OpenAIResponsesTransport()


def _ev(etype, **fields):
    return SimpleNamespace(type=etype, **fields)


def _item(item_type="function_call", item_id="fc_1", call_id="call_1", name="read", arguments=""):
    return SimpleNamespace(type=item_type, id=item_id, call_id=call_id, name=name, arguments=arguments)


def _types(events):
    return [e.type for e in events]


def test_reasoning_and_text_deltas(transport):
    events = list(
        transport.to_events(
            [
                _ev("response.reasoning_summary_text.delta", delta="**Plan**\n\n先看代码。"),
                _ev("response.output_text.delta", delta="结论。"),
            ]
        )
    )
    assert _types(events) == ["reasoning_delta", "content_delta"]
    assert events[0].text == "**Plan**\n\n先看代码。"
    assert events[1].text == "结论。"


def test_tool_call_three_stage(transport):
    """begin 用 call_id、参数增量按 item_id 映射回 call_id、done 带完整参数"""
    events = list(
        transport.to_events(
            [
                _ev("response.output_item.added", item=_item(), output_index=0),
                _ev("response.function_call_arguments.delta", item_id="fc_1", delta='{"path":'),
                _ev("response.function_call_arguments.delta", item_id="fc_1", delta='"a.py"}'),
                _ev("response.output_item.done", item=_item(arguments='{"path":"a.py"}')),
            ]
        )
    )
    assert _types(events) == ["tool_call_begin", "tool_args_delta", "tool_args_delta", "tool_call_done"]
    assert events[0].tool_call_id == "call_1"
    assert events[0].name == "read"
    assert events[1].tool_call_id == "call_1"
    assert events[3].arguments == '{"path":"a.py"}'


def test_completed_usage_and_finish(transport):
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, total_tokens=120)
    events = list(
        transport.to_events([_ev("response.completed", response=SimpleNamespace(usage=usage))])
    )
    assert _types(events) == ["usage", "finish"]
    assert events[0].usage == {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
    assert events[1].finish_reason == "stop"


def test_incomplete_maps_to_length(transport):
    events = list(
        transport.to_events(
            [_ev("response.incomplete", response=SimpleNamespace(usage=None))]
        )
    )
    assert _types(events) == ["finish"]
    assert events[0].finish_reason == "length"


def test_missing_error_code_does_not_add_empty_parentheses(transport):
    event = _ev("error", error={"message": "Unsupported parameter: image"})
    with pytest.raises(StreamInterruptedError) as exc_info:
        list(transport.to_events([event]))
    assert str(exc_info.value) == "模型响应失败: Unsupported parameter: image"
    assert exc_info.value.retryable is False


def test_failed_event_raises(transport):
    with pytest.raises(StreamInterruptedError) as exc_info:
        list(
            transport.to_events(
                [
                    _ev(
                        "response.failed",
                        response=SimpleNamespace(error={"message": "boom", "code": "server_error"}),
                    )
                ]
            )
        )
    assert exc_info.value.retryable is True

def test_failed_event_upstream_error_is_retryable(transport):
    """网关流内 upstream_error（HTTP 200）→ 瞬态，标记可重试"""
    with pytest.raises(StreamInterruptedError) as exc_info:
        list(
            transport.to_events(
                [
                    _ev(
                        "error",
                        error={
                            "message": "The service is temporarily unavailable. Please retry later.",
                            "code": "upstream_error",
                        },
                    )
                ]
            )
        )
    assert exc_info.value.retryable is True

def test_failed_event_deterministic_error_not_retryable(transport):
    """确定性失败（如 invalid_prompt）→ 不重试"""
    with pytest.raises(StreamInterruptedError) as exc_info:
        list(
            transport.to_events(
                [
                    _ev(
                        "response.failed",
                        response=SimpleNamespace(error={"message": "bad prompt", "code": "invalid_prompt"}),
                    )
                ]
            )
        )
    assert exc_info.value.retryable is False


def test_dict_events_supported(mod, transport):
    """部分网关给 dict 事件而非 pydantic 对象"""
    events = list(transport.to_events([{"type": "response.output_text.delta", "delta": "hi"}]))
    assert _types(events) == ["content_delta"]


# ---------- 请求参数 ----------
def _cfg(**overrides):
    base = {"模型名称": "gpt-6-luna", "API_URL": "http://fake", "API_KEY": ""}
    base.update(overrides)
    return base


def test_request_kwargs_include_reasoning_summary(transport):
    kwargs = transport.build_request_kwargs(
        _cfg(思考模式=True, 思考等级="low"), [{"type": "message"}], None, None, None
    )
    assert kwargs["reasoning"]["summary"] == "auto"
    assert kwargs["reasoning"]["effort"] == "low"
    assert kwargs["stream"] is True


def test_request_kwargs_thinking_off(transport):
    kwargs = transport.build_request_kwargs(_cfg(思考模式=False), [{"type": "message"}], None, None, None)
    assert kwargs["reasoning"] == {"effort": "none"}


def test_request_kwargs_flattens_tools(transport):
    tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
    kwargs = transport.build_request_kwargs(_cfg(), [{"type": "message"}], "sys", tools, None)
    assert kwargs["instructions"] == "sys"
    assert kwargs["tools"] == [
        {"type": "function", "name": "read", "description": "", "parameters": {"type": "object"}}
    ]


def test_request_kwargs_clamps_max_output(transport):
    kwargs = transport.build_request_kwargs(
        _cfg(最大输出=999999), [{"type": "message"}], None, None, None, cap_max_tokens=lambda m, v: 32000
    )
    assert kwargs["max_output_tokens"] == 32000


def test_request_kwargs_empty_max_output_not_sent(transport):
    """空串「最大输出」不得进请求体（网关要求整数，收到 "" 报 422）。"""
    kwargs = transport.build_request_kwargs(_cfg(最大输出=""), [{"type": "message"}], None, None, None)
    assert "max_output_tokens" not in kwargs


def test_summary_dropped_when_gateway_rejects(transport):
    """网关拒绝 summary → 去掉该参数重发一次（第二次请求不带 summary）"""
    calls = []

    class _FakeResponses:
        def create(self, **kwargs):
            calls.append(dict(kwargs))

            class _Err(Exception):
                pass

            if "summary" in (kwargs.get("reasoning") or {}):
                raise _Err("400 unknown parameter reasoning.summary")
            return [{"type": "response.completed", "response": {"status": "completed"}}]

    client = SimpleNamespace(responses=_FakeResponses())
    stream = transport.create_stream(
        _cfg(思考模式=True, 思考等级="low"), [{"type": "message"}], client=client
    )
    list(stream)
    assert len(calls) == 2
    assert "summary" not in calls[1]["reasoning"]
    assert calls[1]["reasoning"]["effort"] == "low"

def test_create_stream_headers_timeout(transport):
    """等响应头阶段带 180s 读超时，避免 worker 卡到 client 默认 600s"""
    calls = []

    class _FakeResponses:
        def create(self, **kwargs):
            calls.append(dict(kwargs))
            return []

    client = SimpleNamespace(responses=_FakeResponses())
    transport.create_stream(_cfg(), [{"type": "message"}], client=client)
    assert calls[0]["timeout"].read == 180.0
    assert calls[0]["timeout"].connect == 60.0


@pytest.mark.parametrize(
    "extra, expected",
    [
        ({"input_tokens_details": SimpleNamespace(cached_tokens=3072)}, 3072),
        ({"input_tokens_details": {"cached_tokens": 0}, "prompt_cache_hit_tokens": 3072}, 0),
        ({"input_tokens_details": {"cached_tokens": None}, "prompt_cache_hit_tokens": "3072"}, 3072),
        ({"input_tokens_details": {}}, None),
    ],
)
def test_responses_cache_usage_is_already_in_input(transport, extra, expected):
    from plugins.model_backend.inference.cache_tracker import CacheHitRateTracker

    usage = SimpleNamespace(input_tokens=4096, output_tokens=20, **extra)
    event = next(iter(transport.to_events([_ev("response.completed", response=SimpleNamespace(usage=usage))])))
    stats = CacheHitRateTracker().record_usage_dict(event.usage)
    assert stats.total_input_tokens == 4096
    assert stats.cache_reported == (expected is not None)
    assert stats.cache_read_tokens == (expected or 0)


@pytest.mark.parametrize(
    ("model", "url", "prefix"),
    [
        ("gpt-6.2-sol", "https://chatgpt.com/backend-api/codex", True),
        ("gpt-6.3-astra", "https://api.openai.com/v1", True),
        ("gpt-6.10", "https://api.openai.com/v1", True),
        ("gpt-6.1-sol", "https://chatgpt.com/backend-api/codex", False),
        ("gpt-5.5", "https://api.openai.com/v1", False),
        ("gpt-6.2-sol", "https://api.openai.com.example.com/v1", False),
        ("other-gpt-6.2", "https://api.openai.com/v1", False),
    ],
)
def test_responses_instruction_prefix(transport, model, url, prefix):
    config = _cfg(模型名称=model, API_URL=url)
    items = [{"role": "user", "content": "question"}]
    sys = "stable rules\n\n工具调用规则"
    kwargs = transport.build_request_kwargs(config, items, sys, None, None)
    if prefix:
        assert kwargs["input"][0] == {
            "type": "message",
            "role": "developer",
            "content": [{"type": "input_text", "text": sys}],
        }
        assert kwargs["input"][1:] == items
        assert sys not in (kwargs.get("instructions") or "")
        if "chatgpt.com" in url:
            assert kwargs["instructions"] == "Follow the developer message."
        else:
            assert "instructions" not in kwargs
    else:
        assert kwargs["input"] == items
        assert kwargs["instructions"] == sys
    assert items == [{"role": "user", "content": "question"}]
    assert transport.build_request_kwargs(config, items, None, None, None)["input"] == items


def test_codex_tool_round_preserves_prefix_and_observed_body(transport):
    from plugins.model_backend.inference.prompt_prefix import snapshot

    config = _cfg(模型名称="gpt-6.2-sol", API_URL="https://chatgpt.com/backend-api/codex")
    messages = [{"role": "system", "content": "规则"}, {"role": "user", "content": "question"}]
    observed, sent = [], []
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: sent.append(kw) or []))
    tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]

    def send():
        transport.create_stream(config, messages, tools, client=client, request_observer=observed.append)
        return snapshot("openai_responses", config, observed[-1])

    first = send()
    messages.extend(
        [
            {"role": "assistant", "tool_calls": [{"id": "c", "function": {"name": "read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c", "content": "ok"},
        ]
    )
    second = send()
    assert sent == observed and sent[0]["store"] is False
    assert sent[0]["input"][0]["role"] == "developer"
    assert sent[1]["input"][:2] == sent[0]["input"]
    assert [item["type"] for item in sent[1]["input"][2:]] == ["function_call", "function_call_output"]
    assert first.history == second.history[:1] and first.system == second.system and first.tools == second.tools
    messages[0]["content"] = "新规则"
    assert send().system != first.system


def test_summary_boundaries_stream_without_duplicates(transport):
    def delta(item, index, text):
        return _ev("response.reasoning_summary_text.delta", item_id=item, summary_index=index, delta=text)

    parts = [{"type": "summary_text", "text": title} for title in ("**Plan**", "**Check**")]
    item = {"type": "reasoning", "id": "rs", "summary": parts}
    events = list(
        transport.to_events(
            [
                delta("rs", 0, "**Pl"),
                delta("rs", 0, "an**"),
                _ev("response.reasoning_summary_text.done", item_id="rs", summary_index=0, text="**Plan**"),
                _ev("response.reasoning_summary_part.done", item_id="rs", summary_index=0, part=parts[0]),
                delta("rs", 1, "**Check**"),
                _ev("response.output_item.done", item=item),
                delta("rs2", 0, "**下一步**"),
                _ev("response.completed", response={"output": [item]}),
            ]
        )
    )
    assert "".join(e.text for e in events if e.type == "reasoning_delta") == "**Plan**\n\n**Check**\n\n**下一步**"
    assert events[-1].type == "finish"


def test_summary_done_only_and_partial_deltas(transport):
    parts = [{"type": "summary_text", "text": t} for t in ("第一段", "第二段", "第三段", "第四段")]
    item = {"type": "reasoning", "id": "rs", "summary": parts, "encrypted_content": "private"}
    events = list(
        transport.to_events(
            [
                {"type": "response.reasoning_summary_text.delta", "item_id": "rs", "summary_index": 0, "delta": "第一"},
                {"type": "response.reasoning_summary_text.done", "item_id": "rs", "summary_index": 0, "text": "第一段"},
                {"type": "response.reasoning_summary_part.done", "item_id": "rs", "summary_index": 1, "part": parts[1]},
                {"type": "response.output_item.done", "item": {**item, "summary": parts[:3]}},
                {"type": "response.completed", "response": {"output": [item]}},
            ]
        )
    )
    assert "".join(e.text for e in events if e.type == "reasoning_delta") == "第一段\n\n第二段\n\n第三段\n\n第四段"


def test_unindexed_deltas_do_not_repeat_on_done(transport):
    events = list(
        transport.to_events(
            [
                _ev("response.reasoning_summary_text.delta", delta="**A"),
                _ev("response.reasoning_summary_text.delta", delta="**"),
                _ev(
                    "response.output_item.done", item={"type": "reasoning", "id": "rs", "summary": [{"text": "**A**"}]}
                ),
            ]
        )
    )
    assert "".join(e.text for e in events) == "**A**"


@pytest.mark.parametrize("delta_fields", [{"output_index": 0}, {"item_id": "rs0"}, {}])
def test_summary_recovers_missing_identifiers_once(transport, delta_fields):
    def item(name, title):
        return {"type": "reasoning", "id": name, "summary": [{"text": title}]}

    first, second = item("rs0", "**A**"), item("rs1", "**B**")
    events = list(
        transport.to_events(
            [
                _ev("response.reasoning_summary_text.delta", delta="**A", **delta_fields),
                _ev("response.reasoning_summary_text.done", item_id="rs0", output_index=0, text="**A**"),
                _ev("response.output_item.done", item=first, output_index=0),
                _ev("response.output_item.done", item=second, output_index=1),
                _ev("response.completed", response={"output": [first, second]}),
            ]
        )
    )
    assert "".join(e.text for e in events) == "**A**\n\n**B**"


@pytest.mark.parametrize("ending", ["arguments", "output", "both"])
def test_final_arguments_without_item_done(transport, ending):
    item = _item(arguments='{"path":"sample"}')
    events = [_ev("response.output_item.added", item=_item(), output_index=0)]
    if ending != "output":
        events.append(_ev("response.function_call_arguments.done", item_id=item.id, arguments=item.arguments))
    if ending == "both":
        events.append(_ev("response.output_item.done", item=item))
    events.append(_ev("response.completed", response={"output": [item] if ending != "arguments" else []}))
    done = [event for event in transport.to_events(events) if event.type == "tool_call_done"]
    assert [(event.tool_call_id, event.name, event.arguments) for event in done] == [
        (item.call_id, item.name, item.arguments)
    ]
