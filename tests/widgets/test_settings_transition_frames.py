"""快速反向、首帧、末帧和减少动态效果。"""

import pytest
from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget

from plugins.qt_frontend.qt import ExpandSettingCard
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.settings.expand_height_mixin import DynamicHeightExpandCardMixin


class _Dynamic(DynamicHeightExpandCardMixin, ExpandSettingCard):
    pass


@pytest.fixture(params=[ExpandSettingCard, _Dynamic])
def card(request, qtbot, monkeypatch, qapp):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(440, 480)
    layout = QVBoxLayout(host)
    widget = request.param(None, "工具管理", "已启用 3 个组件")
    layout.addWidget(widget)
    layout.addStretch()
    for _ in range(3):
        widget.viewLayout.addWidget(QLabel("组件详情"))
    host.show()
    qapp.processEvents()
    yield widget


def test_double_click_before_first_tick_cancels_pending_expansion(card):
    start = card.height()
    card.card.expandButton.click()
    animation = card._expand_height_ani
    card.card.expandButton.click()
    assert not animation.state()
    assert not card.isExpand and card.view.isHidden() and card.height() == start


def test_arrow_tracks_height_and_reverses_in_place(card):
    button = card.card.expandButton
    start = card.height()
    button.click()
    animation = card._expand_height_ani
    full = start + card.viewLayout.sizeHint().height()
    animation.setCurrentTime(60)
    mid = card.height()
    assert start < mid < full
    level = button.progress
    assert level == pytest.approx((mid - start) / (full - start), abs=0.02)
    button.click()
    assert button.progress == level and card.height() == mid
    animation.setCurrentTime(50)
    assert 0 < button.progress < level
    animation.setCurrentTime(animation.duration())
    assert button.progress == 0 and card.height() == start and card.view.isHidden()
    button.click()
    animation.setCurrentTime(animation.duration())
    assert button.progress == 1 and card.height() == full


def test_reduce_motion_mid_flight_stops_old_writes(card, monkeypatch):
    card.setExpand(True)
    animation = card._expand_height_ani
    animation.setCurrentTime(65)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    card.setExpand(False)
    assert not animation.state()
    assert card.height() == card.card.height() and card.view.isHidden()
    assert card.card.expandButton.progress == 0


def test_animation_frames_do_not_queue_height_measurements(card, monkeypatch, qapp):
    method = "_expanded_height" if isinstance(card, _Dynamic) else "_target_height"
    calls = []
    original = getattr(card, method)

    def measured(*args):
        calls.append(True)
        return original(*args)

    monkeypatch.setattr(card, method, measured)
    card.setExpand(True)
    animation = card._expand_height_ani
    calls.clear()
    for time in (30, 65, 110):
        animation.setCurrentTime(time)
        qapp.processEvents()
        assert not calls and not getattr(card, "_height_resync_queued", False)
    animation.setCurrentTime(animation.duration())
    qapp.processEvents()
    qapp.processEvents()
    assert len(calls) <= 2


def test_header_stays_under_pointer_through_collapse_and_reversal(card, qapp):
    arrow = card.card.expandButton
    origin = arrow.mapTo(card, QPoint())
    arrow.click()
    animation = card._expand_height_ani
    animation.setCurrentTime(animation.duration())
    arrow.click()
    for instant in (20, 70, 130):
        animation.setCurrentTime(instant)
        qapp.processEvents()
        assert arrow.mapTo(card, QPoint()) == origin
        assert card.childAt(origin + arrow.rect().center()) is arrow
    arrow.click()
    animation.setCurrentTime(50)
    assert arrow.mapTo(card, QPoint()) == origin
