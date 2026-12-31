"""会话服务的重入投递，以及前后台请求重试时的消息一致性。"""

import json
import time

import httpx
import pytest

from plugins.session_events import events as ev
from tests.core.test_backend_ui_session import _make_backend
from tests.core.test_message_log import history, store as store
from tests.core.test_model_request_control import config, protocols as protocols
from tests.runtime_probe import model_probe

pytestmark = pytest.mark.usefixtures("isolated_conversation_service")


@pytest.mark.parametrize("event", ["content_received", "error", "stream_finished"])
def test_replace_inside_listener(qapp, event):
    backend, svc, sa, sb, engines = _make_backend()
    ui = []
    backend.set_all_callbacks({event: ui.append})
    engine = backend.bind_ui_session("sess-a", sa).engine
    assert backend.send_message_to_engine("A-1")
    assert backend.send_to_session("sess-b", "B-1", session=sb)
    old = svc.snapshot("sess-a")["request_id"]

    def replace(sid, payload):
        if payload["request_id"] != old or payload["type"] not in (ev.STREAM_CHUNK, ev.RUN_FINISHED):
            return
        if payload["type"] == ev.STREAM_CHUNK:
            svc.stop(sid)
        backend.send_to_session(sid, "A-2", request_id="replacement")

    svc.subscribe("sess-a", replace)
    engine.emit(event, "旧任务")
    assert svc.snapshot("sess-a")["request_id"] == "replacement"
    assert engine.is_streaming and engines["sess-b"].is_streaming
    assert ui == []
    engine.emit(event, "新任务")
    assert ui == ["新任务"]


@pytest.mark.parametrize("target", ["snapshot", "sqlite", "legacy"])
def test_retry_replaces_only_failed_phase(qapp, target, store, monkeypatch, tmp_path):
    backend, svc, sa, sb, engines = _make_backend()
    if target == "sqlite":
        backend._history_manager = history(store, monkeypatch, tmp_path)
    backend.set_all_callbacks({"output_phase_finished": lambda phase: None})
    for session in (sa, sb):
        sid = session.session_id
        assert backend.send_to_session(sid, sid, session=session)
        session.add_user_message(sid)
        engines[sid].emit("user_added", session)
        engines[sid].emit("content_received", "已完成")
        engines[sid].emit("output_phase_finished", "process")
        engines[sid].emit("reasoning_content_received", "旧思考")
        engines[sid].emit("content_received", "断流")
    a = engines["sess-a"]
    a.emit("output_phase_finished", "retry")
    a.emit("content_received", "重试中")
    a.emit("output_phase_finished", "retry")
    a.emit("reasoning_content_received", "新思考")
    a.emit("content_received", "新答案")

    def read(session):
        sid = session.session_id
        if target == "snapshot":
            stream = svc.frontend_snapshot(sid)["stream"]
            return stream["text"], stream["reasoning"]
        messages = store.get_full_messages(sid) if target == "sqlite" else session.messages
        return messages[-1]["content"], messages[-1]["reasoning_content"]

    assert read(sb) == ("已完成断流", "旧思考")
    assert read(sa) == ("已完成新答案", "新思考")


def test_repeated_stop_resend_with_stale_events(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    ui = []
    backend.set_all_callbacks({"content_received": ui.append, "retry_resolved": lambda: ui.append("过期恢复")})
    backend.bind_ui_session("sess-a", sa)
    assert backend.send_to_session("sess-b", "B", session=sb)
    engine, other = engines["sess-a"], engines["sess-b"]
    delayed = []
    assert backend.send_message_to_engine("A0")
    for i in range(1, 257):
        delayed.append(dict(engine.callbacks))
        backend.cancel_streaming()
        assert backend.send_message_to_engine(f"A{i}")
        stale = delayed[i // 2]
        stale["content_received"]("过期")
        stale["retry_resolved"]()
        stale["stream_finished"]("过期结束")
        stale["error"]("过期错误")
        other.emit("content_received", "B")
        engine.emit("content_received", f"A{i}")
        assert svc.snapshot("sess-a")["running"] and engine.is_streaming
        assert svc.frontend_snapshot("sess-b")["stream"]["text"] == "B" * i
    assert ui == [f"A{i}" for i in range(1, 257)]
    assert [text for text, _ in engine.sent] == ["A0", *ui]
    assert len(other.sent) == 1 and not other.stop_calls


@pytest.mark.parametrize("failure", [httpx.ReadError, httpx.RemoteProtocolError])
def test_transport_recovery_with_parallel_session(protocols, monkeypatch, store, tmp_path, failure):
    """真实传输插件和流接收器，只有 HTTP 响应来自测试。"""
    backend, svc, sa, sb, engines = _make_backend()
    backend._history_manager = history(store, monkeypatch, tmp_path)
    for session in (sa, sb):
        sid = session.session_id
        assert backend.send_to_session(sid, sid, session=session)
        session.add_user_message(sid)
        engines[sid].emit("user_added", session)
    worker = model_probe(sa.messages, [], config("openai_chat"), session_id=sa.session_id)
    for name in ("content_received", "reasoning_content_received", "output_phase_finished"):
        getattr(worker._owner, name).connect(engines["sess-a"].callbacks[name], mode="direct")
    sent = []
    answers = ["旧" * 140, "短暂恢复" * 40, "最终成功" * 48]

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            event = {"choices": [{"index": 0, "delta": {"content": answers[len(sent) - 1]}}]}
            yield f"data: {json.dumps(event)}\n\n".encode()
            if len(sent) < len(answers):
                raise failure("incomplete chunked read")
            yield b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
            yield b"data: [DONE]\n\n"

    def send(_transport, request):
        if sent:
            assert store.get_full_messages("sess-a")[-1]["content"] == answers[len(sent) - 1]
        sent.append(request)
        engines["sess-b"].emit("content_received", f"B{len(sent)}")
        return httpx.Response(200, stream=Stream(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    try:
        worker._make_api_call(sa.messages, use_cache=False)
        assert len(sent) == 3
        assert worker._owner.get_interrupted_messages()[-1]["content"] == answers[-1]
        for sid, expected in (("sess-a", answers[-1]), ("sess-b", "B1B2B3")):
            assert svc.frontend_snapshot(sid)["stream"]["text"] == expected
            assert store.get_full_messages(sid)[-1]["content"] == expected
    finally:
        worker._close_http_client()


def test_retry_replacement_rollback_and_replay(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    assert store.save_session({"session_id": "s", "messages": [{"role": "user", "content": "问题"}]})
    for part in ("前一轮", "断", "流"):
        assert hm.append_stream_part("s", "content", part, "", "")
    db = store._db._conn
    db.execute("""CREATE TEMP TRIGGER fail_insert BEFORE INSERT ON session_stream_parts
                  BEGIN SELECT RAISE(ABORT, 'simulate failure'); END""")
    try:
        assert not hm.append_stream_part("s", "content", "重", "", "", replace_tail={"text": "断流"})
        assert not hm.append_stream_part("s", "content", "试", "", "")
        assert store.get_full_messages("s")[-1]["content"] == "前一轮断流"
    finally:
        db.execute("DROP TRIGGER fail_insert")
    assert hm.flush_for_exit()
    assert store.get_full_messages("s")[-1]["content"] == "前一轮重试"
    # 数据库已前进时，不能按长度裁掉其他回合。
    assert hm.append_stream_part("s", "content", "追加", "", "", replace_tail={"text": "其他"})
    assert store.get_full_messages("s")[-1]["content"] == "前一轮重试追加"


@pytest.mark.parametrize("details", ["round", "retry"])
@pytest.mark.parametrize("stale", ["session", "request"])
def test_worker_snapshot_checks_owner(qapp, details, stale):
    """模拟 UI 绑定刚变化而目标引擎暂时还在返回旧 worker。"""
    from types import SimpleNamespace

    from plugins.session_backend.services.clients import _worker_state

    backend, svc, sa, sb, engines = _make_backend()
    engine = backend.bind_ui_session("sess-a", sa).engine
    assert backend.send_message_to_engine("A")
    assert backend.send_to_session("sess-b", "B", session=sb)
    owner = "sess-b" if stale == "session" else "sess-a"
    old = SimpleNamespace(
        session_id=owner,
        _delivery_request_id="old" if stale == "request" else "",
        _partial="过期内容",
        _retry_snapshot=("Timeout", 1, 3, 5),
    )
    engine.get_current_worker = lambda: old
    assert _worker_state(backend, "sess-a", details=details) is None
    old.session_id = "sess-a"
    old._delivery_request_id = svc.snapshot("sess-a")["request_id"]
    assert _worker_state(backend, "sess-a", details=details)
