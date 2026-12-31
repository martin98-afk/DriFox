# -*- coding: utf-8 -*-
"""繁忙发送派发加固测试（2026-09-13）

场景：UI 的 _is_streaming 在流式收尾阶段领先于 worker（worker 已退出、
finished_with_content 尚未派发）。此时按「繁忙」处理会把消息放进无人消费的
队列——插话进 hook 队列无人消费、排队等不到 _on_stream_finished 的续发调度，
表现为「发了消息 AI 无响应」。

加固：_dispatch_busy_send 延迟一 tick 用 worker 真实状态（engine.is_streaming）
复核，worker 已退出时复位滞后标志并改走新一轮发送。
"""

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from tests.main_window_source import method_module


def _make_widget(*, ui_streaming: bool, engine_streaming):
    """构造最小 widget：__new__ 绕过 Qt 初始化，仅注入判定链路依赖的属性"""
    w = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    engine = None if engine_streaming is None else type("E", (), {"is_streaming": engine_streaming})()
    w.backend = type("B", (), {"engine_state": engine})()
    w._is_streaming = ui_streaming
    from unittest.mock import Mock

    w.session_manager = Mock()
    w._is_destroyed = False
    w._toggle_send_stop = lambda flag: None
    w._clear_input_area = lambda: None
    w._clear_attachments = lambda: None
    w._pending_message_queue = []
    w._deferred_send_pending = 0
    return w


class TestWorkerActuallyBusy:
    def test_engine_streaming_counts_as_busy(self):
        w = _make_widget(ui_streaming=False, engine_streaming=True)
        assert OpenAIChatToolWindow._worker_actually_busy(w) is True

    def test_stale_ui_flag_is_not_busy(self):
        """worker 已退出（engine 不忙）→ 非繁忙，即便 UI 标志仍为 True"""
        w = _make_widget(ui_streaming=True, engine_streaming=False)
        assert OpenAIChatToolWindow._worker_actually_busy(w) is False

    def test_missing_engine_falls_back_to_ui_flag(self):
        """engine 不可用 → 退回 UI 标志（保守判繁忙）"""
        w = _make_widget(ui_streaming=True, engine_streaming=None)
        assert OpenAIChatToolWindow._worker_actually_busy(w) is True


class TestScheduleBusySend:
    def test_single_shot_receives_wrapped_callable(self, monkeypatch):
        """QTimer.singleShot 参数形式回归（2026-09-13 实测 TypeError）

        PySide6 的 singleShot 只接受 (msec, receiver, callable)，业务参数直传会抛
        「singleShot expected at most 4 arguments, got 6」——必须包在 lambda/partial 内。
        """
        captured: dict = {}

        def fake_single_shot(msec, callable_obj=None, *extra):
            captured["msec"] = msec
            captured["fn"] = callable_obj
            captured["extra"] = extra

        timer = type("FakeQTimer", (), {"singleShot": staticmethod(fake_single_shot)})
        monkeypatch.setattr(method_module("_schedule_busy_send"), "QTimer", timer)
        w = _make_widget(ui_streaming=True, engine_streaming=True)

        OpenAIChatToolWindow._schedule_busy_send(w, "文本", ["a.png"], "queue", True)

        assert captured["msec"] == 0
        assert captured["extra"] == (), "业务参数不能作为 singleShot 位置参数直传"
        assert callable(captured["fn"])
        dispatched = []
        w._dispatch_busy_send = lambda *args: dispatched.append(args)
        captured["fn"]()
        w.session_manager.get_current_session.return_value = object()
        captured["fn"]()
        assert dispatched == [("文本", ["a.png"], "queue", True, None)]


class TestDispatchBusySend:
    def test_idle_worker_routes_to_new_round_with_flag_reset(self):
        """worker 已结束：复位滞后标志，消息按新一轮发送（而非入队孤儿）"""
        w = _make_widget(ui_streaming=True, engine_streaming=False)
        calls: dict = {}
        w._continue_from_entry = lambda entry: calls.setdefault("entry", entry)
        w._enqueue_pending_message = lambda t, i: calls.setdefault("queue", (t, i))
        w._interject_message = lambda t, i: calls.setdefault("interject", (t, i))

        OpenAIChatToolWindow._dispatch_busy_send(w, "迟到的消息", ["a.png"], "queue", True)

        assert calls["entry"]["text"] == "迟到的消息"
        assert calls["entry"]["image_paths"] == ["a.png"]
        assert "queue" not in calls
        assert "interject" not in calls
        assert w._is_streaming is False

    def test_busy_worker_keeps_queue_route(self):
        """worker 真忙：按设置项路由（queue → 排队），注入标记随条目保留"""
        w = _make_widget(ui_streaming=True, engine_streaming=True)
        calls: dict = {}
        w._continue_from_entry = lambda entry: calls.setdefault("entry", entry)
        w._enqueue_pending_message = lambda t, i, h=None: calls.setdefault("queue", (t, i, h))

        OpenAIChatToolWindow._dispatch_busy_send(w, "排队消息", [], "queue", False, "SubAgentFinished")

        assert calls["queue"][0] == "排队消息"
        assert calls["queue"][2] == "SubAgentFinished"
        assert "entry" not in calls

    def test_busy_worker_keeps_interject_route(self):
        """worker 真忙：interject → 插话注入"""
        w = _make_widget(ui_streaming=True, engine_streaming=True)
        calls: dict = {}
        w._continue_from_entry = lambda entry: calls.setdefault("entry", entry)
        w._interject_message = lambda t, i: calls.setdefault("interject", (t, i))

        OpenAIChatToolWindow._dispatch_busy_send(w, "插话消息", [], "interject", True)

        assert calls["interject"][0] == "插话消息"
        assert "entry" not in calls

    def test_pending_send_counts_as_busy(self):
        """在途 send（已登记 defer、engine 未启动）不得判为「worker 已结束」

        复现现场（2026-11-23 13:57:03）：两个定时任务同一 drain 出队
        actions=['send', 'send']，第一条 defer 未执行时第二条复核拿到
        engine.is_streaming=False → 误判 worker 已退出 → 重开新一轮，
        第二次 execute 撞 Already streaming 并把 UI 回滚成空闲态。
        """
        w = _make_widget(ui_streaming=True, engine_streaming=False)
        w._deferred_send_pending = 1
        calls: dict = {}
        w._continue_from_entry = lambda entry: calls.setdefault("entry", entry)
        w._enqueue_pending_message = lambda t, i, h=None: calls.setdefault("queue", (t, i, h))

        OpenAIChatToolWindow._dispatch_busy_send(w, "第二条定时任务", [], "queue", False)

        assert calls["queue"][0] == "第二条定时任务"
        assert "entry" not in calls
        assert w._is_streaming is True, "在途 send 期间不得复位流式标志"


def test_busy_team_mail_keeps_task_identity_in_authoritative_followup_queue(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.session_backend.core.conversation.service import ConversationService
    from plugins.session_events import events as ev

    started = []
    runner = SimpleNamespace(start=lambda request: started.append(request) or True)
    svc = ConversationService()
    sid = "member"
    svc.attach_runner(sid, runner)
    first = svc.send(sid, "initial")
    assert len(started) == 1

    # 仅替换真实模型 runner，前端排队、协议字段过滤及后端调度走实际实现。
    class Backend:
        queue_message = ChatBackend.queue_message
        edit_queued = ChatBackend.edit_queued
        send_to_session = ChatBackend.send_to_session
        _followup_options = staticmethod(ChatBackend._followup_options)

        def owns_session(self, value):
            return value == sid

        def _service_instance(self):
            return svc

        def _reserve_session_send(self, value):
            return nullcontext(True)

        def ensure_session_runner(self, value, session):
            return runner

    warnings = []
    monkeypatch.setattr(
        method_module("_dispatch_busy_send").InfoBar, "warning", lambda **kwargs: warnings.append(kwargs)
    )
    host = SimpleNamespace(
        backend=Backend(), _current_session_id=sid, _pending_message_queue=[],
        _refresh_queue_card=lambda: None, _worker_actually_busy=lambda: True, _deferred_send_pending=0,
    )
    host._enqueue_pending_message = lambda *a, **k: OpenAIChatToolWindow._enqueue_pending_message(host, *a, **k)
    host._queue_payload = lambda entry: OpenAIChatToolWindow._queue_payload(host, entry)
    envelope = {
        "id": "mail-1", "from_agent": "leader", "from_window": "leader-window", "to_window": sid,
        "team_task_id": "task-1", "assignment": True,
    }
    mail = {**envelope, "body": "not duplicated in envelope"}
    OpenAIChatToolWindow._dispatch_busy_send(
        host, "任务邮件正文", [], "interject", True, "TeamMail", input_meta={"_team_mail": mail}
    )
    entry = host._pending_message_queue[0]
    rid = entry["id"]
    assert entry["state"] == "queued" and not warnings
    assert svc.snapshot(sid)["pending_turn_ids"] == [rid]
    assert len(started) == 1

    # 同回执重试、编辑均沿用 request_id / turn_id，不额外派发邮件。
    assert host.backend.queue_message(sid, rid, *host._queue_payload(entry))
    assert svc.snapshot(sid)["pending_turn_ids"] == [rid]
    OpenAIChatToolWindow._on_queue_edit_requested(host, rid, "修改后的任务邮件")
    assert not warnings
    svc.publish(sid, ev.RUN_FINISHED, {"request_id": first, "ok": True})
    assert len(started) == 2
    request = started[-1]
    assert request.request_id == rid and request.extra["_turn_id"] == rid
    assert request.followup and request.content == "修改后的任务邮件"
    assert request.extra["_hook_event"] == "TeamMail"
    assert request.extra["_team_mail"] == envelope
    assert host.backend.queue_message(sid, rid, *host._queue_payload(entry))
    assert len(started) == 2
    svc.publish(sid, ev.RUN_FINISHED, {"request_id": rid, "ok": True})


def test_followup_options_reject_invalid_mail_and_unknown_fields():
    import pytest

    from plugins.session_backend.core.conversation.backend import ChatBackend

    ordinary = {"_raw_input_text": "text", "_image_attachments": ["img.png"], "_session_refs": []}
    assert ChatBackend._followup_options(ordinary) == ordinary
    for options in (
        {"_team_mail": {"id": "mail"}, "_hook_event": "PostUserMessage"},
        {"_team_mail": {}, "_hook_event": "TeamMail"},
        {"_team_mail": {"id": "mail"}, "_hook_event": "TeamMail", "_llm_config": {}},
    ):
        with pytest.raises(ValueError):
            ChatBackend._followup_options(options)

def test_busy_prompts_are_frozen_per_request_and_retry_keeps_identity(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_backend.core.conversation.service import ConversationService
    from plugins.session_events import events as ev

    started = []
    runner = SimpleNamespace(start=lambda request: started.append(request) or True)
    svc = ConversationService()
    session = ChatSession("queued prompts")
    sid = session.session_id
    svc.attach_runner(sid, runner)
    first = svc.send(sid, "initial")

    class Backend:
        edit_queued = ChatBackend.edit_queued
        send_to_session = ChatBackend.send_to_session
        _followup_options = staticmethod(ChatBackend._followup_options)
        reject = True

        def owns_session(self, value):
            return value == sid

        def _service_instance(self):
            return svc

        def _reserve_session_send(self, value):
            return nullcontext(True)

        def ensure_session_runner(self, value, session):
            return runner

        def queue_message(self, *args, **kwargs):
            if self.reject:
                self.reject = False
                return False
            return ChatBackend.queue_message(self, *args, **kwargs)

    callbacks, warnings = [], []
    monkeypatch.setattr(method_module("_schedule_busy_send").QTimer, "singleShot", lambda _, fn: callbacks.append(fn))
    monkeypatch.setattr(
        method_module("_dispatch_busy_send").InfoBar, "warning", lambda **kwargs: warnings.append(kwargs)
    )
    host = SimpleNamespace(
        backend=Backend(), session_manager=SimpleNamespace(get_current_session=lambda: session),
        _current_session_id=sid, _pending_message_queue=[], _refresh_queue_card=lambda: None,
        _worker_actually_busy=lambda: True, _deferred_send_pending=0, _is_destroyed=False,
        _take_busy_turn_prompt=OpenAIChatToolWindow._take_busy_turn_prompt,
        _restore_busy_turn_prompt=OpenAIChatToolWindow._restore_busy_turn_prompt,
    )
    host._dispatch_busy_send = lambda *a, **k: OpenAIChatToolWindow._dispatch_busy_send(host, *a, **k)
    host._enqueue_pending_message = lambda *a, **k: OpenAIChatToolWindow._enqueue_pending_message(host, *a, **k)
    host._queue_payload = lambda entry: OpenAIChatToolWindow._queue_payload(host, entry)

    skill = {"name": "audit", "content": "unique skill", "workspace": "/workspace", "remainder": "old"}
    command = {"command_name": "review", "prompt_text": "unique command", "remainder": ""}
    session.metadata["_pending_skill"] = skill
    OpenAIChatToolWindow._schedule_busy_send(host, "/audit old", [], "queue", True)
    assert "_pending_skill" not in session.metadata
    session.metadata["_pending_command"] = command
    OpenAIChatToolWindow._schedule_busy_send(host, "/review", [], "queue", True)
    assert "_pending_command" not in session.metadata
    # 两个定时回调执行前没有任何提示词残留；后续普通输入不能误消费它们。
    OpenAIChatToolWindow._schedule_busy_send(host, "ordinary", [], "queue", True)
    for fn in callbacks:
        fn()
    skill_entry, command_entry, plain_entry = host._pending_message_queue
    assert skill_entry["state"] == "failed" and skill_entry["turn_prompt"] == {"skill": skill}
    assert command_entry["state"] == plain_entry["state"] == "queued"
    assert "turn_prompt" not in plain_entry and not session.metadata

    # 后端拒绝后仍保留原条目和提示词；同 ID 重试不会重复排队。
    rid = skill_entry["id"]
    assert host.backend.queue_message(sid, rid, *host._queue_payload(skill_entry))
    assert host.backend.queue_message(sid, rid, *host._queue_payload(skill_entry))
    skill_entry["state"] = "queued"
    OpenAIChatToolWindow._on_queue_edit_requested(host, rid, "/audit new")
    assert svc.snapshot(sid)["pending_turn_ids"] == [command_entry["id"], plain_entry["id"], rid]
    svc.publish(sid, ev.RUN_FINISHED, {"request_id": first, "ok": True})
    assert started[-1].extra["_turn_prompt"] == {"command": command}
    svc.publish(sid, ev.RUN_FINISHED, {"request_id": command_entry["id"], "ok": True})
    assert started[-1].content == "ordinary" and "_turn_prompt" not in started[-1].extra
    svc.publish(sid, ev.RUN_FINISHED, {"request_id": plain_entry["id"], "ok": True})
    assert started[-1].request_id == rid and started[-1].extra["_turn_id"] == rid
    assert started[-1].extra["_turn_prompt"] == {"skill": {**skill, "remainder": "new"}}
    assert len(started) == 4 and len(warnings) == 1
    svc.publish(sid, ev.RUN_FINISHED, {"request_id": rid, "ok": True})


def test_followup_turn_prompt_validates_shape_and_does_not_cross_team_mail():
    import pytest
    from plugins.session_backend.core.conversation.backend import ChatBackend

    command = {"command_name": "review", "prompt_text": "body"}
    assert ChatBackend._followup_options({"_turn_prompt": {"command": command}}) == {
        "_turn_prompt": {"command": command}
    }
    for bad in (
        {"_turn_prompt": {}},
        {"_turn_prompt": {"command": command, "skill": {"name": "x", "content": "x"}}},
        {"_turn_prompt": {"command": {**command, "unknown": "x"}}},
        {"_turn_prompt": {"skill": {"name": "x", "content": 1}}},
        {"_turn_prompt": {"command": command}, "_hook_event": "TeamMail", "_team_mail": {"id": "m"}},
    ):
        with pytest.raises(ValueError):
            ChatBackend._followup_options(bad)
