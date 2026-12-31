"""共享聊天画布的高速预取、取消和管道重入。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QObject
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.history_prefetch import continue_input
from plugins.qt_frontend.widgets.servo_view import ServoView
from plugins.qt_frontend.widgets.conversation.scroll_follow_mixin import ScrollFollowMixin


@pytest.mark.parametrize(
    "reason", ["fast", "large", "stalled", "budget", "reversed", "full", "session", "hidden", "dragging", "jump",
               "replay", "unprepared", "inactive"]
)
def test_fast_prefetch_is_bounded_and_cancelable(qtbot, reason):
    window = QWidget()
    qtbot.addWidget(window)
    window.chat_container = QWidget(window)
    window.chat_container._retained_handoff = True
    motion = (1, 20000)
    window._history_motion = motion if reason != "session" else None
    window._history_drag_full = True
    window._is_virtual_recycling = False
    window._thumb_dragging = reason == "dragging"
    window._is_jump_in_flight = lambda: reason == "jump"
    window._is_lazy_render_page_active = lambda: reason != "hidden"
    window._has_recent_user_scroll_input = lambda: True
    window._pending_lazy_cards = [object()] * (3 if reason == "full" else 1)
    window.chat_scroll_area = SimpleNamespace(viewport=lambda: window)
    window._history_travel = (window.height() + int(reason in ("large", "stalled", "budget")),)

    def restore(*, ahead):
        assert ahead == -1
        if reason == "budget":
            window._pending_lazy_cards.extend([object(), object()])
        return int(reason != "stalled")

    window._restore_placeholders_in_viewport = Mock(side_effect=restore)
    ordinary = reason in ("replay", "unprepared", "inactive")
    if ordinary:
        window._pending_lazy_cards.clear()
        window.chat_container._session_scene = SimpleNamespace(
            active={} if reason == "inactive" else {1: object()}, prepared=int(reason != "unprepared")
        )
    continue_input(window, 1 if reason == "reversed" else -1, motion, fast=not ordinary)
    if reason in ("fast", "large", "stalled", "budget", "replay"):
        assert window._restore_placeholders_in_viewport.call_count == (2 if reason == "large" else 1)
    else:
        window._restore_placeholders_in_viewport.assert_not_called()
    if reason in ("reversed", "full", "unprepared", "inactive"):
        window._history_motion = None
        qtbot.wait(1)
        window._restore_placeholders_in_viewport.assert_not_called()


@pytest.mark.parametrize(
    "reason", ["current", "superseded", "stopped", "changed", "dragging", "jump", "hidden"]
)
def test_queued_input_respects_timer_and_current_motion(reason):
    motion = object()
    timer = Mock()
    timer.isActive.return_value = reason != "stopped"
    timer.interval.return_value = 90 if reason == "changed" else 0
    chat = SimpleNamespace(
        _scroll_sync_timer=timer, _scheduled_motion=motion,
        _history_motion=motion if reason != "superseded" else object(),
        _thumb_dragging=reason == "dragging", _is_jump_in_flight=lambda: reason == "jump",
        _is_lazy_render_page_active=lambda: reason != "hidden", _sync_visible_cards_on_scroll=Mock(),
    )
    ScrollFollowMixin._flush_queued_history(chat)
    assert not chat._history_queued
    assert timer.stop.call_count == chat._sync_visible_cards_on_scroll.call_count == int(reason == "current")


def test_handoff_does_not_dispatch_into_partial_transfer(qtbot, monkeypatch):
    owner = QObject()
    view = ServoView(chat_owner=owner, transparent=True)
    qtbot.addWidget(view)
    process = view._process
    read = Mock(return_value=b"")
    monkeypatch.setattr(process, "readAllStandardOutput", read)
    process._publishing = True
    try:
        process._route_packets()
        process._route_packets()
        read.assert_not_called()
    finally:
        process._publishing = False
    qtbot.waitUntil(lambda: read.called)
    read.assert_called_once()
    view.shutdownRenderer()


@pytest.mark.parametrize("rate", [60.0, 120.0, 30.0, 0.0])
def test_plain_stream_clock_returns_to_screen_rate(qtbot, monkeypatch, rate):
    view = ServoView()
    qtbot.addWidget(view)
    view._composite_band = True
    screen = view.screen()
    monkeypatch.setattr(view, "screen", lambda: SimpleNamespace(
        refreshRate=lambda: rate, size=screen.size, availableSize=screen.availableSize,
    ))
    sent = []
    monkeypatch.setattr(view, "_send", lambda command, **kw: sent.append((command, kw)))
    try:
        view._resize_page()
        view._stream_rows = True
        view._resize_page()
        view._resize_page()
        del view._stream_rows
        view._resize_page()
        rates = [kw["refresh_hz"] for command, kw in sent if command == "geometry"]
        assert rates == ([rate, 90.0, rate] if rate == 60.0 else [rate])
    finally:
        view.shutdownRenderer()
