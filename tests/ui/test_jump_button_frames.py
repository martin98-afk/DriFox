"""贴底时增加内容不应先弹出按钮。用实际主窗口及 Qt Show 事件覆盖中间状态。"""

import pytest
from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from tests.ui.test_scroll_stability import _wheel, chat  # noqa: F401

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("motion", [False, True])
def test_growth_does_not_flash_jump_button(chat, qtbot, monkeypatch, motion):  # noqa: F811
    monkeypatch.setattr(Animations, "motion_enabled", lambda: motion)
    button = chat._scroll_to_bottom_button
    bar = chat.chat_scroll_area.verticalScrollBar()
    qtbot.waitUntil(button.isHidden)
    shows = []

    class Observer(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Show:
                shows.append((bar.value(), bar.maximum()))
            return False

    spy = Observer()
    button.installEventFilter(spy)
    tail = QWidget()
    tail.setFixedHeight(1)
    chat.chat_layout.addWidget(tail)
    try:
        chat._scroll_to_bottom(sticky_ms=3000)
        qtbot.waitUntil(lambda: tail.isVisible() and bar.value() == bar.maximum())
        for height in range(250, 3001, 250):
            before = bar.maximum()
            tail.setFixedHeight(height)
            qtbot.waitUntil(lambda: bar.value() == bar.maximum() > before)
        print(f"跟底 12 次，按钮弹出 {len(shows)} 次")
        assert not shows
        _wheel(chat, 240)
        assert not button.isHidden()
        qtbot.waitUntil(lambda: button.isVisible() and not chat._should_follow_bottom())
        current = bar.value()
        tail.setFixedHeight(3400)
        qtbot.waitUntil(lambda: bar.maximum() - current > 500)
        assert bar.value() == current and len(shows) == 1
        button.click()
        qtbot.waitUntil(lambda: button.isHidden() and bar.value() == bar.maximum())
    finally:
        button.removeEventFilter(spy)
        chat.chat_layout.removeWidget(tail)
        tail.hide()
        tail.deleteLater()
