"""上方历史落高和下方流式增长重合时，跟踪真实可见回复在视口里的位置。"""

import pytest
from PyQt5.QtCore import QEvent, QObject, QPoint
from PyQt5.QtWidgets import QWidget

from tests.ui.test_scroll_stability import _wheel, chat  # noqa: F401

pytestmark = pytest.mark.ui


def test_history_settles_while_tail_grows(chat, qtbot):  # noqa: F811
    area = chat.chat_scroll_area
    bar = area.verticalScrollBar()
    viewport = area.viewport()
    button = chat._scroll_to_bottom_button
    samples = []

    class Observer(QObject):
        def eventFilter(self, a0, a1):
            if a1 is not None and a1.type() == QEvent.Type.Paint:
                samples.append(reply.mapTo(viewport, QPoint()))
            return False

    spy = Observer()
    # 底下模拟持续输出，上方模拟历史估高回收。中间保留真实的末条历史回复。
    tail = QWidget()
    tail.setFixedHeight(1)
    chat.chat_layout.addWidget(tail)
    earlier = None
    limits = None
    try:
        chat._scroll_to_bottom(sticky_ms=3000)
        qtbot.waitUntil(
            lambda: (
                tail.isVisible()
                and bar.value() == bar.maximum()
                and button.isHidden()
                and all(chat._batch_cards[i] and chat._batch_cards[i][0].is_layout_height_settled() for i in (-3, -1))
            ),
            timeout=10000,
        )
        earlier = chat._batch_cards[-3][0]
        reply = chat._batch_cards[-1][0]
        limits = earlier.minimumHeight(), earlier.maximumHeight()
        before = earlier.height()
        initial = reply.y()
        earlier.setFixedHeight(before + 1200)
        qtbot.waitUntil(lambda: reply.y() > initial + 1000 and bar.value() == bar.maximum())
        _wheel(chat, 12)
        assert bar.maximum() - bar.value() == 12
        assert not chat._should_follow_bottom()
        _wheel(chat, 228)
        qtbot.waitUntil(button.isVisible)
        point = reply.mapTo(viewport, QPoint())
        assert point.y() < viewport.height() and point.y() + reply.height() > 0
        viewport.installEventFilter(spy)
        # 两个布局增量方向相反、总高可完全不变，不能用滚动范围代替正文位置。
        for delta, growth in ((880, 320), (480, 400), (720, 600), (0, 800)):
            samples.clear()
            previous = reply.y()
            earlier.setFixedHeight(before + delta)
            tail.setFixedHeight(growth + 1)
            qtbot.waitUntil(lambda: bool(samples) and reply.y() != previous)
            assert all(sample == point for sample in samples), (point, samples)
            assert reply.mapTo(viewport, QPoint()) == point
            assert not chat._should_follow_bottom() and button.isVisible()
        viewport.removeEventFilter(spy)
        button.click()
        qtbot.waitUntil(lambda: bar.value() == bar.maximum() and button.isHidden())
        old = bar.maximum()
        tail.setFixedHeight(1001)
        qtbot.waitUntil(lambda: bar.value() == bar.maximum() > old)
        assert button.isHidden()
    finally:
        viewport.removeEventFilter(spy)
        if earlier is not None and limits is not None and chat._is_widget_alive(earlier):
            minimum, maximum = limits
            earlier.setMinimumHeight(minimum)
            earlier.setMaximumHeight(maximum)
        chat.chat_layout.removeWidget(tail)
        tail.hide()
        tail.deleteLater()
