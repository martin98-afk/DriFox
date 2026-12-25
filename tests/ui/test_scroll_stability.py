"""对话区滚动稳定性（离屏主窗口）。"""

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QWidget

from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = pytest.mark.ui


def _wheel(mw, dy):
    viewport = mw.chat_scroll_area.viewport()
    pos = viewport.rect().center()
    event = QWheelEvent(
        pos, viewport.mapToGlobal(pos), QPoint(0, dy), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False
    )
    QApplication.sendEvent(viewport, event)


@pytest.fixture
def chat(ui_app, qtbot):
    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    try:
        mw._switch_to_session_by_id(_seed_history(mw, _make_messages(50, True), "scroll-stability"))
        bar = mw.chat_scroll_area.verticalScrollBar()
        qtbot.waitUntil(
            lambda: (
                not mw._loading_session
                and not mw._history_first_paint_gate().is_waiting
                and bar.value() == bar.maximum() > 1000
                and not mw._virtual_scroll_timer.isActive()
                and not mw._scroll_sync_timer.isActive()
            ),
            timeout=10000,
        )
        yield mw
    finally:
        _reset_to_empty_session(mw)


def test_idle_placeholder_replacement_keeps_reading_position(chat):
    """停手后异步补建上方历史，不得因先摘占位再建卡产生往返位移。"""
    bar = chat.chat_scroll_area.verticalScrollBar()
    _wheel(chat, 225)
    assert not chat._should_follow_bottom()
    idx = max(i for i, ph in chat._batch_placeholders.items() if ph.geometry().bottom() < bar.value())
    anchor = chat.chat_layout.indexOf(chat._batch_placeholders[idx])
    values = []
    bar.valueChanged.connect(values.append)
    try:
        chat._restore_pending_placeholder_batches([(idx, anchor)])
        assert chat._batch_cards[idx]
        assert not values
    finally:
        bar.valueChanged.disconnect(values.append)


def test_wheel_back_to_bottom_follows_growth_without_reversing(chat, qtbot):
    bar = chat.chat_scroll_area.verticalScrollBar()
    _wheel(chat, 180)
    _wheel(chat, -180)
    assert bar.value() == bar.maximum()
    values = [bar.value()]
    bar.valueChanged.connect(values.append)
    try:
        tail = QWidget()
        tail.setFixedHeight(90)
        chat.chat_layout.addWidget(tail)
        for height in (90, 180, 270):
            previous = bar.value()
            tail.setFixedHeight(height)
            qtbot.waitUntil(lambda: bar.value() == bar.maximum() > previous)
        assert values == sorted(values)
    finally:
        bar.valueChanged.disconnect(values.append)


def test_reactivation_after_background_growth_respects_reading(chat, qtbot):
    """仅切到别的应用再切回，聊天页本身不经历 hide/show。"""
    bar = chat.chat_scroll_area.verticalScrollBar()
    chat._bottom_anchor_timer.stop()
    chat._bottom_anchor_deadline = 0.0
    chat._ensure_ab_active = False
    old = bar.value()
    tail = QWidget()
    tail.setFixedHeight(450)
    chat.chat_layout.addWidget(tail)
    qtbot.waitUntil(lambda: bar.maximum() > old + 400)
    assert bar.value() == old
    QApplication.sendEvent(chat, QEvent(QEvent.WindowActivate))
    qtbot.waitUntil(lambda: bar.value() == bar.maximum())
    _wheel(chat, 180)
    reading = bar.value()
    QApplication.sendEvent(chat, QEvent(QEvent.WindowActivate))
    qtbot.wait(180)
    assert bar.value() == reading < bar.maximum()


def test_idle_recycle_does_not_scroll_through_temporary_heights(chat, qtbot, monkeypatch):
    """收回视口外卡片时，占位和旧卡不能同时计入列表高度。"""
    bar = chat.chat_scroll_area.verticalScrollBar()
    _wheel(chat, 180)
    qtbot.wait(1300)
    values = []
    bar.valueChanged.connect(values.append)
    try:
        monkeypatch.setattr(chat, "_incremental_visible_batch_count", 1)
        before = len(chat._batch_placeholders)
        chat._recycle_out_of_view_batches()
        assert len(chat._batch_placeholders) > before
        assert not values
    finally:
        bar.valueChanged.disconnect(values.append)
