"""网页图表滚过会话标题时，检查窗口系统最终合成的像素。"""

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QVBoxLayout, QWidget
from PyQt5.QtWebEngineWidgets import QWebEngineView

from app.widgets.modules.chat_area_module import ChatAreaModule
from app.widgets.modules.title_bar_module import TitleBarModule


@pytest.mark.ui
def test_web_chart_scrolls_behind_session_title(qapp, qtbot):
    host = QWidget()
    if qapp.platformName() == "windows":
        # 取样来自桌面，确保其他应用不会盖住正在检查的像素。
        host.setWindowFlag(Qt.WindowStaysOnTopHint)
    qtbot.addWidget(host)
    QVBoxLayout(host)
    TitleBarModule().build(host)
    ChatAreaModule().build(host)
    title = host.title_edit._label
    assert title.alignment() & Qt.AlignLeft
    assert host.title_edit._edit.alignment() & Qt.AlignLeft
    title.setText("━━━━━━━━")
    title.setStyleSheet("color: #ff00aa; font-size: 24px; background: transparent")
    web = QWebEngineView()
    web.page().setBackgroundColor(Qt.transparent)
    web.setFixedHeight(700)
    host.chat_layout.addWidget(web)
    host.resize(560, 300)
    host.move(qapp.primaryScreen().availableGeometry().center() - host.rect().center())
    host.show()
    host.raise_()
    with qtbot.waitSignal(web.loadFinished, timeout=10000):
        web.setHtml('<style>*{margin:0}</style><svg width="100%" height="700">'
                    '<rect width="100%" height="700" fill="#087040"/></svg>')
    area = host.chat_scroll_area
    area.verticalScrollBar().setValue(160)

    def pixels(offset_y=0):
        origin = title.mapToGlobal(QPoint(0, offset_y))
        screen = qapp.screenAt(origin)
        image = screen.grabWindow(0, origin.x(), origin.y(), title.width(), title.height()).toImage()
        return [image.pixelColor(x, y) for y in range(0, image.height(), 2) for x in range(0, image.width(), 3)]

    def chart_visible():
        return any(c.green() > 80 and c.red() < 50 and c.blue() < 100 for c in pixels(title.height() // 2))

    qtbot.waitUntil(chart_visible, timeout=5000)
    assert any(c.red() > 200 and c.green() < 90 and c.blue() > 110 for c in pixels()), "图表合成面盖住了标题文字"

    header = host._session_bar
    assert header.surface.windowHandle().transientParent() is host.windowHandle()
    host.move(host.pos() + QPoint(36, 20))

    def follows_host():
        origin = QPoint(host.mapToGlobal(QPoint()).x(), header.mapToGlobal(QPoint()).y())
        return header.surface.pos() == header._backdrop.pos() == origin

    qtbot.waitUntil(follows_host)
    host.hide()
    assert not header.surface.isVisible() and not header._backdrop.isVisible()


@pytest.mark.ui
def test_cocoa_drag_moves_title_without_qt_move_events(qapp, qtbot):
    if qapp.platformName() != "cocoa":
        pytest.skip("检查 macOS 原生子窗口的同步拖动")
    from qframelesswindow.utils.mac_utils import getNSWindow

    host = QWidget()
    qtbot.addWidget(host)
    QVBoxLayout(host)
    TitleBarModule().build(host)
    ChatAreaModule().build(host)
    host.resize(560, 300)
    host.show()
    header = host._session_bar
    parent = getNSWindow(host.winId())
    layers = [getNSWindow(widget.winId()) for widget in (header._backdrop, header.surface)]
    for _ in range(2):
        assert all(layer.parentWindow() == parent for layer in layers)
        pos = parent.frame().origin
        offsets = [(layer.frame().origin.x - pos.x, layer.frame().origin.y - pos.y) for layer in layers]
        for dx, dy in ((12, 8), (24, 16), (36, 20)):
            parent.setFrameOrigin_((pos.x + dx, pos.y + dy))
            current = parent.frame().origin
            for layer, (x, y) in zip(layers, offsets):
                assert (layer.frame().origin.x - current.x, layer.frame().origin.y - current.y) == (x, y)
        header.hide()
        assert all(layer.parentWindow() is None for layer in layers)
        header.show()


@pytest.mark.ui
def test_windows_drag_and_minimize_chat_overlays(ui_app, qtbot):
    if ui_app["app"].platformName() != "windows":
        pytest.skip("检查 Windows 原生移动和最小化")
    import ctypes
    from ctypes.wintypes import RECT

    import win32gui

    host = ui_app["tm"]
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    header = chat._session_bar
    was_welcome = header._welcome_active
    header.set_welcome_mode(False)
    from app.widgets.question_edge_navigator import QuestionPreview

    edge = chat._question_edge
    original_rows, session_id = edge.rows, edge.session_id
    edge.set_questions([QuestionPreview("历史问题", "question")], "drag-test")
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    hwnd = int(host.winId())
    handles = [int(layer.winId()) for layer in (header._backdrop, header.surface, edge.surface, edge.preview)]
    try:
        qtbot.waitUntil(lambda: all(win32gui.IsWindowVisible(h) for h in handles))
        originals = [win32gui.GetWindowRect(h) for h in handles]
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        win32gui.SendMessage(hwnd, host._WM_ENTERSIZEMOVE, 0, 0)
        try:
            for dx, dy in ((35, 12), (35, 12), (-8, 20)):
                rect = RECT(left + dx, top + dy, right + dx, bottom + dy)
                win32gui.SendMessage(hwnd, host._WM_MOVING, 0, ctypes.addressof(rect))
                for handle, (x, y, _, _) in zip(handles, originals):
                    actual_x, actual_y = win32gui.GetWindowRect(handle)[:2]
                    assert abs(actual_x - x - dx) <= 1 and abs(actual_y - y - dy) <= 1
        finally:
            win32gui.SendMessage(hwnd, host._WM_EXITSIZEMOVE, 0, 0)
        assert [win32gui.GetWindowRect(h) for h in handles] == originals

        host.showMinimized()
        qtbot.waitUntil(lambda: all(not win32gui.IsWindowVisible(h) for h in handles))
        header.set_welcome_mode(True)
        header.set_welcome_mode(False)
        edge.expand()
        edge._sync()
        assert all(not win32gui.IsWindowVisible(h) for h in handles)
        host.showNormal()
        qtbot.waitUntil(lambda: all(win32gui.IsWindowVisible(h) for h in handles[:3]))
        assert not win32gui.IsWindowVisible(handles[3])
        edge.set_questions([], "empty")
        header.set_welcome_mode(True)
        host.showMinimized()
        host.showNormal()
        assert all(not win32gui.IsWindowVisible(h) for h in handles)
    finally:
        host.showNormal()
        edge.set_questions(original_rows, session_id)
        header.set_welcome_mode(was_welcome)
