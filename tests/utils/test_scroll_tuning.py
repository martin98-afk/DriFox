# -*- coding: utf-8 -*-
"""触控板滚动接管单测（scroll_tuning）。

回归的核心事实（离屏实测，旧实现）：
  `QAbstractSlider::wheelEvent` 只认 angleDelta，按 singleStep×行数 做
  「累积到 120 才走一步」的量化；macOS 触控板的 pixelDelta 被整段丢掉。
  实测 pixelDelta=-10 连发 6 次，滚动条只走 1px（应走 60px）。

覆盖：
- pixelDelta 1:1 跟手，不再量化
- 无 pixelDelta 的细分 angleDelta 按比例折算（保留小数残差）
- 整格鼠标滚轮保持既有距离（step × lines × step_ratio）
- 到顶/到底放行，不吞外层链路
- scroll_wheel_to 走已装接管器（转发点不再绕过 viewport 过滤器）
- 滚动活跃窗口（供动画控件降级重绘）

★ 用假 area / 假 bar，不构造任何 QWidget：向未显示的 QScrollArea 投递 wheel
  并驱动 scrollContentsBy，会在 macOS 离屏环境留下状态，导致后续用例在 qfw
  SVG 图标绘制处段错误（已实测复现）。真实事件派发链路由探针与真机覆盖。
"""

import pytest
from PyQt5.QtCore import QObject, QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.utils import scroll_tuning


class _FakeBar:
    """只实现接管器读写的滚动条接口。"""

    def __init__(self, value: int = 2500, maximum: int = 5000) -> None:
        self._value = value
        self._maximum = maximum

    def value(self) -> int:
        return self._value

    def setValue(self, value: int) -> None:  # noqa: N802 - Qt 命名
        self._value = max(0, min(self._maximum, int(value)))

    def isSliderDown(self) -> bool:
        return False

    def maximum(self) -> int:
        return self._maximum

    def minimum(self) -> int:
        return 0

    def singleStep(self) -> int:  # noqa: N802 - Qt 命名
        return 1


class _FakeArea:
    """只实现接管器需要的 area 接口。"""

    def __init__(self, vbar: _FakeBar | None = None) -> None:
        self.vbar = vbar or _FakeBar()
        self.hbar = _FakeBar(0, 0)
        self.wheel_event_calls = 0

    def screen(self):
        return None

    def verticalScrollBar(self):  # noqa: N802 - Qt 命名
        return self.vbar

    def horizontalScrollBar(self):  # noqa: N802 - Qt 命名
        return self.hbar

    def wheelEvent(self, _event):  # noqa: N802 - Qt 命名
        self.wheel_event_calls += 1


@pytest.fixture
def flt(qapp):
    """一个挂在真实 QObject 上的接管器（parent 用于 QObject 生命周期）。

    teardown 必须显式 sip.delete：留着 QObject/QTimer 交给 GC，会让后续用例
    在 qfw 的 SVG 图标绘制处段错误（macOS 离屏，已实测稳定复现）。
    """
    from PyQt5 import sip

    holder = QObject()
    filt = scroll_tuning._FastWheelFilter(_FakeArea(), parent=holder)
    yield filt
    if filt._timer is not None:
        filt._timer.stop()
    sip.delete(filt)
    sip.delete(holder)
    qapp.processEvents()


def _wheel(*, angle: int = 0, pixel: int = 0) -> QWheelEvent:
    pos = QPointF(0, 0)
    return QWheelEvent(
        pos,
        pos,
        QPoint(0, pixel),
        QPoint(0, angle),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )


def test_pixel_delta_is_one_to_one(flt):
    """触控板：每个事件的像素位移精确落到滚动条上。"""
    bar = flt._area.vbar
    before = bar.value()

    assert flt.handle_wheel(_wheel(pixel=-10)) is True
    assert bar.value() == before + 10

    assert flt.handle_wheel(_wheel(pixel=-7)) is True
    assert bar.value() == before + 17


def test_trackpad_burst_is_not_quantized(flt):
    """旧实现 6 个细分事件只走 1px；现应走满 60px。"""
    bar = flt._area.vbar
    before = bar.value()

    for _ in range(6):
        assert flt.handle_wheel(_wheel(angle=-15, pixel=-10)) is True

    assert bar.value() - before == 60


def test_fine_angle_without_pixel_is_proportional(flt, monkeypatch):
    """无 pixelDelta 的细分滚轮：按 120 → step×lines(3) 折算，残差不丢。

    关键不是总位移（120 单位最终都是 3px），而是**中途就跟手**：
    旧路径 3 个事件（45 单位）位移为 0，新路径已走 1px。
    """
    monkeypatch.setattr(QApplication, "wheelScrollLines", staticmethod(lambda: 3))
    bar = flt._area.vbar
    before = bar.value()

    for _ in range(3):
        assert flt.handle_wheel(_wheel(angle=-15)) is True
    assert bar.value() - before == 1

    for _ in range(5):
        assert flt.handle_wheel(_wheel(angle=-15)) is True
    assert bar.value() - before == 3


def test_mouse_notch_keeps_existing_distance(flt, monkeypatch):
    """整格鼠标滚轮：距离仍为 step × lines × 1.5。"""
    monkeypatch.setattr(QApplication, "wheelScrollLines", staticmethod(lambda: 3))
    bar = flt._area.vbar
    before = bar.value()

    assert flt.handle_wheel(_wheel(angle=-120)) is True

    assert bar.value() - before == int(1 * 3 * 1.5)


def test_boundary_releases_event(flt):
    """到底/到顶时不 accept，保留外层容器的滚轮链路。"""
    bar = flt._area.vbar

    bar.setValue(bar.maximum())
    ev = _wheel(pixel=-10)
    ev.ignore()  # wheel 事件默认 accepted，放行语义看返回值与 accept 标志是否被改
    assert flt.handle_wheel(ev) is False
    assert bar.value() == bar.maximum()
    assert not ev.isAccepted()

    bar.setValue(bar.minimum())
    ev = _wheel(pixel=10)
    ev.ignore()
    assert flt.handle_wheel(ev) is False
    assert bar.value() == bar.minimum()
    assert not ev.isAccepted()


def test_scroll_wheel_to_uses_installed_filter(flt):
    """转发点走统一入口：装了接管器就走像素直通，不再绕过过滤器。"""
    area = flt._area
    setattr(area, scroll_tuning._INSTALLED_ATTR, flt)
    before = area.vbar.value()

    assert scroll_tuning.scroll_wheel_to(area, _wheel(pixel=-12)) is True
    assert area.vbar.value() == before + 12
    assert area.wheel_event_calls == 0


def test_scroll_wheel_to_falls_back_to_native():
    """未装接管器：回退调用 area.wheelEvent（保持旧语义）。"""
    area = _FakeArea()
    assert scroll_tuning.scroll_wheel_to(area, _wheel(pixel=-12)) is True
    assert area.wheel_event_calls == 1


def test_forwarded_wheel_notifies_input_hook(flt):
    """转发滚轮必须通知宿主「这是真实用户输入」。

    卡片内滚到边界后，viewer / MessageCard 把 wheel 直接交给
    ``scroll_wheel_to`` → ``handle_wheel``，事件**不经过** viewport 上的
    eventFilter。宿主（聊天区）若只靠 eventFilter 标记「真实滚动输入」，
    经卡片转发的外层滚动会被当成程序滚动 → away 永不置位 → 内容更新时
    视口恒被拽回底部（用户报障）。
    """
    area = flt._area
    setattr(area, scroll_tuning._INSTALLED_ATTR, flt)
    calls: list[int] = []
    scroll_tuning.set_wheel_input_hook(area, lambda: calls.append(1))
    assert scroll_tuning.scroll_wheel_to(area, _wheel(pixel=-12)) is True
    assert calls == [1]


def test_wheel_input_hook_survives_install_order(qapp):
    """钩子先注册、接管器后安装 → 仍生效（两处构建分支装配顺序不同）。"""
    from PyQt5 import sip

    area = _FakeArea()
    calls: list[int] = []
    scroll_tuning.set_wheel_input_hook(area, lambda: calls.append(1))
    holder = QObject()
    filt = scroll_tuning._FastWheelFilter(area, parent=holder)
    try:
        assert filt.handle_wheel(_wheel(pixel=-12)) is True
        assert calls == [1]
    finally:
        if filt._timer is not None:
            filt._timer.stop()
        sip.delete(filt)
        sip.delete(holder)
        qapp.processEvents()


def test_scroll_activity_window(qapp, monkeypatch):
    """滚动活跃标记：窗口内 True，超窗 False。"""

    class _FakeTime:
        now = 1000.0

        @classmethod
        def monotonic(cls) -> float:
            return cls.now

    monkeypatch.setattr(scroll_tuning, "time", _FakeTime)
    monkeypatch.setattr(scroll_tuning, "_scroll_active_until", 0.0)

    assert scroll_tuning.is_scroll_active() is False
    scroll_tuning.mark_scroll_activity()
    assert scroll_tuning.is_scroll_active() is True
    _FakeTime.now += (scroll_tuning._SCROLL_ACTIVE_MS / 1000.0) + 0.01
    assert scroll_tuning.is_scroll_active() is False


def test_fine_angle_can_continue_in_outer_scroll_area(flt):
    bar = flt._area.vbar
    bar.setValue(bar.maximum())
    ev = _wheel(angle=-15)
    ev.ignore()
    assert not flt.handle_wheel(ev)
    assert not ev.isAccepted()


def test_default_wheel_needs_no_acceleration_history(flt):
    assert flt.handle_wheel(_wheel(angle=-120))
    assert flt._stamps is None
    flt._accel = True
    flt._stamp_cap = 3
    for _ in range(5):
        assert flt.handle_wheel(_wheel(angle=-120))
    assert len(flt._stamps) == 3


def test_notch_round_trip_has_no_drift(flt, monkeypatch):
    monkeypatch.setattr(QApplication, "wheelScrollLines", staticmethod(lambda: 3))
    bar = flt._area.vbar
    origin = bar.value()
    for _ in range(20):
        assert flt.handle_wheel(_wheel(angle=-120))
        assert flt.handle_wheel(_wheel(angle=120))
    assert bar.value() == origin
    assert flt._timer is None
    for _ in range(2):
        assert flt.handle_wheel(_wheel(angle=-120))
    assert bar.value() == origin + 9


class _FrameClock:
    ms = 0

    def start(self):
        self.ms = 0

    def elapsed(self):
        return self.ms


@pytest.fixture
def smooth(flt, monkeypatch):
    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(QApplication, "wheelScrollLines", staticmethod(lambda: 3))
    flt._elapsed = _FrameClock()
    flt._smooth_ms = 100
    flt._step_ratio = 20
    return flt


def _advance(flt, ms):
    flt._elapsed.ms = ms
    flt._tick()
    return flt._area.vbar.value()


def test_notch_retarget_starts_at_visible_position(smooth):
    assert smooth.handle_wheel(_wheel(angle=-120))
    first = _advance(smooth, 40)
    assert smooth.handle_wheel(_wheel(angle=-120))
    assert _advance(smooth, 40) == first
    assert _advance(smooth, 50) == 2532  # 第一格走完一半，第二格刚起步
    assert _advance(smooth, 100) == 2599
    assert _advance(smooth, 140) == 2620


def test_chat_notches_keep_moving_between_inputs(smooth):
    from plugins.qt_frontend.widgets.modules.chat_area_module import _CHAT_WHEEL_MS

    smooth._smooth_ms = _CHAT_WHEEL_MS
    positions = []
    for ms in range(0, 301, 16):
        smooth._elapsed.ms = ms
        if ms % 112 == 0:
            assert smooth.handle_wheel(_wheel(angle=-120))
        positions.append(_advance(smooth, ms))
    steps = [b - a for a, b in zip(positions, positions[1:])]
    assert min(steps) > 0
    # 从第二格开始检查衔接处的速度，防止仅移动 1 px 也通过连续性检查。
    assert min(steps[7:]) >= 0.7 * max(steps)
    assert _advance(smooth, 224 + _CHAT_WHEEL_MS) == 2680


def test_new_scroll_uses_current_screen_refresh_rate(smooth, monkeypatch):
    class Screen:
        def refreshRate(self):
            return 144

    assert smooth.handle_wheel(_wheel(angle=-120))
    normal = smooth._timer.interval()
    _advance(smooth, 100)
    monkeypatch.setattr(smooth._area, "screen", Screen)
    assert smooth.handle_wheel(_wheel(angle=-120))
    assert 8 <= smooth._timer.interval() < normal


def test_burst_before_first_frame_keeps_moving(smooth):
    positions = []
    for ms in range(0, 80, 8):
        smooth._elapsed.ms = ms
        assert smooth.handle_wheel(_wheel(angle=-120))
        if ms % 16 == 0:
            positions.append(_advance(smooth, ms))
    assert all(b > a for a, b in zip(positions, positions[1:]))
    assert _advance(smooth, 172) == 3100
    assert not smooth._timer.isActive()


@pytest.mark.parametrize(("angle", "anchor", "edge"), [(120, 10, 0), (-120, 4990, 5000)])
def test_anchor_shift_clips_outstanding_wheel_without_reversing(smooth, angle, anchor, edge):
    area = smooth._area
    area._drifox_fast_wheel_filter = smooth
    assert smooth.handle_wheel(_wheel(angle=angle))
    _advance(smooth, 20)
    assert smooth.handle_wheel(_wheel(angle=angle))
    _advance(smooth, 40)
    scroll_tuning.set_anchored_value(area, anchor)
    positions = [area.vbar.value(), *(_advance(smooth, ms) for ms in range(40, 121, 10))]
    assert positions[0] == anchor and positions[-1] == edge
    assert positions == sorted(positions, reverse=angle > 0)
    assert not smooth._timer.isActive()


def test_manual_position_before_layout_preempts_wheel(smooth):
    area = smooth._area
    area._drifox_fast_wheel_filter = smooth
    assert smooth.handle_wheel(_wheel(angle=120))
    _advance(smooth, 20)
    area.vbar.setValue(1900)
    scroll_tuning.set_anchored_value(area, 1960)
    assert _advance(smooth, 100) == 1960
    assert not smooth._timer.isActive()


def test_reversal_at_edge_cancels_pending_step(smooth):
    smooth._area.vbar.setValue(0)
    assert smooth.handle_wheel(_wheel(angle=-120))
    assert not smooth.handle_wheel(_wheel(angle=120))
    assert _advance(smooth, 100) == 0


def test_reversal_discards_outstanding_distance(smooth):
    assert smooth.handle_wheel(_wheel(angle=-240))
    first = _advance(smooth, 10)
    assert smooth.handle_wheel(_wheel(angle=120))
    assert _advance(smooth, 20) < first
    assert _advance(smooth, 100) == first - 60


@pytest.mark.parametrize("source", ["pixel", "fine", "drag", "boundary"])
def test_direct_input_preempts_transition(smooth, source):
    bar = smooth._area.vbar
    assert smooth.handle_wheel(_wheel(angle=-120))
    _advance(smooth, 10)
    if source == "pixel":
        assert smooth.handle_wheel(_wheel(pixel=7))
    elif source == "fine":
        assert smooth.handle_wheel(_wheel(angle=10))
    elif source == "drag":
        bar.setValue(129)
    else:
        bar.setValue(0)
        assert not smooth.handle_wheel(_wheel(angle=120))
    current = bar.value()
    assert _advance(smooth, 100) == current
    assert not smooth._timer.isActive()


def test_reduced_motion_skips_wheel_timer(smooth, monkeypatch):
    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    assert smooth.handle_wheel(_wheel(angle=-120))
    assert smooth._area.vbar.value() == 2560
    assert smooth._timer is None


@pytest.mark.parametrize("precise", [True, False])
def test_diagonal_input_uses_main_scroll_axis(flt, precise, monkeypatch):
    monkeypatch.setattr(QApplication, "wheelScrollLines", staticmethod(lambda: 3))
    area = flt._area
    area.hbar = _FakeBar()

    def move(x, y):
        vector = QPoint(x, y)
        event = QWheelEvent(
            QPointF(),
            QPointF(),
            vector if precise else QPoint(),
            QPoint() if precise else vector,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        return flt.handle_wheel(event)

    distance = 120 if precise else 4
    assert move(-120, 1)
    assert (area.hbar.value(), area.vbar.value()) == (2500 + distance, 2500)
    assert move(-1, 120)
    assert (area.hbar.value(), area.vbar.value()) == (2500 + distance, 2500 - distance)
    area.hbar.setValue(0)
    assert not move(120, -1)  # 横向到头不能把微小的垂直分量传给本区
    assert area.vbar.value() == 2500 - distance
    area.vbar = _FakeBar(0, 0)
    assert move(-80, 120) and area.hbar.value() > 0


def test_hidden_viewport_stops_pending_scroll(smooth):
    from PyQt5.QtCore import QEvent

    assert smooth.handle_wheel(_wheel(angle=-120))
    before = _advance(smooth, 25)
    smooth.eventFilter(None, QEvent(QEvent.Type.Hide))
    assert not smooth._timer.isActive()
    assert _advance(smooth, 100) == before


def test_scroll_idle_extends_without_restarting_native_timer(qapp, monkeypatch):
    from unittest.mock import Mock

    timer = scroll_tuning.ScrollIdleTimer(qapp, 500)
    armed = Mock(wraps=timer._timer.start)
    monkeypatch.setattr(timer._timer, "start", armed)
    fired = Mock()
    timer.timeout.connect(fired)
    for _ in range(120):
        timer.start()
    armed.assert_called_once_with(500)
    assert timer.isActive()

    # 模拟第一拍到期时距离最后一次滚动仅 80ms。只补剩余时间，不能提前回收。
    monkeypatch.setattr(timer._elapsed, "elapsed", lambda: 80)
    timer._timer.stop()
    timer._timer.timeout.emit()
    armed.assert_called_with(420)
    assert timer.isActive() and not fired.called
    timer.stop()
    assert not timer.isActive()
    timer.start()
    armed.assert_called_with(500)
    timer.stop()
    timer.deleteLater()


def test_scroll_idle_fires_once_and_can_restart_from_callback(qapp, qtbot):
    timer = scroll_tuning.ScrollIdleTimer(qapp, 20)
    fired = []

    def on_idle():
        fired.append(timer.isActive())
        if len(fired) == 1:
            timer.start()

    timer.timeout.connect(on_idle)
    timer.start()
    qtbot.waitUntil(lambda: len(fired) >= 2, timeout=1500)
    assert fired == [False, False] and not timer.isActive()
    timer.start()
    timer.stop()
    qtbot.wait(50)
    assert len(fired) == 2
    timer.deleteLater()


def test_late_viewport_event_after_python_state_cleared(flt):
    from PyQt5.QtCore import QEvent

    state = flt.__dict__.copy()
    try:
        # Qt 销毁视口时可能继续投递事件，Python 循环引用已先被清理。
        flt.__dict__.clear()
        for event in (QEvent(QEvent.Hide), QEvent(QEvent.Resize), _wheel(pixel=12)):
            assert flt.eventFilter(None, event) is False
    finally:
        flt.__dict__.update(state)
