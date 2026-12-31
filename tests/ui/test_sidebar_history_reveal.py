"""完整窗口的历史页开合。直接取动画中间帧，记录实际交给 Servo 页的尺寸。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QEvent, QObject


class _ResizeTrace(QObject):
    def __init__(self):
        super().__init__()
        self.widths = []

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and obj.isVisible():
            self.widths.append(event.size().width())
        return False


@pytest.mark.ui
def test_history_reveal_keeps_page_width(ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations
    from tests.ui.test_background_selftest import _history_titles_visible
    from tests.ui.test_history_first_paint import _seed_history

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    plugin = "history-manager"
    loaded = registry.is_loaded(plugin)
    panel = tm._tab_panel
    starting_size = tm.size()
    starting_widths = tm._splitter.sizes()
    collapsed = panel._collapsed
    button = tm.titleBar._sidebar_btn
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    sid = _seed_history(chat, [{"role": "user", "content": "准备导航测试"}], "侧栏开合时会话列表应保持原来的行宽")
    try:
        # 直接写入隔离存储绕过了窗口保存通知。已有的侧栏不会因重复装载插件而重建。
        if loaded:
            chat._notify_history_data_changed()
        assert registry.ensure_plugin_loaded(plugin, Path(__file__).resolve().parents[2] / "plugins" / plugin)
        tm._update_shared_launcher()
        tm.resize(1350, 800)
        qtbot.wait(600)
        if panel._collapsed:
            button.click()
            qtbot.waitUntil(lambda: not panel._animating)
        tm._splitter.setSizes(tm._splitter_sizes_with_left(340))
        page = panel._history_page
        qtbot.waitUntil(lambda: page._ready and page.isVisible() and page._frame_received, timeout=15000)
        assert page._rows_cache is not None and sid in page._rows_cache[1]
        qtbot.waitUntil(lambda: _history_titles_visible(panel), timeout=5000)
        qtbot.wait(250)
        width = page.width()
        trace = _ResizeTrace()
        page.installEventFilter(trace)
        host = panel._history_host
        # 逐帧推进，消除定时器调度抖动。每帧同样走实际 splitter 和 Qt 布局。
        for closing in (True, False):
            button.click()
            anim = tm._sidebar_anim
            assert anim.state() == anim.Running
            clipped = False
            for frame in range(1, 13):
                anim.setCurrentTime(round(anim.duration() * frame / 12))
                if page.isVisible() and 150 <= host.width() < width:
                    assert page.width() == width
                    if not clipped:
                        assert _history_titles_visible(panel)
                    clipped = True
            assert clipped and not panel._animating
            assert page.isVisible() is not closing
        # 中途反向，从当前宽度原路展开，不能把未完成的中间宽度留给 Web 页。
        button.click()
        anim = tm._sidebar_anim
        anim.setCurrentTime(anim.duration() // 2)
        middle = host.width()
        button.click()
        assert host.width() == middle < width
        anim.setCurrentTime(0)
        assert not panel._animating and page.isVisible()
        assert host.width() == page.width() == width
        assert all(w == width for w in trace.widths)
        page.removeEventFilter(trace)

        # 结束后真实拖宽或缩窄需立即生效，不得把子页面锁在旧宽度。
        tm._splitter.setSizes(tm._splitter_sizes_with_left(265))
        assert page.width() == host.width() < width
    finally:
        qtbot.waitUntil(lambda: not panel._animating)
        if panel._collapsed != collapsed:
            button.click()
            qtbot.waitUntil(lambda: not panel._animating)
        chat.history_manager.delete_history_by_id(sid, missing_ok=True)
        if loaded:
            chat._notify_history_data_changed()
        else:
            registry.unload_plugin(plugin)
            tm._update_shared_launcher()
        tm.resize(starting_size)
        tm._splitter.setSizes(starting_widths)


@pytest.mark.ui
@pytest.mark.parametrize("closing", [True, False])
def test_left_card_takes_over_sidebar(ui_app, qtbot, monkeypatch, closing):
    """侧栏开合中途打开插件，只有一条动画能继续分配主分隔条的宽度。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.tab_manager_window import _FRAME_PADDING_X
    from tests.ui.test_left_card_toggle import _DockCard

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    key = "test-sidebar-handoff"
    panel, slot = tm._tab_panel, tm._global_left_wrapper
    button = tm.titleBar._sidebar_btn
    original = panel._collapsed
    widths = tm._splitter.sizes()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    registry.register_floating_card(key, key, _DockCard, "left", title="左侧插件")
    try:
        if panel._collapsed:
            button.click()
            qtbot.waitUntil(lambda: not panel._animating)
        tm._splitter.setSizes(tm._splitter_sizes_with_left(340))
        expanded = tm._splitter.sizes()[0]
        compact = panel._collapsed_min_width + _FRAME_PADDING_X
        if not closing:
            button.click()
            tm._sidebar_anim.setCurrentTime(tm._sidebar_anim.duration())
        button.click()
        sidebar = tm._sidebar_anim
        # 延长测试时间轴，避免宿主异步加载过程中侧栏自然跑完。
        sidebar.setDuration(10000)
        sidebar.setCurrentTime(5000)
        middle = tm._splitter.sizes()[0]
        assert compact < middle < expanded
        assert panel._history_layout.reveal_width > 0
        registry.toggle_floating_card(key)
        qtbot.waitUntil(lambda: slot.isVisible() and panel._left_card_present)
        assert not sidebar.state()
        assert abs(tm._left_card_anim_frame_from - round(sidebar.currentValue())) <= 2
        qtbot.waitUntil(lambda: not slot._host_animating)
        assert slot.width() > 100 and not panel._animating
        assert panel._history_layout.reveal_width == 0
        assert panel._collapsed and tm._content_area.updatesEnabled()

        registry.toggle_floating_card(key)
        qtbot.waitUntil(slot.isHidden)
        assert not panel._animating and panel._collapsed == closing
        assert abs(tm._splitter.sizes()[0] - (compact if closing else expanded)) <= 2
    finally:
        if tm._sidebar_anim is not None and tm._sidebar_anim.state():
            tm._sidebar_anim.setCurrentTime(tm._sidebar_anim.duration())
        registry.hide_floating_card_globally(key)
        qtbot.waitUntil(slot.isHidden)
        registry.unload_plugin(key)
        if panel._collapsed != original:
            button.click()
            qtbot.waitUntil(lambda: not panel._animating)
        tm._splitter.setSizes(widths)
