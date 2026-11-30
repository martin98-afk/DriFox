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

    def pixels():
        origin = title.mapToGlobal(QPoint())
        screen = qapp.screenAt(origin)
        image = screen.grabWindow(0, origin.x(), origin.y(), title.width(), title.height()).toImage()
        return [image.pixelColor(x, y) for y in range(0, image.height(), 2) for x in range(0, image.width(), 3)]

    def chart_visible():
        return any(c.green() > 80 and c.red() < 50 and c.blue() < 100 for c in pixels())

    qtbot.waitUntil(chart_visible, timeout=5000)
    assert any(c.red() > 200 and c.green() < 90 and c.blue() > 110 for c in pixels()), "图表合成面盖住了标题文字"

    header = host._session_bar
    assert header.surface.windowHandle().transientParent() is host.windowHandle()
    host.move(host.pos() + QPoint(36, 20))
    qtbot.waitUntil(lambda: header.surface.pos() == header.mapToGlobal(QPoint()))
    host.hide()
    assert not header.surface.isVisible()
