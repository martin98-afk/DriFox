"""Qt 纵向滚动的边界阻尼。只移动可见内容，不扩展滚动范围。"""

from PyQt5.QtCore import Qt, QTimer, QVariantAnimation
from PyQt5.QtWidgets import QScrollArea

from .motion import Animations, retarget


class ScrollElasticity(QVariantAnimation):
    """手指拖动时逐渐增加阻力，离手回到原点。滚轮每格给一个短促推力。"""

    def __init__(self, area):
        super().__init__(area)
        self._area = area
        self._bar = area.verticalScrollBar()
        self._offset = self._goal = 0.0
        self._momentum = False
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self.release)
        self.valueChanged.connect(self._move)
        self._bar.sliderPressed.connect(self.cancel)
        self._bar.valueChanged.connect(self.cancel)
        self._bar.rangeChanged.connect(self.cancel)

    def _move(self, offset):
        # QScrollArea 移动消息列，固定视口、渐隐层与输入框。编辑器和列表自行绘制
        # 内容，沿用 Qt 的 overshoot 方式移动 viewport，表头和滚动条留在原位。
        target = self._area.widget() if isinstance(self._area, QScrollArea) else self._area.viewport()
        if target is None:
            return
        if not self._offset:
            self._origin = target.y()
        self._offset = offset
        target.move(target.x(), self._origin + round(offset))

    def cancel(self):
        self._momentum = False
        if not self._goal and not self._offset:
            return
        self._idle.stop()
        self.stop()
        self._goal = 0.0
        if self._offset:
            # 滚动条变化时 QScrollArea 已将子控件移到新值，不能写回旧原点。
            if isinstance(self._area, QScrollArea) and self._bar.value() != self._start_value:
                self._offset = 0.0
            else:
                self._move(0.0)

    def release(self):
        self._idle.stop()
        self._goal = 0.0
        if not retarget(self, self._offset, 0, duration=Animations.ENTER_MS + Animations.PRESS_MS):
            self._move(0.0)

    def unwind(self, delta, precise):
        """反向时先收回拉伸，只把剩余位移交还原滚动器。"""
        if self._offset * delta >= 0:
            return delta
        distance = abs(round(self._offset))
        if precise and abs(delta) < distance:
            self.stop()
            self._goal = self._offset + delta
            self._move(self._goal)
            self._idle.start(350)
            return 0
        self.cancel()
        return delta - (distance if delta > 0 else -distance) if precise else delta

    def handle(self, event, delta, precise):
        phase = event.phase()
        if phase == Qt.ScrollPhase.ScrollEnd:
            self._momentum = False
            if self._idle.isActive():
                self.release()
                return True
            return False
        inertia = phase == Qt.ScrollPhase.ScrollMomentum
        if not inertia:
            self._momentum = False
        if not delta:
            return False
        if inertia and self._momentum:
            return True
        self._momentum = inertia
        if inertia and (self._idle.isActive() or self._offset):
            # 系统惯性尾巴可能很长，只触发一次回位。
            if self._idle.isActive():
                self.release()
            return True

        self._start_value = self._bar.value()
        limit = min(88, self._area.viewport().height() * 0.15)
        if limit < 1:
            return False
        # 在阻尼曲线上累积手势距离。松手中途再拉，接住屏幕上这一帧的位置。
        current = abs(self._goal if self._idle.isActive() else self._offset)
        distance = limit * current / max(0.01, limit - current)
        distance += 0.55 * abs(delta) * (1 if precise else 40 / 120)
        self._goal = (1 if delta > 0 else -1) * limit * distance / (limit + distance)
        if precise and not inertia:
            self.stop()
            self._move(self._goal)
            # 子控件可能拿不到最后一帧 ScrollEnd，空闲时兜底回位。
            self._idle.start(350 if phase == Qt.ScrollPhase.ScrollUpdate else 100)
        else:
            if not retarget(self, self._offset, self._goal, duration=Animations.PRESS_MS):
                self._move(self._goal)
            self._idle.start(Animations.PRESS_MS + 16)
        return True
