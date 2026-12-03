"""回归：左右侧栏手动拖拽时，正文不能切为占位或因中途停顿而落定。"""
import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QGuiApplication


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
            _assert_title_edges(tm, mw)
            qtbot.wait(8)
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
    panel = frame.rect().adjusted(1, 1, -1, -1)
    if tm.titleBar._is_mac:
        bar = tm.titleBar
        for widget in (mw.title_edit, mw._share_btn, bar._sidebar_btn, bar._workbench_btn):
            assert widget.isVisible() and bar.isAncestorOf(widget)
        menu = mw._share_btn
        assert menu.mapTo(bar, menu.rect().topRight()).x() < bar._workbench_btn.mapTo(bar, bar.rect().topLeft()).x()
        assert frame.mapTo(tm, frame.rect().topLeft()).y() >= bar.height()
        return
    back = mw._session_bar._backdrop
    assert back.isVisible()
    assert back.pos().x() == frame.mapToGlobal(panel.topLeft()).x()
    right = frame.mapToGlobal(panel.topRight()).x()
    assert back.geometry().right() == right
    if QGuiApplication.platformName() == "windows":
        from win32gui import GetWindowRect

        # Qt 几何和 Windows 分层窗口宽度必须在同一帧生效。
        for layer in (back, mw._session_bar.surface):
            left_px, _, right_px, _ = GetWindowRect(int(layer.winId()))
            assert abs(right_px - left_px - layer.width() * layer.devicePixelRatioF()) <= 1
    title = mw.title_edit
    button = mw._share_btn
    toggle = tm.titleBar._workbench_btn
    assert title.isVisible() and button.isVisible()
    assert button.parentWidget() is mw._session_bar.title_row
    right_edge = button.mapToGlobal(button.rect().topRight()).x()
    assert right_edge <= right and right_edge < toggle.mapToGlobal(toggle.rect().topLeft()).x()
    assert title.mapToGlobal(title.rect().topRight()).x() < button.mapToGlobal(button.rect().topLeft()).x()
    origin = mw._session_bar.title_row.mapToGlobal(mw._session_bar.title_row.rect().topLeft())
    assert origin.y() - back.y() == origin.x() - back.x()
    assert title.mapToGlobal(title.rect().center()).y() < frame.mapToGlobal(frame.rect().topLeft()).y() + tm.titleBar.height()


@pytest.mark.ui
@pytest.mark.parametrize("side", ["left", "right"])
def test_title_follows_sidebar_animation_frames(ui_app, qtbot, monkeypatch, side):
    from unittest.mock import Mock

    from app.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    header = mw._session_bar
    was_welcome = header._welcome_active
    header.set_welcome_mode(False)
    sync = Mock(wraps=header._sync_geometry)
    monkeypatch.setattr(header, "_sync_geometry", sync)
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
                sync.reset_mock()
                anim.setCurrentTime(int(anim.duration() * fraction))
                assert sync.call_count <= 1
                _assert_title_edges(tm, mw)
            anim.setCurrentTime(anim.duration())
            _assert_title_edges(tm, mw)
    finally:
        if expanded() != original:
            button.click()
        header.set_welcome_mode(was_welcome)


@pytest.mark.ui
def test_left_splitter_paints_both_title_edges_before_idle(ui_app, ui_session, qtbot):
    from PyQt5.QtCore import QEvent, QObject

    if QGuiApplication.platformName() != "windows":
        pytest.skip("检查 Windows 透明浮层的当帧绘制")
    tm, header = ui_app["tm"], ui_session._session_bar
    splitter = tm._splitter
    index = splitter.indexOf(tm._chat_frame)
    start = splitter.handle(index).x()
    avatar = ui_session._project_avatar
    menu = ui_session._share_btn
    painted = {}

    class PaintObserver(QObject):
        def eventFilter(self, widget, event):
            if event.type() == QEvent.Paint:
                painted[widget] = widget.mapToGlobal(widget.rect().center())
            return False

    observer = PaintObserver()
    widgets = (header._backdrop, avatar, ui_session.title_edit, menu)
    qtbot.waitUntil(lambda: all(w.isVisible() for w in widgets))
    for widget in widgets:
        widget.installEventFilter(observer)
    try:
        for delta in (44, -24, 32, 0):
            painted.clear()
            splitter.moveSplitter(start + delta, index)
            for widget in widgets:
                center = widget.mapToGlobal(widget.rect().center())
                layer = widget.window()
                assert layer.mask().isEmpty() or layer.mask().contains(layer.mapFromGlobal(center))
                assert painted.get(widget) == center, (widget, delta, painted)
    finally:
        for widget in widgets:
            widget.removeEventFilter(observer)
        splitter.moveSplitter(start, index)
