"""Both runtime plugins must use the selected DriFox transport and stream exactly once."""

import json
import os
from pathlib import Path
import runpy

import httpx
import pytest

from tests.core.test_model_request_control import config, protocols as protocols
from tests.runtime_probe import drive, model_probe


@pytest.mark.parametrize("kept", [0, 1])
def test_runtime_cannot_silently_drop_current_attachments(kept):
    from tests.runtime_probe import runtime_port

    refs = [{"type": "image_ref", "image_ref": {"file": f"{i}.png"}} for i in range(2)]
    history = [{"role": "user", "content": refs}, {"role": "assistant", "content": "ok"}]
    original = [*history, {"role": "user", "content": [{"type": "text", "text": "看看"}, *refs]}]
    port = runtime_port(original, [], {})
    current = {"role": "user", "content": refs[:kept] if kept else "看看"}
    with pytest.raises(RuntimeError, match=f"{kept}/2 张图片"):
        port._complete([*history, current, {"role": "user", "content": "hook"}], [])
    assert port._client is None


def test_model_descriptor_excludes_provider_configuration():
    from plugins.model_backend.inference.session import model_info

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
    # 共享模型传输时，只有明确支持宿主工具参数的运行时才能使用首轮文件预读。
    prefetch = []
    monkeypatch.setattr(
        "plugins.runtime_bridge.execution.explicit_reads.queue_reads",
        lambda *args, **kwargs: prefetch.append(True),
    )
    sid = f"model-bridge-{provider}-{protocol}"
    messages[0]["_turn_id"] = "card"
    model = model_probe(messages, messages, cfg, session_id=sid, agent_runtime=runtime)
    model._owner.runtime_temporary = True
    owner = model._owner
    owner.content_received.connect(deltas.append, mode="direct")
    owner.finished_with_content.connect(final.append, mode="direct")
    owner.error_occurred.connect(errors.append, mode="direct")
    drive(model)
    assert errors == []
    assert bool(prefetch) == (provider == "fox")
    assert len(requests) == 1
    assert requests[0].url.path.endswith(path)
    assert json.loads(requests[0].content)["model"] == cfg["模型名称"]
    assert final == ["".join(parts)]
    assert deltas == parts
    from plugins.runtime_service.services.observations import observations

    row = observations.metrics(sid, "card")
    assert row["runtime_id"] == owner.agent_runtime.id
    assert row["status"] == "completed" and row["context"]["sends"] == 1
    assert row["context"]["last_request_tokens"] > 0
    assert row["context"]["output_tokens"] == len(final[0].encode()) // 4
    assert row["context"]["output_is_estimate"]
    (message,) = [m for m in owner._current_session_messages if m.get("role") == "assistant"]
    assert message["elapsed_ms"] > 0
    assert 0 <= message.get("ttft_ms", 0) <= message["elapsed_ms"]


def test_pi_pending_messages_survive_tool_rounds_and_stop_once(tmp_path):
    """真实 Pi SDK，覆盖中途插话、工具续轮和 Stop 的再次 prompt。"""
    from threading import Event
    from types import SimpleNamespace

    root = os.getenv("DRIFOX_TEST_PI_PLUGIN")
    if not root:
        pytest.skip("Set DRIFOX_TEST_PI_PLUGIN to a trusted local Pi runtime plugin directory")
    provider = runpy.run_path(str(Path(root) / "agent_runtimes/pi.py"))["PiRuntime"]()
    requests, pending, errors = [], [], []
    done = Event()

    def hook(event, data):
        if event == "PreAssistantMessage" and len(requests) == 1:
            pending.extend([{"role": "user", "content": "中途插话一"}, {"role": "user", "content": "中途插话二"}])
        if event == "Stop":
            pending.append({"role": "user", "content": "收尾检查"})
        return {}

    def fetch():
        result = pending.copy()
        pending.clear()
        return result

    def complete(messages, tools):
        requests.append(messages)
        calls = []
        if len(requests) <= 2:
            calls.append(dict(id=f"tool-{len(requests)}", name="probe", arguments={}))
        return dict(text="" if calls else "done", calls=calls, usage={})

    services = SimpleNamespace(
        hook=hook,
        pending=fetch,
        complete=complete,
        emit=lambda event: None,
        model_info=lambda: dict(id="probe", context_window=100000, max_tokens=4096),
        cancelled=lambda: False,
        close=lambda error: (errors.append(error), done.set()),
        invoke=lambda cid, *_: dict(ok=True, content=cid),
    )
    session = provider.create_session(
        dict(
            session_id="test",
            cwd=str(tmp_path),
            temporary=True,
            messages=[{"role": "user", "content": "开始"}],
            native=[],
            tools=[dict(name="probe", parameters=dict(type="object", properties={}))],
        ),
        services,
    )
    session.start()
    try:
        assert done.wait(timeout=20)
    finally:
        session.dispose()
    assert errors == [""], errors
    assert len(requests) == 4
    for i, rows in enumerate(requests):
        expected = ["开始"]
        if i >= 1:
            expected += ["中途插话一", "中途插话二"]
        if i == 3:
            expected.append("收尾检查")
        assert [row["content"] for row in rows if row["role"] == "user"] == expected
        assert [row["content"] for row in rows if row["role"] == "tool"] == ["tool-1", "tool-2"][:i]
