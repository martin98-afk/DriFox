"""顶行仍能响应拖动，滚动区的布局、绘制和新增消息不走顶行过滤器。"""

from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QScrollArea, QWidget

from plugins.qt_frontend.widgets.custom_title_bar import _TopRowDragFilter
from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout


def test_drag_filter_skips_both_existing_and_late_message_children(qtbot):
    class Spy(_TopRowDragFilter):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.User:
                calls.append(obj)
            return super().eventFilter(obj, event)

    calls = []
    root = QWidget()
    qtbot.addWidget(root)
    title = QWidget(root)
    area = QScrollArea(root)
    body = QWidget()
    layout = ChatMessageLayout(body, area)
    first = QWidget()
    layout.addWidget(first)
    area.setWidget(body)
    drag = Spy(root)
    drag.install_tree(root)
    late = QWidget()
    layout.addWidget(late)
    extra = QWidget(title)
    for widget in (title, first, late, extra):
        QCoreApplication.sendEvent(widget, QEvent(QEvent.User))
    assert calls == [title, extra]
