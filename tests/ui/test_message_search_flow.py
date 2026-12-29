"""会话搜索使用完整窗口和临时历史，键盘事件只发往离屏控件。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = pytest.mark.ui


def test_search_submit_and_switch_session(ui_app, qtbot, ui_capture):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    try:
        sid = _seed_history(chat, _make_messages(12, False), "搜索与定位")
        chat._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: chat._displayed_session_id == sid and not chat._loading_session, timeout=10000)
        chat._toggle_message_search()
        bar = chat._message_search_bar
        bar.input.setText("个问题")
        qtbot.keyClick(bar.input, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: bar.result_label.text() == "1/12")
        qtbot.keyClick(bar.input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        assert bar.result_label.text() == "12/12"
        bar.input.setText("个回答")
        qtbot.keyClick(bar.input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        qtbot.waitUntil(lambda: bar.result_label.text() == "12/12")
        ui_capture(bar, "message-search")
        ui_capture(ui_app["tm"], "search-chat")
        # 首屏尚在落高时连续定位首尾，旧的阅读保位高度不能压住新正文。
        target = chat._message_search_active_card
        qtbot.waitUntil(
            lambda: target.viewer is not None and target.viewer.isVisible() and target.viewer._document_height > 0
        )
        qtbot.waitUntil(
            lambda: (
                target.viewer.height() <= target.viewer.parentWidget().height()
                and chat.chat_container.height() >= chat.chat_layout.minimumSize().height()
            ),
            timeout=2000,
        )
        # 在一轮查询内连续定位，按键与按钮共用计数，焦点仍留在输入框。
        qtbot.keyClick(bar.input, Qt.Key.Key_Down)
        assert bar.result_label.text() == "1/12"
        qtbot.keyClick(bar.input, Qt.Key.Key_F3)
        assert bar.result_label.text() == "2/12"
        qtbot.keyClick(bar.input, Qt.Key.Key_F3, Qt.KeyboardModifier.ShiftModifier)
        assert bar.result_label.text() == "1/12"
        qtbot.keyClick(bar.input, Qt.Key.Key_Up)
        assert bar.result_label.text() == "12/12"
        # Tab 进入操作按钮后仍能定位、修改查询和退出搜索。
        qtbot.keyClick(bar.input, Qt.Key.Key_Tab)
        assert bar.focusWidget() is bar.previous_button
        qtbot.keyClick(bar.previous_button, Qt.Key.Key_Return)
        assert bar.result_label.text() == "11/12"
        qtbot.keyClick(bar.previous_button, Qt.Key.Key_F3)
        assert bar.result_label.text() == "12/12"
        qtbot.keyClick(bar.previous_button, Qt.Key.Key_Tab)
        assert bar.focusWidget() is bar.next_button
        qtbot.keyClick(bar.next_button, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
        assert bar.result_label.text() == "1/12"
        qtbot.keyClick(bar.next_button, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        assert bar.focusWidget() is bar.input and bar.input.selectedText() == "个回答"
        qtbot.keyClick(bar.input, Qt.Key.Key_Tab)
        qtbot.keyClick(bar.previous_button, Qt.Key.Key_Escape)
        assert bar.isHidden() and not chat._message_search_hits
        chat._toggle_message_search()
        bar.input.setText("不应跨会话执行")
        chat._create_new_session()
        qtbot.waitUntil(bar.isHidden)
        assert QApplication.activeWindow() is not bar
        assert not bar._search_debounce.isActive()
        assert bar._work is None
        assert not chat._message_search_hits
    finally:
        chat._close_message_search()
        _reset_to_empty_session(chat)


def test_search_tracks_theme_and_sidebar_width(ui_app, qtbot, ui_capture):
    from plugins.qt_frontend.utils import theme_mode
    from plugins.qt_frontend.utils.design_tokens import Colors
    from plugins.qt_frontend.utils.theme_manager import theme_manager
    from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    original = theme_mode.current_mode()
    _reset_to_empty_session(chat)

    def switch(mode):
        epoch = ThemeRefreshCoordinator.get_appearance_epoch()
        theme_mode.set_mode(mode, save=False)
        qtbot.waitUntil(lambda: ThemeRefreshCoordinator.get_appearance_epoch() > epoch)

    try:
        session = _seed_history(chat, _make_messages(12, False), "主题切换时搜索")
        chat._switch_to_session_by_id(session)
        qtbot.waitUntil(lambda: chat._displayed_session_id == session and not chat._loading_session, timeout=10000)
        chat._toggle_message_search()
        bar = chat._message_search_bar
        bar.input.setText("个问题")
        qtbot.keyClick(bar.input, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: bar.result_label.text() == "1/12")
        for _ in range(5):
            qtbot.keyClick(bar.input, Qt.Key.Key_Down)
        for mode in ("dark", "light"):
            switch(mode)
            assert theme_manager.is_light_theme() == (mode == "light")
            assert Colors.BORDER in bar.styleSheet()
            assert bar.input.text() == "个问题" and bar.result_label.text() == "6/12"
            for width in (220, 470):
                bar.resize(width, 42)
                assert bar.result_label.isHidden() == (width == 220)
                assert bar.input.toolTip() == ("6/12" if width == 220 else "")
                assert bar.result_label._progress == 0.5
                ui_capture(bar, f"search-{mode}-{width}", delay=0)
        bar.input.setText("未匹配短语")
        qtbot.keyClick(bar.input, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: bar.result_label.text() == "未找到")
        bar.resize(220, 42)
        assert bar._empty_notice.isVisible() and bar.focusWidget() is bar.input
        ui_capture(bar, "search-no-results", delay=0)
    finally:
        chat._close_message_search()
        switch(original)
        _reset_to_empty_session(chat)
