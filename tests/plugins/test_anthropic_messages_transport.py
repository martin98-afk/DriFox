# -*- coding: utf-8 -*-
"""anthropic_messages transport 单测：build_request 思考参数分代形状。

回归背景（2026-11-16）：claude-sonnet-5-5 开思考发 thinking.type=enabled 被
服务端 400（"Use thinking.type.adaptive and output_config.effort"）。
协议事实（platform.claude.com thinking-troubleshooting）：
- Claude 4.5 及以下：仅 enabled+budget_tokens，adaptive 反而 400
- Claude 4.6：两种都收（enabled 已弃用，优先 adaptive）
- Claude 4.7+ / 5.x：仅 adaptive，enabled 400；effort 走 output_config.effort

插件目录非包，按路径 importlib 加载（对齐运行时真实加载方式）。
"""

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

_PLUGIN = Path(__file__).resolve().parent.parent.parent / "plugins" / "system-transports"
_MODULE_PATH = _PLUGIN / "transports" / "anthropic_messages.py"


def _load():
    spec = importlib.util.spec_from_file_location("anthropic_messages_transport_test", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod():
    return _load()


@pytest.fixture(scope="module")
def transport(mod):
    return mod.AnthropicMessagesTransport()


def _cfg(model, **extra):
    cfg = {"模型名称": model, "思考模式": True}
    cfg.update(extra)
    return cfg


@pytest.fixture(autouse=True)
def _isolate_caps(monkeypatch, mod):
    """单测不依赖 models.dev 缓存/插件注册表：caps 默认空，按需覆写。"""
    monkeypatch.setattr(mod, "resolve_model_capabilities", lambda cfg: {}, raising=False)


# ---------- 1. 新模型（4.7+/5.x）：adaptive + output_config.effort ----------


def test_claude_5_5_uses_adaptive_with_effort(transport):
    body = transport.build_request(_cfg("claude-sonnet-5-5", **{"思考等级": "high"}))
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "high"}


def test_adaptive_omits_effort_when_unset(transport):
    body = transport.build_request(_cfg("claude-sonnet-5-5"))
    assert body["thinking"] == {"type": "adaptive"}
    assert "output_config" not in body


def test_adaptive_ignores_budget_and_keeps_max_tokens(transport):
    body = transport.build_request(
        _cfg("claude-opus-5-5", **{"思考预算": 8192, "最大输出": 4096})
    )
    assert body["thinking"] == {"type": "adaptive"}
    assert body["max_tokens"] == 4096  # adaptive 无预算概念，不抬 max_tokens


def test_claude_4_6_uses_adaptive(transport):
    body = transport.build_request(_cfg("claude-sonnet-4-6"))
    assert body["thinking"] == {"type": "adaptive"}


def test_claude_major_only_5_uses_adaptive(transport):
    body = transport.build_request(_cfg("claude-opus-5"))
    assert body["thinking"] == {"type": "adaptive"}


def test_adaptive_drops_temperature(transport):
    body = transport.build_request(_cfg("claude-sonnet-5-5", **{"温度": 0.7}))
    assert "temperature" not in body


def test_effort_normalized_by_caps_values(transport, mod, monkeypatch):
    monkeypatch.setattr(
        mod,
        "resolve_model_capabilities",
        lambda cfg: {"thinking_enable_value": "adaptive", "reasoning_effort_values": ["low", "medium", "high"]},
    )
    body = transport.build_request(_cfg("claude-sonnet-5-5", **{"思考等级": "max"}))
    assert body["output_config"] == {"effort": "medium"}  # 非法档位回退三档中间值


def test_effort_invalid_without_caps_falls_back(transport):
    body = transport.build_request(_cfg("claude-sonnet-5-5", **{"思考等级": "minimal"}))
    assert body["output_config"] == {"effort": "high"}  # 协议全集的中间值


# ---------- 2. 老模型（4.5 及以下）：enabled + budget_tokens 不变 ----------


def test_claude_4_5_keeps_enabled_budget(transport):
    body = transport.build_request(_cfg("claude-opus-4-5-20251101", **{"思考预算": 4096}))
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 4096}
    assert "output_config" not in body


def test_claude_dot_version_4_5_keeps_enabled(transport):
    body = transport.build_request(_cfg("claude-haiku-4.5"))
    assert body["thinking"]["type"] == "enabled"


def test_claude_4_0_date_suffix_not_parsed_as_minor(transport):
    # 日期后缀 20250514 不得被当成 minor=20 → 4.0 仍走 enabled
    body = transport.build_request(_cfg("claude-opus-4-20250514"))
    assert body["thinking"]["type"] == "enabled"


def test_claude_legacy_3_5_keeps_enabled(transport):
    body = transport.build_request(_cfg("claude-3-5-sonnet-20241022"))
    assert body["thinking"]["type"] == "enabled"


def test_enabled_bumps_max_tokens_above_budget(transport):
    body = transport.build_request(
        _cfg("claude-sonnet-4-5-20250929", **{"思考预算": 8192, "最大输出": 4096})
    )
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 8192}
    assert body["max_tokens"] > 8192


# ---------- 3. caps 显式声明优先于版本启发式 ----------


def test_caps_enable_value_overrides_version(transport, mod, monkeypatch):
    monkeypatch.setattr(
        mod, "resolve_model_capabilities", lambda cfg: {"thinking_enable_value": "enabled"}
    )
    body = transport.build_request(_cfg("claude-sonnet-5-5"))
    assert body["thinking"]["type"] == "enabled"


def test_caps_adaptive_for_unknown_alias(transport, mod, monkeypatch):
    monkeypatch.setattr(
        mod, "resolve_model_capabilities", lambda cfg: {"thinking_enable_value": "adaptive"}
    )
    body = transport.build_request(_cfg("my-relay-claude-alias", **{"思考等级": "low"}))
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "low"}


def test_unknown_model_defaults_enabled(transport):
    body = transport.build_request(_cfg("some-relay-alias"))
    assert body["thinking"]["type"] == "enabled"


# ---------- 4. 关闭思考：行为不变（不发 thinking 字段） ----------


def test_thinking_off_sends_nothing(transport):
    body = transport.build_request({"模型名称": "claude-sonnet-5-5", "思考模式": False})
    assert "thinking" not in body
    assert "output_config" not in body
# ---------- 5. 采样参数分代：4.7+ 弃用（非默认值即 400），4.6 及以下照常透传 ----------

def test_claude_4_7_drops_sampling_params(transport):
    cfg = {'模型名称': 'claude-opus-4-7', '思考模式': False,
           '温度': 0.7, 'top_p': 0.9, 'top_k': 40}
    body = transport.build_request(cfg)
    assert 'temperature' not in body
    assert 'top_p' not in body
    assert 'top_k' not in body

def test_claude_5_x_drops_sampling_params_with_thinking(transport):
    cfg = {'模型名称': 'claude-sonnet-5', '思考模式': True, '温度': 0.7, 'top_p': 0.9}
    body = transport.build_request(cfg)
    assert 'temperature' not in body
    assert 'top_p' not in body

def test_claude_4_6_still_passes_sampling_params(transport):
    cfg = {'模型名称': 'claude-sonnet-4-6', '思考模式': False,
           '温度': 0.7, 'top_p': 0.9, 'top_k': 40}
    body = transport.build_request(cfg)
    assert body['temperature'] == 0.7
    assert body['top_p'] == 0.9
    assert body['top_k'] == 40

def test_claude_4_0_date_suffix_keeps_sampling_params(transport):
    # 日期后缀不构成 minor=20：4.0 不在弃用代内
    cfg = {'模型名称': 'claude-opus-4-20250514', '思考模式': False, 'top_p': 0.9}
    body = transport.build_request(cfg)
    assert body['top_p'] == 0.9

def test_claude_legacy_3_5_keeps_sampling_params(transport):
    cfg = {'模型名称': 'claude-3-5-sonnet-20241022', '思考模式': False, 'top_p': 0.9}
    body = transport.build_request(cfg)
    assert body['top_p'] == 0.9

# ---------- 6. 提示缓存断点（Anthropic 前缀缓存 opt-in，不发断点命中恒 0） ----------

def _FakeResp(status_code=200, text=""):
    return httpx.Response(status_code, text=text)


def _capture_post(monkeypatch, responses):
    """检查 httpx 实际交到传输层的请求头、分块与重发内容。"""
    calls = []
    seq = iter(responses)

    def send(_transport, request):
        chunks = list(request.stream)
        raw = b"".join(chunks)
        assert request.headers["Content-Length"] == str(len(raw))
        assert "Transfer-Encoding" not in request.headers
        timeouts = request.extensions["timeout"]
        calls.append({
            "url": str(request.url),
            "json": json.loads(raw),
            "raw": raw,
            "chunks": chunks,
            "headers": request.headers,
            "timeout": (timeouts["write"], timeouts["read"]),
        })
        result = next(seq)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr("time.sleep", lambda _: None)
    return calls


_CACHE_CFG = {
    "模型名称": "claude-sonnet-5-5",
    "API_URL": "https://api.anthropic.com",
    "API_KEY": "sk-test",
    "思考模式": False,
}
_CACHE_MESSAGES = [
    {"role": "system", "content": "系统提示"},
    {"role": "user", "content": "你好"},
]
_CACHE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "读文件",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]


def test_create_stream_marks_tools_system_and_last_message(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [_FakeResp()])
    transport.create_stream(_CACHE_CFG, _CACHE_MESSAGES, tools=_CACHE_TOOLS)
    body = calls[0]["json"]
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert body["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert body["system"] == [{"type": "text", "text": "系统提示", "cache_control": {"type": "ephemeral"}}]


def test_relay_keeps_string_system_with_tools(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [_FakeResp()])
    cfg = {**_CACHE_CFG, "API_URL": "https://api.anthropic.com.example.org"}
    transport.create_stream(cfg, _CACHE_MESSAGES, tools=_CACHE_TOOLS).close()
    assert calls[0]["json"]["system"] == "系统提示"


def test_steering_removal_reuses_the_user_prefix(transport, monkeypatch):
    from importlib import import_module

    from plugins.conversation_engine.contracts.message_serializer import SerializeContext
    from plugins.conversation_engine.contracts.model_adapter import ProtocolFlags
    from plugins.conversation_engine.session_events import context_messages

    serializer = import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer()
    ctx = SerializeContext(flags=ProtocolFlags())
    notes = context_messages("capability-discovery", "本轮提示", {"name": "read"})
    first = [*_CACHE_MESSAGES, *[{**note, "_turn_steering": True} for note in notes]]
    second = [*_CACHE_MESSAGES, {"role": "assistant", "content": "答复"}, {"role": "user", "content": "继续"}]
    calls = _capture_post(monkeypatch, [_FakeResp(), _FakeResp()])
    for messages in (first, second):
        api = serializer.serialize(messages, ctx).messages
        transport.create_stream(_CACHE_CFG, messages, tools=_CACHE_TOOLS, api_messages=api).close()
        assert "cache_control" not in repr((api, messages, _CACHE_TOOLS))
    before, after = [call["json"]["messages"] for call in calls]
    assert [b.get("cache_control") for b in before[0]["content"]] == [
        {"type": "ephemeral"},
        None,
        {"type": "ephemeral"},
    ]
    assert after[0]["content"] == before[0]["content"][:1]
    assert after[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert all(call["raw"].count(b'"cache_control"') == 4 and b"_turn_steering" not in call["raw"] for call in calls)


@pytest.mark.parametrize("official", [False, True])
def test_followup_with_same_feedback_anchors_only_the_current_turn(transport, monkeypatch, official):
    from plugins.conversation_engine.core.workers import prompt_prefix
    from plugins.conversation_engine.session_events import fixed_feedback
    from tests.core.test_codex_context import group, reply, wire

    note = dict(fixed_feedback("capability-quality", "核对结果")[0], _turn_steering=True)
    prior = [*_CACHE_MESSAGES, *group(0, 10)]
    first = [*prior, note]
    second = [
        *prior,
        dict(note, _historical=True),
        reply("完成"),
        {"role": "user", "content": "继续"},
        *group(1, 10),
        note,
    ]
    cfg = _CACHE_CFG if official else {**_CACHE_CFG, "模型名称": "k3.2-flash", "API_URL": "https://relay.example"}
    calls = _capture_post(monkeypatch, [_FakeResp(), _FakeResp()])
    for items in (first, second):
        transport.create_stream(cfg, items, tools=_CACHE_TOOLS, api_messages=wire(items)[1]).close()
    a, b = [prompt_prefix.snapshot("anthropic_messages", cfg, call["json"]) for call in calls]
    assert b.history[: a.length] == a.history
    assert a.breakpoints == b.breakpoints == (4 if official else 2)
    last = calls[1]["json"]["messages"][-1]["content"]
    assert last[-2]["type"] == "tool_result" and ("cache_control" in last[-2]) == official
    assert "cache_control" in last[-1] and b"_historical" not in calls[1]["raw"]


def test_large_append_keeps_previous_tool_result_breakpoint(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [_FakeResp(), _FakeResp()])
    call = {"id": "call", "function": {"name": "read_file", "arguments": "{}"}}
    prior = [
        *_CACHE_MESSAGES,
        {"role": "assistant", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "call", "content": "文件内容"},
    ]
    # 1 个 assistant 文本和 19 个 user 文本把上轮写入点推到回看范围外。
    more = [{"role": "assistant", "content": "已读取"}] + [{"role": "user", "content": str(i)} for i in range(19)]
    for messages in (prior, prior + more):
        transport.create_stream(_CACHE_CFG, messages, tools=_CACHE_TOOLS).close()
    old = calls[0]["json"]["messages"][-1]
    new = calls[1]["json"]["messages"]
    assert old == new[-3] and old["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert new[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert calls[1]["raw"].count(b'"cache_control"') == 4


def test_create_stream_system_breakpoint_without_tools(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [_FakeResp()])
    transport.create_stream(_CACHE_CFG, _CACHE_MESSAGES)
    body = calls[0]["json"]
    assert body["system"] == [{"type": "text", "text": "系统提示", "cache_control": {"type": "ephemeral"}}]


def test_create_stream_cache_off_sends_no_marker(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [_FakeResp()])
    transport.create_stream({**_CACHE_CFG, "提示缓存": False}, _CACHE_MESSAGES, tools=_CACHE_TOOLS)
    body = calls[0]["json"]
    assert body["system"] == "系统提示"
    assert b"cache_control" not in calls[0]["raw"]
    assert "cache_control" not in body["tools"][-1]
    assert "cache_control" not in body["messages"][-1]["content"][-1]


def test_create_stream_retries_without_markers_on_400(transport, monkeypatch):
    calls = _capture_post(
        monkeypatch,
        [
            _FakeResp(400, '{"error":{"message":"cache_control: unsupported"}}'),
            _FakeResp(200),
        ],
    )
    transport.create_stream(_CACHE_CFG, _CACHE_MESSAGES, tools=_CACHE_TOOLS)
    assert len(calls) == 2
    assert "cache_control" in calls[0]["json"]["tools"][-1]
    assert b"cache_control" not in calls[1]["raw"]
    assert "cache_control" not in calls[1]["json"]["tools"][-1]
    assert "cache_control" not in calls[1]["json"]["messages"][-1]["content"][-1]


def test_mark_last_message_cacheable_skips_empty_text(mod):
    messages = [
        {
            "role": "user",
            "content": [{"type": "text", "text": "有效"}, {"type": "text", "text": ""}],
        }
    ]
    assert mod.mark_last_message_cacheable(messages) is True
    assert "cache_control" in messages[0]["content"][0]
    assert "cache_control" not in messages[0]["content"][1]

def test_strip_cache_markers_clears_all(mod):
    marker = {"type": "ephemeral"}
    body = {
        "system": [{"type": "text", "text": "s", "cache_control": marker}],
        "tools": [{"name": "t", "cache_control": marker}],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "x", "cache_control": marker}]}
        ],
    }
    assert mod.strip_cache_markers(body) == 3
    assert "cache_control" not in body["system"][0]
    assert "cache_control" not in body["tools"][0]
    assert "cache_control" not in body["messages"][0]["content"][0]

def test_prompt_cache_enabled_defaults_true_and_reads_off_values(mod):
    assert mod._prompt_cache_enabled({}) is True
    assert mod._prompt_cache_enabled({"提示缓存": True}) is True
    assert mod._prompt_cache_enabled({"提示缓存": False}) is False
    assert mod._prompt_cache_enabled({"提示缓存": "false"}) is False


# ---------- 7. 请求体写入超时与重发 ----------


def _write_timeout():
    return httpx.WriteTimeout("The write operation timed out")


def test_upload_streams_compact_utf8_with_length(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [_FakeResp()])
    text = "上传测试🦊" * 10000
    transport.create_stream(_CACHE_CFG, [{"role": "user", "content": text}]).close()
    sent = calls[0]
    assert sent["url"].endswith("/v1/messages")
    assert sent["headers"]["Content-Type"] == "application/json"
    assert len(sent["chunks"]) > 1
    raw = sent["raw"]
    assert json.loads(raw)["messages"][0]["content"][0]["text"] == text
    assert text.encode("utf-8") in raw
    assert len(raw) < len(text.encode("utf-8")) + 512


def test_write_timeout_replays_full_body_once(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [_write_timeout(), _FakeResp()])
    observed = []
    transport.create_stream(_CACHE_CFG, _CACHE_MESSAGES, tools=_CACHE_TOOLS, request_observer=observed.append).close()
    assert [c["timeout"] for c in calls] == [(30, 180), (60, 180)]
    assert calls[0]["raw"] == calls[1]["raw"]
    assert [c["json"] for c in calls] == observed


def test_cache_fallback_retries_only_the_unmarked_payload(transport, monkeypatch):
    rejected = _FakeResp(400, "cache_control: unsupported")
    calls = _capture_post(monkeypatch, [rejected, _write_timeout(), _FakeResp()])
    transport.create_stream(_CACHE_CFG, _CACHE_MESSAGES, tools=_CACHE_TOOLS).close()
    assert rejected.is_closed
    assert b"cache_control" in calls[0]["raw"]
    assert b"cache_control" not in calls[1]["raw"]
    assert calls[1]["raw"] == calls[2]["raw"]


def test_write_timeout_retry_budget_survives_cache_fallback(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [_write_timeout(), _FakeResp(400, "cache_control"), _write_timeout()])
    with pytest.raises(TimeoutError, match="上传超时"):
        transport.create_stream(_CACHE_CFG, _CACHE_MESSAGES)
    assert len(calls) == 3


def test_worker_reports_write_timeout_without_outer_replays(transport, monkeypatch, qapp):
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    calls = _capture_post(monkeypatch, [_write_timeout(), _write_timeout()])
    cfg = {**_CACHE_CFG, "协议入口": "transport:anthropic_messages", "API_URL": "https://example.invalid"}
    worker = OpenAIChatWorker(messages=[], session_messages=[], llm_config=cfg)
    monkeypatch.setattr(worker, "_get_chat_transport", lambda _: transport)
    errors = []
    worker.error_occurred.connect(errors.append)
    with pytest.raises(TimeoutError) as caught:
        worker._make_api_call(_CACHE_MESSAGES, use_cache=False)
    worker._handle_error(caught.value)
    assert len(calls) == 2
    assert isinstance(caught.value.__cause__, httpx.WriteTimeout)
    assert len(errors) == 1
    assert errors[0].startswith("[超时] Anthropic 通道上传超时")
    assert "KiB" in errors[0] and "代理" in errors[0]
    assert "sk-test" not in errors[0] and "你好" not in errors[0]


def test_header_timeout_never_replays_delivered_request(transport, monkeypatch):
    calls = _capture_post(monkeypatch, [httpx.ReadTimeout("timed out")])
    with pytest.raises(TimeoutError, match="等待响应头超时"):
        transport.create_stream(_CACHE_CFG, _CACHE_MESSAGES)
    assert [c["timeout"] for c in calls] == [(30, 180)]


@pytest.mark.parametrize(
    "extra, expected",
    [
        ({"cache_creation_input_tokens": 500}, (500, 0)),
        ({"cache_creation": {"ephemeral_5m_input_tokens": 300, "ephemeral_1h_input_tokens": 200}}, (300, 200)),
    ],
)
def test_normalized_anthropic_writes_are_not_double_counted(mod, extra, expected):
    from plugins.conversation_engine.core.workers.cache_tracker import CacheHitRateTracker
    from plugins.conversation_engine.core.workers.chat_worker import _build_token_usage
    from plugins.session_storage.utils.token_usage_stats import _cache_totals

    raw = {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 8000, **extra}
    normalized = mod._usage_from_anthropic(raw)
    tracker = CacheHitRateTracker()
    stats = tracker.record_usage_dict(normalized)
    usage = _build_token_usage(normalized, stats)
    assert usage["input"] == 9500
    assert (usage["cache_write_5m"], usage["cache_write_1h"]) == expected
    assert _cache_totals(usage, usage["input"]) == (8000, 500, 1000, 0)
    assert stats.hit_rate == tracker.get_current_hit_rate() == 8000 / 9500


def test_null_delta_preserves_initial_usage(transport, monkeypatch):
    start = {"input_tokens": 1000, "cache_read_input_tokens": 8000, "cache_creation_input_tokens": 500}
    records = [
        {"type": "message_start", "message": {"usage": start}},
        {"type": "message_delta", "usage": {**dict.fromkeys(start), "output_tokens": 21}},
        {"type": "message_stop"},
    ]
    _capture_post(monkeypatch, [_FakeResp(text="".join(f"data: {json.dumps(r)}\n\n" for r in records))])
    events = list(transport.create_stream(_CACHE_CFG, _CACHE_MESSAGES))
    (usage,) = [event.usage for event in events if event.type == "usage"]
    assert usage["prompt_tokens"] == 9500 and usage["completion_tokens"] == 21
    assert usage["prompt_tokens_details"]["cached_tokens"] == 8000
    assert usage["cache_creation_tokens"] == 500


def test_anthropic_missing_cache_read_is_not_reported_zero(mod):
    from plugins.conversation_engine.core.workers.cache_tracker import CacheHitRateTracker

    tracker = CacheHitRateTracker()
    missing = tracker.record_usage_dict(mod._usage_from_anthropic({"input_tokens": 99}))
    zero = tracker.record_usage_dict(mod._usage_from_anthropic({"input_tokens": 99, "cache_read_input_tokens": 0}))
    assert not missing.cache_reported and zero.cache_reported
    assert tracker.get_session_stats().cache_misses == 1
