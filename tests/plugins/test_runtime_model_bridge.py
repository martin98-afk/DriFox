"""Both runtime plugins must use the selected DriFox transport and stream exactly once."""

import json
import os
from pathlib import Path
import runpy

import httpx
import pytest

from tests.core.test_model_request_control import config, protocols as protocols
from tests.runtime_probe import drive, model_probe


def test_model_descriptor_excludes_provider_configuration():
    from plugins.conversation_engine.core.conversation.model_service import model_info

    cfg = config("anthropic_messages")
    cfg.update(headers={"X-Private": "private"}, max_tokens=1024)
    descriptor = model_info(cfg)
    assert set(descriptor) == {"id", "max_tokens", "context_window"}
    assert descriptor["id"] == cfg["模型名称"]
    assert descriptor["max_tokens"] == 1024
    assert 0 < descriptor["context_window"] <= 32768


@pytest.mark.parametrize("provider", ["fox", "pi"])
@pytest.mark.parametrize(
    "protocol,path",
    [
        ("anthropic_messages", "/messages"),
        ("openai_responses", "/responses"),
        ("openai_chat", "/chat/completions"),
    ],
)
def test_shared_streaming_model_service(protocols, monkeypatch, protocol, path, provider):
    runtime = None
    if provider == "pi":
        root = os.getenv("DRIFOX_TEST_PI_PLUGIN")
        if not root:
            pytest.skip("Set DRIFOX_TEST_PI_PLUGIN to a trusted local Pi runtime plugin directory")
        runtime = runpy.run_path(str(Path(root) / "agent_runtimes/pi.py"))["PiRuntime"]()

    requests, deltas, final, errors = [], [], [], []
    cfg = config(protocol)
    messages = [{"role": "user", "content": "hello"}]

    # 每段超过合并发送的 120 字符阈值，确保在 SSE 结束前能看到两次输出。
    parts = ["第一段" * 50, "第二段" * 50]

    class Response(httpx.SyncByteStream):
        def __iter__(self):
            for part in parts:
                event = {
                    "openai_chat": {"choices": [{"index": 0, "delta": {"content": part}}]},
                    "openai_responses": {"type": "response.output_text.delta", "delta": part},
                    "anthropic_messages": {
                        "type": "content_block_delta",
                        "delta": {"type": "text_delta", "text": part},
                    },
                }[protocol]
                yield ("data: " + json.dumps(event) + "\n\n").encode()
            assert deltas == parts and not final
            yield {
                "openai_chat": b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
                "openai_responses": b'data: {"type":"response.completed","response":{"status":"completed"}}\n\ndata: [DONE]\n\n',
                "anthropic_messages": b'data: {"type":"message_stop"}\n\n',
            }[protocol]

    def handle(transport, request):
        requests.append(request)
        return httpx.Response(200, stream=Response(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    model = model_probe(messages, messages, cfg, agent_runtime=runtime)
    owner = model._owner
    owner.content_received.connect(deltas.append, mode="direct")
    owner.finished_with_content.connect(final.append, mode="direct")
    owner.error_occurred.connect(errors.append, mode="direct")
    drive(model)
    assert errors == []
    assert len(requests) == 1
    assert requests[0].url.path.endswith(path)
    assert json.loads(requests[0].content)["model"] == cfg["模型名称"]
    assert final == ["".join(parts)]
    assert deltas == parts
    assert len([m for m in owner._current_session_messages if m.get("role") == "assistant"]) == 1
