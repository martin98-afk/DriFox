"""标题栏两个用量浮层共用的进度条和定位逻辑。"""

from PyQt5.QtCore import QPoint, QRectF, Qt, QVariantAnimation
from PyQt5.QtGui import QColor, QPainter, QPainterPath
from PyQt5.QtWidgets import QApplication, QWidget

from ..utils.motion import Animations, retarget
from ..utils.theme_manager import theme_manager


USAGE_RING_SIZE = 26
USAGE_RING_RADIUS = 11.0  # 含外圈描边


class UsageBar(QWidget):
    """数值立即生效。仅同组数据变化时，在条内平滑移动分界线。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedHeight(8)
        self._segments = []
        self._start = self._shown = self._target = ()
        self._motion = QVariantAnimation(self)
        self._motion.valueChanged.connect(self._step)
        self.refresh_theme()

    def refresh_theme(self):
        track = QColor(15, 23, 42, 28) if theme_manager.is_light_theme() else QColor(255, 255, 255, 26)
        if track != getattr(self, "_track", None):
            self._track = track
            self.update()

    def set_segments(self, segments):
        if self._segments == segments:
            if self._shown != self._target and not Animations.motion_enabled():
                self._motion.stop()
                self._step(1.0)
            return
        # 单色条会随用量改变色相。多段条换类别或换顺序时直接显示新分布。
        same_series = len(segments) == len(self._segments) == 1 or (
            [c for _, c in self._segments] == [c for _, c in segments]
        )
        self._segments = segments
        self._start = self._shown
        targets = tuple(max(0.0, frac) for frac, _ in segments)
        self._target = targets
        if (
            same_series
            and self.isVisible()
            and any(abs(a - b) * self.width() >= 1 for a, b in zip(self._start, targets))
        ):
            if retarget(self._motion, 0, 1, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER):
                return
        self._motion.stop()
        self._shown = targets
        self.update()

    def _step(self, progress):
        if progress >= 1:
            self._shown = self._target
        else:
            self._shown = tuple(a + (b - a) * progress for a, b in zip(self._start, self._target))
        self.update()

    def hideEvent(self, a0):
        self._motion.stop()
        self._shown = self._target
        super().hideEvent(a0)

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        mask = QPainterPath()
        radius = self.height() / 2
        mask.addRoundedRect(QRectF(self.rect()), radius, radius)
        painter.setClipPath(mask)
        painter.fillRect(self.rect(), self._track)
        x = fraction = 0
        for amount, (_, color) in zip(self._shown, self._segments):
            if amount <= 0:
                continue
            fraction += amount
            # 按累计比例取整，避免多段取整误差在条尾留下空白。
            end = min(self.width(), max(x + 1, round(fraction * self.width())))
            painter.fillRect(x, 0, end - x, self.height(), color)
            x = end
            if x >= self.width():
                break


def position_usage_tip(anchor, tip):
    """优先向窗口内部展开，空间不足时翻转，避开触发圆环与任务栏。"""
    pos = anchor.mapToGlobal(QPoint())
    screen = anchor.screen() or QApplication.primaryScreen()
    if screen is None:
        return
    bounds = screen.availableGeometry().adjusted(5, 5, -5, -5)
    x = pos.x() + (anchor.width() - tip.width()) // 2
    above = pos.y() - tip.height() - 4
    below = pos.y() + anchor.height() + 4
    prefer_above = pos.y() > anchor.window().frameGeometry().center().y()
    if above < bounds.top():
        prefer_above = False
    elif below + tip.height() > bounds.bottom() + 1:
        prefer_above = True
    y = above if prefer_above else below
    tip.move(
        max(bounds.left(), min(x, bounds.right() + 1 - tip.width())),
        max(bounds.top(), min(y, bounds.bottom() + 1 - tip.height())),
    )
