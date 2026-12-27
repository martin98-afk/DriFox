"""侧栏页签布局稳定后应归还 Qt 事件循环。"""

import pytest
from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.custom_title_bar import CustomTitleBar


@pytest.mark.parametrize("width", [64, 360])
def test_sidebar_page_layout_settles_after_opening_tab(qtbot, width):
    window = QWidget()
    qtbot.addWidget(window)
    window.setFixedSize(width, 400)
    QVBoxLayout(window)
    bar = CustomTitleBar(window, sidebar_pages=True)
    bar.mount_sidebar_pages(window)
    bar.add_tab("chat", "对话")
    bar.add_tab("browser", "浏览器")
    bar.set_active_tab("browser")
    window.show()

    class Requests(QObject):
        count = 0

        def eventFilter(self, obj, event):
            if event.type() == QEvent.LayoutRequest:
                self.count += 1
            return False

    requests = Requests(window)
    bar._tab_container.installEventFilter(requests)
    for _ in range(20):
        QApplication.processEvents()
    # 展开态页签去托盘底（视觉精修）；收起 rail 仍保留托盘底做分组
    assert bar._tab_container._plate_mode == ("rail" if width == 64 else "off")
    requests.count = 0
    for _ in range(40):
        QApplication.processEvents()
    assert requests.count == 0
