"""通过真实能力池验证跨窗口活动、目标复核与审批冷却。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.core.conversation import action_queue
from plugins.session_events import activity_feed
from plugins.qt_frontend import window_registry
from drifox_zero.capabilities import bootstrap
from plugins.qt_frontend.capabilities import ui_core
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.fixture
def desktop(monkeypatch):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    bootstrap.reset_bootstrap()
    CapabilityRegistry.reset_instance()
    bootstrap.ensure_registered("ui")
    registry = CapabilityRegistry.get_instance()
    windows = {}
    for ident in ("a", "b"):
        session = SimpleNamespace(session_id=ident, name="聊天 " + ident)
        win = SimpleNamespace(
            _window_id="w" + ident, _ai_state="streaming", _is_streaming=True,
            backend=SimpleNamespace(owns_session=lambda sid, s=session: sid == s.session_id),
            session_manager=SimpleNamespace(get_current_session=lambda s=session: s),
            _question_tool_call_id="q", _manual_permission_id="p", _pending_permission_id="p",
            _pending_permission_tool={"tool_name": "test"}, _on_stop_clicked=Mock(),
            question_control_snapshot=lambda: {"tool_call_id": "q"}, question_control_answer=Mock(return_value=True),
            _on_send_clicked=Mock(), _attachments=["主输入框附件"],
        )
        win._action_session_matches = OpenAIChatToolWindow._action_session_matches.__get__(win)
        windows[win._window_id] = win
    from plugins.session_backend.services import clients

    monkeypatch.setattr(clients, "by_scope", windows.get)
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", windows.get)
    monkeypatch.setattr(window_registry, "alive_window_instances", lambda: list(windows.values()))
    queue = action_queue.WindowActionQueue()
    monkeypatch.setattr(action_queue, "get_action_queue", lambda: queue)
    from collections import deque
    monkeypatch.setattr(activity_feed, "_recent", deque(maxlen=200))
    monkeypatch.setattr(activity_feed, "activity_bus", activity_feed.base_events.UIEventBus())
    declared = {"session.focus", "window.focus_main", "conversation.activity", "permission.control", "question.control", "session.send", "session.interrupt"}
    pool = registry.build_pool(surface="ui", host=windows["wa"], plugin="companion", declared=declared)
    yield pool, windows, registry, queue
    registry.release_plugin("companion")
    bootstrap.reset_bootstrap()
    CapabilityRegistry.reset_instance()


def test_replay_and_unload(desktop):
    pool, windows, registry, _ = desktop
    api = pool["conversation.activity"]
    seen = []
    assert api["subscribe"](seen.append)
    for wid, win in windows.items():
        activity_feed.publish(wid, win.session_manager.get_current_session(), "finished", "已完成")
    assert [row["window_id"] for row in api["sessions"]()] == ["wa", "wb"]
    assert api["snapshot"](1) == seen[-1:]
    assert len({e["event_id"] for e in seen}) == 2
    registry.release_plugin("companion")
    activity_feed.publish("wa", windows["wa"].session_manager.get_current_session(), "started")
    assert len(seen) == 2


def test_activity_states_include_background_session(desktop):
    """活动表状态投影覆盖后台运行会话：切走后旧会话仍可被历史页角标读到。"""
    from plugins.session_events import events as ev
    from plugins.session_events.activity import ActivityState
    from plugins.session_backend.core.conversation.service import ConversationService

    pool, windows, registry, _ = desktop
    api = pool["conversation.activity"]
    ConversationService.reset_instance()
    svc = ConversationService.get_instance()
    seen = []
    try:
        assert api["subscribe_states"](seen.append)
        windows["wa"]._ai_state = "idle"

        svc.publish("bg", ev.STREAM_STARTED, {"title": "后台会话"})
        assert svc.activity("bg").state is ActivityState.RUNNING
        assert api["states"]() == {"bg": "streaming"}
        assert seen[-1] == {"session_id": "bg", "state": "streaming"}
        assert all(row["session_id"] != "bg" for row in api["sessions"]())

        svc.publish("bg", ev.QUESTION_REQUESTED, {"question": "继续吗"})
        assert api["states"]()["bg"] == "question"
        assert seen[-1] == {"session_id": "bg", "state": "question"}

        svc.publish("bg", ev.RUN_FINISHED, {"ok": True})
        assert api["states"]() == {}
        assert seen[-1] == {"session_id": "bg", "state": ""}

        count = len(seen)
        registry.release_plugin("companion")
        svc.publish("bg2", ev.STREAM_STARTED, {})
        assert len(seen) == count
    finally:
        ConversationService.reset_instance()


def test_history_runtime_states_merge_activity_table(monkeypatch):
    """历史页运行状态：窗口当前会话之外，含活动表里的后台会话；活动表优先。"""
    from importlib import import_module

    web = import_module("plugins.history-manager.ui.history_web_page")
    api = {
        "sessions": lambda: [
            {"session_id": "cur", "state": "thinking"},
            {"session_id": "idle", "state": "idle"},
        ],
        "states": lambda: {"cur": "question", "bg": "streaming"},
    }
    monkeypatch.setattr(web, "_api", lambda cap: api if cap == "conversation.activity" else None)
    assert web.HistoryPage._runtime_states() == {"cur": "question", "bg": "streaming"}

    monkeypatch.setattr(web, "_api", lambda cap: (
        {"sessions": api["sessions"]} if cap == "conversation.activity" else None
    ))
    assert web.HistoryPage._runtime_states() == {"cur": "thinking"}


def test_history_page_subscribes_activity_states(monkeypatch):
    """历史页 build 时同时订阅活动通知与活动表状态（重复调用不重复订阅）。"""
    from importlib import import_module
    from types import SimpleNamespace

    web = import_module("plugins.history-manager.ui.history_web_page")
    calls = []
    api = {
        "subscribe": lambda cb: calls.append(("activity", cb)) or True,
        "subscribe_states": lambda cb: calls.append(("states", cb)) or True,
    }
    monkeypatch.setattr(web, "_api", lambda cap: api if cap == "conversation.activity" else None)
    page = SimpleNamespace(
        _activity_subscribed=False,
        _states_subscribed=False,
        _on_activity=lambda payload=None: None,
    )
    web.HistoryPage._subscribe_activity(page)
    web.HistoryPage._subscribe_activity(page)
    assert [kind for kind, _ in calls] == ["activity", "states"]
    assert page._activity_subscribed and page._states_subscribed


def test_targeted_send_and_drain(desktop):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    pool, windows, _, queue = desktop
    send = pool["session.send"]
    b = windows["wb"]
    handler = OpenAIChatToolWindow._handle_action_send.__get__(b)
    assert not send("串窗", window_id="wb", expected_session_id="a")
    assert not send("", window_id="wb", expected_session_id="b")
    assert send("查看", window_id="wb", expected_session_id="b", attachments=["伙伴附件"])
    assert not queue.peek("wa")
    queue.drain("wb", {"send": handler})
    b._on_send_clicked.assert_called_once_with("查看", preserve_input=True, ephemeral=False,
                                               hook_event=None, attachment_paths=["伙伴附件"])
    assert b._attachments == ["主输入框附件"]
    assert send("过期", window_id="wb", expected_session_id="b")
    b.session_manager.get_current_session().session_id = "new"
    queue.drain("wb", {"send": handler})
    assert b._on_send_clicked.call_count == 1

def test_targeted_send_to_background_session(desktop):
    """统一会话：目标会话已切走（不在 session_manager 当前位）仍按会话定向派发。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    pool, windows, _, queue = desktop
    b = windows["wb"]
    b.session_manager.get_current_session().session_id = "current"
    b._session_in_window = OpenAIChatToolWindow._session_in_window.__get__(b)
    b.history_manager = None
    b.backend = SimpleNamespace(
        session_by_id=lambda sid: object() if sid == "bg" else None,
        session_runner=lambda sid: None,
        send_to_session=Mock(return_value="rid"),
    )
    handler = OpenAIChatToolWindow._handle_action_send.__get__(b)
    queue.enqueue("wb", "send", {"text": "后台提醒", "expected_session_id": "bg", "ephemeral": False})
    queue.drain("wb", {"send": handler})
    b.backend.send_to_session.assert_called_once_with("bg", "后台提醒", _ephemeral=False)
    b._on_send_clicked.assert_not_called()


def test_request_identity_and_native_cooldown(desktop, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating.permission_approval_widget import PermissionApprovalWidget, RISK_DANGER

    pool, windows, _, _queue = desktop
    b = windows["wb"]
    b._current_session_id = b.backend.selected_session_id = "b"
    pending = dict(session_id="b", request_id="r", call_id="q", type="question_requested")
    b.backend.pending_interaction = lambda **kw: dict(pending) if kw["session_id"] == "b" else {}
    b.backend.respond_interaction = Mock(return_value={"accepted": True})
    questions = pool["question.control"]
    assert not questions["answer"]("回答", window_id="wb", session_id="a", call_id="q")
    assert not questions["answer"]("回答", window_id="wb", session_id="b", call_id="old")
    assert questions["answer"]("回答", window_id="wb", session_id="b", call_id="q")
    b.backend.respond_interaction.assert_called_once_with(
        session_id="b", request_id="r", call_id="q", decision="answer", text="回答", interaction_seq=None
    )
    pending.update(call_id="p", type="permission_requested", tool_name="test", arguments={}, workdir="/test")
    windows["wa"].question_control_answer.assert_not_called()
    widget = PermissionApprovalWidget()
    qtbot.addWidget(widget)
    b._permission_floating_widget = widget
    from PyQt5.QtWidgets import QMessageBox

    confirmations = []
    monkeypatch.setattr(QMessageBox, "exec_", lambda dialog: confirmations.append(dialog) or QMessageBox.Yes)

    def respond(**kwargs):
        b._pending_permission_id = None
        return {"accepted": True}

    b.backend.respond_interaction.side_effect = respond
    widget._risk = RISK_DANGER
    widget._allow_btn.setEnabled(False)
    permissions = pool["permission.control"]
    assert not permissions["snapshot"]("wa", "b", "p")
    assert not permissions["answer"]("wb", "b", "old", "allow")
    assert not permissions["answer"]("wb", "b", "p", "allow")
    assert b._pending_permission_id == "p"
    assert not confirmations
    widget._allow_btn.setEnabled(True)
    assert permissions["answer"]("wb", "b", "p", "allow")
    assert not permissions["answer"]("wb", "b", "p", "allow")
    assert len(confirmations) == 1
    from plugins.session_backend.core.conversation.service import ConversationService

    service = Mock()
    monkeypatch.setattr(ConversationService, "get_instance", lambda: service)
    interrupt = pool["session.interrupt"]
    assert not interrupt(window_id="wb", expected_session_id="a")
    service.snapshot.assert_not_called()
    service.snapshot.return_value = {"running": False, "queued": 0}
    assert not interrupt(window_id="wb", expected_session_id="b")
    service.stop.assert_not_called()
    service.snapshot.return_value = {"running": False, "queued": 1}
    service.stop.return_value = True
    assert interrupt(window_id="wb", expected_session_id="b")
    service.snapshot.assert_called_with("b")
    service.stop.assert_called_once_with("b")
    b._on_stop_clicked.assert_not_called()

def test_focus_main_restores_hidden_and_minimized_shell(desktop, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QWidget

    pool, *_ = desktop
    shell = QWidget()
    qtbot.addWidget(shell)
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: shell)
    focus = pool["window.focus_main"]
    assert focus() and shell.isVisible()
    shell.showMinimized()
    assert focus() and not shell.isMinimized()


def test_focus_recovers_the_requested_session_from_history(desktop, monkeypatch):
    from plugins.storage_backend.utils.history_manager import HistoryManager

    pool, windows, *_ = desktop
    tabs = Mock(activate_session_window=None)  # 旧版多窗口宿主
    tabs.get_current_window.return_value = windows["wa"]
    reopened = tabs.spawn_tab.return_value
    tabs._window_to_index = {id(reopened): 2}
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: tabs)
    record = {"session_id": "saved", "project": "project-b"}
    history = Mock()
    history.peek_session_record.return_value = None
    history.get_session_by_session_id.side_effect = lambda sid, **_: record if sid == "saved" else None
    monkeypatch.setattr(HistoryManager, "get_instance", lambda: history)
    focus = pool["session.focus"]
    assert not focus("wb", "saved")
    assert not focus("wb", "missing", reopen=True)
    assert focus("wb", "saved", reopen=True)
    tabs.spawn_tab.assert_called_once_with(windows["wa"], session_record=record, project="project-b")
    tabs._tab_panel.set_active_index.assert_called_once_with(2)
    reopened.window.return_value.activateWindow.assert_called_once_with()
