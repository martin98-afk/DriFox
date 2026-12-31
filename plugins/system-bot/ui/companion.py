"""可拖到桌面的主对话入口。只在悬浮可见时重绘，不另建网页或会话。"""

import math
import sys
import weakref
from time import monotonic

from PyQt5.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PyQt5.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt5.QtWidgets import QApplication, QWidget

from . import activity
from .avatar import paint_avatar, picture


class Companion(QWidget):
    def __init__(self, pane):
        flags = Qt.WindowType
        window = (
            Qt.WindowFlags(flags.Tool)
            | flags.FramelessWindowHint
            | flags.WindowStaysOnTopHint
            | flags.NoDropShadowWindowHint
        )
        super().__init__(pane, window)
        self.pane = weakref.proxy(pane)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        if sys.platform == "darwin":
            self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setFixedSize(84, 84)
        self.c = pane.c
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.elapsed = monotonic()
        self.press = None
        self.dragging = False
        self.attached = False
        self.placed = False
        self.quiet = self.lively = False
        self.phase = "idle"
        self.raster = QPixmap()
        self.eyes = None
        self.asset = self.color = ""
        self.appearance = None
        self.c.changed.connect(self.sync)
        self.c.shutting_down.connect(self.hide)

    def present(self, drag, asset, color):
        self.attached = drag
        self.set_picture(asset, color)
        anchor = QCursor.pos()
        if drag:
            self.place(anchor - self.rect().center())
        elif not self.placed:
            screen = QGuiApplication.screenAt(anchor) or QGuiApplication.primaryScreen()
            if screen:
                self.place(screen.availableGeometry().bottomRight() - QPoint(self.width() + 24, self.height() + 36))
        else:
            self.place(self.pos())
        self.show()
        self.raise_()
        self.sync()

    def set_picture(self, asset, color):
        bot = self.c.primary
        self.asset, self.color = asset, color
        self.appearance = (bot["id"], bot.get("avatar"), bot.get("color"))
        self.raster, self.eyes = picture(bot, asset, color)

    def place(self, pos):
        screen = QGuiApplication.screenAt(pos + self.rect().center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        bounds = screen.availableGeometry()
        self.move(
            max(bounds.left(), min(pos.x(), bounds.right() + 1 - self.width())),
            max(bounds.top(), min(pos.y(), bounds.bottom() + 1 - self.height())),
        )
        self.placed = True

    def sync(self):
        if not self.isVisible() or self.c.closed or self.c.closing:
            return
        bot = self.c.primary
        key = bot["id"]
        # 网页预览会先于防抖持久化到达；保存后再读取照片及其最新裁剪。
        if self.appearance != (key, bot.get("avatar"), bot.get("color")):
            self.set_picture(self.asset, self.color)
        active = self.c.running(key)
        pending = any(self.c.pending.get(slot) for slot in active)
        waiting = pending or any(job.get("needsInput") for job in activity.latest_jobs(self.c.data["jobs"], key))
        self.phase = "waiting" if waiting else "working" if active else "idle"
        motion = self.c.data["prefs"].get("motion")
        self.quiet, self.lively = motion == "quiet", motion == "lively"
        label = {"waiting": "需要关注", "working": "正在处理", "idle": "打开主对话"}[self.phase]
        self.setAccessibleName(f"{self.c.primary['name']} · {label}")
        self.setToolTip(f"{self.accessibleName()}\n单击打开，拖动移动，右键收起")
        self.set_rate()
        self.update()

    def set_rate(self):
        if self.attached:
            self.timer.start(16)
        elif self.quiet:
            self.timer.stop()
        else:
            close_to_blink = self.eyes and abs((monotonic() - self.elapsed) % 4.8 - 1.92) < 0.24
            self.timer.start(20 if close_to_blink else 48 if self.phase != "idle" else 85)

    def tick(self):
        if self.attached:
            self.place(QCursor.pos() - self.rect().center())
            if not int(QApplication.mouseButtons() & Qt.MouseButton.LeftButton):
                self.attached = False
        if not self.attached:
            self.set_rate()
        self.update()

    def showEvent(self, a0):
        super().showEvent(a0)
        self.pane.companion_visibility(True)

    def hideEvent(self, a0):
        self.timer.stop()
        self.press = None
        self.dragging = self.attached = False
        self.pane.companion_visibility(False)
        super().hideEvent(a0)

    def mousePressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.button() == Qt.MouseButton.RightButton:
            self.hide()
        elif event.button() == Qt.MouseButton.LeftButton:
            self.press = event.globalPos()
            self.origin = self.pos()
            self.dragging = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if self.press is None:
            return
        offset = event.globalPos() - self.press
        if self.dragging or offset.manhattanLength() >= QApplication.startDragDistance():
            self.dragging = True
            self.place(self.origin + offset)

    def mouseReleaseEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.button() != Qt.MouseButton.LeftButton or self.press is None:
            return
        self.mouseMoveEvent(event)
        self.press = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if not self.dragging:
            self.pane.open_primary()
        self.dragging = False

    def keyPressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.pane.open_primary()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, a0):
        p = QPainter(self)
        try:
            self.draw(p, monotonic() - self.elapsed, QCursor.pos() - self.geometry().center())
        finally:
            p.end()

    def draw(self, p, elapsed, delta):
        t = 0 if self.quiet else elapsed
        period = {"idle": 3.1 if self.lively else 4.8, "working": 1.6, "waiting": 2.4}[self.phase]
        angle = math.tau * t / period
        lift = 1 - math.cos(angle)
        tilt = {"working": 6 * math.sin(angle), "waiting": 5 * lift, "idle": -lift}[self.phase]
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setPen(Qt.PenStyle.NoPen)
        shadow = QRadialGradient(0, 0, 1)
        shadow.setColorAt(0, QColor(53, 26, 73, 65))
        shadow.setColorAt(1, QColor(53, 26, 73, 0))
        p.save()
        p.translate(42, 78)
        p.scale(27 - lift, 5)
        p.setBrush(shadow)
        p.drawEllipse(QRectF(-1, -1, 2, 2))
        p.restore()
        p.save()
        p.translate(42, 46 - lift * 2)
        p.rotate(tilt)
        p.scale(1 + 0.005 * lift, 1 + 0.016 * lift)
        gaze = (
            QPointF()
            if self.quiet
            else QPointF(max(-4.0, min(4.0, delta.x() / 55)), max(-3.0, min(3.0, delta.y() / 65)))
        )
        p.translate(gaze.x() * 0.65, gaze.y() * 0.45 - 4)
        p.scale(0.67, 0.67)
        paint_avatar(p, self.raster, self.eyes, min(1.0, 0.07 + abs(t % 4.8 - 1.92) * 8), gaze)
        p.restore()
        if self.phase != "idle":
            p.setPen(QPen(QColor("#ffffff"), 2))
            p.setBrush(QColor("#ffb600" if self.phase == "waiting" else "#a04aff"))
            p.drawEllipse(60, 59, 14, 14)
            if self.phase == "waiting":
                p.drawLine(64, 66, 70, 66)
