# -*- coding: utf-8 -*-
"""统一动效层（plugins/qt_frontend/utils/motion.py + Animations token）回归测试

覆盖三类守卫：

1. **行为**：``retarget`` 从当前实测值续接（连点/反向不跳变）、亚像素不启动、
   ``HeightAnimator`` 终态成对恢复 min/max、``LoopTimer`` 门控拦截。
2. **静态**：改造过的文件不得退回硬编码魔法时长 / 缺少无障碍检查。
3. **规范**：``Animations`` 方向语义 token 存在且关系正确。

行为用例依赖系统「减少动态效果」为**关闭**状态；开启时自动 skip（那些路径
的语义是"直接落终值"，由静态用例保证其存在）。
"""

import pytest

from plugins.qt_frontend.utils.design_tokens import Animations

pytestmark = pytest.mark.usefixtures("qapp")

_MOTION_ON = pytest.mark.skipif(
    not Animations.motion_enabled(),
    reason="系统已开启「减少动态效果」，动画类断言不适用",
)


# ── 规范：token 关系 ──────────────────────────────────────────────


def test_animations_directional_tokens_ordered():
    """方向语义时长必须满足 按下 < hover < 退出 < 进入 < 大重排

    这组序关系是"手感规则"的载体：进入比退出长（展开让人看清）、退出比
    进入短（不拖沓）、hover 最短（快速划过不发钝）。被改乱就等于手感规则失效。
    """
    assert (
        Animations.PRESS_MS
        < Animations.HOVER_MS
        < Animations.EXIT_MS
        < Animations.ENTER_MS
        < Animations.SLOW_MS
    )


def test_animations_has_directional_curves():
    """存在方向语义曲线：进场/离场分开，且离场不用 OutCubic

    OutCubic 在轴向尺寸收起的尾段拖尾明显（后 12.5% 距离磨掉一半时间 →
    "收到一半顿一下"），所以离场必须是 OutQuad。
    """
    from PyQt5.QtCore import QEasingCurve

    assert Animations.EASE_ENTER == QEasingCurve.OutCubic
    assert Animations.EASE_EXIT == QEasingCurve.OutQuad
    assert Animations.EASE_HOVER == QEasingCurve.OutQuad


# ── 行为：retarget ────────────────────────────────────────────────


@_MOTION_ON
def test_retarget_starts_from_current_value(qapp):
    """起点必须是**当前实测值**，不是 0 / 上次终点（反向跳变的根因）"""
    from PyQt5.QtCore import QVariantAnimation
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import retarget

    host = QWidget()
    anim = QVariantAnimation(host)
    assert retarget(anim, 100.0, 300.0, duration=200) is True
    assert abs(float(anim.startValue()) - 100.0) < 0.5
    assert abs(float(anim.endValue()) - 300.0) < 0.5


@_MOTION_ON
def test_retarget_interrupt_resumes_without_jump(qapp):
    """动画中途反向：起点 = 中断时的实际值（不先跳到终值再动）"""
    from PyQt5.QtCore import QVariantAnimation
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import retarget

    host = QWidget()
    anim = QVariantAnimation(host)
    retarget(anim, 0.0, 400.0, duration=200)
    anim.setCurrentTime(100)
    mid = float(anim.currentValue())
    assert 0.0 < mid < 400.0
    assert retarget(anim, mid, 50.0, duration=200) is True
    assert abs(float(anim.startValue()) - mid) < 0.5, "反向起点必须续接当前值"


def test_fade_can_reverse_and_snap_during_playback(qapp, monkeypatch):
    from PyQt5.QtCore import QAbstractAnimation
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import fade_widget

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    widget = QWidget()
    finished = []
    assert fade_widget(widget, 0.0, duration=200, on_finished=lambda: finished.append("out"))
    anim = widget._fade_anim
    anim.setCurrentTime(80)
    mid = widget._fade_effect.opacity()
    assert 0 < mid < 1
    assert fade_widget(widget, 1.0, duration=200, on_finished=lambda: finished.append("in"))
    assert widget._fade_effect.opacity() == pytest.approx(mid)
    assert not fade_widget(widget, mid, duration=0, on_finished=lambda: finished.append("snap"))
    assert anim.state() == QAbstractAnimation.Stopped
    assert finished == ["snap"]


def test_fade_finish_drops_callback_and_can_restart(qtbot, monkeypatch):
    import gc
    import weakref

    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import fade_widget

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    widget = QWidget()
    qtbot.addWidget(widget)
    events = []

    def reverse():
        events.append("out")
        fade_widget(widget, 1.0, duration=100, on_finished=lambda: events.append("in"))

    ref = weakref.ref(reverse)
    assert fade_widget(widget, 0.0, duration=100, on_finished=reverse)
    del reverse
    gc.collect()
    animation = widget._fade_anim
    animation.setCurrentTime(100)
    assert events == ["out"] and widget._fade_anim is animation
    assert ref() is None
    animation.setCurrentTime(100)
    assert events == ["out", "in"]
    assert widget._fade_effect.opacity() == pytest.approx(1.0)


def test_retarget_skips_subpixel_change(qapp):
    """<1px 的变化不值得一次完整动画（否则是无意义的抖动）"""
    from PyQt5.QtCore import QVariantAnimation
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import retarget

    host = QWidget()
    anim = QVariantAnimation(host)
    assert retarget(anim, 50.0, 50.2, duration=200) is False
    assert retarget(anim, 50.0, 50.0, duration=200) is False


def test_retarget_returns_false_when_motion_disabled(qapp, monkeypatch):
    """系统「减少动态效果」时必须返回 False，由调用方直接落终值"""
    from PyQt5.QtCore import QVariantAnimation
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils import motion as motion_mod

    monkeypatch.setattr(motion_mod.Animations, "motion_enabled", classmethod(lambda cls: False))
    host = QWidget()
    anim = QVariantAnimation(host)
    assert motion_mod.retarget(anim, 0.0, 300.0, duration=200) is False


# ── 行为：HeightAnimator ──────────────────────────────────────────


@_MOTION_ON
def test_height_animator_releases_min_and_max(qapp):
    """动画结束必须**成对**恢复 min/max

    只放开 max 会让控件永久卡死在动画末值高度（这是改造前的一个真实坑）。
    """
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import HeightAnimator

    box = QWidget()
    box.resize(200, 0)
    box.show()
    animator = HeightAnimator(box)
    assert animator.animate_to(300, duration=60) is True
    QTest.qWait(160)
    assert abs(box.height() - 300) <= 2, f"高度未到位: {box.height()}"
    assert box.minimumHeight() == 0
    assert box.maximumHeight() == HeightAnimator.UNLIMITED


# ── 行为：LoopTimer ───────────────────────────────────────────────


@_MOTION_ON
def test_loop_timer_respects_visibility_gate(qapp):
    """宿主不可见时零回调（隐藏的控件不再空转重绘）"""
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import LoopTimer

    hidden = QWidget()  # 故意不 show()
    ticks = {"n": 0}
    clock = LoopTimer(hidden, 10, lambda: ticks.__setitem__("n", ticks["n"] + 1))
    clock.start()
    QTest.qWait(80)
    clock.stop()
    assert ticks["n"] == 0


@_MOTION_ON
def test_loop_timer_respects_custom_gate(qapp):
    """自定义门控为假时不回调，为真时恢复回调"""
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import LoopTimer

    host = QWidget()
    host.show()
    ticks = {"n": 0}
    gate = {"on": False}
    clock = LoopTimer(host, 10, lambda: ticks.__setitem__("n", ticks["n"] + 1), gate=lambda: gate["on"])
    clock.start()
    QTest.qWait(80)
    assert ticks["n"] == 0
    gate["on"] = True
    QTest.qWait(80)
    clock.stop()
    assert ticks["n"] > 0
    assert clock.running is False


# ── 静态守卫：改造过的调用点不得退化 ──────────────────────────────

_SRC = {
    "motion": "plugins/qt_frontend/utils/motion.py",
    "sidebar": "plugins/qt_frontend/widgets/sidebar_hover_preview.py",
    "tree": "plugins/qt_frontend/widgets/workspace_tree.py",
    "titlebar": "plugins/qt_frontend/widgets/custom_title_bar.py",
    "tabwin": "plugins/qt_frontend/widgets/tab_manager_window.py",
    "tabpanel": "plugins/qt_frontend/widgets/tab_panel.py",
    "scrollbtn": "plugins/qt_frontend/widgets/scroll_to_bottom_button.py",
    "viewer": "plugins/qt_frontend/widgets/markdown_block_viewer.py",
    "card": "plugins/qt_frontend/widgets/cards/card_container.py",
    "stop_btn": "plugins/qt_frontend/widgets/stop_button.py",
    "arc": "plugins/assistant_hub/ui/arc_stack.py",
    "subagent": "plugins/qt_frontend/widgets/cards/floating/sub_agent_compact_widget.py",
}


def _read(key: str) -> str:
    with open(_SRC[key], encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize(
    "key,needle",
    [
        # hover / 箭头 / 树展开：连点不丢事件、从当前值续接
        ("sidebar", "retarget("),
        ("tree", "retarget("),
        ("tabpanel", "retarget("),
        # 无障碍：这些文件改造前 0 检查
        ("titlebar", "motion_enabled()"),
        ("tabwin", "motion_enabled()"),
        ("card", "motion_enabled()"),
        ("arc", "motion_enabled()"),
        # 循环动画门控
        ("stop_btn", "LoopTimer"),
        ("subagent", "LoopTimer"),
    ],
)
def test_static_guards(key, needle):
    """关键调用点必须保留统一动效层提供的机制（防止后续改回手写实现）"""
    assert needle in _read(key), f"{_SRC[key]} 丢失 {needle}"


@pytest.mark.parametrize(
    "key",
    ["sidebar", "tree", "titlebar", "tabpanel", "arc"],
)
def test_no_hardcoded_duration_regression(key):
    """不得再出现裸的 setDuration(<字面量>)，一律走 Animations token

    允许 ``setDuration(0)``（禁用插值的显式语义）。
    """
    import re

    src = _read(key)
    bad = [m for m in re.findall(r"setDuration\(\s*(\d+)\s*\)", src) if m != "0"]
    assert not bad, f"{_SRC[key]} 仍有硬编码时长: {bad}"


def test_loop_timer_suspends_and_resumes_only_when_requested(qtbot):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import LoopTimer

    host = QWidget()
    qtbot.addWidget(host)
    timer = LoopTimer(host, 50, lambda: None)
    timer.start()
    assert not timer.running
    host.show()
    assert timer.running
    host.hide()
    assert not timer.running
    timer.stop()
    host.show()
    assert not timer.running


def test_composer_hover_reverses_without_reset_frame(qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent

    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.composer_buttons import ComposerButton

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    button = ComposerButton(None)
    qtbot.addWidget(button)
    hover = button._hover
    hover.eventFilter(button, QEvent(QEvent.Type.Enter))
    hover.setCurrentTime(hover.duration() // 2)
    mid = hover.progress
    assert 0 < mid < 1
    frames = []
    hover.valueChanged.connect(frames.append)
    hover.eventFilter(button, QEvent(QEvent.Type.Leave))
    assert hover.progress == mid and all(frame == mid for frame in frames)
    hover.eventFilter(button, QEvent(QEvent.Type.Hide))
    assert hover.progress == 0 and not hover.state()


def test_large_card_settles_before_first_oversized_paint(qtbot, monkeypatch):
    from PyQt5.QtWidgets import QGraphicsOpacityEffect, QWidget

    from plugins.qt_frontend.utils.design_tokens import fade_in_widget

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(860, 400)
    card = QWidget(viewport)
    card.resize(800, 200)
    viewport.show()
    fade_in_widget(card)
    initial = card.graphicsEffect()
    card.resize(800, 320)
    assert initial is not None and card.graphicsEffect() is initial
    # Servo 返回真实正文高度时，不能为整个长页面合成离屏透明图。
    card.resize(800, 30000)
    assert card.graphicsEffect() is None and card._fade_anim is None
    assert not viewport.grab().isNull()
    fade_in_widget(card)
    assert card.graphicsEffect() is None

    # 相同的逻辑尺寸在高分屏上需要更多像素。
    card.resize(800, 1800)
    monkeypatch.setattr(card, "devicePixelRatioF", lambda: 2.0)
    fade_in_widget(card)
    assert card.graphicsEffect() is None

    card.resize(800, 200)
    fade_in_widget(card)
    replacement = QGraphicsOpacityEffect(card)
    card.setGraphicsEffect(replacement)
    card.resize(800, 30000)
    assert card.graphicsEffect() is replacement


def test_entry_fade_releases_effect_without_removing_replacement(qtbot, monkeypatch):
    from PyQt5 import sip
    from PyQt5.QtWidgets import QGraphicsOpacityEffect, QWidget

    from plugins.qt_frontend.utils.design_tokens import Animations, fade_in_widget

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    widget = QWidget()
    qtbot.addWidget(widget)
    fade_in_widget(widget, 30)
    qtbot.waitUntil(lambda: widget.graphicsEffect() is None)
    fade_in_widget(widget, 60)
    previous = widget._fade_anim
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    qtbot.wait(100)
    assert widget.graphicsEffect() is effect and sip.isdeleted(previous)


@pytest.mark.parametrize("enabled", [True, False])
def test_session_title_and_arrow_share_one_hover(qtbot, monkeypatch, enabled):
    from PyQt5.QtCore import QEvent
    from PyQt5.QtWidgets import QApplication
    from plugins.qt_frontend.widgets.ui_helpers import TitleEditWidget

    monkeypatch.setattr(Animations, "motion_enabled", lambda: enabled)
    title = TitleEditWidget("短标题")
    qtbot.addWidget(title)
    title.resize(600, 32)
    title.show()
    QApplication.sendEvent(title._label, QEvent(QEvent.Enter))
    anim = title._hover_anim
    if enabled:
        anim.setCurrentTime(anim.duration() // 2)
        assert 0 < title._hover_progress < 1
    else:
        assert title._hover_progress == 1
        assert anim.state() == anim.Stopped
    mid = title._hover_progress
    QApplication.sendEvent(title._label, QEvent(QEvent.Leave))
    QApplication.sendEvent(title._menu_btn, QEvent(QEvent.Enter))
    assert title._hover_progress == mid
    assert title._hover_rect().width() < title.width() // 2
    title.setReadOnly(False)
    assert anim.state() == anim.Stopped
    assert title._hover_progress == 0
    title.setReadOnly(True)
    QApplication.sendEvent(title._label, QEvent(QEvent.Enter))
    title.hide()
    assert anim.state() == anim.Stopped
    assert title._hover_progress == 0
