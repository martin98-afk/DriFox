"""滚到边界时只移动可见内容。Qt 滚动区和本地 WebView 共用同一条阻尼曲线。"""

import json
from math import exp
from time import perf_counter

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QRect, Qt, QTimer
from PyQt5.QtGui import QMoveEvent, QRegion
from PyQt5.QtWidgets import QScrollArea, QTableView, QWidget

from .motion import Animations


class _ScrollMotion(QObject):
    """手指跟随、鼠标短推及离手回弹，按经过的时间采样，不补跑积压的帧。"""

    def __init__(self, owner):
        super().__init__(owner)
        self._offset = self._goal = 0.0
        self._momentum = False
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self.release)
        self._frame = QTimer(self)
        self._frame.setTimerType(Qt.TimerType.PreciseTimer)
        self._frame.setInterval(8)
        self._frame.timeout.connect(self._step)

    def _move(self, offset):
        raise NotImplementedError

    def _animate(self, goal):
        self._from = self._offset
        self._goal = goal
        self._start = perf_counter()
        if not self._frame.isActive():
            self._frame.start()

    def _step(self):
        if not Animations.motion_enabled():
            self.cancel()
            return
        elapsed = (perf_counter() - self._start) * 1000
        if self._goal:
            remaining = max(0, 1 - elapsed / Animations.PRESS_MS) ** 3
        else:
            # 临界阻尼弹簧。初速度为零，避免松手第一帧突然跳一大段。
            t = elapsed / 43
            remaining = (1 + t) * exp(-t)
        diff = (self._from - self._goal) * remaining
        if abs(diff) < 0.4 or elapsed >= 350:
            self._frame.stop()
            self._move(self._goal)
        else:
            self._move(self._goal + diff)

    def cancel(self):
        self._momentum = False
        self._idle.stop()
        self._frame.stop()
        if not self._goal and not self._offset:
            return
        self._goal = 0.0
        self._move(0.0)

    def release(self):
        self._idle.stop()
        if self._goal:
            self._animate(0.0)

    def unwind(self, delta, precise):
        """反向时先收回拉伸，只把剩余位移交还原滚动器。"""
        if not self._offset and self._goal * delta < 0:
            # 反向输入可能早于第一次拉伸绘制，不能留下反方向的定时器。
            self.cancel()
        if self._offset * delta >= 0:
            return delta
        distance = abs(round(self._offset))
        if precise and abs(delta) < distance:
            self._frame.stop()
            self._goal = self._offset + delta
            self._move(self._goal)
            self._idle.start(100)
            return 0
        self.cancel()
        return delta - (distance if delta > 0 else -distance) if precise else delta

    def pull(self, phase, delta, precise, height):
        if phase == Qt.ScrollPhase.ScrollEnd:
            self._momentum = False
            if self._idle.isActive():
                self.release()
                return True
            return False
        inertia = phase == Qt.ScrollPhase.ScrollMomentum
        if not delta or (inertia and self._momentum):
            return bool(delta)
        self._momentum = inertia
        if inertia and (self._idle.isActive() or self._offset):
            self.release()
            return True

        limit = min(48, height * 0.10)
        if limit < 1:
            return False
        current = abs(self._goal if self._idle.isActive() else self._offset)
        distance = limit * current / max(0.01, limit - current)
        distance += 0.32 * abs(delta) * (1 if precise else 40 / 120)
        goal = (1 if delta > 0 else -1) * limit * distance / (limit + distance)
        if precise and not inertia:
            self._frame.stop()
            self._goal = goal
            self._move(goal)
            # 子控件可能收不到手势结束事件，短暂空闲就释放。
            self._idle.start(100)
        else:
            self._animate(goal)
            self._idle.start(Animations.PRESS_MS + 8)
        return True


class ScrollElasticity(_ScrollMotion):
    def __init__(self, area):
        super().__init__(area)
        self._area = area
        self._bar = area.verticalScrollBar()
        self._backdrop = None
        self._bar.sliderPressed.connect(self.cancel)
        self._bar.valueChanged.connect(self.cancel)
        self._bar.rangeChanged.connect(self.cancel)

    def handle(self, event, delta, precise):
        self._start_value = self._bar.value()
        return self.pull(event.phase(), delta, precise, self._area.viewport().height())

    def _move(self, offset):
        # QScrollArea 移动消息列，固定视口、渐隐层与输入框。编辑器和列表自行绘制
        # 内容，沿用 Qt 的 overshoot 方式移动 viewport，表头和滚动条留在原位。
        target = self._area.widget() if isinstance(self._area, QScrollArea) else self._area.viewport()
        if target is None:
            self._offset = 0.0
            return
        if not self._offset:
            self._origin = target.y()
            # 编辑器和列表拉开后露出的是外框底色，用视口原来的底色补齐。
            if offset and not isinstance(self._area, QScrollArea) and target.autoFillBackground():
                if self._backdrop is None:
                    self._backdrop = QWidget(self._area)
                    self._backdrop.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    self._backdrop.setAutoFillBackground(True)
                    self._backdrop.lower()
                self._backdrop.setGeometry(target.geometry())
                self._backdrop.setBackgroundRole(target.backgroundRole())
                self._backdrop.setPalette(target.palette())
                self._backdrop.show()
        previous = self._offset
        self._offset = offset
        if isinstance(self._area, QScrollArea):
            if offset and not previous:
                target.installEventFilter(self)
            elif previous and not offset:
                target.removeEventFilter(self)
        if offset and round(previous) == round(offset) and target.y() == self._origin + round(offset):
            return
        target.move(target.x(), self._origin + round(offset))
        if isinstance(self._area, QTableView):
            header = self._area.verticalHeader()
            if header is not None and (labels := header.viewport()) is not None:
                labels.move(labels.x(), round(offset))
        if not offset and self._backdrop is not None:
            self._backdrop.hide()

    def eventFilter(self, a0, a1):
        # QScrollArea 在 LayoutRequest 中会按滚动条的值把内容移回原点。
        # 拉伸期间同一帧内补回偏移，只把纠正后的 Move 传给历史预取和回收逻辑。
        if a1 is None or not isinstance(a0, QWidget) or sip.isdeleted(self._area):
            return False
        if a1.type() in (QEvent.Type.Hide, QEvent.Type.ParentAboutToChange):
            self.cancel()
            a0.removeEventFilter(self)
        elif (
            isinstance(a1, QMoveEvent)
            and (shift := round(self._offset))
            and a1.oldPos().y() == self._origin + shift
            and a0.y() == self._origin
            and not sip.isdeleted(self._bar)
            and self._bar.value() == self._start_value
            and self._area.widget() is a0
        ):
            # 新位置必定不等于原点，嵌套的移动事件不会再次进入这里。
            a0.move(a0.x(), self._origin + shift)
            return True
        return False

    def viewport_moved(self, y):
        # Qt 在首次切换像素模式、显示底色层时会将视口重新排回原位。
        if self._offset and y == self._origin and round(self._offset) and not isinstance(self._area, QScrollArea):
            QTimer.singleShot(0, self._after_layout)

    def _after_layout(self):
        if self._offset and not sip.isdeleted(self._area):
            self._move(self._offset)

    def cancel(self):
        # 析构时 Qt 可能在销毁滚动区后才把 Hide 发给 viewport。
        if sip.isdeleted(self._area) or sip.isdeleted(self._bar):
            return
        if self._offset and isinstance(self._area, QScrollArea) and self._bar.value() != self._start_value:
            # QScrollArea 已经将子控件移到新值，不能写回旧原点。
            target = self._area.widget()
            self._origin = target.y() if target is not None else 0
        super().cancel()


class WebScrollElasticity(_ScrollMotion):
    """WebView 只报告一次边界和可见矩形，复用最新 Servo 帧平移列表，避免每帧重排网页。"""

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.rect = QRect()
        self.shift = 0
        self._last_phase = Qt.ScrollPhase.NoScrollPhase
        self._precise = True

    def receive(self, payload):
        try:
            bounds = json.loads(payload)
        except ValueError:
            return
        if not bounds:
            self.cancel()
            return
        if (
            not isinstance(bounds, list)
            or len(bounds) != 5
            or not all(isinstance(n, (int, float)) and abs(n) <= 100000 for n in bounds)
        ):
            return
        if not Animations.motion_enabled() or not self.view.isVisible():
            self.view.runJavaScript("window.__drifoxWheelDone?.()")
            return
        left, top, right, bottom, dy = bounds
        if any(abs(x) > 4 for x in bounds[:4]):
            return
        box = self.view.rect()
        self.rect = QRect(
            round(left * box.width()),
            round(top * box.height()),
            round((right - left) * box.width()),
            round((bottom - top) * box.height()),
        ).intersected(box)
        if (
            self.rect.isEmpty()
            or self._last_phase == Qt.ScrollPhase.ScrollEnd
            or (self._last_phase == Qt.ScrollPhase.ScrollMomentum and self._momentum and not self._offset)
        ):
            self._move(0)
            return
        self.pull(self._last_phase, -dy if self._precise else -dy * 3, self._precise, self.rect.height())

    def wheel(self, event, delta):
        """返回仍需交给 Servo 的原始滚轮量，或在本层消费后返回 None。"""
        self._last_phase = event.phase()
        if self._last_phase != Qt.ScrollPhase.ScrollMomentum:
            self._momentum = False
        self._precise = not event.pixelDelta().isNull()
        if self.rect.isEmpty():
            return delta
        if self._last_phase == Qt.ScrollPhase.ScrollEnd:
            self.release()
            return None
        if (
            not self.rect.contains(event.pos())
            or event.modifiers()
            or event.buttons()
            or abs(delta.x()) > abs(delta.y())
        ):
            self.cancel()
            return delta
        dy = self.unwind(delta.y(), self._precise)
        if not dy:
            return None
        if self.rect.isEmpty():
            delta.setY(dy)
            return delta
        self.pull(self._last_phase, dy, self._precise, self.rect.height())
        return None

    def _move(self, offset):
        self._offset = offset
        shift = round(offset)
        if shift != self.shift:
            self.shift = shift
            self.view.update(self.rect)
        if not offset and not self.rect.isEmpty():
            self.rect = QRect()
            self.view.runJavaScript("window.__drifoxWheelDone?.()")

    def paint(self, painter, image, origin):
        # 只画事件脏区内的像素。固定标题、搜索、页脚和滚动条沿用未移动的原帧。
        painter.save()
        painter.setClipRegion(QRegion(self.view.rect()).subtracted(QRegion(self.rect)))
        painter.drawImage(origin, image)
        painter.setClipRect(self.rect.intersected(self.rect.translated(0, self.shift)))
        origin.setY(origin.y() + self.shift)
        painter.drawImage(origin, image)
        painter.restore()
