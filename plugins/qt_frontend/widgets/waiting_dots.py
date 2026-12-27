"""会话加载和首字等待共用的三点提示。节拍由各自的宿主提供。"""

from PyQt5.QtCore import QPointF, Qt
from PyQt5.QtGui import QColor, QPainter

DOTS_WIDTH = 25
PERIOD_MS = 1200


def paint_waiting_dots(painter: QPainter, color: QColor, x: float, y: float, phase: float | None) -> None:
    """phase 为一个周期内的进度。减少动效时三点保持相同的亮度与高度。"""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    dot = QColor(color)
    for i in range(3):
        t = 0.0 if phase is None else (phase - i * 0.125) % 1.0
        level = 0.0 if phase is None else max(0.0, 1.0 - abs(t - 0.4) / 0.4)
        dot.setAlphaF(0.72 if phase is None else 0.25 + 0.75 * level)
        painter.setBrush(dot)
        painter.drawEllipse(QPointF(x + i * 10 + 2.5, y - 2 * level), 2.5, 2.5)
    painter.restore()
