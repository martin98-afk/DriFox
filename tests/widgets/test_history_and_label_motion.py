"""会话交接、长标题改宽和悬停滚动的交互回归。"""

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, Qt
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets import history_first_paint
from plugins.qt_frontend.widgets.elided_label import _ElidedLabel
from plugins.qt_frontend.widgets.history_span import HistorySpan


def test_opaque_cover_stops_clipping_before_crossfade(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    monkeypatch.setattr(history_first_paint, "_cover_background", lambda: "#222222")
    cover = history_first_paint._FirstPaintCover(host)
    host.show()
    assert cover.testAttribute(Qt.WA_OpaquePaintEvent)
    monkeypatch.setattr(history_first_paint, "_cover_background", lambda: "rgba(12, 34, 56, 0.4)")
    cover.apply_theme()
    assert not cover.testAttribute(Qt.WA_OpaquePaintEvent)
    monkeypatch.setattr(history_first_paint, "_cover_background", lambda: "#ffffff")
    cover.apply_theme()
    assert cover.testAttribute(Qt.WA_OpaquePaintEvent)
    cover.fade_out(cover.hide)
    assert not cover.testAttribute(Qt.WA_OpaquePaintEvent)
    cover._fade_anim.setCurrentTime(cover._fade_anim.duration() // 2)
    cover.apply_theme()
    assert not cover.testAttribute(Qt.WA_OpaquePaintEvent)
    cover._fade_anim.setCurrentTime(cover._fade_anim.duration())
    assert cover.isHidden()


def test_recycled_span_never_becomes_a_window(qtbot):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    host = QWidget()
    qtbot.addWidget(host)
    host.chat_layout = QVBoxLayout(host)
    span = HistorySpan(host)
    host.chat_layout.addWidget(span)
    host.show()
    OpenAIChatToolWindow._remove_placeholder_widget(host, span)
    assert span.isHidden() and not span.isWindow() and host.chat_layout.count() == 0
    QCoreApplication.sendPostedEvents(span, QEvent.DeferredDelete)
    assert sip.isdeleted(span)


@pytest.mark.parametrize("mode", [Qt.ElideLeft, Qt.ElideRight, Qt.ElideMiddle])
def test_long_paths_match_native_elision_after_rebinding(qtbot, mode):
    label = _ElidedLabel("", elide_mode=mode)
    qtbot.addWidget(label)
    label.show()
    for part in ("工作区/配置/", "file.123_A-V ", "🦊/e\u0301/אב/"):
        title = part * 42 + "目标" + part * 40
        label.setText(title)
        fm = label.fontMetrics()
        for width in (160, 322, 1280, 340, 8000):
            label.resize(width, 24)
            assert label.text() == fm.elidedText(title, mode, width)
        label.resize(360, 24)
        label.setHighlights(["目标"], "#ffaa33")
        assert "目标</span>" in label.text()


def test_hover_only_schedules_for_clipped_titles(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    label = _ElidedLabel("会话标题" * 6, hover_scroll=True)
    qtbot.addWidget(label)
    label.resize(900, 28)
    label.show()
    label.enterEvent(QEvent(QEvent.Enter))
    assert label._scroll_timer is None and label._scroll_delay_timer is None
    label.resize(110, 28)
    assert label._scroll_delay_timer.isActive()
    label._begin_scroll()
    label._scroll_timer.setInterval(900)
    label._scroll_offset = 50
    label.resize(900, 28)
    assert not label._is_scrolling() and not label._scroll_delay_timer.isActive()
    assert label._scroll_offset == 0


def test_initial_history_range_preserves_existing_card_and_placeholder(qtbot, monkeypatch):
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.widgets import history_prefetch
    from tests.widgets.test_history_jump_chunked_load import _make_win

    monkeypatch.setattr(history_prefetch, "seed_history", lambda _: None)
    win = _make_win(batch_count=10, visible_start=9)
    win._estimate_batch_height = lambda _: 120
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    host = win.chat_container = QWidget()
    area.setWidget(host)
    layout = win.chat_layout = QVBoxLayout(host)
    first, second, last = QWidget(host), QWidget(host), QWidget(host)
    win._batch_cards[2] = [first, second]
    win._batch_cards[9] = [last]
    layout.addWidget(first)
    layout.addWidget(second)
    win._insert_history_span(5, 6, 120, 2)
    existing = win._batch_placeholders[5]
    layout.addWidget(last)
    win._prepare_history_drag_range()
    win._prepare_history_drag_range()
    slots = win._batch_placeholders
    assert [layout.itemAt(i).widget() for i in range(layout.count())] == [
        slots[0],
        first,
        second,
        slots[3],
        existing,
        slots[6],
        last,
    ]
    assert {i: getattr(span, "_history_span", (1,))[0] for i, span in slots.items()} == {0: 2, 3: 2, 5: 1, 6: 3}
