"""请求指纹以实际协议输入为准，只保存结构化差异。"""

from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.workers import prompt_prefix
from plugins.conversation_engine.core.workers.cache_tracker import CacheHitRateTracker
from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker, _build_token_usage
from plugins.conversation_engine.registries.transport_registry import TransportRegistry


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(prompt_prefix, "_recent", prompt_prefix.OrderedDict())


def record(sid, body, protocol="openai_chat", cfg=None):
    tracker = CacheHitRateTracker()
    tracker.observe_request(sid, protocol, cfg or {}, body)
    usage = {"prompt_tokens": 5000, "prompt_tokens_details": {"cached_tokens": 1024}}
    result = tracker.record_usage_dict(usage)
    return _build_token_usage(usage, result)["cache_prefix"]


def test_prefix_reports_only_structural_changes_and_isolates_sessions():
    prompt = {"role": "system", "content": "private instructions"}
    user = {"role": "user", "content": "sensitive"}
    body = {"messages": [prompt, user], "tools": [{"name": "read"}]}
    assert record("a", body) == {"change": "first"}
    assert record("b", body) == {"change": "first"}
    body["messages"].append({"role": "assistant", "content": "answer"})
    added = record("a", body)
    assert added["change"] == "append" and added["shared"] == added["previous"] == 1
    user["content"] = "new"
    assert record("a", body)["change"] == "history"
    prompt["content"] = "other"
    body["tools"].append({"name": "edit"})
    assert record("a", body)["change"] == "tools+system"
    assert record("a", body, cfg={"config_id": "different"})["change"] == "route"
    assert not any(word in repr(prompt_prefix._recent) for word in ("read", "answer", "sensitive", "private"))


@pytest.mark.parametrize("protocol", ["openai_responses", "anthropic_messages"])
def test_overrides_and_retry_keep_last_confirmed_baseline(protocol):
    key, header = ("input", "instructions") if protocol == "openai_responses" else ("messages", "system")
    body = {key: [{"text": "x"}], header: "base", "extra_body": {key: [{"text": "correct"}]}}
    record("s", body, protocol)
    tracker = CacheHitRateTracker()
    tracker.observe_request("s", protocol, {}, {"tools": ["failed attempt"]})
    body[key].clear()
    body["extra_headers"] = {"Authorization": "ignored"}
    tracker.observe_request("s", protocol, {}, body)
    assert tracker.record_usage_dict({"prompt_tokens": 1500}).prefix["change"] == "same"
    body[header] = "changed"
    assert record("s", body, protocol)["change"] == "system"
    body["extra_body"][key] = [{"text": "updated"}]
    assert record("s", body, protocol)["change"] == "history"


def test_invalid_or_overlong_capture_cannot_block_requests_or_claim_a_match(monkeypatch):
    tracker = CacheHitRateTracker()
    tracker.observe_request("s", "chat", {}, {"messages": [object()]})
    assert tracker.record_usage_dict({"prompt_tokens": 1}).prefix is None
    monkeypatch.setattr(prompt_prefix, "_MAX_ITEMS", 1)
    body = {"messages": [{"role": "user", "content": str(i)} for i in range(2)]}
    record("s", body)
    body["messages"][-1]["content"] = "changed"
    assert record("s", body)["change"] == "partial"


def test_observer_works_without_debug_window(monkeypatch):
    def send(config, messages, *, request_observer, client, **kwargs):
        request_observer({"messages": messages})

    transport = SimpleNamespace(create_stream=send, id="openai_chat", supports_input_capture=True)
    monkeypatch.setattr(TransportRegistry.get_instance(), "resolve", lambda _: transport)
    worker = SimpleNamespace(
        session_id="test",
        _cache_tracker=CacheHitRateTracker(),
        _get_http_client=lambda: None,
        _cap_max_output_tokens=None,
    )
    bound = OpenAIChatWorker._get_chat_transport(worker, "openai_chat")
    for n, change in [(1, "first"), (2, "append")]:
        bound.create_stream({}, [{"role": "user", "content": "x"}] * n)
        assert worker._cache_tracker.record_usage_dict({"prompt_tokens": 10}).prefix["change"] == change


def test_anthropic_breakpoints_follow_the_final_attempt_without_changing_content():
    marker = {"type": "ephemeral"}
    tool = {"name": "read", "input_schema": {"properties": {"cache_control": {"type": "string"}}}}
    system = {"type": "text", "text": "private instructions"}
    blocks = [{"type": "text", "text": "question"}, {"type": "text", "text": "hint"}]

    def request(marked):
        def block(item):
            return {**item, "cache_control": marker} if marked else item

        return {
            "tools": [block(tool)],
            "system": [block(system)],
            "messages": [{"role": "user", "content": [block(b) for b in blocks]}],
        }

    body = request(True)
    assert record("s", body, "anthropic_messages") == {"change": "first", "breakpoints": 4}
    tracker = CacheHitRateTracker()
    tracker.observe_request("s", "anthropic_messages", {}, body)
    tracker.observe_request("s", "anthropic_messages", {}, request(False))
    prefix = tracker.record_usage_dict({"prompt_tokens": 5000}).prefix
    assert prefix["breakpoints"] == 0 and prefix["change"] == "same"
    assert body == request(True)
    assert "private" not in repr(prompt_prefix._recent)
    body["thinking"] = {"type": "adaptive"}
    assert record("s", body, "anthropic_messages")["change"] == "thinking"
    body["output_config"] = {"effort": "high"}
    assert record("s", body, "anthropic_messages")["change"] == "thinking"


def test_truncated_anthropic_sample_does_not_report_zero_breakpoints(monkeypatch):
    monkeypatch.setattr(prompt_prefix, "_MAX_ITEMS", 1)
    body = {
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "first"}]},
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "last", "cache_control": {"type": "ephemeral"}}],
            },
        ]
    }
    assert "breakpoints" not in record("s", body, "anthropic_messages")
    assert record("s", body, "anthropic_messages")["change"] == "partial"


def test_moving_anthropic_marker_is_append_but_tool_input_changes_count():
    marker = {"type": "ephemeral"}
    tool = {"type": "tool_use", "input": {"cache_control": "keep"}}
    marked = {**tool, "cache_control": marker}
    first = {"role": "assistant", "content": [marked]}
    record("s", {"messages": [first]}, "anthropic_messages")
    assert marked["cache_control"] == marker
    second = {"role": "user", "content": [{"type": "text", "text": "next", "cache_control": marker}]}
    body = {"messages": [{"role": "assistant", "content": [tool]}, second]}
    assert record("s", body, "anthropic_messages")["change"] == "append"
    tool["input"]["cache_control"] = "changed"
    assert record("s", body, "anthropic_messages")["change"] == "history"
    assert record("s", body, "anthropic_messages", {"provider_name": "other"})["change"] == "route"


def test_first_difference_identifies_merged_feedback_without_saving_text():
    tool = {"type": "tool_result", "tool_use_id": "private-call", "content": "private-result"}
    note = {"type": "text", "text": '<internal_context source="private-plugin">private</internal_context>'}

    def send(blocks):
        return record("s", {"messages": [{"role": "user", "content": blocks}]}, "anthropic_messages")

    send([tool, note])
    diff = send([tool])
    assert diff["change"] == "history" and diff["shared"] == 0
    assert (diff["old_kind"], diff["new_kind"]) == ("context_tag", "tool_result")
    assert "private" not in repr(prompt_prefix._recent) + repr(diff)


def test_compact_prefix_keeps_signed_bits_and_first_difference_after_reload():
    from dataclasses import replace

    # 模拟旧版回执跨过热更新。相差一个高位的指纹也必须识别。
    before = prompt_prefix.Prefix(1, 2, 3, (-(1 << 63), 13, 0), 3, 10.0)
    prompt_prefix._recent[hash("s")] = before
    after = replace(before, history=(-(1 << 63), 13, 1 << 62), sent=11.0)
    change = prompt_prefix.compare_and_store("s", after)
    assert (change["shared"], change["change"]) == (2, "history")
    assert prompt_prefix.compare_and_store("s", before) == {"change": "out_of_order"}
    assert prompt_prefix.compare_and_store("s", after)["change"] == "same"
    shorter = replace(after, history=after.history[:1], length=1, sent=12.0)
    cut = prompt_prefix.compare_and_store("s", shorter)
    assert (cut["shared"], cut["new_kind"], cut["change"]) == (1, "end", "history")


def test_prefix_storage_is_bounded_and_reports_late_kind_changes():
    messages = [{"role": "user", "content": str(i)} for i in range(4096)]
    sample = prompt_prefix.snapshot("openai_chat", {}, {"messages": messages})
    for i in range(33):
        assert prompt_prefix.compare_and_store(str(i), sample)["change"] == "first"
    assert len(prompt_prefix._recent) == 32 and hash("0") not in prompt_prefix._recent
    baseline = prompt_prefix._recent[hash("32")]
    assert len(baseline.history) == 8 * 4096 and len(baseline.kinds) == 4096
    messages[-1] = {"role": "assistant", "content": "different"}
    diff = record("32", {"messages": messages})
    assert (diff["shared"], diff["old_kind"], diff["new_kind"]) == (4095, "user", "assistant")


def test_prefix_accepts_snapshot_from_previous_module_with_unknown_kind():
    from dataclasses import fields

    sample = prompt_prefix.snapshot("openai_chat", {}, {"messages": [{"role": "assistant", "content": "first"}]})
    old = SimpleNamespace(**{field.name: getattr(sample, field.name) for field in fields(sample)})
    old.history.kinds = ("legacy_tool",)
    prompt_prefix._recent[hash("s")] = old
    diff = record("s", {"messages": [{"role": "user", "content": "second"}]})
    assert (diff["shared"], diff["old_kind"], diff["new_kind"]) == (0, "legacy_tool", "user")
