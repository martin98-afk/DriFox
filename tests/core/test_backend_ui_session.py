# -*- coding: utf-8 -*-
"""ChatBackend UI 会话绑定（P2b UI 接入）。

当前绑定会话的 runner 引擎 = UI 引擎：
  - 引擎事件按会话走服务桥（统一服务订阅 + 活动表），并调用当前 UI 绑定会话的 UI 回调；
  - 切走会话 = UI 回调自动停用（切为无头，run 继续），切回自动恢复 UI 回调；
  - 前后台都由后端合并消息，旧存储在前台仍由 UI 请求保存；
  - 当前会话发送经 ConversationService 派发到该会话 runner。
"""
from __future__ import annotations

import pytest

from plugins.session_events import events as ev
from plugins.session_events.activity import ActivityState
from plugins.session_backend.core.conversation.backend import ChatBackend
from plugins.session_backend.core.conversation.chat_session import ChatSession, SessionManager


class _FakeEngine:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.callbacks: dict = {}
        self.sent: list[tuple[str, dict]] = []
        self.stop_calls: list = []
        self.cleaned = False
        self._streaming = False

    @property
    def is_streaming(self) -> bool:
        return self._streaming

    def set_callback(self, name, cb):
        self.callbacks[name] = cb

    def clear_callbacks(self):
        self.callbacks.clear()

    def send_message(self, text, **kwargs):
        if self._streaming:
            return False
        self.sent.append((text, dict(kwargs)))
        self._streaming = True
        self.emit("stream_started")
        return True

    def stop(self, timeout_ms=None):
        self.stop_calls.append(timeout_ms)
        self._streaming = False
        return []

    def cancel_streaming(self):
        self._streaming = False

    def cleanup(self):
        self.cleaned = True
        self._streaming = False

    def emit(self, name, *args):
        if name in ("stream_finished", "error"):
            self._streaming = False
        cb = self.callbacks.get(name)
        if cb is not None:
            return cb(*args)
        return None


pytestmark = pytest.mark.usefixtures("isolated_conversation_service")


def _make_backend():
    backend = ChatBackend(window_id="win-ui")
    sm = SessionManager()
    backend._session_manager = sm
    session_a = sm.create_new_session()
    session_a.session_id = "sess-a"
    session_a.name = "会话A"
    session_b = ChatSession(name="会话B")
    session_b.session_id = "sess-b"
    sm.sessions.append(session_b)
    engines: dict[str, _FakeEngine] = {}

    def _factory(session):
        eng = _FakeEngine(session.session_id)
        engines[session.session_id] = eng
        return eng

    backend._session_engine_factory = _factory
    svc = backend.bind_service()
    return backend, svc, session_a, session_b, engines


def test_bind_ui_session_routes_events_to_ui_callbacks_and_service(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    ui_got: list = []
    backend.set_all_callbacks({"content_received": lambda text: ui_got.append(text)})

    runner = backend.bind_ui_session("sess-a", sa)

    assert runner is not None
    assert backend._chat_engine is runner.engine
    got: list = []
    svc.subscribe("sess-a", lambda sid, e: got.append(e["type"]))

    runner.engine.emit("content_received", "hello")

    assert ui_got == ["hello"]
    assert ev.STREAM_CHUNK in got


def test_switching_ui_session_detaches_ui_callback_but_keeps_headless_stream(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    ui_got: list = []
    backend.set_all_callbacks({"content_received": lambda text: ui_got.append(text)})
    runner_a = backend.bind_ui_session("sess-a", sa)
    engine_a = runner_a.engine
    assert backend.send_message_to_engine("hi") is True
    engine_a.emit("content_received", "one")
    assert ui_got == ["one"]

    # 切到 B（不停止 A 的流）：A 变无头，UI 回调不再触发
    backend.bind_ui_session("sess-b", sb)
    got_a: list = []
    svc.subscribe("sess-a", lambda sid, e: got_a.append(e["type"]))
    engine_a.emit("content_received", "two")

    assert ui_got == ["one"]
    assert not engine_a.stop_calls
    assert engine_a.is_streaming
    assert ev.STREAM_CHUNK in got_a

    # 切回 A：UI 回调自动恢复
    backend.bind_ui_session("sess-a", sa)
    engine_a.emit("content_received", "three")
    assert ui_got == ["one", "three"]


def test_bound_and_background_sessions_merge_once_before_delivery(qapp):
    backend, svc, sa, sb, engines = _make_backend()

    class _FakeHistory:
        def __init__(self) -> None:
            self.updated: list = []
            self.saved: list = []

        def update_session_by_id(self, sid, messages, **kwargs):
            self.updated.append((sid, list(messages)))
            return True

        def save_session(self, messages, **kwargs):
            self.saved.append((list(messages), kwargs))
            return True

    hm = _FakeHistory()
    backend._history_manager = hm
    ui_messages: list = []
    backend.set_all_callbacks({"messages_updated": lambda msgs: ui_messages.append(list(msgs))})
    runner = backend.bind_ui_session("sess-a", sa)

    # 前台也在后端合并，旧存储仍等待 UI 请求落盘。
    sa.messages.append({"role": "user", "content": "插话", "_turn_id": "t-2"})
    runner.engine.emit("messages_updated", [{"role": "assistant", "content": "done"}])
    assert len(ui_messages) == 1
    assert hm.updated == []
    assert [m.get("content") for m in sa.messages] == ["done", "插话"]

    # 切走后（后台会话）：无头落盘恢复执行
    backend.bind_ui_session("sess-b", sb)
    runner.engine.emit("messages_updated", [{"role": "assistant", "content": "done"}])
    assert hm.updated and hm.updated[-1][0] == "sess-a"
    contents = [m.get("content") for m in sa.messages]
    assert contents == ["done", "插话"]


def test_send_message_to_engine_uses_service_for_bound_session(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner = backend.bind_ui_session("sess-a", sa)

    assert backend.send_message_to_engine("hello") is True

    engine = runner.engine
    assert engine.sent == [("hello", {})]
    row = svc.activity("sess-a")
    assert row is not None and row.state is ActivityState.RUNNING

    engine.emit("stream_finished", "hi")
    assert svc.activity("sess-a") is None


def test_send_message_to_engine_returns_false_when_runner_busy(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner = backend.bind_ui_session("sess-a", sa)
    runner.engine._streaming = True

    assert backend.send_message_to_engine("again") is False
    assert svc.activity("sess-a") is None


def test_send_message_to_engine_blank_text_with_attachments_routes_via_service(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner = backend.bind_ui_session("sess-a", sa)

    ok = backend.send_message_to_engine("", _image_attachments=["a.png"], _raw_input_text="@@")

    assert ok is True
    assert runner.engine.sent == [("", {"_image_attachments": ["a.png"], "_raw_input_text": "@@"})]
    assert svc.activity("sess-a") is not None


@pytest.mark.parametrize("stop", ["cancel_streaming", "stop_streaming"])
def test_parallel_guard_stop_cannot_finish_replacement(qapp, monkeypatch, stop):
    """原引擎在取消中同步收尾，新请求的执行槽不能被旧停止操作清掉。"""
    backend, svc, sa, sb, engines = _make_backend()
    other = backend.bind_ui_session("sess-b", sb).engine
    assert backend.send_message_to_engine("B-1")
    engine = backend.bind_ui_session("sess-a", sa).engine
    assert backend.send_message_to_engine("A-1")
    first = svc.snapshot("sess-a")["request_id"]
    terminal = []

    def next_turn(sid, event):
        if event["type"] in (ev.RUN_FINISHED, ev.RUN_STOPPED) and event.get("request_id") == first:
            terminal.append(event["type"])
            backend.send_to_session(sid, "A-2", request_id="replacement")

    svc.subscribe("sess-a", next_turn)
    monkeypatch.setattr(
        engine, "stop" if stop == "stop_streaming" else stop, lambda **kwargs: engine.emit("stream_finished", "A-1")
    )
    getattr(backend, stop)()
    assert [text for text, _ in engine.sent] == ["A-1", "A-2"]
    assert other.is_streaming and svc.snapshot("sess-b")["running"]
    assert svc.snapshot("sess-a")["request_id"] == "replacement" and engine.is_streaming
    assert terminal == [ev.RUN_STOPPED]


@pytest.mark.parametrize("blocked", ["same", "other", "read"])
def test_parallel_guard_reopen_before_persist(qapp, blocked):
    """A 结束后再打开，落盘线程还在写 A 或另一会话 B，旧历史不能替换最新一轮。"""
    from threading import Event

    from plugins.session_backend.services.clients import Client

    backend, svc, sa, sb, engines = _make_backend()
    entered, release, reading = Event(), Event(), Event()

    class SlowHistory:
        writes_message_log = True

        def update_session_by_id(self, sid, messages, **kwargs):
            entered.set()
            release.wait(5)
            return True

        def get_session_by_session_id(self, sid, **kwargs):
            record = {"session_id": sid, "title": sid, "messages": [{"role": "user", "content": "问题A"}]}
            if blocked == "read" and reading.is_set():
                # 读取已拿到旧记录，但写线程在反序列化完成前刚好提交了最终回答。
                release.set()
                with backend._runner_persist_condition:
                    assert backend._runner_persist_condition.wait_for(lambda: not backend._runner_persist_worker_running, 3)
            return record

    backend._history_manager = SlowHistory()
    engine = backend.bind_ui_session("sess-a", sa).engine
    assert backend.send_message_to_engine("问题A")
    backend.bind_ui_session("sess-b", sb)
    assert backend.send_message_to_engine("问题B")
    try:
        if blocked == "other":
            engines["sess-b"].emit("messages_updated", [{"role": "user", "content": "问题B"}])
            assert entered.wait(2)
        engine.emit("messages_updated", [
            {"role": "user", "content": "问题A"}, {"role": "assistant", "content": "最终回答A"},
        ])
        assert entered.wait(2)
        engine.emit("stream_finished", "最终回答A")
        assert not svc.snapshot("sess-a")["running"]
        assert backend.session_removal_busy("sess-a")
        from types import SimpleNamespace

        client = SimpleNamespace(backend=backend, _background_runner=lambda sid: None)
        reading.set()
        current = Client.command(client, "restore_history", "sess-a")
        assert [m["content"] for m in current.messages] == ["问题A", "最终回答A"]
        assert engines["sess-b"].is_streaming
    finally:
        release.set()
        with backend._runner_persist_condition:
            assert backend._runner_persist_condition.wait_for(lambda: not backend._runner_persist_worker_running, 3)


def test_parallel_guard_question_changed_while_answering(qapp, monkeypatch):
    """处理上一个答案时同步发出下一题，上一题的收尾不得把新题清掉。"""
    backend, svc, sa, sb, engines = _make_backend()
    engine = backend.bind_ui_session("sess-a", sa).engine
    assert backend.send_message_to_engine("提问")
    engine.emit("question_asked", "old", [{"question": "旧题"}])
    backend.bind_ui_session("sess-b", sb)
    assert backend.send_message_to_engine("B继续执行")
    received = []

    def next_question(answer):
        received.append(answer)
        engine.emit("question_asked", "new", [{"question": "新题"}])

    monkeypatch.setattr(engine, "provide_question_answer", next_question, raising=False)
    assert backend.provide_question_answer("第一题答案", session_id="sess-a", call_id="old")
    assert (svc.snapshot("sess-a")["pending"] or {}).get("call_id") == "new"
    assert not backend.provide_question_answer("旧卡迟到", session_id="sess-a", call_id="old")
    assert received == ["第一题答案"] and engines["sess-b"].is_streaming


@pytest.mark.parametrize("next_kind", ["approval", "same_id", "question", "finished"])
def test_decision_returns_after_engine_advanced(qapp, monkeypatch, next_kind):
    """同步回调可能在引擎返回前打开下一张卡或结束本轮。"""
    backend, service, session, _, _ = _make_backend()
    sid = session.session_id
    runner = backend.bind_ui_session(sid, session)
    assert runner is not None
    engine = runner.engine
    assert backend.send_message_to_engine("连续交互")
    engine.emit("permission_approval_requested", "first", "read", {"path": "a"})
    expected = []
    next_id = "first" if next_kind == "same_id" else "second"

    def advance(*_args):
        if next_kind == "question":
            engine.emit("question_asked", next_id, [{"question": "继续吗"}])
        elif next_kind == "finished":
            engine.emit("stream_finished", "完成")
        else:
            engine.emit("permission_approval_requested", next_id, "read", {"path": "b"})
        expected.append(service.snapshot(sid))
        return True

    monkeypatch.setattr(engine, "decide_tool_permission", advance, raising=False)
    assert backend.decide_tool_permission("first", "deny", session_id=sid)
    assert service.snapshot(sid) == expected[0]
    if next_kind in ("approval", "same_id"):
        assert backend.approval_state(sid, next_id)
    else:
        assert not backend.approval_state(sid, "first")


def test_question_reused_call_id_during_answer_preserves_next_question(qapp, monkeypatch):
    backend, service, session, _, _ = _make_backend()
    sid = session.session_id
    runner = backend.bind_ui_session(sid, session)
    assert runner is not None
    engine = runner.engine
    assert backend.send_message_to_engine("提问")
    engine.emit("question_asked", "same", [{"question": "第一题"}])

    def advance(answer):
        engine.emit("question_asked", "same", [{"question": "第二题"}])

    monkeypatch.setattr(engine, "provide_question_answer", advance, raising=False)
    assert backend.provide_question_answer("第一题答案", session_id=sid, call_id="same")
    assert service.snapshot(sid)["pending"]["question"] == "第二题"
    row = service.activity(sid)
    assert row is not None and row.state is ActivityState.WAITING_ANSWER


def test_stop_streaming_publishes_run_stopped_to_service(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner = backend.bind_ui_session("sess-a", sa)
    assert backend.send_message_to_engine("hi") is True
    assert svc.activity("sess-a").state is ActivityState.RUNNING

    backend.stop_streaming(timeout_ms=10)

    assert runner.engine.stop_calls
    assert svc.activity("sess-a") is None


def test_hook_messages_update_falls_back_to_ui_callback_without_engine(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    ui_got: list = []
    backend.set_all_callbacks({"messages_updated": lambda msgs: ui_got.append(list(msgs))})
    backend._ui_session_id = "sess-a"  # UI 绑定但会话引擎尚未创建（延迟创建窗口）
    sa.messages.append({"role": "user", "content": "hook msg", "_hook_event": "SessionStart"})

    backend._on_hook_messages_changed()

    assert ui_got and [m["content"] for m in ui_got[-1]] == ["hook msg"]


def test_ui_bound_session_is_pinned_and_switched_one_releases_on_sweep(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner_a = backend.bind_ui_session("sess-a", sa)
    runner_b = backend.bind_ui_session("sess-b", sb)

    freed = svc.sweep(now=10**12)

    assert "sess-a" in freed and "sess-b" not in freed
    assert runner_a.engine.cleaned
    assert not runner_b.engine.cleaned
    assert svc.runner_of("sess-b") is runner_b
    assert backend.session_runner("sess-b") is runner_b


def test_set_current_session_tracks_ui_binding_without_creating_engines(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner_a = backend.bind_ui_session("sess-a", sa)
    engine_a = runner_a.engine
    assert backend.send_message_to_engine("hi") is True
    engine_a.emit("stream_started")

    backend.set_current_session(sb)

    assert backend._ui_session_id == "sess-b"
    assert backend._chat_engine is None  # 未就绪（无 tool_resources）：等延迟批/发送兜底
    assert engine_a.is_streaming  # 不停止切走会话的 run
    assert len(engines) == 1

    backend.set_current_session(sa)
    assert backend._chat_engine is engine_a


def test_snapshot_carries_pending_permission_until_decided(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner = backend.bind_ui_session("sess-a", sa)
    backend.send_message_to_engine("hi")
    engine = runner.engine

    engine.emit("permission_approval_requested", "call-1", "bash", {"cmd": "ls"})
    snap = svc.snapshot("sess-a")
    assert snap["pending"]["type"] == ev.PERMISSION_REQUESTED
    assert snap["pending"]["call_id"] == "call-1"
    assert snap["pending"]["name"] == "bash"
    assert snap["pending"]["arguments"] == {"cmd": "ls"}

    svc.publish("sess-a", ev.PERMISSION_DECIDED, {"call_id": "call-1", "approved": True})
    assert svc.snapshot("sess-a")["pending"] is None


def test_snapshot_carries_full_question_payload_for_restore(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner = backend.bind_ui_session("sess-a", sa)
    backend.send_message_to_engine("hi")
    questions = [{"question": "继续吗？", "options": ["是", "否"]}]

    runner.engine.emit("question_asked", "call-2", questions, {"multi": False})

    snap = svc.snapshot("sess-a")
    pending = snap["pending"]
    assert pending["type"] == ev.QUESTION_REQUESTED
    assert pending["call_id"] == "call-2"
    assert pending["questions"] == questions
    assert pending["extra"] == {"multi": False}

    runner.engine.emit("stream_finished", "done")
    assert svc.snapshot("sess-a")["pending"] is None


def test_forget_session_clears_pending_interaction(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner = backend.bind_ui_session("sess-a", sa)
    backend.send_message_to_engine("hi")
    runner.engine.emit("permission_approval_requested", "call-1", "bash", {"cmd": "ls"})

    svc.forget_session("sess-a")

    assert svc.snapshot("sess-a")["pending"] is None


def test_default_session_engine_factory_does_not_reenter_ensure_deferred():
    """默认引擎工厂兜底只补组件：重入 ensure_deferred_components 会递归并多建孤儿引擎。"""
    import inspect

    from plugins.session_backend.core.conversation.backend import ChatBackend

    src = inspect.getsource(ChatBackend._default_session_engine_factory)
    assert "ensure_deferred_components()" not in src


def test_stream_started_project_uses_session_project_not_window(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend._current_project = "窗口项目"
    sa.originating_project = "会话项目"
    backend.bind_ui_session("sess-a", sa)

    backend.send_message_to_engine("hi")

    row = svc.activity("sess-a")
    assert row is not None and row.project == "会话项目"


def test_stream_started_project_falls_back_to_window_project(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend._current_project = "窗口项目"
    backend.bind_ui_session("sess-a", sa)

    backend.send_message_to_engine("hi")

    row = svc.activity("sess-a")
    assert row is not None and row.project == "窗口项目"


def test_send_queues_when_parallel_limit_full_then_dispatches(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    svc.policy.max_parallel_runs = 1
    ra = backend.bind_ui_session("sess-a", sa)
    assert backend.send_message_to_engine("hi") is True
    assert svc.activity("sess-a") is not None

    backend.bind_ui_session("sess-b", sb)
    assert backend.send_message_to_engine("yo") is True

    # B 排队：并行槽被 A 占满，尚未启动
    assert engines["sess-b"].sent == []
    assert svc.activity("sess-b") is None
    assert svc.snapshot("sess-b")["queued"] == 1

    # A 结束 → 服务自动派发 B
    ra.engine.emit("stream_finished", "done")
    assert engines["sess-b"].sent == [("yo", {})]
    assert svc.activity("sess-b") is not None


def test_cancel_streaming_clears_service_slot_and_allows_next_send(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    runner = backend.bind_ui_session("sess-a", sa)
    assert backend.send_message_to_engine("hi") is True
    assert svc.activity("sess-a") is not None

    backend.cancel_streaming()

    assert svc.activity("sess-a") is None
    assert svc.snapshot("sess-a")["running"] is False
    # 引擎已取消（fake cancel_streaming 置 _streaming False）→ 可再次发送
    assert backend.send_message_to_engine("again") is True
    assert [t for t, _ in runner.engine.sent] == ["hi", "again"]


def test_cancel_streaming_drops_queued_request(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    svc.policy.max_parallel_runs = 1
    ra = backend.bind_ui_session("sess-a", sa)
    backend.send_message_to_engine("hi")
    backend.bind_ui_session("sess-b", sb)
    assert backend.send_message_to_engine("yo") is True
    assert svc.snapshot("sess-b")["queued"] == 1

    backend.cancel_streaming()  # 前台 B 排队中，用户点停止

    assert svc.snapshot("sess-b")["queued"] == 0
    assert svc.activity("sess-b") is None
    ra.engine.emit("stream_finished", "done")  # 槽空出后 B 的排队已取消，不会启动
    assert engines["sess-b"].sent == []
    assert svc.activity("sess-b") is None


def test_send_message_to_engine_aligns_stale_ui_binding_to_target_session(qapp):
    """UI 显示会话 A 但 backend 绑定停在 B：发送必须对齐到 A，不能发给 B。"""
    backend, svc, sa, sb, engines = _make_backend()
    backend.bind_ui_session("sess-a", sa)
    backend.bind_ui_session("sess-b", sb)
    assert backend._ui_session_id == "sess-b"

    sent = backend.send_message_to_engine("hi", _target_session_id="sess-a")

    assert sent is True
    assert engines["sess-a"].sent == [("hi", {})]
    assert engines["sess-b"].sent == []
    assert backend._ui_session_id == "sess-a"
    assert backend._chat_engine is engines["sess-a"]
    assert svc.activity("sess-a") is not None
    assert svc.activity("sess-b") is None


def test_send_message_to_engine_realigns_runner_when_chat_engine_is_foreign(qapp):
    """runner(A) 存在但 _chat_engine 是 B 的引擎：必须走 A 的 runner，绝不直发 B 引擎。"""
    backend, svc, sa, sb, engines = _make_backend()
    runner_a = backend.bind_ui_session("sess-a", sa)
    backend.bind_ui_session("sess-b", sb)
    # 模拟错位：绑定回到 A，但 _chat_engine 仍指向 B 的引擎
    backend._ui_session_id = "sess-a"
    backend._chat_engine = engines["sess-b"]

    sent = backend.send_message_to_engine("hi")

    assert sent is True
    assert engines["sess-a"].sent == [("hi", {})]
    assert engines["sess-b"].sent == []
    assert backend._chat_engine is runner_a.engine


def test_send_message_with_ui_binding_refuses_foreign_chat_engine_when_runner_missing(qapp):
    """有 UI 绑定但会话 runner 无法重建：拒绝发送，不得回退到别的会话的 _chat_engine。"""
    backend, svc, sa, sb, engines = _make_backend()
    backend.bind_ui_session("sess-a", sa)
    backend.bind_ui_session("sess-b", sb)
    foreign = engines["sess-b"]
    # 会话对象从 session_manager 移除 + 无历史管理器 → ensure_session_runner 无法重建
    backend._session_manager.sessions = []
    backend._session_runners.pop("sess-a", None)
    backend._ui_session_id = "sess-a"
    backend._chat_engine = foreign

    sent = backend.send_message_to_engine("hi")

    assert sent is False
    assert foreign.sent == []


def test_track_ui_session_rebinds_ui_subscription(qapp):
    """set_current_session/switch_session 走 _track_ui_session：UI 订阅必须跟随新会话。"""
    backend, svc, sa, sb, engines = _make_backend()
    backend.bind_ui_session("sess-a", sa)

    backend.set_current_session(sb)

    sub = backend._ui_subscription
    assert sub is not None and sub.session_id == "sess-b"
    freed = svc.sweep(now=10**12)
    assert "sess-a" in freed and "sess-b" not in freed


def test_background_tool_result_notifies_without_ui_callback(qapp):
    """后台会话工具结果：不调 UI 回调，改发 background_tool_result 供 UI 层收集。"""
    backend, svc, sa, sb, engines = _make_backend()
    ui_got: list = []
    backend.set_all_callbacks({"tool_result_received": lambda *a: ui_got.append(a)})
    bg_got: list = []
    backend.background_tool_result.connect(lambda *a: bg_got.append(a))
    runner_a = backend.bind_ui_session("sess-a", sa)
    backend.ensure_session_runner("sess-b", sb)

    # 当前 UI 绑定 sess-a：走 UI 回调，不发后台通知
    runner_a.engine.emit("tool_result_received", "call-a", "edit", {}, {"success": True})
    assert len(ui_got) == 1
    assert bg_got == []

    # 切到 sess-b 后 sess-a 转后台（无头）：UI 回调不再执行，发后台通知
    backend.bind_ui_session("sess-b", sb)
    runner_a.engine.emit("tool_result_received", "call-bg", "edit", {}, {"success": True})
    assert len(ui_got) == 1
    assert bg_got == [("sess-a", "call-bg", "edit", {"success": True})]


@pytest.mark.parametrize("kind", ["command", "skill"])
def test_cancelling_queued_send_does_not_inject_prompt_in_next_turn(qapp, kind):
    from types import SimpleNamespace

    from plugins.session_backend.services.clients import Client

    backend, svc, sa, sb, engines = _make_backend()
    svc.policy.max_parallel_runs = 1
    backend.bind_ui_session("sess-a", sa)
    assert backend.send_message_to_engine("占用并行槽")
    backend.bind_ui_session("sess-b", sb)
    client = SimpleNamespace(backend=backend)
    prompt = {kind: {"prompt_text": "只给取消的请求"}}
    assert Client.command(client, "send_message_to_engine", "排队", _target_session_id="sess-b", _turn_context=prompt)
    assert svc.snapshot("sess-b")["queued"] == 1
    backend.cancel_streaming()
    engines["sess-a"].emit("stream_finished", "完成")
    assert backend.send_message_to_engine("下一轮")
    assert engines["sess-b"].sent == [("下一轮", {})]
    assert "_pending_" + kind not in sb.metadata


@pytest.mark.parametrize("kind", ["command", "skill"])
def test_queued_send_keeps_its_own_prompt_until_dispatch(qapp, kind):
    from types import SimpleNamespace

    from plugins.session_backend.services.clients import Client

    backend, svc, sa, sb, engines = _make_backend()
    svc.policy.max_parallel_runs = 1
    backend.bind_ui_session("sess-a", sa)
    assert backend.send_message_to_engine("先运行")
    backend.bind_ui_session("sess-b", sb)
    prompt = {kind: {"prompt_text": "仅本轮"}}
    client = SimpleNamespace(backend=backend)
    assert Client.command(client, "send_message_to_engine", "排队", _target_session_id="sess-b", _turn_context=prompt)
    assert svc.snapshot("sess-b")["queued"] == 1
    assert "_pending_" + kind not in sb.metadata
    engines["sess-a"].emit("stream_finished", "完成")
    assert engines["sess-b"].sent == [("排队", {"_turn_prompt": prompt})]


def test_management_refresh_checks_current_session_authorization_and_idle(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.session_backend import dependencies

    opt_in = SimpleNamespace(value=False)
    monkeypatch.setattr(dependencies, "base_settings", lambda: SimpleNamespace(ai_capability_management=opt_in))
    registry = Mock()
    registry.has.return_value = True
    monkeypatch.setattr(dependencies, "tools_registry", lambda: registry)
    service = Mock()
    service.refresh_idle_session_version.return_value = True
    backend = SimpleNamespace(
        _ui_session_id="current",
        owns_session=lambda sid: sid == "current",
        session_removal_busy=Mock(return_value=False),
        _service_instance=lambda: service,
        session_runner=Mock(return_value=SimpleNamespace(engine=Mock())),
    )
    refresh = ChatBackend.refresh_management_session
    assert not refresh(backend, "other")
    assert not refresh(backend, "current")
    opt_in.value = True
    backend.session_removal_busy.return_value = True
    assert not refresh(backend, "current")
    backend.session_removal_busy.return_value = False
    registry.has.return_value = False
    assert not refresh(backend, "current")
    service.refresh_idle_session_version.assert_not_called()
    registry.has.return_value = True
    assert refresh(backend, "current")
    service.refresh_idle_session_version.assert_called_once_with("current")
    backend.session_runner.return_value.engine.invalidate_tools_snapshot.assert_called_once_with("current")
