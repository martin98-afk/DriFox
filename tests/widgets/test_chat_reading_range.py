"""历史占位、实际阅读区域和跨会话的贴底回调。"""

from time import monotonic
from types import SimpleNamespace
from weakref import ref

import pytest
from PyQt5.QtCore import QObject, QTimer
from PyQt5.QtWidgets import QScrollArea, QWidget

from plugins.qt_frontend import main_widget
from plugins.qt_frontend.widgets.conversation import scroll_follow_mixin as follow
from plugins.qt_frontend.widgets.history_span import HistorySpan
from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout


class _Slots(dict):
    scans = 0

    def items(self):
        self.scans += 1
        return super().items()


@pytest.fixture
def chat(qtbot):
    win = main_widget.OpenAIChatToolWindow.__new__(main_widget.OpenAIChatToolWindow)
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(400, 200)
    area.setWidgetResizable(True)
    body = win.chat_container = QWidget()
    layout = win.chat_layout = ChatMessageLayout(body, area)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    area.setWidget(body)
    win._batch_placeholders = _Slots()
    win._message_batch = [[{"content": str(i)}] for i in range(300)]
    win._user_intentionally_away_from_bottom = True
    win._scroll_sync_timer = QTimer(area)
    return win


def test_reading_position_reuses_live_layout_and_validates_reindexed_slots(chat, qapp, monkeypatch):
    for i in range(256):
        assert chat._install_batch_placeholder(i, 74, i)
    area = chat.chat_scroll_area
    area.show()
    qapp.processEvents()
    layout = chat.chat_layout
    bar = area.verticalScrollBar()
    bar.setValue(204 * 80 + 17)
    for _ in range(9):
        layout.widgets_near(bar.value(), bar.value() + area.viewport().height(), chat._batch_placeholders)
    assert chat._viewport_reading_position() == (204, -17)
    assert chat._batch_placeholders.scans == 0
    chat._batch_placeholders = _Slots((i + 1, w) for i, w in chat._batch_placeholders.items())
    assert chat._viewport_reading_position() == (205, -17)
    assert chat._batch_placeholders.scans == 1
    assert chat._viewport_reading_position() == (205, -17)
    assert chat._batch_placeholders.scans == 1
    # 移动到视口里的早期占位必须优先，禁用范围索引时也使用同一阅读位置。
    chat._batch_placeholders[1].move(0, bar.value() + 5)
    assert chat._viewport_reading_position() == (1, 5)
    monkeypatch.setattr(ChatMessageLayout, "widgets_near", None)
    assert chat._viewport_reading_position() == (1, 5)


def test_partial_history_span_gap_must_not_select_a_fully_obscured_row(chat, qapp):
    chat._insert_history_span(0, 20, 80, 0)
    area = chat.chat_scroll_area
    area.show()
    qapp.processEvents()
    area.verticalScrollBar().setValue(74)
    assert chat._viewport_reading_position() == (1, 6)
    # 输入区和标题占满窗口，裸露 6px 恰好全是行间距。
    chat._chat_viewport = SimpleNamespace(top=0, bottom=area.viewport().height() - 6)
    assert chat._viewport_reading_position() is None
    chat._chat_viewport.bottom -= 1
    assert chat._viewport_reading_position() == (1, 6)


def test_scroll_drops_hidden_anchor_even_when_old_geometry_still_intersects(chat, qapp, monkeypatch):
    old, new = QWidget(chat.chat_container), QWidget(chat.chat_container)
    chat.chat_scroll_area.show()
    qapp.processEvents()
    old.hide()
    chat._viewport_reading_anchor = (old, 0)
    chat._scroll_anchor_candidates = [new]
    chat._forget_reading_offset = lambda: chat.__dict__.pop("_viewport_reading_anchor", None)
    monkeypatch.setattr(new, "installEventFilter", lambda _host: None)
    chat._capture_scroll_reading_anchor()
    assert chat._viewport_reading_anchor == (new, new.y())


def test_first_paint_ignores_touching_edges_and_hidden_placeholders(chat, qapp, monkeypatch):
    class Card(QWidget):
        def is_layout_height_settled(self):
            return self.y() == 30

    monkeypatch.setattr(main_widget, "MessageCard", Card)
    cards = [Card(chat.chat_container) for _ in range(3)]
    placeholder = HistorySpan(chat.chat_container)
    for widget in (*cards, placeholder):
        chat.chat_layout.addWidget(widget)
    area = chat.chat_scroll_area
    area.show()
    qapp.processEvents()
    chat.chat_layout.setEnabled(False)
    for widget, top in zip(cards, (-20, 30, area.viewport().height())):
        widget.setGeometry(0, top, 300, 20)
    placeholder.hide()
    placeholder.setGeometry(0, 60, 300, 20)
    state = chat._history_first_paint_state()
    assert state["visible_cards"] == 1
    assert state["pending_cards"] == 0
    assert state["offscreen_pending"]


def test_delayed_follow_does_not_keep_closed_window_alive(qapp, monkeypatch):
    callbacks = []
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: callbacks.append(callback))
    win = QObject()
    owner = ref(win)
    follow._schedule_bottom_recheck(win, 300)
    del win
    assert owner() is None
    callbacks.pop()()


def test_loading_jump_outlives_tail_but_still_honors_hard_cap(chat):
    chat._user_intentionally_away_from_bottom = False
    chat._pending_scroll_to_index = 7
    chat._jump_scroll_lock_until = monotonic() - 0.1
    assert not chat._should_follow_bottom()
    chat._jump_scroll_lock_until -= follow.JUMP_SCROLL_LOCK_HARD_CAP_MS / 1000
    assert chat._should_follow_bottom()


def test_follow_reset_releases_old_reading_cards_and_wheel_history(chat):
    wrapper = QObject()
    owner = ref(wrapper)
    chat._scroll_anchor_candidates = [wrapper]
    chat._scroll_anchor_full_scan_at = monotonic()
    chat._history_motion = (monotonic(), 5000)
    chat._history_travel = (320, 320, 320, 320)
    chat._release_viewport_hold = lambda: None
    del wrapper
    chat._reset_bottom_follow()
    assert owner() is None
    assert not chat.__dict__.get("_scroll_anchor_full_scan_at")
    assert not chat.__dict__.get("_history_motion")
    assert not chat.__dict__.get("_history_travel")


def test_wheel_cancels_pending_scroll_only_once(chat, qapp):
    chat._insert_history_span(0, 20, 80, 0)
    area = chat.chat_scroll_area
    area.show()
    qapp.processEvents()
    chat._programmatic_scroll_depth = 0
    chat._bottom_anchor_deadline = 0
    chat._history_load_threshold = 20
    chat._pending_scroll_to_bottom = True
    stops = []
    chat._scroll_bottom_timer = SimpleNamespace(stop=lambda: stops.append(True))
    chat._capture_scroll_reading_anchor = lambda **_: None
    chat._mark_user_scroll_input()
    bar = area.verticalScrollBar()
    for value in (600, 500, 400):
        bar.setValue(value)
        chat._on_scroll_changed(value)
    assert stops == [True]
    assert not chat._pending_scroll_to_bottom


def test_first_paint_tolerates_container_teardown_while_restoring_position(chat, monkeypatch):
    chat._jump_reading_card = QWidget(chat.chat_container)
    chat._jump_reading_offset = 0

    def missing():
        raise RuntimeError("聊天容器已销毁")

    monkeypatch.setattr(chat.chat_scroll_area, "widget", missing)
    state = chat._history_first_paint_state()
    assert state["layout_height"] == 0
    assert not state["settled_reading_viewport"]
