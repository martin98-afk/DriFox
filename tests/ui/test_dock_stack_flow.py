"""通过 UI 注册表打开侧栏多页插件，覆盖切会话和热卸载。"""

import pytest
from PyQt5.QtWidgets import QLabel


@pytest.mark.ui
def test_sidebar_pages_follow_active_session_and_unload(ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.cards.card_manager import ContainerType

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)

    class Panel(QLabel):
        def __init__(self, parent=None):
            super().__init__("插件详情", parent)
            self.setMinimumWidth(120)

    tm = ui_app["tm"]
    reg = UIPluginRegistry.get_instance()
    old_scope = reg._active_tab_scope
    cm = tm._card_manager
    stack = tm._global_left_stack
    try:
        reg.sync_floating_cards_to_tab("dock-session-a")
        # 等上一张卡完全收起，原宽处直接换卡时宿主无需播放展开动画。
        wrapper = tm._global_left_wrapper
        qtbot.waitUntil(wrapper.isHidden)
        for key in ("dock-a", "dock-b"):
            reg.register_floating_card(key, key, Panel, "left", title=key, metadata={"stack": True})
            reg.toggle_floating_card(key)
        qtbot.waitUntil(lambda: stack.isVisible() and stack.width() > 0 and stack._pivot.isVisible())
        a, b = [reg.get_floating_card_widget(k) for k in ("dock-a", "dock-b")]
        assert b.isVisible() and a.isHidden()
        # 多页卡与普通卡一样按终宽排版，只改变外框的可见宽度。
        anim = tm._left_card_anim
        anim.setCurrentTime(anim.duration() // 4)
        width = b.width()
        assert 0 < wrapper.width() < width
        # 展开中途切走再回来，不能把尚未展开的临时宽度记成用户拖出的宽度。
        reg.sync_floating_cards_to_tab("dock-session-b")
        qtbot.waitUntil(wrapper.isHidden)
        reg.sync_floating_cards_to_tab("dock-session-a")
        qtbot.waitUntil(lambda: stack.isVisible() and not anim.state())
        assert abs(stack.width() - width) <= 4
        stack._pivot.items["dock-a"].click()
        assert a.isVisible() and b.isHidden()
        stack._pivot.items["dock-b"].click()
        assert b.isVisible() and a.isHidden()
        reg.sync_floating_cards_to_tab("dock-session-b")
        assert not cm.get_visible_cards(tm._window_id, ContainerType.LEFT)
        assert stack.isHidden()
        reg.sync_floating_cards_to_tab("dock-session-a")
        qtbot.waitUntil(lambda: stack.isVisible() and stack._pivot.isVisible())
        reg.unload_plugin("dock-b")
        qtbot.waitUntil(lambda: a.isVisible() and stack._pivot.isHidden())
        assert cm.is_card_visible("dock-a", tm._window_id)
        reg.unload_plugin("dock-a")
        qtbot.waitUntil(stack.isHidden)
    finally:
        for key in ("dock-a", "dock-b"):
            reg.unload_plugin(key)
        reg._active_tab_scope = old_scope
        if old_scope:
            reg.sync_floating_cards_to_tab(old_scope)
