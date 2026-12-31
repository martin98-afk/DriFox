"""占位替换过程中窗口可能切换会话，留住同步挂回的卡片。"""

from contextlib import nullcontext

import pytest
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.message_card import MessageCard
from tests.widgets.test_recycle_rendered_guard import _make_restore_win


@pytest.fixture
def window(qtbot):
    win = _make_restore_win((4, 5))
    win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(win.chat_container)
    qtbot.addWidget(win.chat_scroll_area)
    win.chat_layout = QVBoxLayout(win.chat_container)
    win.chat_layout.setSpacing(7)
    win._pending_lazy_cards = []
    win._batch_fully_rendered = lambda cards: True
    win._batch_must_stay_loaded = lambda idx: False
    win._batch_distance = lambda idx, vp: 3
    win._programmatic_scroll = nullcontext
    win._schedule_restore_continuation = lambda: None
    win._try_detach_card_viewer = lambda card, **kw: False
    return win


def _insert(win, index, *heights):
    group = win._batch_cards[index] = []
    for height in heights:
        card = MessageCard(role="assistant", parent=win.chat_container)
        card.setFixedHeight(height)
        win.chat_layout.addWidget(card)
        win._pending_lazy_cards.append(card)
        group.append(card)
    return group


@pytest.mark.parametrize("index", [0, 9])
@pytest.mark.parametrize("operation", ["replace", "shrink", "switch"])
@pytest.mark.parametrize("force", [False, True])
def test_detaching_old_card_does_not_remove_replacement(window, index, operation, force):
    win = window
    old = _insert(win, index, 80)
    incoming = []

    def switch(card, **kw):
        assert card is old[0]
        if operation == "shrink":
            win._batch_cards.clear()
            return
        if operation == "switch":
            win._batch_cards = [None] * 10
        incoming.extend(_insert(win, index, 99))

    win._try_detach_card_viewer = switch
    if force:
        assert win._unload_batch(index, force=True) == 0
        assert not win._install_batch_placeholder.called
    else:
        win._recycle_outside_buffer(3, 7, (4, 5))
    if operation == "shrink":
        assert win._batch_cards == []
    else:
        assert win._batch_cards[index] == incoming
    if not force:
        assert win._pending_lazy_cards == incoming


def test_rebuilt_list_keeps_new_bottom_and_scroll_position(window):
    """同步切换可能复用批次数组，原先的另一侧范围与滚动补偿均已过期。"""
    win = window
    old = _insert(win, 0, 80)
    incoming = []
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.setRange(0, 1000)
    bar.setValue(600)

    def replace_in_place(card, **kw):
        if card is old[0]:
            win._batch_cards[:] = [None] * 10
            incoming.extend(_insert(win, 9, 133))
            bar.setValue(420)

    win._try_detach_card_viewer = replace_in_place
    win._install_batch_placeholder.return_value = False
    assert win._recycle_outside_buffer(3, 7, (4, 5)) == 1
    assert win._batch_cards[9] == incoming
    assert win._pending_lazy_cards == incoming
    assert bar.value() == 420


@pytest.mark.parametrize("index", [0, 9])
@pytest.mark.parametrize("success", [True, False])
def test_placeholder_gap_and_scroll_correction(window, index, success):
    win = window
    _insert(win, index, 80, 120)
    win._install_batch_placeholder.return_value = success
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.setRange(0, 1000)
    bar.setValue(600)
    assert win._recycle_outside_buffer(3, 7, (4, 5)) == 1
    assert win._install_batch_placeholder.call_args.args[:3] == (index, 207, 0)
    assert bar.value() == (393 if index == 0 and not success else 600)
    assert win._pending_lazy_cards == [] and win._batch_cards[index] is None
