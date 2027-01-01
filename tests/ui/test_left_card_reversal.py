"""左侧卡片重开后，旧动画不能再把槽位收到零。"""

import pytest

from tests.ui.test_left_card_toggle import _toggle_left_card


@pytest.mark.ui
@pytest.mark.parametrize("replace_plugin", [False, True])
def test_reopen_left_card_before_next_event_loop(ui_app, qtbot, monkeypatch, replace_plugin):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations

    tm, window = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    slot = tm._global_left_wrapper
    # 共享整窗上前一个插件已隐藏时，槽位自己的退场动画可能尚未结束。
    qtbot.waitUntil(slot.isHidden)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm.set_workbench_visible(False, animate=False)
    tm._tab_panel.set_collapsed(False)
    tm._on_sidebar_toggled(False, animate=False, auto=True)
    reg = UIPluginRegistry.get_instance()
    card_id = "t-left-same-turn"
    try:
        _toggle_left_card(tm, card_id, True)
        qtbot.waitUntil(lambda: slot.width() > 100 and not tm._left_card_anim.state())
        anim = tm._left_card_anim
        expanded = slot.width()
        full_duration = anim.duration()

        # 手动推进关闭，不让机器负载或定时器调度决定测试落在哪一帧。
        if replace_plugin:
            reg.unload_plugin("t-left-toggle")
        else:
            reg.toggle_floating_card(card_id)
        tm._global_left_container._flush_expand()
        slot._sync()
        assert slot._pending_host_hide
        anim.setCurrentTime(anim.duration() // 2)
        intermediate = slot.width()
        assert 0 < intermediate < expanded

        if replace_plugin:
            _toggle_left_card(tm, "t-left-replacement", True)
        else:
            reg.toggle_floating_card(card_id)
        # 旧动画的末帧可能比 0ms 定时器先到，重开必须在本轮就反向。
        assert abs(slot.width() - intermediate) <= 4
        anim.setCurrentTime(anim.duration())
        assert slot.isVisible() and tm._tab_panel._left_card_present
        assert abs(slot.width() - expanded) <= 4
        assert anim.duration() < full_duration
        if tm.titleBar._is_mac:
            button = tm.titleBar._sidebar_btn
            assert button.isEnabled() and button.parentWidget() is tm._tab_panel
            assert tm.childAt(button.mapTo(tm, button.rect().center())) is button
    finally:
        reg.unload_plugin("t-left-toggle")
        qtbot.waitUntil(slot.isHidden)
