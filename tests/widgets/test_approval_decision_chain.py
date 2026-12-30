"""验证宿主在不创建 Qt 窗口时也能完成交互审批。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.conversation_engine.core.conversation import approval
from plugins.conversation_engine.core.conversation.backend import ChatBackend


@pytest.fixture
def scope(monkeypatch):
    state = {
        "running": True,
        "request_id": "r",
        "pending": {"call_id": "c", "name": "read", "arguments": {}, "type": "permission_requested"},
    }
    policy = dict(mode="ai", ai_model="", timeout_sec=8, timeout_action="deny")
    timers = []

    def later(ms, callback):
        handle = SimpleNamespace(ms=ms, fire=callback, cancel=Mock())
        timers.append(handle)
        return handle

    monkeypatch.setattr(approval, "dispatch", SimpleNamespace(post=lambda cb: cb(), call_later=later))
    monkeypatch.setattr(approval, "sandbox", SimpleNamespace(read_approval_policy=lambda: policy))
    worker = SimpleNamespace(llm_config={"模型名称": "session-model"}, _approval_context={"goal": "test"})
    backend = ChatBackend()
    backend._thread_pool = Mock()
    backend.session_snapshot = lambda sid: state
    backend.get_session_workdir = lambda sid: f"/{sid}"
    backend._engine_for_session = lambda sid: SimpleNamespace(get_current_worker=lambda: worker)
    backend._on_ui_session_event = Mock()
    backend.decide_tool_permission = Mock(return_value=True)
    return backend, state, policy, timers


def test_background_review_binds_request_before_submission(scope):
    backend, _, _, _ = scope
    backend._begin_approval("a")
    task = backend._thread_pool.start.call_args.args[0]
    assert not backend.approval_state("a", "c")["manual"]
    assert task.timeout == approval.APPROVAL_REVIEW_TIMEOUT_SEC
    assert (task.session_id, task.workdir, task.context) == ("a", "/a", {"goal": "test"})
    assert task.llm_config == {"模型名称": "session-model"}
    backend._begin_approval("b")
    task.callback({"decision": "allow", "reason": "ok"})
    backend.decide_tool_permission.assert_called_once_with("c", "allow", "", "ok", session_id="a")


@pytest.mark.parametrize("reason", ["manual", "replaced", "finished", "changed"])
def test_late_ai_cannot_override_or_cross_turns(scope, reason):
    backend, state, _, _ = scope
    backend._begin_approval("a")
    task = backend._thread_pool.start.call_args.args[0]
    if reason == "manual":
        backend._end_approval("a")
    elif reason == "replaced":
        backend._begin_approval("a")
    elif reason == "finished":
        state["running"] = False
    else:
        state["request_id"] = "next"
    task.callback({"decision": "allow"})
    backend.decide_tool_permission.assert_not_called()


def test_failed_review_returns_to_manual_without_review_loop(scope):
    backend, _, policy, timers = scope
    policy.update(mode="manual", timeout_action="ai")
    backend._begin_approval("a")
    assert timers[0].ms == 8000
    timers[0].fire()
    task = backend._thread_pool.start.call_args.args[0]
    task.callback(None, error="private")
    state = backend.approval_state("a", "c")
    assert state["manual"] and state["note"] and "private" not in state["note"]
    assert not state["remaining"] and len(timers) == 1
    backend.decide_tool_permission.assert_not_called()


@pytest.mark.parametrize("action", ["allow", "deny"])
def test_manual_timeout_per_session_and_cancel(scope, action):
    backend, _, policy, timers = scope
    policy.update(mode="manual", timeout_action=action)
    backend._begin_approval("a")
    backend._begin_approval("b")
    backend._end_approval("b")
    timers[1].cancel.assert_called_once()
    timers[1].fire()
    timers[0].fire()
    backend.decide_tool_permission.assert_called_once()
    assert backend.decide_tool_permission.call_args.args[:2] == ("c", action)
    assert backend.decide_tool_permission.call_args.kwargs == {"session_id": "a"}
