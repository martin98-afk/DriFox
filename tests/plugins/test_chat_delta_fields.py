"""实测 SDK 增量与自定义增量的可见内容一致。"""

from importlib import import_module
from types import SimpleNamespace
from typing import Any


def test_standard_sdk_fields_and_custom_properties():
    from openai.types.chat.chat_completion_chunk import ChoiceDelta

    transport = import_module("plugins.system-transports.transports.openai_chat").OpenAIChatTransport()

    class VendorDelta(ChoiceDelta):
        @property
        def reasoning_content(self):
            return "动态字段"

    def with_extra(**extra: Any) -> ChoiceDelta:
        return ChoiceDelta(**extra)

    def chunk(delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)

    chunks = [
        chunk(ChoiceDelta(content="正文")),
        chunk(with_extra(reasoning="思考", reasoning_content="优先字段")),
        chunk(with_extra(reasoning_details=[{"type": "reasoning.encrypted", "data": "密文"}])),
        chunk(with_extra(reasoning_details=[{"type": "reasoning.summary", "summary": "摘要"}])),
        chunk(with_extra(thinking="推理")),
        chunk(VendorDelta()),
    ]
    assert [(ev.type, ev.text) for ev in transport.to_events(chunks)] == [
        ("content_delta", "正文"),
        ("reasoning_delta", "优先字段"),
        ("reasoning_delta", "摘要"),
        ("reasoning_delta", "推理"),
        ("reasoning_delta", "动态字段"),
    ]
