"""同一个输入框切换历史会话时，插件补全浮层应保留各自的编辑状态。"""

import pytest
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QPlainTextEdit

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = pytest.mark.ui


class _Panel(QPlainTextEdit):
    closed = pyqtSignal()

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
        window._switch_to_session_by_id(sid)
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
        assert second.context()["session_id"] == b

        switch(a)
        assert registry.get_floating_card_widget(key, window) is first
        qtbot.waitUntil(first.isVisible)
        assert first.toPlainText() == "A 的后台结果" and not second.isVisible()
        registry.toggle_floating_card(key, window)
        switch(b)
        qtbot.waitUntil(second.isVisible)
        assert second.toPlainText() == "B 的内容"
        switch(a)
        assert first.isHidden() and second.isHidden()
        assert not window._card_manager.is_card_visible(key, window._window_id)
    finally:
        registry.unload_plugin(owner)
        _reset_to_empty_session(window)
