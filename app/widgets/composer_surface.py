"""输入卡与工具栏共同的实色表面。焦点变化只更新像素，保留子控件样式。"""

from PyQt5.QtCore import QRect, QRectF, QVariantAnimation
from PyQt5.QtGui import QColor, QPainter, QPen, QRegion
from PyQt5.QtWidgets import QWidget

from app.utils.motion import Animations, retarget


def update_outline(widget: QWidget, bounds: QRect, radius: int) -> None:
    """只刷新外圈和圆角，让透明的文本编辑器、工具按钮跳过重绘。"""
    # 圆角最深处在 45 度方向，内缩 r/3 再保留 1px 抗锯齿余量。
    inset = radius // 3 + 1
    inside = bounds.adjusted(inset, inset, -inset, -inset)
    # 发送键离底边 6px，直边多排除一行，避免擦到它而触发整枚图标重绘。
    interior = QRegion(inside).united(QRegion(inside.adjusted(2, -1, -2, 1)))
    widget.update(QRegion(widget.rect()).subtracted(interior))


def _mix(a: QColor, b: QColor, progress: float) -> QColor:
    if a == b or progress >= 1:
        return b
    return QColor.fromRgbF(
        a.redF() + (b.redF() - a.redF()) * progress,
        a.greenF() + (b.greenF() - a.greenF()) * progress,
        a.blueF() + (b.blueF() - a.blueF()) * progress,
    )


class ComposerSurface(QWidget):
    """上下两块各自裁掉接缝一侧，收起输入区后工具栏独立显示四个圆角。"""

    def __init__(self, parent: QWidget | None, *, toolbar: bool = False):
        super().__init__(parent)
        self._toolbar = toolbar
        self._upper_height = 0
        self._radius = 0
        self._colors = self._start = self._target = None
        self._transition = QVariantAnimation(self)
        self._transition.valueChanged.connect(self._step)

    def set_upper_height(self, height: int) -> None:
        # 输入卡收至最后一个圆角时，剩下的圆弧逐步落在工具栏上。
        height = min(self._radius + 1, max(0, height))
        if self._upper_height != height:
            self._upper_height = height
            self.update(0, 0, self.width(), self._radius + 2)

    def set_surface(self, background: str, border: str, radius: int, *, animate: bool) -> None:
        self._radius = radius
        self._start = self._colors
        self._target = QColor(background), QColor(border)
        if animate and self.isVisible() and self._start and self._start != self._target:
            if retarget(self._transition, 0, 1, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER):
                return
        self._settle()

    def _settle(self):
        self._transition.stop()
        self._colors = self._target
        self.update()

    def _step(self, progress: float) -> None:
        if self._start is None or self._target is None:
            return
        colors = _mix(self._start[0], self._target[0], progress), _mix(self._start[1], self._target[1], progress)
        if self._colors != colors:
            border_only = self._colors is not None and self._colors[0] == colors[0]
            self._colors = colors
            if border_only:
                # 两段相接的一侧没有横边，重绘区与实际圆角矩形保持一致。
                update_outline(self, self._surface_rect(), self._radius)
            else:
                self.update()

    def hideEvent(self, a0):
        self._settle()
        super().hideEvent(a0)

    def _surface_rect(self) -> QRect:
        if self._toolbar:
            return self.rect().adjusted(0, -self._upper_height, 0, 0)
        return self.rect().adjusted(0, 0, 0, self._radius * 2 + 1)

    def paintEvent(self, a0):
        if not self._colors:
            return super().paintEvent(a0)
        background, border = self._colors
        rect = QRectF(self._surface_rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = min(self._radius, rect.width() / 2)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(background)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(rect, radius, radius)
