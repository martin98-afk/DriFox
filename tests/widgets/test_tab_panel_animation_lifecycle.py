# -*- coding: utf-8 -*-
"""标签删除后动画计数必须与剩余标签一致。"""

from unittest.mock import patch

import pytest

from plugins.qt_frontend.widgets.tab_panel import TabPanel


@pytest.fixture
def panel(qtbot):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        widget = TabPanel()
    widget.set_mode("list", persist=False)
    qtbot.addWidget(widget)
    widget.show()
    with patch("plugins.qt_frontend.widgets.tab_panel.Animations.motion_enabled", return_value=True):
        yield widget
    widget._stop_anim_timer()


def test_hide_after_animation_cleanup(panel):
    del panel._anim_timer
    try:
        panel.hide()
        assert panel.isHidden()
    finally:
        panel._anim_timer = None


def test_removing_question_tab_stops_idle_animation(panel, qtbot):
    panel.add_tab("等待回答")
    panel.update_tab_question(0, True)
    assert panel._anim_timer.isActive()
    ticks = []
    panel._anim_timer.timeout.connect(lambda: ticks.append(1))

    panel.remove_tab(0)

    assert panel._question_count == 0
    assert not panel._anim_timer.isActive()
    qtbot.wait(180)
    assert ticks == []


def test_removing_question_tab_keeps_remaining_stream_animation(panel):
    panel.add_tab("等待回答")
    panel.add_tab("正在输出")
    panel.update_tab_question(0, True)
    panel.update_tab_streaming(1, True)

    panel.remove_tab(0)

    assert panel._question_count == 0
    assert panel._streaming_count == 1
    assert panel._anim_timer.isActive()
    panel.update_tab_streaming(0, False)
    assert not panel._anim_timer.isActive()


def test_batch_removal_clears_all_animation_counts(panel):
    for title in ("等待回答", "正在输出", "输出报错"):
        panel.add_tab(title)
    panel.update_tab_question(0, True)
    panel.update_tab_streaming(1, True)
    panel.update_tab_streaming(2, False, error=True)

    panel.begin_batch_remove()
    for index in (2, 1, 0):
        panel.remove_tab(index)
    panel.end_batch_remove()

    assert (panel._streaming_count, panel._question_count, panel._error_count) == (0, 0, 0)
    assert not panel._anim_timer.isActive()


def test_hidden_and_resizing_panel_suspends_animation(panel, qtbot):
    panel.add_tab("正在输出")
    panel.update_tab_streaming(0, True)
    ticks = []
    panel._anim_timer.timeout.connect(lambda: ticks.append(1))
    panel.hide()
    panel.update_tab_question(0, True)
    qtbot.wait(400)
    assert ticks == []

    panel.set_resizing(True)
    panel.show()
    panel.update_tab_streaming(0, False, error=True)
    assert not panel._anim_timer.isActive()
    panel.set_resizing(False)
    qtbot.waitUntil(lambda: bool(ticks))
    panel.hide()
    panel.update_tab_question(0, False)
    panel.update_tab_streaming(0, False)
    panel.show()
    assert not panel._anim_timer.isActive()


def test_unread_ring_is_blue_and_blinks_by_phase():
    from plugins.qt_frontend.widgets.tab_panel import _status_ring_color

    bright = _status_ring_color("unread", 90.0)
    dim = _status_ring_color("unread", 270.0)
    assert bright.blue() > bright.red() and bright.blue() > bright.green()
    assert bright.alpha() > dim.alpha()


def test_unread_tab_drives_animation_until_marked_read(panel):
    panel.add_tab("后台完成")
    panel.update_tab_unread(0, True)
    assert panel._unread_count == 1
    assert panel._items[0]._ring_spec()[0] == "unread"
    assert panel._anim_timer.isActive()

    panel.update_tab_unread(0, False)
    assert panel._unread_count == 0
    assert panel._items[0]._ring_spec()[0] == ""
    assert not panel._anim_timer.isActive()


def test_removing_unread_tab_stops_idle_animation(panel):
    panel.add_tab("未读")
    panel.update_tab_unread(0, True)
    assert panel._anim_timer.isActive()

    panel.remove_tab(0)

    assert panel._unread_count == 0
    assert not panel._anim_timer.isActive()


def test_reselect_preserves_highlight_and_notification(panel, qtbot):
    panel.add_tab("任务")
    panel.set_active_index(0)
    item = panel._items[0]
    with patch.object(item, "_apply_title_style") as restyle, qtbot.waitSignal(panel.tabSelected) as signal:
        panel.set_active_index(0)
    assert signal.args == [0]
    restyle.assert_not_called()


def test_compact_selection_tracks_session_without_hover_trail(panel):
    from plugins.qt_frontend.widgets.tab_panel import UIPluginRow

    panel.add_tab("任务")
    panel.add_tab("笔记")
    panel.set_collapsed(True)
    plugin = UIPluginRow("插件", parent=panel)
    plugin.set_compact(True)
    plugin.show()
    for index in (0, 1, 0):
        panel.set_active_index(index)
        plugin.set_docked(index == 0)
        current, previous = panel._items[index], panel._items[1 - index]
        assert current._tint_alpha == current._SELECTED_ALPHA
        assert previous._tint_alpha <= previous._HOVER_ALPHA
        assert plugin._tint_alpha == (plugin._SELECTED_ALPHA if index == 0 else 0)


def test_hover_hidden_midway_does_not_resume_on_show(panel, qtbot):
    panel.add_tab("任务")
    panel.add_tab("笔记")
    panel.set_active_index(0)
    item = panel._items[1]
    item._hovered = True
    item._refresh_tint()
    assert item._tint_anim.state() == item._tint_anim.Running
    panel.hide()
    assert item._tint_anim.state() == item._tint_anim.Stopped
    assert not item._hovered and item._tint_alpha == 0
