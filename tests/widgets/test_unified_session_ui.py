# -*- coding: utf-8 -*-
"""主窗口统一会话 UI 接入（P2b）：切回后台运行中会话的流式状态重建。"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


@pytest.fixture(autouse=True)
def _no_sip_delete(monkeypatch):
    monkeypatch.setattr("plugins.qt_frontend.utils.memory_governor._is_sip_deleted", lambda _obj: False)


def _make_stub(session_messages):
    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._is_destroyed = False
    inst._session_switched = True
    inst._is_streaming = False
    inst._response_start_time = None
    inst._processed_tool_result_ids = {"old"}
    inst._tool_card_map = {"old": object()}
    session = MagicMock()
    session.messages = list(session_messages)
    inst.session_manager = MagicMock()
    inst.session_manager.get_current_session.return_value = session
    inst._set_ai_state = MagicMock()
    inst._toggle_send_stop = MagicMock()
    inst._find_latest_assistant_card = MagicMock(return_value=None)
    inst._append_assistant_message = MagicMock(return_value=None)
    inst.chat_layout = MagicMock()
    inst.chat_layout.count.return_value = 0
    inst.backend = MagicMock()
    runner = MagicMock()
    runner.busy = True
    from plugins.session_backend.core.conversation.projection import current_round

    def snapshot(*_, details="round"):
        worker = runner.engine.get_current_worker()
        if details == "retry":
            return worker.__dict__.get("_retry_snapshot") if worker is not None else None
        return {"messages": current_round(worker, session)} if worker is not None else None

    inst.backend.worker_state.side_effect = snapshot
    inst.backend.session_runner.return_value = runner
    return inst, runner


def test_resume_stream_rebuilds_ui_state_for_busy_runner():
    inst, _runner = _make_stub([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "part"}])
    card = MagicMock()
    inst._find_latest_assistant_card.return_value = card

    ok = OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-1")

    assert ok is True
    assert inst._session_switched is False
    assert inst._is_streaming is True
    assert inst._response_start_time is not None
    inst.backend.session_runner.assert_called_once_with("sess-1")
    inst._set_ai_state.assert_called_once_with("streaming")
    inst._toggle_send_stop.assert_called_once_with(True)
    assert inst._current_assistant_card is card
    card.start_streaming_anim.assert_called_once()
    assert inst._processed_tool_result_ids == set()
    assert inst._tool_card_map == {}


def test_resume_stream_creates_placeholder_card_when_tail_is_user():
    inst, _runner = _make_stub([{"role": "user", "content": "hi"}])
    placeholder = MagicMock()
    inst._append_assistant_message.return_value = placeholder

    ok = OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-2")

    assert ok is True
    inst._find_latest_assistant_card.assert_not_called()
    inst._append_assistant_message.assert_called_once()
    assert inst._current_assistant_card is placeholder
    placeholder.start_streaming_anim.assert_called_once()


@pytest.mark.parametrize("retry", [None, ("ConnectionError", 1, 3, 5)])
def test_resume_stream_reconciles_retry_banner_with_selected_worker(retry):
    inst, _runner = _make_stub([{"role": "user", "content": "hi"}])
    card = MagicMock()
    card._retrying = True
    inst._append_assistant_message.return_value = card
    inst.backend.worker_state.side_effect = lambda sid, *, details="round": retry if details == "retry" else None

    assert inst._resume_session_stream_ui("sess-retry")
    inst.backend.worker_state.assert_any_call("sess-retry", details="retry")
    if retry is None:
        card.stop_retry_anim.assert_called_once_with()
        card.update_retry_status.assert_not_called()
        inst._set_ai_state.assert_called_with("streaming")
    else:
        card.stop_retry_anim.assert_not_called()
        card.update_retry_status.assert_called_once_with(*retry)
        inst._set_ai_state.assert_called_with("error")


def test_resume_stream_returns_false_when_runner_idle():
    inst, runner = _make_stub([{"role": "user", "content": "hi"}])
    runner.busy = False

    assert OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-3") is False
    assert inst._session_switched is True  # 未处于流式：哨兵与展示状态不动
    assert inst._is_streaming is False
    inst._set_ai_state.assert_not_called()
    inst._toggle_send_stop.assert_not_called()


def test_resume_stream_returns_false_without_runner():
    inst, _runner = _make_stub([])
    inst.backend.session_runner.return_value = None

    assert OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-4") is False
    assert inst._is_streaming is False


def test_restore_pending_interaction_shows_permission_card(monkeypatch):
    inst, _runner = _make_stub([])
    inst.backend.session_snapshot.return_value = {
        "pending": {
            "type": "permission_requested",
            "call_id": "c1",
            "name": "bash",
            "arguments": {"cmd": "ls"},
        }
    }
    inst._show_permission_card = MagicMock()
    inst._current_session_id = "sess-1"
    inst.backend.approval_state.return_value = {"manual": True, "workdir": "/tmp/wd", "remaining": 7}
    inst._permission_floating_widget = MagicMock()

    OpenAIChatToolWindow._restore_pending_interaction_ui(inst, "sess-1")

    inst._show_permission_card.assert_called_once_with("c1", "bash", {"cmd": "ls"}, "/tmp/wd", extra_note="")
    inst._permission_floating_widget.start_countdown.assert_called_once_with(7)


def test_restore_pending_interaction_shows_question_card():
    inst, _runner = _make_stub([])
    questions = [{"question": "Q?", "options": ["A", "B"]}]
    inst.backend.session_snapshot.return_value = {
        "pending": {
            "type": "question_requested",
            "call_id": "c2",
            "questions": questions,
            "extra": {"multi": False},
        }
    }
    inst._on_question_asked = MagicMock()

    OpenAIChatToolWindow._restore_pending_interaction_ui(inst, "sess-2")

    inst._on_question_asked.assert_called_once_with("c2", questions, {"multi": False})


def test_restore_pending_interaction_noop_without_pending():
    inst, _runner = _make_stub([])
    inst.backend.session_snapshot.return_value = {"pending": None}
    inst._show_permission_card = MagicMock()
    inst._on_question_asked = MagicMock()

    OpenAIChatToolWindow._restore_pending_interaction_ui(inst, "sess-3")

    inst._show_permission_card.assert_not_called()
    inst._on_question_asked.assert_not_called()


def test_resume_stream_hydrates_content_from_worker_blocks():
    inst, runner = _make_stub([{"role": "user", "content": "hi"}])
    worker = MagicMock()
    worker._response_content_blocks = [{"type": "text", "text": "前半段"}]
    runner.engine.get_current_worker.return_value = worker
    card = MagicMock()
    inst._append_assistant_message.return_value = card

    ok = OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-5")

    assert ok is True
    card.set_content.assert_called_once_with([{"type": "text", "text": "前半段"}])
    card.start_streaming_anim.assert_called_once()
    assert inst._current_assistant_card is card


def test_resume_stream_without_worker_blocks_keeps_placeholder_clean():
    inst, runner = _make_stub([{"role": "user", "content": "hi"}])
    runner.engine.get_current_worker.return_value = None
    placeholder = MagicMock()
    inst._append_assistant_message.return_value = placeholder

    assert OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-6") is True
    placeholder.set_content.assert_not_called()
    placeholder.start_streaming_anim.assert_called_once()


def test_resume_stream_rebuilds_tool_and_thinking_blocks_without_overwrite():
    """切回后台流式会话：历史/保留卡里的工具与思考完成框不得被正文回填覆盖。"""
    inst, runner = _make_stub(
        [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "思考",
                "tool_calls": [{"id": "t1", "function": {"name": "bash", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "t1", "name": "bash", "content": "done", "arguments": {}},
            {"role": "assistant", "content": "前半段", "_partial": True},
        ]
    )
    worker = MagicMock()
    worker._response_content_blocks = [{"type": "text", "text": "前半段更全"}]
    runner.engine.get_current_worker.return_value = worker
    card = MagicMock()
    inst._find_latest_assistant_card.return_value = card

    ok = OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-7")

    assert ok is True
    # 先清空再按当前轮完整消息重建（含工具与思考完成框）
    assert card.set_content.call_args_list[0].args == ([],)
    card.append_reasoning.assert_called()
    card.append_tool_result.assert_called_once()
    assert card.append_tool_result.call_args.kwargs.get("tool_call_id") == "t1"
    card.start_streaming_anim.assert_called_once()
    assert inst._current_assistant_card is card


def test_resume_idle_session_restores_error_card_from_activity():
    """后台报错切回：活动表 ERROR 行 → 在最新助手卡上恢复报错卡片。"""
    inst, runner = _make_stub([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "partial"}])
    runner.busy = False
    inst.backend.session_snapshot.return_value = {
        "activity": {"state": "error", "error": "[连接失败] 无法连接到 API 服务器"}
    }
    card = MagicMock()
    inst._find_latest_assistant_card.return_value = card

    assert OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-err") is False
    card.set_error_state.assert_called_once_with(True, error_message="[连接失败] 无法连接到 API 服务器")
    inst._set_ai_state.assert_called_once_with("error")
    inst._append_assistant_message.assert_not_called()


def test_resume_idle_session_restores_error_card_with_placeholder_when_tail_is_user():
    """报错发生在无内容阶段（尾部是 user）：建占位助手卡承载报错卡片。"""
    inst, runner = _make_stub([{"role": "user", "content": "hi"}])
    runner.busy = False
    inst.backend.session_snapshot.return_value = {"activity": {"state": "error", "error": "连接超时"}}
    placeholder = MagicMock()
    inst._append_assistant_message.return_value = placeholder

    assert OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-err2") is False
    inst._append_assistant_message.assert_called_once()
    placeholder.set_error_state.assert_called_once_with(True, error_message="连接超时")
    inst._find_latest_assistant_card.assert_not_called()


def test_resume_idle_session_without_error_activity_keeps_idle():
    """活动表无错误行（正常空闲会话）：切回不误触发报错卡片。"""
    inst, runner = _make_stub([{"role": "user", "content": "hi"}])
    runner.busy = False
    inst.backend.session_snapshot.return_value = {"activity": {"state": "running", "error": ""}}
    card = MagicMock()
    inst._find_latest_assistant_card.return_value = card

    assert OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-idle") is False
    card.set_error_state.assert_not_called()
    inst._set_ai_state.assert_not_called()
    inst._append_assistant_message.assert_not_called()


def test_resume_idle_session_reuses_kept_placeholder_assistant_card():
    """保留卡片树已有占位助手卡（尾部仍是 user）：复用它而不是再建一张。"""
    from plugins.qt_frontend.widgets.message_card import MessageCard

    inst, runner = _make_stub([{"role": "user", "content": "hi"}])
    runner.busy = False
    inst.backend.session_snapshot.return_value = {"activity": {"state": "error", "error": "连接超时"}}
    kept_card = MagicMock(spec=MessageCard)
    kept_card.role = "assistant"
    item = MagicMock()
    item.widget.return_value = kept_card
    inst.chat_layout = MagicMock()
    inst.chat_layout.count.return_value = 1
    inst.chat_layout.itemAt.return_value = item
    inst._find_latest_assistant_card.return_value = kept_card

    assert OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-err3") is False
    inst._append_assistant_message.assert_not_called()
    kept_card.set_error_state.assert_called_once_with(True, error_message="连接超时")


def test_ui_service_event_routes_current_mail_only():
    inst, _ = _make_stub([])
    inst._current_session_id = "sess-1"
    inst._enqueue_subagent_mail_delivery = MagicMock()
    event = {"type": "subagent_mail_delivered", "payload": {"_delivery_id": "m1"}}
    for sid in ("other", "sess-1"):
        OpenAIChatToolWindow._on_ui_service_event(inst, sid, event)
    inst._enqueue_subagent_mail_delivery.assert_called_once_with("sess-1", event["payload"])


def test_ui_service_event_skips_restore_when_ui_callback_handles():
    """当前绑定会话的引擎回调会弹卡+通知：服务事件不得再 restore（否则通知发两遍）。"""
    inst, _runner = _make_stub([])
    inst._current_session_id = "sess-1"
    inst.backend.selected_session_id = "sess-1"
    inst.backend.turn_callbacks = {
        "permission_approval_requested": lambda *a: None,
        "question_asked": lambda *a: None,
    }
    inst._restore_pending_interaction_ui = MagicMock()

    OpenAIChatToolWindow._on_ui_service_event(inst, "sess-1", {"type": "permission_requested"})
    OpenAIChatToolWindow._on_ui_service_event(inst, "sess-1", {"type": "question_requested"})

    inst._restore_pending_interaction_ui.assert_not_called()


def test_ui_service_event_restores_when_ui_callback_missing():
    """UI 回调未接管（未注册/非当前绑定）时仍走 restore 兜底。"""
    inst, _runner = _make_stub([])
    inst._current_session_id = "sess-1"
    inst.backend.selected_session_id = "sess-1"
    inst.backend.turn_callbacks = {}
    inst._restore_pending_interaction_ui = MagicMock()

    OpenAIChatToolWindow._on_ui_service_event(inst, "sess-1", {"type": "question_requested"})

    inst._restore_pending_interaction_ui.assert_called_once_with("sess-1")


def test_resume_stream_ignores_held_card_removed_from_layout():
    """驻留卡已被 reconcile 摘出布局（deleteLater 尚未处理）：不得把它设为当前流式卡。"""
    inst, _runner = _make_stub([{"role": "user", "content": "hi"}])
    held = MagicMock()
    inst._pending_kept_restore = {"sid": "sess-held", "running": True, "active_card": held}
    inst.chat_layout.indexOf.return_value = -1
    placeholder = MagicMock()
    inst._append_assistant_message.return_value = placeholder

    ok = OpenAIChatToolWindow._resume_session_stream_ui(inst, "sess-held")

    assert ok is True
    assert inst._current_assistant_card is placeholder
    placeholder.start_streaming_anim.assert_called_once()


def test_idle_projection_restores_error_without_rpc(monkeypatch):
    from plugins.qt_frontend.widgets.conversation import session_events_mixin

    inst, _ = _make_stub([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "part"}])
    card = MagicMock()
    inst._find_latest_assistant_card.return_value = card
    monkeypatch.setattr(session_events_mixin, "display_state", lambda backend, sid: {
        "idle_restore": {"recovered": False, "activity": {"state": "error", "error": "QA timeout"}},
    })
    assert not inst._resume_session_stream_ui("sess-idle")
    card.set_error_state.assert_called_once_with(True, error_message="QA timeout")
    inst.backend.session_snapshot.assert_not_called()
    inst.backend.session_runner.assert_not_called()
