"""消息列表和悬停操作的可中断交互。"""

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtWidgets import QScrollArea, QToolButton, QVBoxLayout, QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.ui_helpers import delete_widgets_from_layout
from tests.main_window_source import method_module


def test_small_removal_does_not_read_every_slot(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    native = QVBoxLayout(host)

    # 只统计 Python 端逐项读取，避免重载 Qt 自己在 indexOf/removeWidget 中使用的虚函数。
    class Layout:
        reads = 0

        def __getattr__(self, attr):
            return getattr(native, attr)

        def itemAt(self, index):
            self.reads += 1
            return native.itemAt(index)

    layout = Layout()
    cards = [QWidget(host) for _ in range(120)]
    for card in cards:
        layout.addWidget(card)
    other = QWidget(host)
    layout.reads = 0
    assert delete_widgets_from_layout([cards[80], cards[80], other], layout) == 1
    assert layout.reads < len(cards)
    assert layout.indexOf(cards[80]) == -1
    assert other.parent() is host and layout.count() == 119


def test_layout_snapshot_tracks_replacements_and_uses_live_geometry(qtbot, qapp):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    container = QWidget()
    layout = win.chat_layout = ChatMessageLayout(container, area)
    area.setWidget(container)
    area.resize(400, 180)
    win._batch_placeholders = {}
    win._message_batch = []
    for i in range(120):
        slot = QWidget(container)
        slot.setFixedHeight(100)
        slot._message_index = i
        layout.addWidget(slot)
    area.show()
    qapp.processEvents()
    snapshot = layout.message_widgets()
    assert layout.message_widgets() is snapshot
    assert win._scan_chat_layout_once()["rng"] == (0, 1)
    assert win._viewport_batch_range() == (0, 1)
    layout.removeWidget(snapshot[0])
    snapshot[0].hide()
    new = QWidget(container)
    new._message_index = 200
    new.setFixedHeight(250)
    layout.insertWidget(0, new)
    new.show()
    qapp.processEvents()
    assert layout.message_widgets()[0] is new
    assert win._scan_chat_layout_once()["rng"] == (200, 200)
    new.setFixedHeight(90)
    qapp.processEvents()
    assert win._viewport_batch_range() == (1, 200)
    new.deleteLater()
    qtbot.waitUntil(lambda: layout.count() == 119)
    assert layout.message_widgets()[0] is snapshot[1]
    assert win._scan_chat_layout_once()["rng"] == (1, 2)


def test_idle_cleanup_yields_and_rechecks_after_scroll(qtbot, monkeypatch):
    from tests.widgets.test_recycle_rendered_guard import _make_restore_win

    win = _make_restore_win((4, 5))
    win.chat_container = QWidget()
    win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(win.chat_container)
    qtbot.addWidget(win.chat_scroll_area)
    win.chat_layout = QVBoxLayout(win.chat_container)
    win._pending_lazy_cards = []
    win._batch_fully_rendered = lambda cards: True
    win._batch_must_stay_loaded = lambda idx: False
    win._batch_distance = lambda idx, vp: 3
    scheduled = []
    win._schedule_restore_continuation = lambda: scheduled.append(True)
    now = [0.0]
    monkeypatch.setattr(method_module("_recycle_outside_buffer").time, "perf_counter", lambda: now[0])

    def detach(card, **kw):
        now[0] += 0.012

    win._try_detach_card_viewer = detach
    for i in (0, 1, 8, 9):
        card = MessageCard(role="assistant", parent=win.chat_container)
        win.chat_layout.addWidget(card)
        win._batch_cards[i] = [card]
        win._pending_lazy_cards.append(card)
    assert win._recycle_outside_buffer(3, 7, (4, 5)) == 1
    assert scheduled == [True] and len(win._pending_lazy_cards) == 3
    assert win._batch_cards[0] is None
    # 此时读者已经翻回首屏。下一拍只可从下方收回最远的一张。
    assert win._recycle_outside_buffer(0, 4, (0, 1)) == 1
    assert win._batch_cards[1] and win._batch_cards[9] is None
    assert win._recycle_outside_buffer(0, 4, (0, 1)) == 1
    assert win._pending_lazy_cards == win._batch_cards[1]


def test_idle_render_prioritizes_reading_position_and_yields_after_a_slow_card(qapp, monkeypatch):
    from tests.widgets.test_render_quota_enforcement import _make_window

    clock = [0.0]
    viewport = [2, 2]
    attempts = []
    scheduled = []

    class Card:
        _lazy_rendered = False

        def __init__(self, index):
            self.index = index

        def ensure_rendered(self):
            attempts.append(self.index)
            clock[0] += 0.010
            self._lazy_rendered = self.index != 1  # 隐藏卡交给 showEvent，不能自行无限重试。

    batches = method_module("_recycle_out_of_view_batches")
    monkeypatch.setattr(batches, "MessageCard", Card)
    monkeypatch.setattr(batches, "_rendered_web_pages", lambda c: int(c._lazy_rendered))
    monkeypatch.setattr(batches.time, "perf_counter", lambda: clock[0])
    win = _make_window(
        _batch_cards=[[Card(i)] for i in range(4)],
        _rendered_card_count=1,
        _effective_max_rendered_cards=lambda: 8,
        _is_loading_history_batches=False,
        _is_jump_in_flight=lambda: False,
        _incremental_visible_batch_count=8,
        _virtual_scroll_buffer=1,
        _resolve_viewport_range=lambda: tuple(viewport),
        _schedule_restore_continuation=lambda: scheduled.append(True),
    )
    win._recycle_out_of_view_batches()
    assert attempts == [2] and win._rendered_card_count == 2 and scheduled == [True]
    viewport[:] = [0, 0]
    win._recycle_out_of_view_batches()
    assert attempts == [2, 0] and win._rendered_card_count == 3
    win._recycle_out_of_view_batches()
    assert attempts == [2, 0, 1, 3] and win._rendered_card_count == 4
    scheduled.clear()
    win._recycle_out_of_view_batches()
    assert not scheduled and win._rendered_card_count == 4


def test_reuse_cancels_pending_markdown_and_drops_stamp(qapp):
    from unittest.mock import MagicMock

    from PyQt5.QtCore import QTimer

    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    viewer = MagicMock()
    viewer._render_seq = viewer._final_render_seq = viewer._live_probe_gen = 0
    viewer._history_text_timer = QTimer()
    viewer._history_text_timer.setSingleShot(True)
    viewer._history_text_timer.start(1000)
    viewer._history_text_scheduled = (-1, None, "old")
    CodeWebViewer.reset_for_reuse(viewer)
    assert not viewer._history_text_timer.isActive()
    assert "_history_text_scheduled" not in viewer.__dict__


def test_prompt_actions_reverse_without_relayout_or_hidden_clicks(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = MessageCard(role="user")
    qtbot.addWidget(card)
    card.set_content("短问题")
    card.show()
    qapp.processEvents()
    before = card.sizeHint()
    card.enterEvent(QEvent(QEvent.Enter))
    actions = card._user_action_btns
    qapp.processEvents()
    anim = actions._reveal
    anim.setCurrentTime(anim.duration() // 2)
    mid = actions.action_opacity
    assert 0 < mid < 1 and not actions.graphicsEffect()
    assert [b.accessibleName() for b in actions.findChildren(QToolButton)][-3:] == ["复制", "撤销到这里", "删除"]
    card.leaveEvent(QEvent(QEvent.Leave))
    assert actions.action_opacity == mid and actions.testAttribute(Qt.WA_TransparentForMouseEvents)
    anim.setCurrentTime(anim.duration() // 2)
    lower = actions.action_opacity
    assert 0 < lower < mid
    card.enterEvent(QEvent(QEvent.Enter))
    assert actions.action_opacity == lower
    anim.setCurrentTime(anim.duration())
    assert actions.action_opacity == 1 and not actions.testAttribute(Qt.WA_TransparentForMouseEvents)
    assert card.sizeHint() == before
    card.hide()
    assert not anim.state() and actions.action_opacity == 0
    card.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    card.enterEvent(QEvent(QEvent.Enter))
    assert actions.action_opacity == 1 and not anim.state()
    card.leaveEvent(QEvent(QEvent.Leave))
    assert actions.isHidden() and actions.action_opacity == 0
    assert card.sizeHint() == before


def test_lazy_card_order_and_release():
    import weakref

    from plugins.qt_frontend.main_widget import _LazyCardQueue

    class Card:
        __hash__ = None

        def __eq__(self, other):
            return True

    first, second = Card(), Card()
    queue = _LazyCardQueue([first, second])
    queue.extend([second, first])
    assert len(queue) == 2 and Card() not in queue
    assert queue.popleft() is first
    queue.append(first)
    assert queue.popleft() is second
    ref = weakref.ref(first)
    del first
    queue.clear()
    assert ref() is None
