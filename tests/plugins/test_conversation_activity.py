"""通过真实能力池验证跨窗口活动、目标复核与审批冷却。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.conversation import action_queue, activity_feed
from app.core.infra import window_registry
from app.plugins.capabilities import bootstrap
from app.plugins.capabilities.providers import ui_core
from app.plugins.capabilities.registry import CapabilityRegistry


@pytest.fixture
def desktop(monkeypatch):
    from app.main_widget import OpenAIChatToolWindow

    bootstrap.reset_bootstrap()
    CapabilityRegistry.reset_instance()
    bootstrap.ensure_registered("ui")
    registry = CapabilityRegistry.get_instance()
    windows = {}
    for ident in ("a", "b"):
        session = SimpleNamespace(session_id=ident, name="聊天 " + ident)
        win = SimpleNamespace(
            _window_id="w" + ident, _ai_state="streaming", _is_streaming=True,
            session_manager=SimpleNamespace(get_current_session=lambda s=session: s),
            _question_tool_call_id="q", _manual_permission_id="p", _pending_permission_id="p",
            _pending_permission_tool={"tool_name": "test"}, _on_stop_clicked=Mock(),
            question_control_snapshot=lambda: {"tool_call_id": "q"}, question_control_answer=Mock(return_value=True),
            _on_send_clicked=Mock(), _attachments=["主输入框附件"],
        )
        win._action_session_matches = OpenAIChatToolWindow._action_session_matches.__get__(win)
        windows[win._window_id] = win
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", windows.get)
    monkeypatch.setattr(window_registry, "alive_window_instances", lambda: list(windows.values()))
    queue = action_queue.WindowActionQueue()
    monkeypatch.setattr(action_queue, "get_action_queue", lambda: queue)
    from collections import deque
    monkeypatch.setattr(activity_feed, "_recent", deque(maxlen=200))
    monkeypatch.setattr(activity_feed, "activity_bus", activity_feed.UIEventBus())
    declared = {"conversation.activity", "permission.control", "question.control", "session.send", "session.interrupt"}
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


def test_targeted_send_and_drain(desktop):
    from app.main_widget import OpenAIChatToolWindow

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


def test_request_identity_and_native_cooldown(desktop, qtbot):
    from app.widgets.cards.floating.permission_approval_widget import PermissionApprovalWidget, RISK_DANGER

    pool, windows, _, _queue = desktop
    b = windows["wb"]
    questions = pool["question.control"]
    assert not questions["answer"]("回答", window_id="wb", session_id="a", call_id="q")
    assert not questions["answer"]("回答", window_id="wb", session_id="b", call_id="old")
    assert questions["answer"]("回答", window_id="wb", session_id="b", call_id="q")
    b.question_control_answer.assert_called_once_with("回答")
    windows["wa"].question_control_answer.assert_not_called()
    widget = PermissionApprovalWidget()
    qtbot.addWidget(widget)
    b._permission_floating_widget = widget
    widget.answered.connect(lambda *_: setattr(b, "_pending_permission_id", None))
    widget._risk = RISK_DANGER
    widget._allow_btn.setEnabled(False)
    permissions = pool["permission.control"]
    assert not permissions["snapshot"]("wa", "b", "p")
    assert not permissions["answer"]("wb", "b", "old", "allow")
    assert not permissions["answer"]("wb", "b", "p", "allow")
    assert b._pending_permission_id == "p"
    widget._allow_btn.setEnabled(True)
    assert permissions["answer"]("wb", "b", "p", "allow")
    assert not permissions["answer"]("wb", "b", "p", "allow")
    assert pool["session.interrupt"](window_id="wb", expected_session_id="b")
    b._on_stop_clicked.assert_called_once()
