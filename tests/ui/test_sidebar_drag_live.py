"""回归：左右侧栏手动拖拽时，正文不能切为占位或因中途停顿而落定。"""
import pytest
from PyQt5.QtCore import QPoint, Qt

from plugins.qt_frontend.widgets.modules.title_bar_module import SessionBar


@pytest.mark.ui
@pytest.mark.parametrize("side", ["left", "right"])
def test_manual_drag_keeps_viewer_live_until_release(ui_app, qtbot, side):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    tm, mw = ui_app["tm"], ui_app["chat_window"]
    tm.resize(1400 if side == "right" else 1100, 720)
    tm.set_workbench_visible(side == "right", animate=False)
    qtbot.wait(600)
    card = MessageCard(role="assistant")
    mw.chat_layout.addWidget(card)
    card.set_content("拖动期间保持正文可读。" * 100)
    card.ensure_rendered()
    qtbot.waitUntil(lambda: card.viewer._is_js_ready and card.viewer.isVisible(), timeout=10000)
    mw.chat_scroll_area.ensureWidgetVisible(card)
    mw._do_debounced_resize()
    qtbot.wait(300)
    splitter = tm._splitter
    index = splitter.indexOf(tm._workbench_frame if side == "right" else tm._chat_frame)
    handle = splitter.handle(index)
    assert handle.isVisible()
    header = mw._session_bar
    was_welcome = header._welcome_active
    header.set_welcome_mode(False)
    initial_width = card.width()
    origin = handle.x()
    direction = -1 if side == "right" else 1
    qtbot.mousePress(handle, Qt.LeftButton)
    try:
        # 沿用真实 QSplitter 移动/布局/信号路径，保留按键直到反向拖动完成。
        for delta in (12, 24, 36, 48, 60, 72):
            splitter.moveSplitter(origin + direction * delta, index)
            qtbot.wait(8)
            _assert_title_edges(tm, mw)
            assert card.viewer.isVisible() and not card.resize_placeholder.isVisible()
        top = mw.chat_scroll_area.verticalScrollBar().value()
        assert card.geometry().bottom() >= top and card.geometry().top() < top + mw.chat_scroll_area.viewport().height()
        assert card.width() != initial_width, "持续拖动期间视口内正文宽度必须跟随"
        qtbot.wait(500)
        assert mw._sidebar_drag_live, "按住停顿不能被当成松手"
        assert tm._tab_panel._dragging_splitter == (side == "left"), "右侧拖动不能接管左侧折叠"
        splitter.moveSplitter(origin + direction * 36, index)
        # 最后一次移动和 release 之间没有定时器机会。
        assert card.viewer.isVisible() and not card.resize_placeholder.isVisible()
    finally:
        qtbot.mouseRelease(handle, Qt.LeftButton)
        header.set_welcome_mode(was_welcome)
    target = max(4, mw.chat_scroll_area.viewport().width() - 20) & ~3
    assert card.width() == target, "松手不能取消最后一拍并把可见卡片留到百毫秒后的全量恢复"
    qtbot.waitUntil(lambda: not mw._sidebar_drag_live and not tm._tab_panel._dragging_splitter)
    qtbot.wait(300)
    assert card.viewer.isVisible() and not card.resize_placeholder.isVisible()


def _assert_title_edges(tm, mw):
    frame = tm._chat_frame
    bar = tm.titleBar
    header = mw._session_bar
    assert isinstance(header, SessionBar)
    if bar._is_mac:
        assert mw.title_edit.isVisible() and mw.title_edit._menu_btn.isVisible()
        assert header.isAncestorOf(mw.title_edit) and header.isAncestorOf(mw.title_edit._menu_btn)
        assert bar._sidebar_btn.isVisible() and bar._workbench_btn.parentWidget() is tm
        workbench_right = bar._workbench_btn.mapTo(tm, QPoint(bar._workbench_btn.width(), 0)).x()
        assert abs(workbench_right - (tm.width() - 10)) <= 1
        project_left = mw._project_avatar.mapTo(tm, QPoint()).x()
        sidebar_button_right = bar._sidebar_btn.mapTo(tm, QPoint(bar._sidebar_btn.width(), 0)).x()
        assert project_left >= sidebar_button_right, "项目图标不能落在左侧折叠按钮的命中区内"
        assert frame.mapTo(tm, frame.rect().topLeft()).y() < bar.height() + 12
        assert header.mapToGlobal(header.rect().bottomLeft()).y() < mw.chat_scroll_area.viewport().mapToGlobal(
            mw.chat_scroll_area.viewport().rect().topLeft()
        ).y()
        return

    scroll = mw.chat_scroll_area
    assert header.isVisible()
    # 实心标题条是布局成员：与滚动区同左同宽，且完全位于视口上方。
    assert header.width() == scroll.width()
    assert header.mapTo(mw, header.rect().topLeft()).x() == scroll.mapTo(mw, scroll.rect().topLeft()).x()
    assert header.mapTo(mw, header.rect().bottomLeft()).y() < scroll.mapTo(mw, scroll.rect().topLeft()).y()

    title = mw.title_edit
    button = mw.title_edit._menu_btn
    toggle = bar._workbench_btn
    assert title.isVisible() and button.isVisible()
    assert button.parentWidget() is title
    right_edge = button.mapToGlobal(button.rect().topRight()).x()
    assert right_edge < toggle.mapToGlobal(toggle.rect().topLeft()).x()
    assert title.mapToGlobal(title.rect().topLeft()).x() < button.mapToGlobal(button.rect().topLeft()).x()


@pytest.mark.ui
@pytest.mark.parametrize("side", ["left", "right"])
def test_title_follows_sidebar_animation_frames(ui_app, qtbot, monkeypatch, side):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    header = mw._session_bar
    was_welcome = header._welcome_active
    header.set_welcome_mode(False)
    button = tm.titleBar._sidebar_btn if side == "left" else tm.titleBar._workbench_btn

    def expanded():
        return not tm._tab_panel._collapsed if side == "left" else tm.is_workbench_visible()

    from plugins.foundation.utils.config import Settings

    original = expanded()
    pref = Settings.get_instance().ui_workbench_visible
    saved_pref = pref.value
    try:
        for target in (not original, original):
            button.click()
            assert expanded() == target
            anim = tm._sidebar_anim if side == "left" else tm._wb_anim
            assert anim is not None and anim.state() == anim.Running
            for fraction in (0.25, 0.5, 0.75):
                anim.setCurrentTime(int(anim.duration() * fraction))
                # 布局在 splitter 分配后的下一帧收拢；标题条不得停留在旧宽度。
                qtbot.wait(20)
                _assert_title_edges(tm, mw)
            anim.setCurrentTime(anim.duration())
            qtbot.wait(20)
            _assert_title_edges(tm, mw)
    finally:
        if expanded() != original:
            button.click()
        # 按钮点击会持久化展开偏好，测试开始时程序展开的状态可能与偏好不同。
        if side == "right":
            pref.value = saved_pref
        header.set_welcome_mode(was_welcome)


@pytest.mark.ui
def test_mac_sidebar_button_reverses_in_place(ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.tab_manager_window import _FRAME_PADDING_X

    tm = ui_app["tm"]
    bar = tm.titleBar
    if not bar._is_mac:
        pytest.skip("macOS 交通灯标题栏")
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    tm.resize(1100, 720)
    qtbot.wait(800)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    button = bar._sidebar_btn
    panel = tm._tab_panel
    mw = ui_app["chat_window"]
    header = mw._session_bar
    was_welcome = header._welcome_active
    header.set_welcome_mode(False)
    extra_tab_ids = ("test-collapse-a", "test-collapse-b", "test-collapse-c")
    original_active_id = bar._active_id
    for tab_id in extra_tab_ids:
        bar.add_tab(tab_id, tab_id)
    if original_active_id is not None:
        bar.set_active_tab(original_active_id, animate=False)
    original = panel._collapsed
    if original:
        qtbot.mouseClick(button, Qt.LeftButton)
        qtbot.waitUntil(lambda: not panel._animating)
    original_width = tm._splitter.sizes()[0]
    try:
        tm._splitter.setSizes(tm._splitter_sizes_with_left(250))
        expanded_width = tm._splitter.sizes()[0]
        assert bar._titlebar_brand.isVisible()
        # macOS 品牌与开关共用标题栏首行，页签从标题栏下方开始。
        qtbot.waitUntil(lambda: bar.width() == panel.width())
        assert bar._tab_container.mapTo(tm, QPoint()).y() >= bar.height()
        center = button.mapTo(tm, button.rect().center())
        qtbot.mouseClick(button, Qt.LeftButton)
        anim = tm._sidebar_anim
        anim.setCurrentTime(anim.duration() // 2)
        middle_width = tm._splitter.sizes()[0]
        compact_width = panel._collapsed_min_width + _FRAME_PADDING_X
        assert compact_width < middle_width < expanded_width

        qtbot.mouseClick(button, Qt.LeftButton)
        assert tm._sidebar_anim is anim and anim.direction() == anim.Backward
        assert tm._splitter.sizes()[0] == middle_width
        anim.setCurrentTime(0)
        assert tm._splitter.sizes()[0] == expanded_width
        assert not panel._animating and not panel._collapsed

        qtbot.mouseClick(button, Qt.LeftButton)
        # 末段对话页可能仅移动而不再缩放。模拟连续几帧，不给异步重排补救的机会。
        anim = tm._sidebar_anim
        for fraction in (0.75, 0.79, 0.83, 0.90, 0.95, 0.99):
            anim.setCurrentTime(round(anim.duration() * fraction))
            project_left = mw._project_avatar.mapTo(tm, QPoint()).x()
            sidebar_right = button.mapTo(tm, QPoint(button.width(), 0)).x()
            assert project_left >= sidebar_right, (fraction, project_left, sidebar_right)
        qtbot.waitUntil(lambda: not panel._animating)
        assert tm._splitter.sizes()[0] == compact_width and not bar._titlebar_brand.isVisible()
        assert button.isVisible() and button.parentWidget() is bar
        assert button.mapTo(bar, QPoint()).x() == bar.MAC_TRAFFIC_LIGHT_PAD
        assert button.geometry().right() < bar.width()
        left = button.mapTo(tm, button.rect().center())
        right = bar._workbench_btn
        assert left.y() == center.y() == right.mapTo(tm, right.rect().center()).y()
        assert button.iconSize() == right.iconSize() and button.size() == right.size()
        assert tm.childAt(left) is button
        assert tm._tab_panel._collapsed_min_width <= 56
        assert sum(page.isVisible() for page in bar._tabs.values()) == 3
        assert bar._page_menu_btn.isVisible()
        toggle_right = bar.MAC_TRAFFIC_LIGHT_PAD + button.width() + 8
        assert bar.width() == max(tm._tab_panel.width(), toggle_right)
        project_left = mw._project_avatar.mapTo(tm, QPoint()).x()
        sidebar_button_right = button.mapTo(tm, QPoint(button.width(), 0)).x()
        assert project_left >= sidebar_button_right
        assert button.accessibleName() == "展开侧边栏"
        qtbot.mouseClick(button, Qt.LeftButton)
        qtbot.waitUntil(lambda: not panel._animating)
        assert bar._titlebar_brand.isVisible() and tm._splitter.sizes()[0] == expanded_width
        assert button.mapTo(tm, button.rect().center()) == center
    finally:
        header.set_welcome_mode(was_welcome)
        for tab_id in extra_tab_ids:
            bar.remove_tab(tab_id, reactivate=False)
        if original_active_id is not None:
            bar.set_active_tab(original_active_id, animate=False)
        tm._splitter.setSizes(tm._splitter_sizes_with_left(original_width))
        if panel._collapsed != original:
            qtbot.mouseClick(button, Qt.LeftButton)
            qtbot.waitUntil(lambda: not panel._animating)
