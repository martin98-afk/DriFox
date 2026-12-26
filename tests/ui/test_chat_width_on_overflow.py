"""聊天区从一屏变成多屏，以及删除长消息时，不应横向重排。"""

import pytest
from PyQt5.QtWidgets import QWidget

from tests.ui.test_history_first_paint import _reset_to_empty_session


@pytest.mark.ui
def test_chat_width_is_stable_across_first_overflow(ui_app, qtbot):
    host = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(host)
    area = host.chat_scroll_area
    bar = area.verticalScrollBar()
    tail = QWidget()
    tail.setFixedHeight(1)
    host.chat_layout.addWidget(tail)
    try:
        qtbot.waitUntil(lambda: area.isVisible() and bar.maximum() == 0)
        qtbot.wait(80)
        initial = area.viewport().width(), host.chat_container.width()
        tail.setFixedHeight(area.height() + 180)
        qtbot.waitUntil(lambda: bar.maximum() >= 180 and bar.isVisible())
        qtbot.wait(80)
        assert (area.viewport().width(), host.chat_container.width()) == initial
        tail.setFixedHeight(1)
        qtbot.waitUntil(lambda: bar.maximum() == 0)
        qtbot.wait(80)
        assert (area.viewport().width(), host.chat_container.width()) == initial
    finally:
        host.chat_layout.removeWidget(tail)
        tail.hide()
        tail.deleteLater()
        _reset_to_empty_session(host)
