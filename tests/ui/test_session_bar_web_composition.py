"""网页图表滚过会话标题时，检查窗口系统最终合成的像素。"""

import pytest
from PyQt5.QtCore import QPoint, QRect, Qt
from PyQt5.QtWidgets import QMenu, QVBoxLayout, QWidget
from PyQt5.QtWebEngineWidgets import QWebEngineView
from qfluentwidgets import InfoBar, InfoBarPosition, MessageBox

from app.widgets.modules.chat_area_module import ChatAreaModule
from app.widgets.modules.title_bar_module import TitleBarModule


@pytest.mark.ui
def test_web_chart_scrolls_behind_session_title(ui_app, qtbot):
    # 先按主程序顺序初始化共享 WebEngine profile，再创建图表页。
    qapp = ui_app["app"]
    host = QWidget()
    if qapp.platformName() == "windows":
        # 取样来自桌面，确保其他应用不会盖住正在检查的像素。
        host.setWindowFlag(Qt.WindowStaysOnTopHint)
    qtbot.addWidget(host)
    QVBoxLayout(host).setContentsMargins(80, 0, 80, 0)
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
    bar = area.verticalScrollBar()
    qtbot.waitUntil(bar.isVisible)
    button_rect = QRect(host._share_btn.mapToGlobal(QPoint()), host._share_btn.size())
    bar_rect = QRect(bar.mapToGlobal(QPoint()), bar.size())
    assert not button_rect.intersects(bar_rect)
    assert qapp.widgetAt(button_rect.center()) is host._share_btn
    assert qapp.widgetAt(bar_rect.center()) is bar

    def pixels(offset_y=0):
        origin = title.mapToGlobal(QPoint(0, offset_y))
        screen = qapp.screenAt(origin)
        image = screen.grabWindow(0, origin.x(), origin.y(), title.width(), title.height()).toImage()
        return [image.pixelColor(x, y) for y in range(0, image.height(), 2) for x in range(0, image.width(), 3)]

    def chart_visible():
        return any(c.green() > 80 and c.red() < 50 and c.blue() < 100 for c in pixels(title.height() // 2))

    def title_visible():
        return any(c.red() > 200 and c.green() < 90 and c.blue() > 110 for c in pixels())

    qtbot.waitUntil(chart_visible, timeout=5000)
    assert title_visible(), "图表合成面盖住了标题文字"

    header = host._session_bar
    # 在桌面最终合成图上比较原轨道所在列和旁边的留白，两列应有连续的渐变。
    assert bar_rect.top() > header._backdrop.geometry().bottom()
    start = QPoint(bar_rect.center().x(), header.surface.y())
    sample = qapp.screenAt(start).grabWindow(0, start.x(), start.y(), bar.width() + 4, header.height()).toImage()
    for y in (sample.height() // 4, sample.height() // 2, 3 * sample.height() // 4):
        track = sample.pixelColor(0, y).getRgb()
        margin = sample.pixelColor(sample.width() - 1, y).getRgb()
        assert max(abs(a - b) for a, b in zip(track, margin)) <= 3
    assert header.surface.windowHandle().transientParent() is host.windowHandle()
    # 顶部通知滑入标题后须露出底色和关闭按钮，移开后网页上的标题立即恢复。
    web_surface = web.focusProxy()
    original_stacking = web_surface.testAttribute(Qt.WA_AlwaysStackOnTop)
    notice = InfoBar.info("提示", "标题上方的通知", duration=-1, position=InfoBarPosition.NONE, parent=host)
    notice.setCustomBackgroundColor("#1020ef", "#1020ef")
    notice.move(host.mapFromGlobal(title.mapToGlobal(QPoint())))
    button = notice.closeButton
    point = button.mapToGlobal(button.rect().center())
    assert header.surface.geometry().contains(point)
    qtbot.waitUntil(lambda: qapp.widgetAt(point) is button)

    def notice_visible():
        return any(c.blue() > 200 and c.red() < 50 and c.green() < 60 for c in pixels())

    qtbot.waitUntil(notice_visible)
    notice.move(0, host.height() - notice.height())
    qtbot.waitUntil(title_visible)
    assert web_surface.testAttribute(Qt.WA_AlwaysStackOnTop) == original_stacking
    notice.close()

    dialog = MessageBox("确认", "遮罩覆盖消息列表和标题", host)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.isAncestorOf(qapp.widgetAt(point)) or qapp.widgetAt(point) is dialog)
    def layer_yields(layer):
        return not layer.mask().isEmpty() and not layer.mask().contains(layer.mapFromGlobal(point))

    qtbot.waitUntil(lambda: all(layer_yields(layer) for layer in (header._backdrop, header.surface)))
    dialog.hide()
    qtbot.waitUntil(title_visible)

    menu = QMenu(host._share_btn)
    menu.addAction("会话操作")
    menu.popup(point - QPoint(5, 5))
    qtbot.waitUntil(lambda: qapp.widgetAt(point) is menu)
    qtbot.waitUntil(lambda: layer_yields(header.surface))
    menu.close()
    qtbot.waitUntil(lambda: not layer_yields(header.surface))

    host.move(host.pos() + QPoint(36, 20))

    def follows_host():
        origin = QPoint(host.mapToGlobal(QPoint()).x(), header.mapToGlobal(QPoint()).y())
        return header.surface.pos() == header._backdrop.pos() == origin

    qtbot.waitUntil(follows_host)
    host.hide()
    assert not header.surface.isVisible() and not header._backdrop.isVisible()


@pytest.mark.ui
def test_scrolling_transparent_web_card_under_window_controls(ui_app, qtbot):
    app = ui_app["app"]
    host = QWidget()
    qtbot.addWidget(host)
    host.setWindowFlag(Qt.WindowStaysOnTopHint)
    QVBoxLayout(host).setContentsMargins(0, 0, 0, 0)
    TitleBarModule().build(host)
    ChatAreaModule().build(host)
    header = host._session_bar
    controls = host.titleBar = QWidget(host)
    bar_layout = QVBoxLayout(controls)
    bar_layout.setContentsMargins(0, 0, 0, 0)
    group = controls.window_controls = QWidget(controls)
    bar_layout.addWidget(group)
    controls.top_row_drag = controls
    host.set_session_backdrop = lambda backdrop: setattr(controls, "session_backdrop", backdrop)
    icon = QWidget(group)
    icon.setGeometry(40, 13, 8, 12)
    icon.setAttribute(Qt.WA_StyledBackground)
    icon.setStyleSheet("background: #eeaa18")
    controls.setGeometry(300, 0, 100, 38)
    controls.raise_()
    # 用实色气泡托住透明网页，取样点位于标题渐变之外。
    card = QWidget()
    card.setAttribute(Qt.WA_StyledBackground)
    card.setObjectName("testBubble")
    card.setStyleSheet("#testBubble { background-color: #935487; }")
    layout = QVBoxLayout(card)
    web = QWebEngineView(card)
    web.page().setBackgroundColor(Qt.transparent)
    web.setFixedHeight(1000)
    layout.addWidget(web)
    host.chat_layout.addWidget(card)
    host.resize(400, 320)
    screen = app.primaryScreen()
    host.move(screen.availableGeometry().center() - host.rect().center())
    host.show()
    host.raise_()
    with qtbot.waitSignal(web.loadFinished, timeout=10000):
        web.setHtml(
            '<style>body {margin:0} aside {position:absolute; top:0; right:0; bottom:0; width:80px; '
            'background:#204080; color:black; font:18px monospace}</style><aside>'
            + ("消息正文<br>" * 60) + "</aside>"
        )
    area = host.chat_scroll_area
    viewport = area.viewport()
    scroll = area.verticalScrollBar()
    qtbot.waitUntil(lambda: scroll.maximum() > 200 and web.isVisible())
    surface = web.focusProxy()
    probe = viewport.mapToGlobal(QPoint(viewport.width() // 2, 140))

    def bubble_visible():
        image = screen.grabWindow(0, probe.x(), probe.y(), 1, 1).toImage()
        return not image.isNull() and image.pixelColor(0, 0).name() == "#935487"

    for value in (0, 160, 0):
        scroll.setValue(value)
        web_rect = QRect(web.mapToGlobal(QPoint()), web.size())
        assert web_rect.intersects(QRect(controls.mapToGlobal(QPoint()), controls.size())) == bool(value)
        header._sync_layer_masks()
        assert surface.testAttribute(Qt.WA_AlwaysStackOnTop), "滚入标题时整张网页失去透明合成"
        qtbot.waitUntil(bubble_visible)
        if value:
            point = icon.mapToGlobal(icon.rect().center())
            assert web_rect.contains(point)

            def icon_visible():
                image = screen.grabWindow(0, point.x(), point.y(), 1, 1).toImage()
                return image.pixelColor(0, 0).name() == "#eeaa18"

            qtbot.waitUntil(icon_visible)
            assert app.widgetAt(point) is icon
            assert group.parentWidget() is header and group.isWindow()
            # 连续移动右侧按钮；同一行应只有真实图标占用的这一段色块。
            for delta in (30, 55, 90):
                host.resize(400 + delta, 320)
                controls.move(host.width() - controls.width(), 0)
                point = icon.mapToGlobal(icon.rect().center())
                start = host.mapToGlobal(QPoint(0, icon.geometry().center().y()))
                def single_icon():
                    image = screen.grabWindow(0, start.x(), point.y(), host.width(), 1).toImage()
                    xs = [x for x in range(image.width()) if image.pixelColor(x, 0).name() == "#eeaa18"]
                    scale = image.width() / host.width()
                    expected = (point.x() - start.x()) * scale
                    return bool(xs) and abs(len(xs) - icon.width() * scale) <= 1 and min(xs) <= expected <= max(xs)

                qtbot.waitUntil(single_icon)
                assert app.widgetAt(point) is icon
            controls.move(300, 0)
            host.resize(400, 320)
    host.hide()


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
