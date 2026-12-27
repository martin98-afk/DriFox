"""原生弹力球。球外没有接管鼠标的透明窗口，瞄准线只在拖动期间显示。"""

from __future__ import annotations

import math
import time

from PyQt5.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter, QPen, QPolygonF, QRadialGradient, QRegion
from PyQt5.QtWidgets import QWidget


def _bounce(x, v, length, dt):
    """镜像展开轨迹。即使一帧内越过多次边界也不丢失路程。"""
    if length <= 0:
        return 0.0, v
    phase = (min(length, max(0, x)) + v * dt) % (2 * length)
    if phase == 0:
        return phase, abs(v)
    if phase == length:
        return phase, -abs(v)
    return (phase, v) if phase < length else (2 * length - phase, -v)


class _Aim(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.vector = QPointF()
        self.start = QPointF()

    def point(self, start, vector):
        length = math.hypot(vector.x(), vector.y())
        if length < 4:
            self.hide()
            return
        self.vector = vector * min(1.0, 210 / length)
        rect = QRectF(start, start + self.vector).normalized().adjusted(-14, -14, 14, 14).toAlignedRect()
        self.setGeometry(rect)
        self.start = start - QPointF(rect.topLeft())
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(self.start)
        p.rotate(math.degrees(math.atan2(self.vector.y(), self.vector.x())))
        length = math.hypot(self.vector.x(), self.vector.y())
        p.setPen(QPen(QColor("#ffffff"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(), QPointF(length, 0))
        p.setPen(QPen(QColor("#126ec9"), 3, Qt.PenStyle.DotLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(), QPointF(length, 0))
        p.translate(length, 0)
        p.setBrush(QColor("#126ec9"))
        p.setPen(QPen(QColor("white"), 1.5))
        p.drawPolygon(QPolygonF([QPointF(8, 0), QPointF(-9, -8), QPointF(-5, 0), QPointF(-9, 8)]))


class BounceBall(QWidget):
    def __init__(self, parent, options):
        size = options.get("diameter", 48)
        speed = options.get("speed", 340)
        tint = QColor(str(options.get("color", "#008bea")))
        if type(size) is not int or not 22 <= size <= 128 or type(speed) is not int or not 45 <= speed <= 2200:
            raise ValueError("直径范围为 22–128，速度范围为 45–2200")
        if not tint.isValid() or tint.alpha() != 255:
            raise ValueError("请选择不透明的球体颜色")
        super().__init__(parent)
        self.tint = tint
        self.setObjectName("drifoxBouncingBall")
        self.setAccessibleName("弹力球，按住左键拖向目标，松开发射，右键暂停或继续")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFixedSize(size, size)
        self.setMask(QRegion(self.rect(), QRegion.RegionType.Ellipse))
        self.aim = None
        self.paused = False
        self.vx, self.vy = 0.8 * speed, -0.6 * speed
        self.x0, self.y0 = (parent.width() - size) * 0.64, (parent.height() - size) * 0.54
        self.spin = 0.0
        self.last = time.monotonic()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.tick)
        parent.installEventFilter(self)
        self.advance(0)

    def advance(self, dt):
        parent = self.parentWidget()
        if parent is None:
            return
        self.x0, self.vx = _bounce(self.x0, self.vx, parent.width() - self.width(), dt)
        self.y0, self.vy = _bounce(self.y0, self.vy, parent.height() - self.height(), dt)
        self.spin = (self.spin + dt * self.vx * 45 / self.width()) % 360
        self.move(round(self.x0), round(self.y0))
        self.update()

    def tick(self):
        now = time.monotonic()
        self.advance(min(0.1, now - self.last))
        self.last = now

    def _sync(self):
        self.last = time.monotonic()
        if self.isVisible() and not self.paused and self.aim is None:
            self.timer.start()
        else:
            self.timer.stop()
        self.update()

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.advance(0)
        return False

    def showEvent(self, event):
        self.advance(0)
        self._sync()

    def _end_aim(self):
        from PyQt5 import sip

        if self.aim is not None and not sip.isdeleted(self.aim):
            self.aim.hide()
            self.aim.deleteLater()
        self.aim = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def hideEvent(self, event):
        self.timer.stop()
        self._end_aim()

    def retire_live(self):
        self.timer.stop()
        self._end_aim()
        if self.parentWidget() is not None:
            self.parentWidget().removeEventFilter(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.paused = not self.paused
        elif event.button() == Qt.MouseButton.LeftButton:
            self._end_aim()
            self.aim = _Aim(self.parentWidget())
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.raise_()
        self._sync()
        event.accept()

    def mouseMoveEvent(self, event):
        if self.aim is not None:
            center = QRectF(self.rect()).center()
            self.aim.point(QPointF(self.pos()) + center, event.localPos() - center)
            self.raise_()
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.aim is not None:
            vector = event.localPos() - QRectF(self.rect()).center()
            distance = math.hypot(vector.x(), vector.y())
            if distance > self.width() * 0.5:
                factor = min(2200 / distance, 6.0)
                self.vx, self.vy = vector.x() * factor, vector.y() * factor
                self.paused = False
            else:
                self.paused = not self.paused
            self._end_aim()
            self._sync()
        event.accept()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width() / 100, self.height() / 100)
        p.setPen(Qt.PenStyle.NoPen)
        sphere = QRadialGradient(QPointF(50, 50), 50, QPointF(32, 18))
        for t, color in [(0.0,"#ffffff"), (0.18,self.tint.lighter(155)), (0.52,self.tint),
                         (0.84,self.tint.darker(210)), (0.95,self.tint.darker(140)), (1.0,"#90efff")]:
            sphere.setColorAt(t, QColor(color))
        p.setBrush(sphere)
        p.drawEllipse(QRectF(1,1,98,98))
        p.save()
        p.translate(50, 50)
        p.rotate(self.spin)
        p.setPen(QPen(QColor(210,255,255,155),4.0,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-42,-23,84,46), -154*16, 139*16)
        p.restore()
        p.setBrush(QColor(255,255,255,158))
        p.drawEllipse(QRectF(22,16,24,13))
        if self.paused:
            p.setBrush(QColor(255,255,255,215))
            for x in (38,54):
                p.drawRoundedRect(QRectF(x,37,8,26),3,3)
