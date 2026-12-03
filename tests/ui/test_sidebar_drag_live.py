"""回归：左右侧栏手动拖拽时，正文不能切为占位或因中途停顿而落定。"""
import pytest
from PyQt5.QtCore import Qt

from app.widgets.modules.title_bar_module import SessionBar


@pytest.mark.ui
@pytest.mark.parametrize("side", ["left", "right"])
def test_manual_drag_keeps_viewer_live_until_release(ui_app, qtbot, side):
    from app.widgets.message_card import MessageCard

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
        assert card.viewer.isVisible() and not card.resize_placeholder.isVisible()
    finally:
        qtbot.mouseRelease(handle, Qt.LeftButton)
        header.set_welcome_mode(was_welcome)
    qtbot.waitUntil(lambda: not mw._sidebar_drag_live and not tm._tab_panel._dragging_splitter)
    qtbot.wait(300)
    assert card.viewer.isVisible() and not card.resize_placeholder.isVisible()


def _assert_title_edges(tm, mw):
    frame = tm._chat_frame
    bar = tm.titleBar
    header = mw._session_bar
    assert isinstance(header, SessionBar)
    if bar._is_mac:
        for widget in (mw.title_edit, mw._share_btn, bar._sidebar_btn, bar._workbench_btn):
            assert widget.isVisible() and bar.isAncestorOf(widget)
        menu = mw._share_btn
        assert menu.mapTo(bar, menu.rect().topRight()).x() < bar._workbench_btn.mapTo(bar, bar.rect().topLeft()).x()
        assert frame.mapTo(tm, frame.rect().topLeft()).y() >= bar.height()
        return

    scroll = mw.chat_scroll_area
    assert header.isVisible()
    # 实心标题条是布局成员：与滚动区同左同宽，且完全位于视口上方。
    assert header.width() == scroll.width()
    assert header.mapTo(mw, header.rect().topLeft()).x() == scroll.mapTo(mw, scroll.rect().topLeft()).x()
    assert header.mapTo(mw, header.rect().bottomLeft()).y() < scroll.mapTo(mw, scroll.rect().topLeft()).y()

    title = mw.title_edit
    button = mw._share_btn
    toggle = bar._workbench_btn
    assert title.isVisible() and button.isVisible()
    assert button.parentWidget() is header.title_row
    assert header.title_row.rect().contains(button.geometry())
    right_edge = button.mapToGlobal(button.rect().topRight()).x()
    assert right_edge < toggle.mapToGlobal(toggle.rect().topLeft()).x()
    assert title.mapToGlobal(title.rect().topRight()).x() < button.mapToGlobal(button.rect().topLeft()).x()


@pytest.mark.ui
@pytest.mark.parametrize("side", ["left", "right"])
def test_title_follows_sidebar_animation_frames(ui_app, qtbot, monkeypatch, side):
    from app.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    header = mw._session_bar
    was_welcome = header._welcome_active
    header.set_welcome_mode(False)
    button = tm.titleBar._sidebar_btn if side == "left" else tm.titleBar._workbench_btn

    def expanded():
        return not tm._tab_panel._collapsed if side == "left" else tm.is_workbench_visible()

    original = expanded()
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
        header.set_welcome_mode(was_welcome)
