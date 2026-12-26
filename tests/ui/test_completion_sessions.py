"""同一个输入框切换历史会话时，插件补全浮层应保留各自的编辑状态。"""

import pytest
from PyQt5 import sip
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QPlainTextEdit

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = pytest.mark.ui


class _Panel(QPlainTextEdit):
    closed = pyqtSignal()
    heightChanged = pyqtSignal()

    def show_card(self):
        # 插件首次打开从输入框取草稿，切回时调用它会覆盖未确认的编辑。
        self.setPlainText(self.context()["main_widget"].input_area.toPlainText())

    def hide_card(self):
        self.hide()
        self.closed.emit()

    def set_context_provider(self, provider):
        self.context = provider


def test_completion_follows_session_in_shared_window(ui_app, qtbot):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(window)
    a, b = (_seed_history(window, _make_messages(1, False), f"浮层-{name}") for name in "AB")
    registry = UIPluginRegistry.get_instance()
    owner, key = "test-session-panel", "test-session-panel:preview"
    registry.register_floating_card(owner, key, _Panel, container="completion", metadata={"hide_sidebar": True})

    def switch(sid):
        ui_app["tm"]._bind_session(sid)
        qtbot.waitUntil(lambda: window._displayed_session_id == sid and not window._loading_session, timeout=10000)

    try:
        switch(a)
        registry.reveal_floating_card(key, window)
        first = registry.get_floating_card_widget(key, window)
        qtbot.waitUntil(first.isVisible)
        first.setPlainText("A 的内容")

        switch(b)
        assert not first.isVisible()
        assert registry.get_floating_card_widget(key, window) is None
        registry.reveal_floating_card(key, window)
        second = registry.get_floating_card_widget(key, window)
        qtbot.waitUntil(second.isVisible)
        assert second is not first and not second.toPlainText()
        second.setPlainText("B 的内容")
        first.setPlainText("A 的后台结果")
        first.closed.emit()
        assert second.isVisible() and second.toPlainText() == "B 的内容"
        assert first.context()["session_id"] == a
        assert "main_widget" not in first.context()
        assert second.context()["session_id"] == b

        switch(a)
        assert registry.get_floating_card_widget(key, window) is first
        qtbot.waitUntil(first.isVisible)
        assert first.toPlainText() == "A 的后台结果" and not second.isVisible()
        assert first.receivers(first.heightChanged) == 1
        hidden = []
        window._card_manager.on_card_hidden(window._window_id, key, hidden.append)
        registry.toggle_floating_card(key, window)
        assert hidden == [key]
        switch(b)
        qtbot.waitUntil(second.isVisible)
        assert second.toPlainText() == "B 的内容"
        switch(a)
        assert first.isHidden() and second.isHidden()
        assert not window._card_manager.is_card_visible(key, window._window_id)
        registry.unload_plugin(owner)
        qtbot.waitUntil(lambda: sip.isdeleted(first) and sip.isdeleted(second))
        assert key not in window._completion_container._cards
    finally:
        registry.unload_plugin(owner)
        _reset_to_empty_session(window)


def test_completion_new_session_and_disposal(ui_app, qtbot):
    """新建空白会话也要隔离。销毁旧会话不能关闭前台同名面板。"""
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner, key = "test-draft-panel", "test-draft-panel:preview"
    registry.register_floating_card(owner, key, _Panel, container="completion", metadata={"hide_sidebar": True})

    def show():
        registry.reveal_floating_card(key, window)
        widget = registry.get_floating_card_widget(key, window)
        qtbot.waitUntil(widget.isVisible)
        return widget

    try:
        window._create_new_session()
        a = window._current_session_id
        window.input_area.clear()
        first = show()
        first.setPlainText("第一个空白会话")
        window._create_new_session()
        b = window._current_session_id
        assert b != a and first.isHidden()
        assert window._completion_container._plugin_id is None
        second = show()
        assert second is not first and not second.toPlainText()
        registry.drop_scope_state(a)
        qtbot.waitUntil(lambda: sip.isdeleted(first))
        assert second.isVisible() and window._completion_container._plugin_id == key
        qtbot.keyClick(window.input_area, Qt.Key_Escape)
        assert second.isHidden() and window._completion_container._plugin_id is None
        assert show() is second
        registry.drop_scope_state(b)
        qtbot.waitUntil(lambda: sip.isdeleted(second))
        assert registry.get_floating_card_widget(key, window) is None
        assert window._completion_container._plugin_id is None
        assert key not in window._completion_container._cards
        assert not window._card_manager.is_card_visible(key, window._window_id)
    finally:
        registry.unload_plugin(owner)
        _reset_to_empty_session(window)
