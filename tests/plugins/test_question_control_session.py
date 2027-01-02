# -*- coding: utf-8 -*-
"""question.control 能力的会话级路由：后台会话快照/提交答案/倒计时只作用当前卡。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend.capabilities import ui_core
from drifox_zero.capabilities.registry import CapabilityRegistry


def _bind_interactions(win, pending):
    backend = win.backend
    backend.selected_session_id = win._current_session_id
    backend.owns_session = lambda sid: sid in ("sess-a", "sess-bg")

    def read(*, session_id):
        if session_id == "sess-bg" and pending:
            return dict(pending, request_id="r", session_id=session_id)
        if session_id == "sess-a" and getattr(win, "_manual_permission_id", ""):
            return dict(type="permission_requested", call_id="same", request_id="manual", session_id=session_id)
        return {}

    backend.pending_interaction = read
    backend.respond_interaction = Mock(return_value={"accepted": True})


def _make_pool(monkeypatch, *, current_session="sess-a", card_id="", pending=None):
    session_a = SimpleNamespace(session_id="sess-a")
    session_bg = SimpleNamespace(session_id="sess-bg")
    backend = SimpleNamespace(
        _ui_session_id=current_session,
        _session_by_id=lambda sid: session_bg if sid == "sess-bg" else session_a,
        session_snapshot=lambda sid: {"pending": pending} if pending and sid == "sess-bg" else {},
    )
    win = SimpleNamespace(
        _window_id="w1",
        _current_session_id=current_session,
        _question_tool_call_id=card_id,
        backend=backend,
        session_manager=SimpleNamespace(
            get_all_sessions=lambda: [session_a, session_bg],
            get_current_session=lambda: session_bg if current_session == "sess-bg" else session_a,
        ),
        question_control_snapshot=Mock(return_value={"tool_call_id": "q-bg", "questions": [{"question": "继续吗"}]}),
        question_control_answer=Mock(return_value=True),
        question_control_countdown=Mock(return_value=True),
        question_control_stop_countdown=Mock(return_value=True),
    )
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: win if wid == "w1" else None)
    registry = CapabilityRegistry()
    ctx = SimpleNamespace(plugin="system-question", registry=registry)
    _bind_interactions(win, pending)
    pool = {"question.control": ui_core._question_control(win, ctx)}
    return pool, win


def test_background_snapshot_routes_by_session(monkeypatch):
    pool, win = _make_pool(monkeypatch, pending=dict(type="question_requested", call_id="q-bg"))
    snap = pool["question.control"]["snapshot"](window_id="w1", session_id="sess-bg")
    assert snap["tool_call_id"] == "q-bg"
    win.question_control_snapshot.assert_not_called()
    assert snap["request_id"] == "r"


def test_background_answer_requires_matching_pending_call_id(monkeypatch):
    pending = {"type": "question_requested", "call_id": "q-bg", "questions": [{"question": "继续吗"}]}
    pool, win = _make_pool(monkeypatch, pending=pending)
    api = pool["question.control"]
    assert api["answer"]("跳过", window_id="w1", session_id="sess-bg", call_id="wrong") is False
    win.backend.respond_interaction.assert_not_called()

    assert api["answer"]("跳过", window_id="w1", session_id="sess-bg", call_id="q-bg") is True
    win.backend.respond_interaction.assert_called_once_with(
        text="跳过", decision="answer", interaction_seq=None, session_id="sess-bg", request_id="r", call_id="q-bg"
    )


def test_countdown_only_drives_visible_card_of_matching_session(monkeypatch):
    pool, win = _make_pool(monkeypatch, current_session="sess-a", card_id="")
    api = pool["question.control"]
    assert api["countdown"](30, session_id="sess-bg") is False
    win.question_control_countdown.assert_not_called()

    win._current_session_id = "sess-bg"
    win.backend.selected_session_id = "sess-bg"
    win._question_tool_call_id = "q-bg"
    assert api["countdown"](30, session_id="sess-bg") is True
    win.question_control_countdown.assert_called_once_with(30)


def test_timeout_controller_fires_for_background_session(monkeypatch):
    """端到端：后台会话 asked(过去时间) → 控制器 tick 超时 → 能力面按会话提交跳过答案。"""
    import importlib.util
    import sys
    import time
    from pathlib import Path

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    mod_name = "ui_plugin_system_question.timeout"
    for name in list(sys.modules):
        if name == mod_name or name.startswith(mod_name + "."):
            del sys.modules[name]
    path = Path(__file__).resolve().parents[2] / "plugins" / "system-question" / "ui" / "timeout.py"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)

    asked_at = time.monotonic() - 100
    pending = {
        "type": "question_requested",
        "call_id": "q-bg",
        "questions": [{"question": "后台继续吗"}],
        "since": asked_at,
    }
    submitted = []
    session_a = SimpleNamespace(session_id="sess-a")
    session_bg = SimpleNamespace(session_id="sess-bg")
    backend = SimpleNamespace(
        _ui_session_id="sess-a",
        _session_by_id=lambda sid: None,
        session_snapshot=lambda sid: {"pending": pending} if sid == "sess-bg" else {},
    )

    def _provide_answer(text, session_id=""):
        submitted.append((text, session_id))
        return True

    backend.provide_question_answer = _provide_answer
    win = SimpleNamespace(
        _window_id="w1",
        _current_session_id="sess-a",
        _question_tool_call_id="",
        backend=backend,
        session_manager=SimpleNamespace(
            get_all_sessions=lambda: [session_a, session_bg],
            get_current_session=lambda: session_a,
        ),
        _question_listeners=[],
        _is_destroyed=False,
    )
    for name in (
        "_publish_request_activity",
        "_question_session_id",
        "_find_session_for_activity",
        "_pending_question_since",
        "_pending_question_snapshot",
        "_on_service_question_lifecycle",
        "_notify_question_event",
        "question_control_snapshot",
        "question_control_answer",
    ):
        setattr(win, name, getattr(OpenAIChatToolWindow, name).__get__(win))

    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: win if wid == "w1" else None)
    registry = CapabilityRegistry()
    ctx = SimpleNamespace(plugin="system-question", registry=registry)
    values = {"question_timeout_action": "skip", "question_timeout_sec": 30}
    pool = {
        "question.control": ui_core._question_control(win, ctx),
        "plugin.config.read": lambda key, default=None: values.get(key, default),
    }

    _bind_interactions(win, pending)
    backend.respond_interaction.side_effect = lambda **kw: {
        "accepted": _provide_answer(kw["text"], kw["session_id"])
    }
    ctrl = mod.QuestionTimeoutController.__new__(mod.QuestionTimeoutController)
    ctrl._sessions = {}
    ctrl._subscribed_windows = {"w1": {"pool": pool, "api": pool["question.control"], "callback": lambda *a: None}}
    ctrl._ai_pending = set()
    ctrl._ensure_subscriptions = lambda: None

    ctrl._on_question_event(
        "w1",
        "asked",
        {"session_id": "sess-bg", "tool_call_id": "q-bg", "questions": pending["questions"], "asked_at": asked_at},
    )
    assert "sess-bg" in ctrl._sessions
    ctrl._on_tick()
    assert submitted, "后台会话提问到期后未提交超时答案"
    assert submitted[0][1] == "sess-bg"
    assert "已跳过" in submitted[0][0]


def test_host_forwards_user_focus_event_with_session_id():
    """提问卡 userFocusChanged → host 发 focus 事件（补 session_id，payload 带 active）。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    got = []
    win = SimpleNamespace(
        _window_id="w1",
        _current_session_id="sess-a",
        _question_listeners=[lambda event, payload: got.append((event, dict(payload)))],
        _is_destroyed=False,
        backend=None,
    )
    win._question_session_id = OpenAIChatToolWindow._question_session_id.__get__(win)
    win._notify_question_event = OpenAIChatToolWindow._notify_question_event.__get__(win)
    win._on_question_user_focus_changed = OpenAIChatToolWindow._on_question_user_focus_changed.__get__(win)

    win._on_question_user_focus_changed(True)
    win._on_question_user_focus_changed(False)
    assert got == [
        ("focus", {"session_id": "sess-a", "active": True, "window_id": "w1"}),
        ("focus", {"session_id": "sess-a", "active": False, "window_id": "w1"}),
    ]


def test_repeated_call_id_cannot_act_on_another_sessions_card(monkeypatch):
    pending = {"type": "question_requested", "call_id": "same"}
    pool, win = _make_pool(monkeypatch, pending=pending, card_id="same")
    assert pool["question.control"]["answer"]("回复", window_id="w1", session_id="sess-bg", call_id="same")
    win.backend.respond_interaction.assert_called_once_with(
        text="回复", decision="answer", interaction_seq=None, session_id="sess-bg", request_id="r", call_id="same"
    )
    win._manual_permission_id = win._pending_permission_id = "same"
    win._pending_permission_tool = {"tool_name": "demo"}
    permissions = ui_core._permission_control(win)
    assert permissions["snapshot"]("w1", "sess-a", "same")
    assert not permissions["snapshot"]("w1", "sess-bg", "same")
    assert not permissions["answer"]("w1", "sess-bg", "same", "allow")
