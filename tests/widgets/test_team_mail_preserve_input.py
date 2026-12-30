# -*- coding: utf-8 -*-
"""团队任务邮件自动发送不得清空用户输入框（Bug 回归测试）

背景：_process_team_task 复用 _on_send_clicked 走"用户完整发送流程"，
此前会无条件 input_area.clear() + _clear_attachments() + _record_input_history()，
导致成员邮件到达时（非流式路径）把用户正在输入框编辑的内容抹掉。

覆盖范围：
① _process_team_task 调用 _on_send_clicked 时必须传 preserve_input=True
② preserve_input=True 时 _on_send_clicked 不清输入框/附件、不记录输入历史
③ preserve_input=False（用户主动发送）行为不变：仍清空输入框

设计说明：
- qapp 由 pytest-qt 提供（session 级 QApplication）
- 重依赖（backend/QWebEngine/TrayManager）一律用 __new__ 绕过 + MagicMock 隔离
"""

from unittest.mock import MagicMock, patch

from contextlib import ExitStack

import pytest


_PATCHES = [
    "plugins.conversation_engine.core.commands.command_manager.CommandManager.get_instance",
    "plugins.qt_frontend.main_widget.get_model_capabilities",
    "PyQt5.QtCore.QTimer.singleShot",  # _on_send_clicked / _process_team_task 内部 from PyQt5.QtCore import QTimer
]

def _make_main_widget_instance():
    """构造跳过 __init__ 的 OpenAIChatToolWindow 实例（重依赖隔离）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._is_destroyed = False
    inst._is_new_chat_draft = False
    inst._window_id = "win_test"
    inst._exclusive_ui_modes = set()
    inst._attachments = []
    inst._session_start_hook_ready = None
    inst._session_switched = False
    inst._is_streaming = False
    inst._deferred_send_pending = 0
    inst._truncation_sentinel = None
    inst._current_assistant_card = None
    inst._current_model_name = "test-model"
    inst._current_provider_name = "test-provider"
    inst._response_start_time = None

    # 输入框：记录 clear 调用（本 bug 的核心断言对象）
    inst.input_area = MagicMock()
    inst.input_area.toPlainText.return_value = ""
    inst.input_area.pop_card_selected_type.return_value = None

    # 其余副作用全部隔离
    inst._record_input_history = MagicMock()
    inst._hide_welcome_cards = MagicMock()
    inst._append_user_message = MagicMock()
    inst._append_assistant_message = MagicMock(return_value=MagicMock())
    inst._toggle_send_stop = MagicMock()
    inst._clear_attachments = MagicMock()
    inst._get_current_model_config = MagicMock(
        return_value={"API_KEY": "test-key", "模型名称": "test-model"}
    )
    inst.session_manager = MagicMock()
    inst.session_manager.get_current_session.return_value = None
    return inst


def _patch_send_dependencies():
    """patch _on_send_clicked 内部依赖：命令管理器 / 模型能力 / 延迟发送定时器"""
    stack = ExitStack()
    stack.enter_context(patch("plugins.conversation_engine.core.commands.command_manager.CommandManager.get_instance", return_value=MagicMock()))
    stack.enter_context(patch("plugins.qt_frontend.main_widget.get_model_capabilities", return_value={}))
    # _on_send_clicked / _process_team_task 内部 from PyQt5.QtCore import QTimer
    stack.enter_context(patch("PyQt5.QtCore.QTimer.singleShot"))
    return stack


# ══════════════════════════════════════════════════════════
# ① _process_team_task 传参约束
# ══════════════════════════════════════════════════════════


def test_process_team_task_passes_preserve_input(qapp):
    """⚠️ 核心约束：团队邮件自动发送必须 preserve_input=True，禁止清空用户输入框"""
    import plugins.qt_frontend.main_widget as mw

    inst = _make_main_widget_instance()
    inst._team_processing = True  # _check_and_process_pending 置位语义
    inst._current_team_mail = None
    inst._is_streaming = True  # 让 _process_team_task 走正常流式分支（不触发回滚）

    fake_tm = MagicMock()
    fake_tm.mark_mail_running.return_value = None
    inst._get_team_manager = MagicMock(return_value=fake_tm)
    inst._on_send_clicked = MagicMock()
    inst._delayed_team_mail_lock_guard = MagicMock()

    mail = {
        "id": "mail-1",
        "body": "请修复登录页样式",
        "subject": "任务",
        "from_agent": "build",
        "from_window": "win_01",
    }
    with patch("PyQt5.QtCore.QTimer.singleShot") as m_single_shot:
        inst._process_team_task(mail)

    # 关键断言：必须传 preserve_input=True
    args, kwargs = inst._on_send_clicked.call_args
    assert kwargs.get("preserve_input") is True, "团队邮件必须 preserve_input=True"
    assert kwargs.get("hook_event") == "TeamMail"
    assert "任务邮件" in args[0]
    # 延迟锁守卫照常安排
    assert m_single_shot.called


# ══════════════════════════════════════════════════════════
# ② preserve_input=True：不清输入框/附件、不记录历史
# ══════════════════════════════════════════════════════════


def test_on_send_clicked_preserve_input_keeps_input_area(qapp):
    """preserve_input=True 时 input_area.clear / _clear_attachments / _record_input_history 均不得调用"""
    inst = _make_main_widget_instance()

    with _patch_send_dependencies():
        inst._on_send_clicked("📨 **来自 [build@win_01] 的任务邮件：**\n\n请修复", hook_event="TeamMail", preserve_input=True)

    inst.input_area.clear.assert_not_called()
    inst._clear_attachments.assert_not_called()
    inst._record_input_history.assert_not_called()
    # 消息仍正常进入对话流
    inst._append_user_message.assert_called_once()
    inst._append_assistant_message.assert_called_once()
    turn_id = inst._append_user_message.return_value._turn_id
    assert isinstance(turn_id, str) and inst._append_assistant_message.return_value._turn_id == turn_id


@pytest.mark.parametrize("event", ["SessionSend", "SubAgentFinished", "PluginReminder"])
def test_idle_plugin_send_has_navigable_turn_after_reload(qapp, event):
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.conversation_engine.core.conversation.message_content import find_turn_index, get_user_round_ranges, group_messages_for_display
    from plugins.qt_frontend.widgets.question_edge_navigator import locate_question_batch, question_previews

    inst = _make_main_widget_instance()
    session = ChatSession()
    session.add_user_message("继续")
    session.add_assistant_message("上一轮")
    with _patch_send_dependencies():
        inst._on_send_clicked("继续", hook_event=event, preserve_input=True)
    user_card = inst._append_user_message.return_value
    turn_id = user_card._turn_id
    assert turn_id and inst._append_assistant_message.return_value._turn_id == turn_id

    # 走后台预处理的真实会话写入路径，替代外部模型请求。
    from plugins.conversation_engine.core.engines.ui.engine import InputPreparation

    def send(text, **kwargs):
        worker = InputPreparation(
            hook_mgr=None, session=session, user_text=text, content_to_store=text, user_prompt_ctx=None,
            pre_user_ctx=None, post_user_ctx=None, llm_config={}, adapter=MagicMock(), current_agent=None,
            window_workdir=".", agent_manager=None, tool_executor=None, tools_provider=lambda _: [],
            turn_id=kwargs["_turn_id"], hook_event=kwargs["_hook_event"],
        )
        worker.run()
        assert worker._error is None
        return True

    inst.backend = MagicMock()
    inst.backend.engine_state.is_streaming = False
    inst.backend.send_message_to_engine.side_effect = send
    inst.session_manager.get_current_session.return_value = session
    for name in ("_sync_batch_structures", "_fix_new_card_message_index", "_advance_visible_batch_window",
                 "_register_new_cards_into_batches", "_publish_title_request", "_update_history_questions_badge"):
        setattr(inst, name, MagicMock())
    inst._send_epoch = 0
    inst._finish_deferred_send("继续", event, None, None, None, session, inst._append_assistant_message.return_value,
                               None, user_card=user_card)
    session.add_assistant_message("本轮")
    restored = ChatSession.from_dict(session.to_dict())
    messages = restored.messages
    assert messages[2]["_turn_id"] == turn_id and messages[2]["_hook_event"] == event
    assert find_turn_index(messages, turn_id) == 1
    assert get_user_round_ranges(messages) == [(0, 2), (2, 4)]
    rows = question_previews(messages)
    assert len(rows) == 2 and rows[1].key == f"turn:{turn_id}"
    assert locate_question_batch(group_messages_for_display(messages), rows[1].key) == 2
    assert inst._count_user_messages(messages) == 2
    from importlib import import_module

    assert import_module("plugins.system-file-changes.ui.card_diff").find_card_round(restored, inst._append_assistant_message.return_value) == 1


def test_on_send_clicked_preserve_input_skips_attachment_merge(qapp):
    """preserve_input=True 且用户挂了附件：不把附件拼入邮件文本（附件属于用户编辑内容）"""
    inst = _make_main_widget_instance()
    inst._attachments = ["D:/tmp/photo.png"]

    with _patch_send_dependencies():
        inst._on_send_clicked("📨 **来自 [build@win_01] 的任务邮件：**\n\n请修复", hook_event="TeamMail", preserve_input=True)

    # 附件未拼接、未清空
    assert inst._build_user_text_with_attachments is not None or True  # 方法存在性无断言意义
    inst._clear_attachments.assert_not_called()
    sent_text = inst._append_user_message.call_args.args[0]
    assert "photo.png" not in sent_text, "preserve_input 时附件路径不得拼入邮件文本"


# ══════════════════════════════════════════════════════════
# ③ preserve_input=False（用户主动发送）：行为不变
# ══════════════════════════════════════════════════════════


def test_on_send_clicked_default_still_clears_input(qapp):
    """用户主动发送（默认）必须保持原行为：清空输入框/附件、记录历史"""
    inst = _make_main_widget_instance()

    with _patch_send_dependencies():
        inst._on_send_clicked("你好")

    inst.input_area.clear.assert_called_once()
    inst._clear_attachments.assert_called_once()
    inst._record_input_history.assert_called_once()
@pytest.mark.parametrize("cancel", [False, True])
def test_first_send_on_new_tab_keeps_event_loop_responsive(qtbot, cancel):
    import threading

    from PyQt5.QtCore import QTimer

    inst = _make_main_widget_instance()
    session = MagicMock(session_id="new-tab")
    inst.session_manager.get_current_session.return_value = session
    ready = threading.Event()
    inst._session_start_hook_ready = (session.session_id, ready)
    inst._finish_deferred_send = MagicMock()

    # hook 只能在下一次 Qt 事件分派后才能完成，模拟它需要主线程响应。
    processed = []

    def while_waiting():
        processed.append(True)
        if cancel:
            inst._reply_token = object()
            inst._is_streaming = False
            inst._deferred_send_pending = 0
        ready.set()

    with patch("plugins.conversation_engine.core.commands.command_manager.CommandManager.get_instance") as commands:
        commands.return_value.execute.return_value = None
        inst._on_send_clicked("第一条消息", preserve_input=True)
    assert inst._deferred_send_pending == 1 and not ready.is_set()
    inst._finish_deferred_send.assert_not_called()
    QTimer.singleShot(0, while_waiting)
    assistant = inst._append_assistant_message.return_value
    if cancel:
        qtbot.waitUntil(lambda: assistant.deleteLater.called)
        inst._finish_deferred_send.assert_not_called()
        assert inst._current_assistant_card is None
    else:
        qtbot.waitUntil(lambda: inst._finish_deferred_send.called)
        assert inst._finish_deferred_send.call_args.kwargs["session"] is session
    assert processed == [True]
