# -*- coding: utf-8 -*-
"""统一动效工具 —— 全项目动画的**唯一实现入口**

## 为什么需要这一层

改造前全项目 42 处动画各自手写 ``QPropertyAnimation``，重复踩同一批坑：

| 坑 | 表现 | 本模块怎么兜 |
|---|---|---|
| 反向跳变 | 动画进行中再触发 → 先跳到终值再动 | ``retarget()`` 一律从**当前实测值**起步 |
| 新旧打架 | 新建动画但不 stop 旧的 → 两个动画同写一属性，抖动 | ``retarget()`` 复用同一个动画对象 |
| 无障碍缺失 | 42 处仅 6 处检查「减少动态效果」 | 本模块所有入口统一检查 |
| 终态残留 | ``setFixedHeight`` 后只放开 max 不开 min → 永久卡死 | ``HeightAnimator`` 结束成对恢复 min/max |
| 亚像素抖动 | <1px 的变化也走 200ms 动画 | ``retarget()`` 低于阈值直接置终值 |

用法约定：**控件上只存一个动画对象，反复 retarget，不要每次 new。**

## 时长/曲线怎么选

见 ``design_tokens.Animations``。要点：

- 展开/进入 ``ENTER_MS`` + ``EASE_OUT``；收起/退出 ``EXIT_MS`` + ``EASE_IN``
- hover ``HOVER_MS`` + ``EASE_HOVER``（不是 ``EASE_IN_OUT``，两头慢会发钝）
- 箭头/指示器旋转必须与被指示内容的时长**一致**，否则出现
  「箭头转完了内容还在长」的割裂

## 循环动画

``LoopTimer`` 是常驻循环动画（呼吸、扫描、旋转、帧动画）的唯一驱动：
不可见 / 系统减少动效 / 自定义门控为假时**跳过回调**，不白烧 CPU。
"""

from __future__ import annotations

from typing import Callable, Optional

from PyQt5.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPropertyAnimation,
    QSignalBlocker,
    QTimer,
    Qt,
    QVariantAnimation,
    pyqtProperty,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtWidgets import QWidget

from .design_tokens import Animations

__all__ = [
    "Animations",
    "HeightAnimator",
    "HorizontalWheelMotion",
    "HoverMotion",
    "LoopTimer",
    "cross_fade",
    "fade_widget",
    "retarget",
]

# 小于该差值认为「已经到位」，直接置终值不启动动画。
# 目的：避免亚像素变化触发一次完整动画（视觉上是无意义的抖动）。
_EPSILON = 1.0


def retarget(
    anim: QVariantAnimation,
    current: float,
    target: float,
    *,
    duration: Optional[int] = None,
    epsilon: float = _EPSILON,
    curve: Optional[QEasingCurve.Type] = None,
    on_finished: Optional[Callable[[], None]] = None,
) -> bool:
    """把动画重定向到新目标：**从当前实测值起步**，全程只用一个动画对象

    这是全项目动画的统一启动方式。它同时解决三件事：

    1. **续接**：``current`` 由调用方从控件实测（``widget.height()`` /
       ``effect.opacity()`` / ``self._angle``），而不是读动画的内部值 ——
       后者在 stop 后会跳到终值，正是「反向先跳一下」的来源。
    2. **互斥**：复用传入的 ``anim``，先 ``stop()`` 旧的再设新值，不存在
       两个动画同时写同一属性的情况。
    3. **无障碍**：系统「减少动态效果」或差值过小 → 不启动动画，返回
       ``False``，由调用方把属性直接置为终值（保留状态反馈，去掉运动过程）。

    Args:
        anim: 复用的动画对象（构造时已挂 parent）
        current: 当前实际值（务必实测，不要用 ``anim.currentValue()``）
        target: 目标值
        epsilon: 属性最小可见差值（默认按像素；透明度按 1/255）。
        duration: 时长（ms），None → ``Animations.ENTER_MS``
        curve: 缓动曲线，None → ``Animations.EASE_OUT``
        on_finished: 结束回调（重定向前会先断开上一次的回调，避免叠加）

    Returns:
        True = 已启动动画；False = 无需动画，调用方应直接置终值
    """
    d = Animations.ENTER_MS if duration is None else duration
    try:
        # ★ finished 必须无条件先断开：上一次重定向挂的回调（典型是「收起完
        # 成后回收/reparent」）若留着，本次打断后会误触发，把还在用的控件
        # 提前收走。需要长期连接的场景不要走 retarget。
        try:
            anim.finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        anim.stop()
        if not Animations.motion_enabled() or d <= 0 or abs(float(target) - float(current)) < epsilon:
            return False
        if on_finished is not None:
            anim.finished.connect(on_finished)
        # Qt 在 Stopped 状态改 duration/start/end 时，仍会拿残留的
        # currentTime 按新区间 evaluate 一次并 emit 中间值（实测 170ms
        # 跑完再重定向到 220ms：先 0.23、再 0、再 0.77、再 0）。逐帧消费
        # 这个信号的控件会照单全收，展开首帧就成了「跳到 80% 再弹回 0」。
        # 参数设置期屏蔽信号，只放行 start() 之后的真实帧。
        blocker = QSignalBlocker(anim)
        try:
            anim.setDuration(int(d))
            anim.setEasingCurve(QEasingCurve(Animations.EASE_OUT if curve is None else curve))
            anim.setStartValue(float(current))
            anim.setEndValue(float(target))
        finally:
            del blocker
        anim.start()
    except RuntimeError:
        return False  # 宿主已销毁
    return True


class HoverMotion(QVariantAnimation):
    """鼠标快速进出时从当前帧反向，隐藏时停止。"""

    def __init__(self, button):
        super().__init__(button)
        self.progress = 0.0
        self.valueChanged.connect(self._apply)
        button.installEventFilter(self)

    def _apply(self, value):
        self.progress = value
        self.parent().update()

    def set_hovered(self, hovered: bool, *, animate: bool = True):
        target = float(hovered)
        if animate and self.state() == self.Running and self.endValue() == target and Animations.motion_enabled():
            return
        if not self.state() and self.progress == target:
            return
        # 只走过一小段时缩短回程，避免扫过一排按钮时同时留下多层高亮。
        distance = max(1 / 3, abs(target - self.progress))
        duration = round(Animations.HOVER_MS * distance) if animate else 0
        if not retarget(self, self.progress, target, duration=duration, curve=Animations.EASE_HOVER, epsilon=1 / 255):
            self._apply(target)

    def eventFilter(self, button, event):
        kind = event.type()
        if kind in (QEvent.Type.Enter, QEvent.Type.Leave):
            self.set_hovered(kind == QEvent.Type.Enter and button.isEnabled())
        elif kind in (QEvent.Type.Hide, QEvent.Type.EnabledChange):
            self.set_hovered(False, animate=False)
        return False


class HorizontalWheelMotion(QVariantAnimation):
    """单行页签与成员列表共用。整格滚轮短滑动，触控板与细分滚轮直接跟手。"""

    def __init__(self, area):
        super().__init__(area)
        self._area = area
        self._bar = area.horizontalScrollBar()
        self._bar.rangeChanged.connect(self.stop)
        self._bar.sliderPressed.connect(self.stop)
        self._bar.valueChanged.connect(self._check_takeover)
        self.valueChanged.connect(self._advance)

    def _check_takeover(self, value):
        # 键盘定位、拖动或其他代码已滚动，旧动画不能在下一帧把视口拉回去。
        if self.state() and value != round(self.currentValue()):
            self.stop()

    def _advance(self, value):
        self._bar.setValue(round(value))

    def handle_wheel(self, event, step=120):
        bar = self._bar
        if bar.maximum() <= bar.minimum():
            return False
        pixels = event.pixelDelta()
        delta = event.angleDelta() if pixels.isNull() else pixels
        # 斜向滑动常夹带 1px 的反向噪声，取位移更大的轴。
        x, y = delta.x(), delta.y()
        amount = x if abs(x) >= abs(y) else y
        if not amount:
            if event.phase() == Qt.ScrollPhase.ScrollBegin:
                self.stop()
            return False
        move = round(amount * step / 120) if pixels.isNull() else amount
        if not move:
            return False
        event.accept()
        current = bar.value()
        if (
            not pixels.isNull()
            or event.phase() != Qt.ScrollPhase.NoScrollPhase
            or amount % 120
            or not self._area.isVisible()
        ):
            self.stop()
            bar.setValue(current - move)
            return True
        origin = current
        if self.state() and (self.endValue() - current) * move < 0:
            origin = round(self.endValue())
        target = max(bar.minimum(), min(origin - move, bar.maximum()))
        if not retarget(self, current, target, duration=Animations.HOVER_MS, curve=Animations.EASE_OUT):
            bar.setValue(target)
        return True


class _HeightDriver(QObject):
    """高度动画驱动：逐帧 ``setFixedHeight``（不用 maximumHeight）

    ``maximumHeight`` 只是给父布局一个上限，控件实际高度仍由布局施舍；控件
    脱离布局或带最小高度约束的子控件时动画等于没跑（或每帧重排 → 双向收缩）。
    用中间对象驱动 + ``setFixedHeight``，高度完全由动画掌控。
    """

    def __init__(self, widget):
        super().__init__(widget)
        self._w = widget
        self._value = 0

    def _get(self) -> int:
        return self._value

    def _set(self, value) -> None:
        self._value = int(value)
        try:
            self._w.setFixedHeight(self._value)
        except RuntimeError:
            pass  # 控件已销毁

    value = pyqtProperty(int, _get, _set)


class HeightAnimator:
    """高度展开/折叠动画：复用驱动 + 续接 + 终态自动放开约束

    典型用法（展开/收起同一个区域）::

        animator = HeightAnimator(widget)
        if not animator.animate_to(target, on_finished=self._on_done):
            widget.setFixedHeight(target)  # 返回 False 时自行定格
            self._on_done()

    动画期间走 ``setFixedHeight``（min/max 同时收紧）；结束时 **min 与 max
    成对恢复** —— 只放开 max 会让控件永久卡死在动画末值高度。
    """

    #: Qt 的「不限制」上界
    UNLIMITED = 16777215

    def __init__(self, widget):
        self._w = widget
        self._driver = _HeightDriver(widget)
        self._anim = QPropertyAnimation(self._driver, b"value", widget)

    @property
    def running(self) -> bool:
        return self._anim.state() == QPropertyAnimation.Running

    def animate_to(
        self,
        target: int,
        *,
        duration: Optional[int] = None,
        curve: Optional[QEasingCurve.Type] = None,
        on_finished: Optional[Callable[[], None]] = None,
        expanded: bool = True,
    ) -> bool:
        """把高度动画到 ``target``

        Args:
            target: 目标高度（px）
            duration: 时长，None → 展开 ``ENTER_MS`` / 收起 ``EXIT_MS``
            curve: 曲线，None → 展开 ``EASE_OUT`` / 收起 ``EASE_IN``
            on_finished: 结束回调（在 min/max 恢复**之后**调用）
            expanded: 方向（决定默认时长/曲线）

        Returns:
            True = 已在动画中；False = 未启动，调用方需自行 ``setFixedHeight``
        """
        widget = self._w
        try:
            current = widget.height()
        except RuntimeError:
            return False

        if duration is None:
            duration = Animations.ENTER_MS if expanded else Animations.EXIT_MS
        if curve is None:
            curve = Animations.EASE_OUT if expanded else Animations.EASE_IN

        def _finish() -> None:
            self.release()
            if on_finished is not None:
                on_finished()

        if not retarget(self._anim, current, int(target), duration=duration, curve=curve, on_finished=_finish):
            return False
        return True

    def release(self) -> None:
        """放开动画期间收紧的高度约束（min 与 max 必须成对恢复）"""
        try:
            self._w.setMinimumHeight(0)
            self._w.setMaximumHeight(self.UNLIMITED)
        except RuntimeError:
            pass

    def stop(self) -> None:
        """停止动画（**不**自动置终值：续接场景下起点由调用方实测）"""
        try:
            self._anim.stop()
        except RuntimeError:
            pass


class _FadeAnimation(QPropertyAnimation):
    """结束通知由动画本身接收。连续换肤和关页时不让独立的 Python 信号代理跨过控件销毁。"""

    callback: Callable[[], None] | None = None

    @pyqtSlot()
    def complete(self) -> None:
        # 回调可能销毁图形效果，也可能立即反向启动。先释放旧引用，只执行一次。
        callback, self.callback = self.callback, None
        if callback is not None:
            callback()


def fade_widget(
    widget,
    target: float,
    *,
    duration: Optional[int] = None,
    curve: Optional[QEasingCurve.Type] = None,
    on_finished: Optional[Callable[[], None]] = None,
) -> bool:
    """淡入/淡出到 ``target``（0.0–1.0），复用同一个 opacity effect

    结束回调里自行决定是否 ``hide()``：淡出必须等动画跑完再隐藏，否则
    末帧「内容还在就突然消失」。

    Args:
        curve: 缓动曲线，None → ``Animations.EASE_OUT``（retarget 同款默认）。
    Returns:
        True = 已在动画中；False = 未启动，调用方需自行写 opacity
    """
    from PyQt5.QtWidgets import QGraphicsOpacityEffect

    effect = getattr(widget, "_fade_effect", None)
    if effect is not None:
        try:
            effect.opacity()
        except RuntimeError:
            # setGraphicsEffect(None) 已销毁 C++ 对象，Python wrapper 仍挂着
            effect = None
    if effect is None:
        effect = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(effect)
        widget._fade_effect = effect
    # 动画对象独立兜底：调用方可预置 _fade_effect（如先置 opacity=0 再淡入），
    # 此时 _fade_anim 尚未创建（既有契约假设两者同生，实测会 AttributeError）。
    # ★ 目标校验：effect 被摘除重建后，旧 anim 的 target 已是野指针，复用它
    # 会 start 即停摆、finished 永不发射——调用方预置的 opacity=0 就永久留下
    # （浮动卡第二次弹出整卡透明的根因）。绑定对象不符一律重建。
    anim = getattr(widget, "_fade_anim", None)
    if anim is not None:
        try:
            stale = not isinstance(anim, _FadeAnimation) or anim.targetObject() is not effect
        except RuntimeError:
            stale = True
        if stale:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass
            anim = None
    if anim is None:
        anim = _FadeAnimation(effect, b"opacity", widget)
        widget._fade_anim = anim
    current = float(effect.opacity())
    if duration is None:
        duration = Animations.ENTER_MS if target > current else Animations.EXIT_MS

    anim.callback = on_finished
    if not retarget(
        anim, current, float(target), duration=duration, curve=curve, epsilon=1 / 255, on_finished=anim.complete
    ):
        effect.setOpacity(float(target))
        anim.complete()
        return False
    return True


def cross_fade(
    out_widget,
    in_widget,
    *,
    duration: Optional[int] = None,
    on_finished: Optional[Callable[[], None]] = None,
) -> bool:
    """两个互斥区域的交叉淡入淡出（同时反向，避免「一个没了另一个才来」的空窗）

    Returns:
        True = 已启动；False = 未启动（已直切终态）
    """
    d = Animations.NORMAL_MS if duration is None else duration
    if not Animations.motion_enabled():
        out_widget.setVisible(False)
        in_widget.setVisible(True)
        if on_finished is not None:
            on_finished()
        return False
    out_widget.setVisible(True)
    in_widget.setVisible(True)
    in_widget.raise_()
    ok_out = fade_widget(out_widget, 0.0, duration=d)
    ok_in = fade_widget(in_widget, 1.0, duration=d)
    if not (ok_out or ok_in):
        out_widget.setVisible(False)
        if on_finished is not None:
            on_finished()
        return False
    if on_finished is not None:
        QTimer.singleShot(d + 20, on_finished)
    return True


class LoopTimer(QObject):
    """常驻循环动画的统一驱动：不可见 / 减少动效 / 门控为假时跳过回调

    改造前项目里有多个「永不停歇」的循环动画（桌面宠物帧循环、按钮呼吸、
    子代理旋转图标…），窗口最小化、控件隐藏、或系统开启「减少动态效果」时
    仍在跑 → 白烧 CPU，流式输出期间还会跟渲染抢主线程。

    隐藏时停掉底层定时器，显示时只恢复仍请求播放的动画。运行期间逐拍检查
    减少动效和自定义门控，允许偏好或任务状态随时变化。

    用法::

        self._clock = LoopTimer(self, 60, self._on_tick)
        self._clock.start()
    """

    def __init__(
        self,
        parent: QObject,
        interval_ms: int,
        on_tick: Callable[[], None],
        *,
        gate: Optional[Callable[[], bool]] = None,
    ):
        super().__init__(parent)
        self._on_tick = on_tick
        self._gate = gate
        self._host = parent
        self._timer = QTimer(self)
        self._timer.setInterval(max(1, int(interval_ms)))
        self._timer.timeout.connect(self._handle_timeout)
        self._requested = False
        if isinstance(parent, QWidget):
            parent.installEventFilter(self)

    def eventFilter(self, a0, a1):
        if a0 is self._host and self._requested and a1 is not None:
            if a1.type() == QEvent.Type.Hide:
                self._timer.stop()
            elif a1.type() == QEvent.Type.Show and not self.running:
                self._timer.start()
        return False

    @property
    def timer(self) -> QTimer:
        """底层 QTimer（需要在别处 stop/setInterval 时用）"""
        return self._timer

    @property
    def running(self) -> bool:
        """底层定时器是否在跑（与 ``active`` 区分：active 表示**门控也通过**）"""
        return self._timer.isActive()

    @property
    def active(self) -> bool:
        """当前是否满足运行条件（可见 + 未减少动效 + 自定义门控）"""
        if not Animations.motion_enabled():
            return False
        host = self._host
        visible = getattr(host, "isVisible", None)
        if visible is not None and callable(visible):
            try:
                if not visible():
                    return False
            except RuntimeError:
                return False
        if self._gate is not None:
            try:
                if not self._gate():
                    return False
            except RuntimeError:
                return False
        return True

    def start(self, interval_ms: Optional[int] = None) -> None:
        if interval_ms is not None:
            self._timer.setInterval(max(1, int(interval_ms)))
        self._requested = True
        if not isinstance(self._host, QWidget) or self._host.isVisible():
            self._timer.start()

    def stop(self) -> None:
        self._requested = False
        self._timer.stop()

    def _handle_timeout(self) -> None:
        if not self.active:
            return
        try:
            self._on_tick()
        except RuntimeError:
            self._timer.stop()  # 宿主已销毁
