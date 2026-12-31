"""用真实运行时、传输和本机流式服务验证插话，不使用外部模型或用户会话。"""

import json
import os
import queue
import runpy
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.interjection import InterjectionGate
from plugins.session_backend.services.session_actions import interject
from tests.core.test_model_request_control import config, protocols as protocols
from tests.runtime_probe import model_probe


def _provider(name):
    if name == "fox":
        return None
    root = os.getenv("DRIFOX_TEST_PI_PLUGIN")
    if not root:
        pytest.skip("Set DRIFOX_TEST_PI_PLUGIN to a trusted local Pi runtime plugin directory")
    return runpy.run_path(str(Path(root) / "agent_runtimes/pi.py"))["PiRuntime"]()


def _events(protocol, text):
    if protocol == "openai_chat":
        return [{"choices": [{"index": 0, "delta": {"content": text}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
    if protocol == "openai_responses":
        return [{"type": "response.output_text.delta", "delta": text},
                {"type": "response.completed", "response": {"status": "completed"}}]
    return [{"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}},
            {"type": "message_stop"}]


@pytest.mark.parametrize("provider", ["fox", "pi"])
@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses", "anthropic_messages"])
def test_stream_and_headers_steer_same_run(protocols, monkeypatch, protocol, provider):
    runtime = _provider(provider)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    gate = InterjectionGate("live")
    session = ChatSession()
    backend = SimpleNamespace(
        hook_manager=None, _hook_message_queue=queue.Queue(), _session_by_id=lambda sid: session,
        session_runner=lambda sid: SimpleNamespace(interjections=gate),
        session_snapshot=lambda sid: dict(running=True, request_id="live"),
    )
    requests, deltas, errors, consumed, final, timings = [], [], [], [], [], []
    waiting, streamed, finished = threading.Event(), threading.Event(), threading.Event()
    release = threading.Event()
    prefix = "obsolete-" * 32

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(json.dumps(body, ensure_ascii=False))
            timings.append(time.monotonic())
            step = len(requests)
            if step == 1:  # 不返回响应头，下一次推理不能依赖旧请求收尾。
                waiting.set()
                release.wait(8)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if step == 2 and protocol == "openai_chat":
                # 工具参数尚未闭合时插话。后续请求和持久化历史都不能含有这次调用。
                partial = dict(index=0, id="unfinished-tool", type="function",
                               function=dict(name="probe", arguments='{"path":"incomplete'))
                chunk = {"choices": [{"index": 0, "delta": {"tool_calls": [partial]}}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            for item in _events(protocol, prefix if step == 2 else "done"):
                self.wfile.write(("data: " + json.dumps(item) + "\n\n").encode())
                self.wfile.flush()
                if step == 2:
                    release.wait(8)
                    return
            self.wfile.write(b"data: [DONE]\n\n")

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        cfg = config(protocol)
        cfg["API_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
        messages = [{"role": "user", "content": "first-input"}]
        model = model_probe(messages, messages, cfg, session_id=session.session_id, agent_runtime=runtime,
                            tool_resources=SimpleNamespace(_backend=backend), interjections=gate)
        port = model._owner
        port.runtime_temporary = True
        port.content_received.connect(lambda t: (deltas.append(t), streamed.set()), mode="direct")
        port.queued_user_injected.connect(consumed.append, mode="direct")
        port.error_occurred.connect(errors.append, mode="direct")
        port.finished_with_content.connect(final.append, mode="direct")
        port.finished.connect(finished.set, mode="direct")
        port.start()
        try:
            assert waiting.wait(8), errors
            assert not interject(backend, session.session_id, "stale", "wrong", "id-0")
            start = time.monotonic()
            assert interject(backend, session.session_id, "live", "steer-one", "id-1")
            assert streamed.wait(3), errors
            assert deltas == [prefix]
            mid = time.monotonic()
            assert interject(backend, session.session_id, "live", "steer-two", "id-2")
            assert finished.wait(3), errors
            assert not interject(backend, session.session_id, "live", "late", "id-3")
        finally:
            release.set()
            if not finished.is_set():
                port.cancel()
                finished.wait(2)
            server.shutdown()
            port.cleanup()
    assert not errors and final == ["done"]
    assert consumed == [1, 1] and len(requests) == 3
    assert deltas == [prefix, "done"]
    assert "wrong" not in str(requests) and "obsolete-" not in requests[-1]
    assert "unfinished-tool" not in requests[-1] and "unfinished-tool" not in str(port._current_session_messages)
    assert requests[1].count("steer-one") == 1
    assert requests[2].count("steer-one") == requests[2].count("steer-two") == 1
    assert requests[2].index("steer-one") < requests[2].index("steer-two")
    assert backend._hook_message_queue.unfinished_tasks == 0
    history = port._current_session_messages
    assert [row["content"] for row in history] == ["first-input", "steer-one", prefix, "steer-two", "done"]
    assert not any("_delivery_request_id" in row or "_interject_pending" in row for row in history)
    print(f"STEER {provider} {protocol} headers_ms={(timings[1]-start)*1000:.2f} stream_ms={(timings[2]-mid)*1000:.2f}")


def test_interjection_between_permission_and_execution(monkeypatch):
    from plugins.runtime_bridge import connection

    model = model_probe([], [], {})
    port = model._owner
    port._session_events = SimpleNamespace(allowed_tools=None, turn_id="turn")
    entry = SimpleNamespace()
    port._entries = {"write": entry}
    port._calls = {"tool": ("write", {})}
    monkeypatch.setattr(connection, "tools_registry", lambda: {"write": entry})
    invoked = []
    port._call_external = lambda *a, **k: invoked.append(a)
    model._has_pending_interject = lambda: False

    def approve(*args, **kwargs):
        model._has_pending_interject = lambda: True
        return True

    port._check_permission = approve
    result = port._invoke("tool", "write", {})
    assert not result["ok"] and "插话" in result["content"]
    assert not invoked


def test_request_bound_delivery_approval_and_stop():
    session = ChatSession()
    gate = InterjectionGate("live")
    q = queue.Queue()
    decisions = []
    backend = SimpleNamespace(
        hook_manager=None, _hook_message_queue=q, _session_by_id=lambda sid: session,
        session_runner=lambda sid: SimpleNamespace(interjections=gate),
        session_snapshot=lambda sid: dict(running=True, request_id="live",
                                          pending=dict(type="permission_requested", call_id="edit-1")),
        decide_tool_permission=lambda cid, decision, **k: decisions.append((cid, decision, k["session_id"])),
        stash_recovered_interjects=lambda items: recovered.extend(items),
    )
    recovered = []
    assert not interject(backend, session.session_id, "stale", "reject", "rejected")
    assert not decisions
    assert interject(backend, session.session_id, "live", "stop editing", "msg")
    assert decisions == [("edit-1", "deny", session.session_id)]
    assert not interject(backend, session.session_id, "live", "stop editing", "msg")
    next_gate = InterjectionGate("next")
    other = model_probe([], [], {}, session_id=session.session_id, tool_resources=SimpleNamespace(_backend=backend),
                        interjections=next_gate)
    assert not other._has_pending_interject()
    assert not other._has_consumable_hook_messages(q)
    other._inject_pending_hook_messages([], include_team_mail=False)
    assert q.qsize() == 1
    gate.close()
    assert q.unfinished_tasks == 0 and len(recovered) == 1
    assert recovered[0]["_delivery_request_id"] == "live"
    assert not interject(backend, session.session_id, "live", "late", "late")


def test_interrupted_fragment_survives_history_but_never_reenters_model():
    from plugins.model_backend.inference.request import request_history

    session = ChatSession(messages=[
        dict(role="user", content="draft"),
        dict(role="assistant", content="stale text", _interrupted_by_user=True),
        dict(role="user", content="new instructions"),
    ])
    history = session.get_context_messages()
    assert history[1]["_interrupted_by_user"]
    assert [m["content"] for m in request_history(history)] == ["draft", "new instructions"]


def test_preparation_failure_recovers_pending_before_delivering_terminal_event():
    from plugins.session_backend.core.conversation.service import ConversationService
    from plugins.session_events import events as ev

    svc = ConversationService()
    runner = SimpleNamespace(start=lambda request: True, interjections=None)
    svc.attach_runner("session", runner)
    rid = svc.send("session", "start")
    gate = runner.interjections = InterjectionGate(rid)
    recovered = []
    assert gate.submit(rid, lambda: True, lambda: recovered.append(rid))
    svc.publish("session", ev.RUN_FINISHED, {"request_id": "older", "ok": False})
    assert not recovered
    svc.publish("session", ev.RUN_FINISHED, {"request_id": rid, "ok": False})
    assert recovered == [rid]
    assert not gate.submit(rid, lambda: True, lambda: None)
