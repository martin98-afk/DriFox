# -*- coding: utf-8 -*-
"""原生滚动区的像素滚动、滚轮步长和可选连续加速。

## 用法

    from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel
    install_fast_wheel(self.scroll_area)   # 幂等，重复调用无副作用

## 边界行为

纵向滚到边界时优先转交同一窗口的外层滚动区。到达最外层才做阻尼回弹。
横向手势和专用控件仍由各自的滚动逻辑裁决。

## 触控板（pixelDelta）

Qt5 的 ``QAbstractSlider::wheelEvent`` 只认 ``angleDelta``，按
``singleStep × wheelScrollLines`` 做「累积到 120 才走一步」的量化，
触控板的连续小 delta 与 ``pixelDelta`` 因此被整段丢掉（离屏实测：
``pixelDelta=-10`` 连发 6 次，滚动条只走 1px；手指滑 60px、内容走 1px）。
本模块对带 ``pixelDelta`` 的事件一律按像素位移 1:1 ``setValue``，
惯性仍由系统 momentum 事件（同样以 wheel 形式到达）驱动，不自造动画。
"""

from __future__ import annotations

import time
from collections import deque
from math import ceil, sqrt

from PyQt5.QtCore import QElapsedTimer, QEvent, QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QMoveEvent
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QHeaderView,
    QListView,
    QPlainTextEdit,
    QScrollArea,
    QTextEdit,
    QTreeView,
)

_DEFAULT_STEP_RATIO = 1.5
_DEFAULT_ACCEL_WINDOW_MS = 500
_DEFAULT_ACCEL_STAMP_CAP = 15
# 普通像素滚动区每格独立叠加，在约 9 格/秒时仍有相邻曲线衔接。
_DEFAULT_SMOOTH_MS = 160
_MIN_FRAME_MS = 8
_WHEEL_NOTCH = 120
_INSTALLED_ATTR = "_drifox_fast_wheel_filter"
# 「滚轮输入到达」回调（由滚动区宿主注册，见 set_wheel_input_hook）。
_INPUT_HOOK_ATTR = "_drifox_wheel_input_hook"
# 滚动活跃窗口：滚轮/触控板消费事件后置位，动画类控件据此在滚动期降级重绘。
# 120ms ≈ 两次手势间的最长空档，滚动一停动画立即恢复（相位由各控件自己保存）。
_SCROLL_ACTIVE_MS = 120.0
_scroll_active_until = 0.0


class ScrollIdleTimer(QObject):
    """从最后一次滚动起算。连续输入只更新时钟，不反复注销、注册系统计时器。"""

    timeout = pyqtSignal()

    def __init__(self, parent: QObject, delay_ms: int):
        super().__init__(parent)
        self._delay_ms = self._wait_ms = delay_ms
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._check)

    def start(self, delay_ms: int | None = None) -> None:
        # 显式短延迟用于续接空闲工作。新滚动仍从最后一次输入起等满默认时长。
        self._elapsed.start()
        self._wait_ms = self._delay_ms if delay_ms is None else delay_ms
        if delay_ms is not None or not self._timer.isActive():
            self._timer.start(self._wait_ms)

    def isActive(self) -> bool:
        return self._timer.isActive()

    def stop(self) -> None:
        self._timer.stop()

    def _check(self) -> None:
        # 期间若有新输入，或 Qt 粗粒度计时提前唤醒，只等剩余时间。
        remaining = self._wait_ms - self._elapsed.elapsed()
        if remaining > 0:
            self._timer.start(remaining)
        else:
            self.timeout.emit()


def mark_scroll_activity(duration_ms: int = 0) -> None:
    """登记一次滚动输入，刷新活跃窗口。"""
    global _scroll_active_until
    _scroll_active_until = time.monotonic() + max(_SCROLL_ACTIVE_MS, duration_ms) / 1000.0


def is_scroll_active() -> bool:
    """是否处于滚动活跃窗口内（供动画类控件跳过装饰性重绘）。"""
    return time.monotonic() < _scroll_active_until


def _switch_to_native_bar(area):
    from .design_tokens import get_unified_scrollbar_style
    from .theme_style import bind_theme_qss

    bar = area.verticalScrollBar()
    bar.setAutoFillBackground(False)
    bind_theme_qss(bar, lambda: get_unified_scrollbar_style(8))


def _can_step(bar, value_delta: int) -> bool:
    """滚动条能否按 value_delta 再走一步（到顶/到底返回 False，保留外层链路）。"""
    if bar is None or bar.maximum() <= bar.minimum():
        return False
    if value_delta > 0 and bar.value() >= bar.maximum():
        return False
    if value_delta < 0 and bar.value() <= bar.minimum():
        return False
    return True


def ensure_wheel_filter(area):
    """普通 Qt 滚动区首次收到滚轮时接入；自定义滚轮、缩放画布和横向页签保留原处理。"""
    flt = getattr(area, _INSTALLED_ATTR, None)
    if flt is not None:
        return flt
    if not isinstance(area, (QScrollArea, QAbstractItemView, QTextEdit, QPlainTextEdit)) or isinstance(
        area, QHeaderView
    ):
        return None
    bar = area.verticalScrollBar()
    if bar is None or bar.maximum() <= bar.minimum() or hasattr(type(area).wheelEvent, "__code__"):
        return None
    at_bottom = bar.value() == bar.maximum()
    install_fast_wheel(area, native_scrollbar=False)
    # 原生列表第一次由逐行切换到逐像素时，最后一行可能只有部分可见。
    if at_bottom and isinstance(area, QAbstractItemView):
        bar.setValue(bar.maximum())
    return getattr(area, _INSTALLED_ATTR, None)


def scroll_wheel_to(area: QAbstractScrollArea, event) -> bool:
    """把 wheel 事件交给 area 已装的接管器；未装则回退 Qt 原生。

    转发点原先直接调 ``area.wheelEvent(event)``，绕过 viewport 上的
    eventFilter → 触控板像素路径与整格放大全部失效。统一收口到这里。

    Returns:
        True = 已消费（调用方应 accept），False = 未消费。
    """
    flt = ensure_wheel_filter(area)
    if isinstance(flt, _FastWheelFilter):
        try:
            return flt.handle_wheel(event)
        except RuntimeError:
            return False
    area.wheelEvent(event)
    return True


def set_anchored_value(area: QAbstractScrollArea, value: int) -> None:
    """补偿阅读位置时同步平移滚轮目标。跳转、拖动等主动定位仍由普通 setValue 接管。"""
    bar = area.verticalScrollBar()
    if bar is None:
        return
    flt = getattr(area, _INSTALLED_ATTR, None)
    if isinstance(flt, _FastWheelFilter) and flt._anim_bar is bar:
        # valueChanged 会同步触发下一次布局，先更新坐标，避免重入时把补偿当成外部接管。
        value = max(bar.minimum(), min(value, bar.maximum()))
        flt._shift_anchor(bar, value)
    bar.setValue(value)


def cancel_wheel_animation(area: QAbstractScrollArea | None) -> None:
    """切会话或跳转时，即使滚动值相同也要清除旧页面的滚轮步长与边缘拉伸。"""
    flt = getattr(area, _INSTALLED_ATTR, None)
    if isinstance(flt, _FastWheelFilter):
        if flt._anim_bar is not None:
            flt._stop_animation()
        if flt._elastic is not None:
            flt._elastic.cancel()


def has_wheel_input_hook(area: QAbstractScrollArea) -> bool:
    """接管器已就绪时，视口和卡片转发的滚轮共用同一个输入回调。"""
    flt = getattr(area, _INSTALLED_ATTR, None)
    return isinstance(flt, _FastWheelFilter) and flt._input_hook is not None


def set_wheel_input_hook(area: QAbstractScrollArea, hook, *, with_event: bool = False) -> None:
    """登记「滚轮输入到达」回调（幂等，与 install_fast_wheel 顺序无关）。

    为什么需要：卡片内滚到边界后，viewer / MessageCard 把 wheel 直接交给
    ``scroll_wheel_to`` → ``handle_wheel``，事件**不经过** viewport 上的
    eventFilter。宿主若只在 eventFilter 里标记「真实滚动输入」，经卡片转发
    的外层滚动会被当成程序滚动（away 永不置位 → 内容更新时视口恒被拽回
    底部）。回调放在接管器上，两条入口（viewport 过滤 / 外部转发）都能覆盖。

    Args:
        area: 已装或待装接管器的滚动区。
        hook: 收到滚轮输入时调用（可为 None 取消登记）。
        with_event: 将原始 QWheelEvent 交给需要区分滚动方向的宿主。
    """
    if area is None:
        return
    try:
        callback = hook if with_event or hook is None else lambda event: hook()
        setattr(area, _INPUT_HOOK_ATTR, callback)
        flt = getattr(area, _INSTALLED_ATTR, None)
    except RuntimeError:
        return  # area 已销毁
    if isinstance(flt, _FastWheelFilter):
        flt._input_hook = callback


class _FastWheelFilter(QObject):
    """viewport 级滚轮过滤器：触控板像素直通 + 连续滚轮加速 + 短过渡帧推进。"""

    def __init__(self, area: QAbstractScrollArea, parent=None):
        super().__init__(parent or area)
        self._area = area
        # 宿主注册的输入回调：install_fast_wheel 可能晚于注册（两处构建分支
        # 装配顺序不同），故安装时也要从 area 上回读一次。
        self._input_hook = getattr(area, _INPUT_HOOK_ATTR, None)
        self._stamps: deque | None = None
        self._step_ratio = _DEFAULT_STEP_RATIO
        self._window_ms = _DEFAULT_ACCEL_WINDOW_MS
        self._stamp_cap = _DEFAULT_ACCEL_STAMP_CAP
        # 默认关：连续滚轮时步长会在 96→180px 间递增，一次到位下这种
        # 「每格不一样远」直接可见，观感就是颜。固定步长反而稳。
        self._accel = False
        self._smooth_ms = 0
        self._immediate_frame = False
        # 短过渡状态：计时器只在动画期间创建并运行，空闲时不占 CPU。
        self._handed_off = False
        self._timer: QTimer | None = None
        self._elapsed = QElapsedTimer()
        self._anim_bar = None
        self._anim_target: int | None = None
        self._elastic = None
        self._line_remainder = 0
        self._steps: deque[tuple[int, float]] = deque()
        self._last_set: int | None = None
        # 在位移上取整，避免绝对坐标向下取整造成正反滚动偏移。
        self._frac = 0.0
        self._frac_vertical = True
        self._frac_fine = False

    def eventFilter(self, a0, a1):  # noqa: N802 - Qt 回调
        # 视口销毁时 Qt 仍可能派发隐藏或移动事件，此时 Python 对象的状态已被回收。
        if "_elastic" not in self.__dict__:
            return False
        if a1 is not None:
            kind = a1.type()
            if kind == QEvent.Type.Wheel:
                return self.handle_wheel(a1)
            if self._elastic is not None:
                if kind in (QEvent.Type.Hide, QEvent.Type.Resize):
                    self._elastic.cancel()
                elif kind == QEvent.Type.Move and isinstance(a1, QMoveEvent):
                    self._elastic.viewport_moved(a1.pos().y())
            if kind == QEvent.Type.Hide:
                self._frac = self._line_remainder = 0
                self._handed_off = False
                if self._anim_bar is not None:
                    self._stop_animation()
        return False

    def _wheel_axis(self, delta):
        """斜滑按主轴，单轴容器只用能滚动的分量。到边界仍交给外层。"""
        dx, dy = delta.x(), delta.y()
        if dx and abs(dx) > abs(dy):
            horizontal = self._area.horizontalScrollBar()
            if not dy or (horizontal is not None and horizontal.maximum() > horizontal.minimum()):
                return horizontal, dx, False
        vertical = self._area.verticalScrollBar()
        if dx and (vertical is None or vertical.maximum() == vertical.minimum()):
            return self._area.horizontalScrollBar(), dx, False
        return vertical, dy, True

    def _scroll_parents(self):
        parent = self._area
        while not parent.isWindow():
            parent = parent.parentWidget()
            if parent is None:
                break
            if isinstance(parent, QAbstractScrollArea):
                yield parent

    def _edge_wheel(self, event, bar, delta, precise):
        area = self._area
        if not isinstance(area, QAbstractScrollArea) or not area.isVisible() or bar.isSliderDown():
            return False
        # 嵌套编辑器和长提问到头时先找外层，弹窗不可穿透到背后的主窗口。
        for parent in self._scroll_parents():
            if parent.verticalScrollBar().maximum() > 0 or parent.__dict__.get("_stretch_short_chat"):
                self._handed_off = scroll_wheel_to(parent, event)
                return self._handed_off

        if not delta:
            # ScrollEnd 常是零位移。若气泡已转交外层，松手也要传给同一层。
            return self._elastic is not None and self._elastic.handle(event, delta, precise)
        if bar.maximum() <= bar.minimum() and not (delta < 0 and area.__dict__.get("_stretch_short_chat")):
            return False
        if event.buttons() or event.modifiers():
            return False
        from .motion import Animations

        if not Animations.motion_enabled():
            return False
        if self._elastic is None:
            from .scroll_elasticity import ScrollElasticity

            self._elastic = ScrollElasticity(area)
        return self._elastic.handle(event, delta, precise)

    def handle_wheel(self, event) -> bool:
        """消费一个 wheel 事件；True = 已滚动并 accept，False = 放行。

        从 viewport 的 eventFilter 与外部转发点（卡内 viewer 到边界后转外层、
        滚轮守卫）共用：直接调 ``area.wheelEvent()`` 会绕过 eventFilter，
        触控板像素路径就失效了。
        """
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            return False
        # 任何到达接管器的 wheel 都是真实用户输入（无论下面是否消费成功）。
        # 必须在 setValue 之前调用：宿主靠这个时间窗判定随后的 valueChanged
        # 是用户意图（away 置位）而非程序滚动。
        hook = self._input_hook
        if hook is not None:
            try:
                hook(event)
            except Exception:  # noqa: BLE001 - 通知失败不得影响滚动本身
                pass
        if event.phase() == Qt.ScrollPhase.ScrollBegin:
            # 新手势的首包可以没有位移。立即交还控制权，不让旧滚轮抢跑一帧。
            self._stop_animation()
            self._frac = self._line_remainder = 0
        pixel = event.pixelDelta()
        precise = not pixel.isNull()
        try:
            bar, delta, vertical = self._wheel_axis(pixel if precise else event.angleDelta())
        except RuntimeError:
            return False  # area 已销毁

        if bar is not None and bar.isSliderDown():
            self._stop_animation()
            return False

        if vertical and bar is not None:
            if self._handed_off and delta and _can_step(bar, -delta):
                # 内层反向接回输入，停止上次转交的外层余程，不能同时滚两层。
                self._handed_off = False
                for parent in self._scroll_parents():
                    owner = getattr(parent, _INSTALLED_ATTR, None)
                    if isinstance(owner, _FastWheelFilter):
                        cancel_wheel_animation(parent)
                        if not owner._handed_off:
                            break
            if self._elastic is not None and delta:
                delta = self._elastic.unwind(delta, precise)
                if not delta:
                    event.accept()
                    return True
            ending = not delta and event.phase() == Qt.ScrollPhase.ScrollEnd
            if ending or (delta and not _can_step(bar, -delta)):
                if delta and self._anim_bar is not None:
                    self._stop_animation()
                self._frac = self._line_remainder = 0
                if self._edge_wheel(event, bar, delta, precise):
                    event.accept()
                    return True
                return False

        # 触控板/高精度指针：pixelDelta 1:1 跟手（正 delta = 内容下移 = value 减）
        if precise:
            self._frac = 0.0
            if self._anim_bar is not None:
                self._stop_animation()
            move = -delta
            if move and bar is not None and _can_step(bar, move):
                mark_scroll_activity()
                if vertical and isinstance(self._area, QPlainTextEdit):
                    # QPlainTextEdit 的滚动值按可见行计数，直接写入像素会放大十几倍。
                    if self._line_remainder * move < 0:
                        self._line_remainder = 0
                    self._line_remainder += move
                    height = max(1, self._area.fontMetrics().lineSpacing())
                    move = int(self._line_remainder / height)
                    self._line_remainder -= move * height
                bar.setValue(bar.value() + move)
                event.accept()
                return True
            return False

        if not delta:
            return False
        self._line_remainder = 0

        fine = abs(delta) % _WHEEL_NOTCH != 0 or event.phase() == Qt.ScrollPhase.ScrollMomentum
        if fine != self._frac_fine or self._frac_vertical != vertical:
            self._frac = 0.0
            self._frac_fine = fine
            self._frac_vertical = vertical
        if (fine or not vertical) and self._anim_bar is not None:
            self._stop_animation()
        if bar is None or not _can_step(bar, -delta):
            self._frac = 0.0
            if self._anim_bar is not None:
                self._stop_animation()
            return False

        accel_ratio = 0.0
        if not fine and self._accel:
            if self._stamps is None:
                self._stamps = deque(maxlen=self._stamp_cap)
            now = time.monotonic() * 1000.0
            self._stamps.append(now)
            while self._stamps and now - self._stamps[0] > self._window_ms:
                self._stamps.popleft()
            accel_ratio = len(self._stamps) / self._stamp_cap

        lines = QApplication.wheelScrollLines()
        if lines <= 0:  # -1 = 系统未设，取 Windows 默认 3 行
            lines = 3
        step = max(1, bar.singleStep()) * lines
        # 细分滚轮按原始比例即时移动，整格才应用倍率和可选动画。
        scale = 1.0 if fine else self._step_ratio * (1.0 + accel_ratio)
        move = -self._accumulate_angle(delta, step * scale)
        if move:
            if fine or not vertical or self._smooth_ms <= 0:
                mark_scroll_activity()
                bar.setValue(bar.value() + move)
            else:
                self._scroll_by(bar, move)
        event.accept()  # 残差不足 1px 的输入也由本区接管
        return True

    def _accumulate_angle(self, delta: int, step_px: float) -> int:
        """把 angleDelta 折算成整数像素并保留小数残差。

        方向翻转时清零残差，避免正反滚互相抵消（会让手感变「黏」）。
        """
        if delta and (delta > 0) != (self._frac > 0):
            self._frac = 0.0
        self._frac += delta * step_px / _WHEEL_NOTCH
        whole = int(self._frac)
        if whole:
            self._frac -= whole
        return whole

    def _ensure_timer(self) -> QTimer:
        """按需创建短过渡计时器。"""
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.timeout.connect(self._tick)
        return self._timer

    # ── 短过渡推进 ──────────────────────────────────────

    def _scroll_by(self, bar, move: int) -> None:
        """从当前帧续滚，仅在同轴、同向、未被外部接管时累加剩余距离。"""
        from .motion import Animations

        cur = bar.value()
        if not Animations.motion_enabled():
            mark_scroll_activity()
            self._stop_animation()
            bar.setValue(cur + move)
            return
        mark_scroll_activity(self._smooth_ms)
        target = self._anim_target
        restart = bar is not self._anim_bar or cur != self._last_set or target is None or (target - cur) * move <= 0
        if restart:
            self._steps.clear()
            self._elapsed.start()
            target = cur
        self._anim_bar = bar
        self._last_set = cur
        self._anim_target = max(bar.minimum(), min(bar.maximum(), target + move))
        distance = self._anim_target - target
        timer = self._ensure_timer()
        if not timer.isActive():
            # 每段滚动开始时读取当前屏幕，跨屏后重新适配。限制高刷屏的重绘频率。
            screen = self._area.screen()
            hz = screen.refreshRate() if screen is not None else 60
            timer.start(max(_MIN_FRAME_MS, min(16, round(1000 / max(60, hz)))))
        if not distance:
            return
        now = self._elapsed.elapsed()
        start = now
        if self._immediate_frame and restart:
            # 在同一条曲线上预采样一帧，小步长也至少显示 1px。下一帧沿原速度
            # 前进；后续同向输入从零速度叠加，既不重置计时，也不再扣掉首帧。
            lead = max(timer.interval(), ceil(0.52 * self._smooth_ms / sqrt(abs(distance))))
            start -= min(lead, self._smooth_ms)
        elif self._immediate_frame and now == 0 and self._steps:
            # 同一时刻的多个整格等价于合并后的一个大步。
            start = self._steps[-1][0]
        if self._steps and self._steps[-1][0] == start:
            distance += self._steps.pop()[1]
        self._steps.append((start, distance))
        if self._immediate_frame and (restart or now == 0):
            self._tick()

    def _shift_anchor(self, bar, value: int) -> None:
        target = self._anim_target
        current = bar.value()
        if target is None or current != self._last_set or bar.isSliderDown():
            self._stop_animation()
            return
        remaining = target - current
        adjusted = max(bar.minimum(), min(value + remaining, bar.maximum()))
        if adjusted == value:
            self._stop_animation()
            return
        if adjusted != value + remaining:
            # 靠近边界时同步压缩每格的余量，保留各自的起始时间，下一拍不会反向跳动。
            ratio = (adjusted - value) / remaining
            self._steps = deque((start, distance * ratio) for start, distance in self._steps)
        self._last_set = value
        self._anim_target = adjusted

    def _tick(self) -> None:
        from .motion import Animations

        bar = self._anim_bar
        target = self._anim_target
        if bar is None or target is None:
            self._stop_animation()
            return
        try:
            cur = bar.value()
        except RuntimeError:
            self._stop_animation()
            return
        if cur != self._last_set or bar.isSliderDown():
            self._stop_animation()
            return
        # 每格独立缓入缓出，后续输入不重置前一格的进度。用总目标减去
        # 所有未走完的距离，只取整一次，密集输入或掉帧也能准确落点。
        now = self._elapsed.elapsed()
        duration = self._smooth_ms
        while self._steps and now - self._steps[0][0] >= duration:
            self._steps.popleft()
        if not self._steps or not Animations.motion_enabled():
            self._stop_animation()
            if cur != target:
                bar.setValue(target)
            return
        remaining = 0.0
        for start, distance in self._steps:
            t = (now - start) / duration
            remaining += distance * (1 - t) ** 2 * (1 + 2 * t)
        v = round(target - remaining)
        if v != cur:
            self._last_set = v
            bar.setValue(v)

    def _stop_animation(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._steps.clear()
        self._anim_bar = None
        self._anim_target = None
        self._last_set = None


def install_fast_wheel(
    area: QAbstractScrollArea,
    *,
    step_ratio: float = _DEFAULT_STEP_RATIO,
    accel_window_ms: int = _DEFAULT_ACCEL_WINDOW_MS,
    accel_stamp_cap: int = _DEFAULT_ACCEL_STAMP_CAP,
    native_scrollbar: bool = True,
    smooth_ms: int | None = None,
    immediate_frame: bool | None = None,
    accel: bool = False,
) -> bool:
    """为原生滚动区安装滚轮处理器（幂等）。

    Args:
        area: 任意 QAbstractScrollArea。
        step_ratio: 单格距离放大系数。
        accel_window_ms: 连续滚轮统计窗口。
        accel_stamp_cap: 达到加速上限的滚轮事件数。
        native_scrollbar: 为原生滚动条绑定主题样式。
        smooth_ms: 纵向整格过渡时长。默认只为普通滚动区、列表和树启用，0 表示立即定位。
        immediate_frame: 同步推进首帧，自动模式默认启用。显式指定时长时沿用原默认值 False。
        accel: 连续滚轮加速（窗口内越密越远）。一次到位下会造成每格
            距离不一致，默认关。

    Returns:
        True = 本次完成安装；False = 已装过或对象不合法。
    """
    if area is None:
        return False
    if getattr(area, _INSTALLED_ATTR, None) is not None:
        return False

    if isinstance(area, QAbstractItemView):
        area.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    if native_scrollbar:
        try:
            _switch_to_native_bar(area)
        except Exception:  # noqa: BLE001 - 换条失败也不能让滚动不可用
            pass
    # ③ 装接管器（viewport hook：事件先到 viewport）
    target = area.viewport() if hasattr(area, "viewport") else area
    if target is None:
        return False
    flt = _FastWheelFilter(area)
    flt._step_ratio = step_ratio
    flt._window_ms = accel_window_ms
    flt._stamp_cap = accel_stamp_cap
    automatic = smooth_ms is None
    if smooth_ms is None:
        # 表格、编辑器、画布、自定义滚轮组件保留即时处理。QPlainTextEdit 按行计数。
        ordinary = isinstance(area, (QScrollArea, QListView, QTreeView)) and not hasattr(
            type(area).wheelEvent, "__code__"
        )
        smooth_ms = _DEFAULT_SMOOTH_MS if ordinary else 0
    flt._smooth_ms = 0 if isinstance(area, QPlainTextEdit) else smooth_ms
    flt._immediate_frame = automatic if immediate_frame is None else immediate_frame
    if flt._smooth_ms > 0:
        area.verticalScrollBar().sliderPressed.connect(flt._stop_animation)
    flt._accel = accel
    target.installEventFilter(flt)
    setattr(area, _INSTALLED_ATTR, flt)  # 挂住引用，防 GC 后过滤器失效
    return True
