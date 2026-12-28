"""长会话中的输入、查找、切换和滚动反馈。"""

import re

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QTextDocument
from PyQt5.QtWidgets import QScrollArea, QSplitter, QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer
from plugins.qt_frontend.widgets.history_first_paint import HistoryFirstPaintGate
from plugins.qt_frontend.widgets.message_search import MessageSearchBar, _UserMatchWindow
from plugins.qt_frontend.widgets.scroll_to_bottom_button import ScrollToBottomButton


def test_short_bubble_defers_accessories_and_settles_once(qtbot, monkeypatch):
    viewer = PlainTextViewer(initial_cap=360)
    qtbot.addWidget(viewer)
    viewer.show()
    viewer.append_chunk("首条正文")
    viewer.finish_streaming()
    assert not viewer._height_debounce_timer.isActive()
    assert viewer._mention_object is None and not viewer._scrollbar_styled
    calls = []
    measure = viewer._measure_document
    monkeypatch.setattr(viewer, "_measure_document", lambda: calls.append(1) or measure())
    viewer._do_resize_update()
    assert not calls
    viewer.set_text("长正文\n" * 60)
    assert viewer._scrollbar_styled
    edit = viewer.text_edit
    assert edit is not None and edit.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
    viewer.set_text("笔记", [("笔记", "note.txt")])
    assert viewer._mention_object is not None
    assert edit.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    doc = edit.document()
    assert doc is not None and doc.toPlainText() == "\ufffc"


@pytest.mark.parametrize(
    ("unit", "query"),
    [
        ("🦊 结论 ", "结论"),
        ("FiLe ", "file"),
        ("aaa", "Aa"),
        ("İıI", "i"),
        ("💡；", "；"),
        ("🦊 LoG 渲染 log ", "log"),
        ("标记 ſSKk", "s"),
        ("🦊 很长的关键字 ", "很长的关键字"),
    ],
)
def test_reverse_search_window_matches_forward_offsets(qapp, unit, query):
    text = unit * 1801
    document = QTextDocument()
    document.setPlainText(text)
    hits = list(re.finditer(re.escape(query), text, re.IGNORECASE))
    for index in (801, len(hits) - 1):
        window = _UserMatchWindow.build(document, query, index)
        assert window.total == len(hits)
        cursor = window.selections[index - window.first].cursor
        assert cursor.selectedText() == hits[index].group()
        assert cursor.selectionStart() == len(text[: hits[index].start()].encode("utf-16-le")) // 2


def test_keyboard_search_feedback_never_moves_focus_or_layout(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.resize(470, 42)
    bar.show_search("查找")
    qtbot.waitUntil(bar.input.hasFocus)
    bar.set_result_count(4, 1)
    events = []
    bar.nextRequested.connect(lambda: events.append(1))
    bar.previousRequested.connect(lambda: events.append(-1))
    size = bar.input.geometry()
    qtbot.keyClick(bar.input, Qt.Key.Key_Down)
    qtbot.keyClick(bar.input, Qt.Key.Key_Up)
    qtbot.keyClick(bar.input, Qt.Key.Key_F3)
    qtbot.keyClick(bar.input, Qt.Key.Key_F3, Qt.KeyboardModifier.ShiftModifier)
    assert events == [1, -1, 1, -1] and bar.input.hasFocus()
    assert bar.input.geometry() == size
    assert bar.previous_button._level == 1
    bar.reset_search()
    for button in (bar.previous_button, bar.next_button):
        assert button._flash is not None and not button._flash.state() and button._level == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    bar.show_search("继续")
    qtbot.keyClick(bar.input, Qt.Key.Key_F3)
    assert bar.next_button._flash is not None
    assert events[-1] == 1 and not bar.next_button._flash.state()
    bar.set_result_count(0)
    qtbot.keyClick(bar.input, Qt.Key.Key_Up)
    assert events[-1] == 1


def test_jump_position_uses_visible_page_and_coalesces_subpixel_steps(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = QWidget()
    qtbot.addWidget(host)
    scroll = QScrollArea(host)
    button = ScrollToBottomButton(host, scroll)
    host.show()
    bar = scroll.verticalScrollBar()
    assert bar is not None
    bar.setRange(50, 9050)
    bar.setPageStep(1000)
    button.watch_scrollbar(lambda: button.set_visible_pref(True))
    bar.setValue(4050)
    assert button.isVisible() and button._position == 50
    assert button.graphicsEffect() is None
    before = button.grab().toImage()
    updates = []
    monkeypatch.setattr(button, "update", lambda: updates.append(True))
    for i in range(1, 25):
        bar.setValue(4050 + i)
    assert not updates
    bar.setValue(7050)
    assert updates == [True] and button._position == 80
    assert button.grab().toImage() != before
    bar.setRange(50, 50)
    qtbot.waitUntil(button.isHidden)


def test_hint_is_gone_before_new_text_fades_in(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(420, 120)
    viewport.show()
    gate = HistoryFirstPaintGate(lambda: viewport, lambda: None, lambda *_: None)
    gate.begin("session")
    cover = gate._cover
    assert cover is not None
    cover.set_hint_visible(True)
    cover.advance_hint(Animations.HOVER_MS)
    assert cover._hint_opacity == 1
    gate.reveal(animate=True)
    assert not cover._hint_opacity and cover.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert cover._fade_anim.duration() == Animations.PRESS_MS
    gate.cancel()


def test_splitter_reads_each_handle_once_per_event_and_tracks_moves(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import splitter_corners as corners

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 600)
    panes = []
    for i in range(8):
        splitter = QSplitter(Qt.Orientation.Horizontal if i % 2 == 0 else Qt.Orientation.Vertical, host)
        splitter.setGeometry(i // 2 * 210, 0, 200, 200)
        splitter.addWidget(QWidget())
        splitter.addWidget(QWidget())
        panes.append(splitter)
    host.show()
    controller = corners.SplitterCornerController(host)
    seen = []
    rect = corners._handle_rect
    monkeypatch.setattr(corners, "_handle_rect", lambda h: seen.append(h) or rect(h))
    try:
        assert controller._find_corner(host, host.mapToGlobal(QPoint(15, 15))) is None
        assert len(seen) == len(set(seen)) == len(panes)
        point = host.mapToGlobal(QPoint(100, 100))
        assert controller._find_corner(host, point) is not None
        panes[1].move(0, 310)
        assert controller._find_corner(host, point) is None
    finally:
        controller.stop()
