"""欢迎页插件切换尚未结束时，改变窗口大小不得保留旧尺寸的合成帧。"""

import pytest
from PyQt5.QtCore import QPoint

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.utils.design_tokens import Animations


@pytest.mark.ui
def test_resize_while_switching_welcome_plugin(ui_app, qtbot, monkeypatch):
    chat, window = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner = "test-resize-welcome"
    original = window.size()
    registry.register_welcome_tab(owner, "resize-demo", "长页", lambda ctx: "<p>内容</p>" * 200)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(chat, "_first_run_enabled", False)
    try:
        window.resize(1080, 760)
        chat._create_new_session()
        chat._show_initial_welcome()
        card = chat._get_or_create_welcome_card()
        footer = chat._welcome_footer
        qtbot.waitUntil(lambda: card.viewer is not None and footer.isVisible())
        card.set_welcome_mode("sessions")
        qtbot.waitUntil(lambda: footer._outgoing is None)
        card.set_welcome_mode("resize-demo")
        assert footer._outgoing is not None
        footer._motion.pause()
        footer._motion.setCurrentTime(40)
        window.resize(1020, 570)
        qtbot.waitUntil(lambda: footer._outgoing is None, timeout=1500)
        assert card.layout().isEnabled() and card._viewer_container.graphicsEffect() is None
        qtbot.waitUntil(lambda: card.geometry() == chat.chat_layout.contentsRect())
        assert card.viewer.mapTo(chat.chat_scroll_area, QPoint()).y() == 0
        assert chat.chat_scroll_area.verticalScrollBar().maximum() == 0
    finally:
        window.resize(original)
        registry.unload_plugin(owner)
