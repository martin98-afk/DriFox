"""OpenAI 序列化按请求解析服务，思考内容只随有效工具调用回放。"""

from collections import Counter
from importlib import import_module

import pytest

from plugins.model_backend.contracts.message_serializer import SerializeContext
from plugins.model_backend.contracts.model_adapter import ProtocolFlags

openai = import_module("plugins.system-serializers.serializers.openai")


@pytest.mark.parametrize("responses", [False, True])
def test_request_scoped_message_services(monkeypatch, responses):
    """同一批只解析一次服务，下一次请求应使用新提供者。"""
    provider = openai.engine_messages
    calls = Counter()

    class Services:
        def __getattr__(self, member):
            calls[member] += 1
            return getattr(provider, member)

    monkeypatch.setattr(openai, "engine_messages", Services())
    serializer = openai.OpenAIChatSerializer()
    ctx = SerializeContext(flags=ProtocolFlags(use_responses_api=responses))
    batch = [
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ=="}}]},
        {"role": "assistant", "tool_calls": [{"id": "c", "function": {"name": "read"}}]},
        {"role": "tool", "tool_call_id": "c", "content": "ok", "_context_ingested": True},
    ]
    first = serializer.serialize(batch * 4, ctx)
    assert len(first.input_items if responses else first.messages) == 12
    assert calls["normalize_message"] == 1
    assert calls["extract_responses_content" if responses else "extract_content_for_api"] == 1
    assert calls["build_api_tool_call"] == (0 if responses else 1)
    assert calls["prune_tool_content_for_api"] == 0

    batch[-1].pop("_context_ingested")
    assert serializer.serialize(batch * 4, ctx) == first
    assert calls["prune_tool_content_for_api"] == 1

    class Replacement:
        @staticmethod
        def normalize_message(message):
            return {"role": "system", "content": "已重载"}

    monkeypatch.setattr(openai, "engine_messages", Replacement())
    second = serializer.serialize(batch[:1], ctx)
    if responses:
        assert second.instructions == "已重载"
    else:
        assert second.messages == [{"role": "system", "content": "已重载"}]


def test_responses_replay_only_before_first_valid_call():
    serializer = openai.OpenAIChatSerializer()
    ctx = SerializeContext(flags=ProtocolFlags(use_responses_api=True, replay_reasoning_text=True))
    invalid = [{"id": "no_name", "function": {}}, {"function": {"name": "no_id"}}]
    assistant = {"role": "assistant", "reasoning_content": "工具轮推理", "tool_calls": invalid}
    assert serializer.serialize([assistant], ctx).input_items == []

    valid = [{"id": call_id, "function": {"name": "read"}} for call_id in ("a", "b")]
    mixed = dict(assistant, content="开始", tool_calls=[*invalid, *valid])
    items = serializer.serialize([mixed], ctx).input_items
    assert [item["type"] for item in items] == ["message", "reasoning", "function_call", "function_call"]
    assert items[1]["content"] == [{"type": "reasoning_text", "text": "工具轮推理"}]
    assert [item["call_id"] for item in items[2:]] == ["a", "b"]
