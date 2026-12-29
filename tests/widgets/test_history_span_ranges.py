"""与实时扫描逐项比对，特别覆盖 Qt 布局尚未传播和控件被复用的时刻。"""

import gc
import weakref

import pytest
from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QScrollArea, QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout


@pytest.fixture
def long_list(qtbot, qapp):
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(540, 510)
    body = win.chat_container = QWidget()
    layout = win.chat_layout = ChatMessageLayout(body, area)
    area.setWidget(body)
    win._batch_placeholders = {}
    win._message_batch = []
    win._virtual_scroll_buffer = 1
    win._incremental_visible_batch_count = 8
    for i in range(321):
        if i in (38, 229):
            card = MessageCard(role="assistant", parent=body)
            card._message_index = i
            card.setFixedHeight(90)
            layout.addWidget(card)
        else:
            assert win._install_batch_placeholder(i, 60 + (i % 7) * 11, i)
    area.show()
    qapp.processEvents()
    bar = area.verticalScrollBar()
    assert bar is not None and bar.maximum() > 0
    return win


def _warm(win):
    for _ in range(10):
        assert win._scan_chat_layout_once()["rng"] is not None
    layout = win.chat_layout
    assert len(layout.widgets_near(0, 600, win._batch_placeholders)) < 150


def _compare(win, monkeypatch):
    actual = win._scan_chat_layout_once()
    expected_range = win._viewport_batch_range()
    assert actual is not None and actual["rng"] == expected_range
    with monkeypatch.context() as patch:
        patch.setattr(ChatMessageLayout, "widgets_near", None)
        assert actual == win._scan_chat_layout_once()
        assert expected_range == win._viewport_batch_range()


def test_stable_scroll_and_live_moves(long_list, monkeypatch, qapp):
    win = long_list
    bar = win.chat_scroll_area.verticalScrollBar()
    _warm(win)
    for i in range(61):
        bar.setValue(round(bar.maximum() * i / 60))
        qapp.processEvents()
        _compare(win, monkeypatch)
    bar.setValue(0)
    _warm(win)
    # 子控件在原生布局以外被移入视口，下一次查询必须立刻看见。
    last = win._batch_placeholders[320]
    QWidget.move(last, 0, 10)
    _compare(win, monkeypatch)
    assert win._viewport_batch_range()[1] == 320
    _warm(win)
    last.hide()
    last.move(0, 1600)
    _compare(win, monkeypatch)
    last.show()
    qapp.processEvents()
    _compare(win, monkeypatch)


def test_resize_replace_reindex_and_release(long_list, monkeypatch, qapp):
    win = long_list
    area = win.chat_scroll_area
    _warm(win)
    area.resize(600, 650)
    win._batch_placeholders[0].set_extent(5, 144, win.chat_layout.spacing())
    _compare(win, monkeypatch)
    qapp.processEvents()
    _compare(win, monkeypatch)
    _warm(win)
    old = win._batch_placeholders.pop(0)
    old_ref = weakref.ref(old)
    win._remove_placeholder_widget(old)
    assert win._install_batch_placeholder(0, 155, 0)
    del old
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    gc.collect()
    assert old_ref() is None
    _compare(win, monkeypatch)
    _warm(win)
    win._batch_placeholders = {i + 14: slot for i, slot in win._batch_placeholders.items()}
    for value in (0, 40, 100, 16000, 25):
        area.verticalScrollBar().setValue(value)
        _compare(win, monkeypatch)
    win.chat_layout.setEnabled(False)
    win._batch_placeholders[334].move(0, 65)
    assert win._viewport_batch_range()[1] == 334
    _compare(win, monkeypatch)


def test_hidden_or_custom_slots_are_not_indexed(long_list, monkeypatch, qapp):
    win = long_list
    widget = win._batch_placeholders[270]
    widget.hide()
    extra = QWidget(win.chat_container)
    extra.setFixedHeight(80)
    win.chat_layout.addWidget(extra)
    extra.show()
    win._batch_placeholders[500] = extra
    qapp.processEvents()
    _warm(win)
    extra.move(0, 1)
    widget.move(0, 2)
    assert win._viewport_batch_range()[1] == 500
    _compare(win, monkeypatch)
    win.chat_scroll_area.hide()
    win._batch_placeholders[164].move(0, 2)
    _compare(win, monkeypatch)
