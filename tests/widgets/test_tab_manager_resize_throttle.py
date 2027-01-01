"""连续缩放时实时传播布局，静默后只恢复最后一轮。"""

from unittest.mock import patch

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QLabel, QScrollArea, QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


@pytest.fixture
def window(qtbot):
    from plugins.qt_frontend.tray_manager import TrayManager

    TabManagerWindow._instance = None
    tm = TabManagerWindow.create_instance()
    try:
        tm.complete_construction()
        tm.show()
        qtbot.waitUntil(lambda: not tm._resize_blocking and not tm._tab_panel._auto_collapse_suppressed)
        yield tm
    finally:
        tm.hide()
        tm.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        TabManagerWindow._instance = None
        TrayManager.get_instance()._tab_manager_window = None


def test_background_follows_each_resize_without_freezing(window):
    label = window._bg_label = QLabel(window)
    label.show()
    for width in (1140, 960, 1020):
        window.resize(width, 720)
        assert window._resize_blocking and window._resize_timer.isActive()
        assert label.size() == window.size() and label.updatesEnabled() and label.isVisible()
        assert window._window_base_layer.geometry() == window.rect()


def test_content_tracks_width_through_reversal(window):
    area = window._content_area
    widths = []
    for width in (1050, 1200, 1090):
        window.resize(width, 700)
        assert area.isVisible() and area.updatesEnabled()
        assert window._tab_panel.updatesEnabled()
        widths.append(area.width())
    assert widths[0] < widths[2] < widths[1]


def test_resize_burst_pauses_sidebar_until_last_size(window, qtbot):
    panel = window._tab_panel
    with patch.object(window, "_deferred_resize_complete", wraps=window._deferred_resize_complete) as finish:
        for width in (1000, 1150, 1090):
            window.resize(width, 700)
            assert panel._is_resizing and panel._auto_collapse_suppressed
            assert not finish.called
        qtbot.waitUntil(lambda: not panel._auto_collapse_suppressed)
        assert not panel._is_resizing and not window._resize_blocking
        finish.assert_called_once()


def test_delayed_completion_cannot_overwrite_new_resize(window):
    old = window._splitter.sizes()
    window.resize(1170, 710)
    with patch.object(window._splitter, "setSizes") as apply:
        window._deferred_resize_complete(old)
        apply.assert_not_called()
    assert window._resize_timer.isActive() and window._tab_panel._auto_collapse_suppressed


@pytest.mark.parametrize("collapsed", [True, False])
def test_sidebar_changed_after_resize_keeps_its_new_width(window, qtbot, collapsed):
    """用户在缩放收尾阶段打开或退出 Bot。旧分栏宽度不能覆盖新选择。"""
    panel = window._tab_panel
    panel.set_collapsed(not collapsed)
    window._on_sidebar_toggled(not collapsed, animate=False, auto=True)
    window.resize(window.width() + 40, window.height())
    window._resize_timer.stop()
    window._on_resize_finished()
    previous = window._splitter.sizes()[0]
    panel.set_collapsed(collapsed)
    window._on_sidebar_toggled(collapsed, animate=False, auto=True)
    current = window._splitter.sizes()[0]
    assert previous != current
    qtbot.waitUntil(lambda: not panel._auto_collapse_suppressed)
    assert window._splitter.sizes()[0] == current
    assert panel._collapsed is collapsed


def test_resize_completion_waits_for_drag_and_discards_old_width(window, qtbot):
    old = window._splitter.sizes()
    window._set_chat_splitter_drag(window._splitter, True)
    with patch.object(window, "_force_relayout", wraps=window._force_relayout) as layout:
        window._deferred_resize_complete(old)
        window._set_resize_drag_active(window._bottom_slot_handle, False)
        window._deferred_resize_complete(old)
        layout.assert_not_called()
        window._splitter.setSizes([old[0] + 30, old[1] - 30, *old[2:]])
        current = window._splitter.sizes()
        assert old != current
        window._set_chat_splitter_drag(window._splitter, False)
        qtbot.waitUntil(lambda: layout.called)
        layout.assert_called_once()
        assert window._splitter.sizes() == current


def test_unchanged_splitter_is_not_reapplied(window):
    sizes = window._splitter.sizes()
    with patch.object(window._splitter, "setSizes", wraps=window._splitter.setSizes) as apply:
        window._deferred_resize_complete(sizes)
        apply.assert_not_called()
    assert window._splitter.sizes() == sizes


@pytest.mark.parametrize("native", [True, False])
def test_resize_card_snapshot_handles_equal_count_replacement(native, qtbot):
    from plugins.qt_frontend.main_widget import _chat_message_cards
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout

    area = QScrollArea()
    qtbot.addWidget(area)
    body = QWidget()
    layout = ChatMessageLayout(body, area) if native else QVBoxLayout(body)
    area.setWidget(body)
    first, last = MessageCard(role="user"), MessageCard(role="user")
    placeholder = QWidget()
    layout.addWidget(first)
    layout.addWidget(placeholder)
    layout.addWidget(last)
    layout.addStretch()
    assert list(_chat_message_cards(layout)) == [first, last]
    layout.removeWidget(first)
    replacement = MessageCard(role="user")
    layout.insertWidget(1, replacement)
    assert list(_chat_message_cards(layout)) == [replacement, last]
