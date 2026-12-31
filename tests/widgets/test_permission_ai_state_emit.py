# -*- coding: utf-8 -*-
"""权限请求回调触发 ai_state_changed("question") 回归测试

== 问题描述 ==
``OpenAIChatToolWindow._on_permission_approval_requested`` 原本没有像
``_on_question_asked`` 那样调用 ``self._set_ai_state("question")``，
导致 TabManagerWindow 中 ``_on_ai_state_changed`` 听不到状态变化，
``update_tab_question`` 不会被调用，TabPanel 边框没有"问题"动画指示。

人工审批路径委托给 ``_show_permission_card``。显示卡片前要通知侧栏进入
question 状态，静默审核路径无需触发人工等待提示。
"""

from functools import partial
from unittest.mock import MagicMock, patch

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from tests.main_window_source import method_module


def _host():
    host = MagicMock(_is_destroyed=False, _current_session_id="session", _window_id="window")
    events = []
    host._set_ai_state.side_effect = lambda state: events.append(("state", state))
    host._card_manager.show_card.side_effect = lambda card, window: events.append(("show", card, window))
    host._show_permission_card = MagicMock(wraps=partial(OpenAIChatToolWindow._show_permission_card, host))
    return host, events


def test_on_permission_approval_requested_emits_question_state():
    """人工审批必须先通知侧栏，再显示权限卡。"""
    host, events = _host()
    host.backend.approval_state.return_value = {"manual": True, "workdir": "/workspace"}
    host._classify_permission_source.return_value = ("policy", "手动确认")
    with patch.object(method_module("_show_permission_card"), "QTimer"):
        OpenAIChatToolWindow._on_permission_approval_requested(host, "call", "read", {})
    host._show_permission_card.assert_called_once_with("call", "read", {}, "/workspace", extra_note="")
    assert events == [("state", "question"), ("show", "permission", "window")]


def test_automatic_review_does_not_enter_manual_question_state():
    host, events = _host()
    host.backend.approval_state.return_value = {"manual": False}
    OpenAIChatToolWindow._on_permission_approval_requested(host, "call", "read", {})
    host._notify_ai_review_started.assert_called_once_with("read")
    host._show_permission_card.assert_not_called()
    assert not events


def test_on_question_asked_still_emits_question_state():
    """普通提问与人工审批都必须在显示卡片前切换等待状态。"""
    host, events = _host()
    question = [{"question": "选哪个文件？"}]
    with patch.object(method_module("_on_question_asked"), "QTimer"):
        OpenAIChatToolWindow._on_question_asked(host, "call", question)
    host._question_floating_widget.show_question.assert_called_once_with(question)
    assert events == [("state", "question"), ("show", "question", "window")]


if __name__ == "__main__":
    test_on_permission_approval_requested_emits_question_state()
    test_automatic_review_does_not_enter_manual_question_state()
    test_on_question_asked_still_emits_question_state()
    print("[permission-ai-state-emit] all passed")
