"""将探针滚轮输入投递给离屏 WebView。"""

from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication


def send_wheel(view, delta):
    target = view.focusProxy() or view
    pos = target.rect().center()
    event = QWheelEvent(
        QPointF(pos), QPointF(target.mapToGlobal(pos)), QPoint(), QPoint(0, delta),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )
    QApplication.sendEvent(target, event)
