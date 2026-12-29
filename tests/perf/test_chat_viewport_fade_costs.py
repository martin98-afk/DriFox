"""对照 Qt 原生透明遮罩与聊天渐隐，在同一窗口中交替绘制。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPixmap
from PyQt5.QtWidgets import QGraphicsOpacityEffect, QScrollArea, QWidget

from plugins.qt_frontend.widgets.chat_viewport import _ViewportFade
from plugins.qt_frontend.widgets.message_footer import FooterActions

pytestmark = pytest.mark.perf


class _Reply(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.resize(960, 600)
        ratio = self.devicePixelRatioF()
        self.frame = QPixmap(self.size() * ratio)
        self.frame.setDevicePixelRatio(ratio)
        self.frame.fill(QColor(48, 62, 92, 175))
        self.paints = 0

    def paintEvent(self, a0):
        self.paints += 1
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.frame)
        painter.end()


@pytest.mark.parametrize("full", [False, True], ids=("footer", "viewport"))
def test_streaming_paint_cost(qapp, qtbot, monkeypatch, full):
    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    area = QScrollArea()
    qtbot.addWidget(area)
    area.setStyleSheet("background: transparent; border: none;")
    area.resize(1000, 800)
    viewport = area.viewport()
    assert viewport is not None
    body = _Reply(viewport)
    body.move(20, 20)
    footer = FooterActions(viewport)
    footer.setGeometry(20, 625, 100, 32)
    area.show()
    footer.set_streaming(True, animate=False)
    gradient = QLinearGradient(0, 0, 0, 800)
    for position, alpha in ((0, 0), (0.1, 255), (0.8, 255), (1, 15)):
        gradient.setColorAt(position, QColor(0, 0, 0, alpha))
    samples = {"Qt": [], "聊天": []}
    paints = {"Qt": 0, "聊天": 0}
    for key in ("Qt", "聊天", "聊天", "Qt") * 2:
        effect = QGraphicsOpacityEffect(viewport) if key == "Qt" else _ViewportFade(area)
        effect.setOpacity(1.0)
        if isinstance(effect, _ViewportFade):
            effect.set_gradient(gradient, 80, 640)
        else:
            effect.setOpacityMask(QBrush(gradient))
        viewport.setGraphicsEffect(effect)
        qapp.processEvents()
        body.paints = 0
        for i in range(25):
            start = perf_counter()
            if full:
                viewport.update()
            else:
                footer._frame((i + 1) / 26)
            qapp.processEvents()
            samples[key].append(1000 * (perf_counter() - start))
        paints[key] += body.paints
    action = "整屏" if full else "页脚"
    for key, times in samples.items():
        print(
            f"{key} {action} 100 帧，正文重绘 {paints[key]} 次，"
            f"中位 {median(times):.3f} ms，P95 {sorted(times)[94]:.3f} ms"
        )
    assert paints["Qt"] == 100
    assert paints["聊天"] == (100 if full else 0)
