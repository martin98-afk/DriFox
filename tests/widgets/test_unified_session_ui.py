# -*- coding: utf-8 -*-
"""主窗口统一会话 UI 接入（P2b）：切回后台运行中会话的流式状态重建。"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.main_widget import OpenAIChatToolWindow


@pytest.fixture(autouse=True)
def _no_sip_delete(monkeypatch):
    monkeypatch.setattr("app.main_widget._is_sip_deleted", lambda _obj: False)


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
    inst.backend = MagicMock()
    runner = MagicMock()
    runner.busy = True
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
    inst._start_permission_countdown = MagicMock()
    inst._current_permission_workdir = MagicMock(return_value="/tmp/wd")
    monkeypatch.setattr("app.tools.sandbox.read_approval_policy", lambda: {"mode": "manual", "timeout_sec": 0})

    OpenAIChatToolWindow._restore_pending_interaction_ui(inst, "sess-1")

    inst._show_permission_card.assert_called_once_with("c1", "bash", {"cmd": "ls"}, "/tmp/wd")
    inst._start_permission_countdown.assert_called_once()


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
