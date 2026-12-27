# -*- coding: utf-8 -*-
"""工作台方向切换。短距离退让后交接新页，快速反向时沿原路径返回。

切换时从布局临时摘下 stack，保留页面自身的布局和输入能力。
不做整页截图，也不让旧页滑出一整屏后露出空白。
"""

from typing import Callable, Optional

from PyQt5.QtCore import QAbstractAnimation, QObject, QRect, QSignalBlocker, QVariantAnimation
from PyQt5.QtWidgets import QBoxLayout, QStackedWidget

from ..utils.design_tokens import Animations


def tab_slide_distance(width: int) -> int:
    """同层页签只让出 5% 的内容宽度，不把整页移出视口。"""
    return min(24, round(width * 0.05))


class SlideTabAnimator(QObject):
    """QStackedWidget 的方向性两段式滑动切页控制器（每栈一个实例）。"""

    # 点击反馈后立即交接，进场与按钮高光使用同一节奏。
    # 离场约四帧。对称曲线让短距离在第一帧已有位移，交接前减速。
    SLIDE_OUT_MS = round(Animations.PRESS_MS * 0.8)
    SLIDE_IN_MS = Animations.HOVER_MS

    def __init__(self, stack: QStackedWidget, layout: QBoxLayout, parent: Optional[QObject] = None):
        super().__init__(parent if parent is not None else stack)
        self._stack = stack
        self._layout = layout
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_tick)
        self._anim.finished.connect(self._on_phase_done)
        self._geo = QRect()
        self._layout_index = -1
        self._stretch = 0
        self._target = -1
        self._dir = 0
        self._pending_dir = 0  # 最后一次选择的进场方向，当前可见帧仍沿原方向移动
        self._phase = ""  # out 滑出 / in 滑入 / back 倒放回原位 / back_in 倒放至交接点
        self._on_switched: Optional[Callable[[], None]] = None

    # ── 状态 ──

    def is_running(self) -> bool:
        """是否有滑动在途（调用方可据此避免叠加动画）"""
        return self._anim.state() == QAbstractAnimation.State.Running

    # ── 切换 ──

    def switch(self, index: int, direction: int, on_switched: Optional[Callable[[], None]] = None) -> bool:
        """尝试以滑动方式切到 ``index``。

        Args:
            index: 目标页索引（越界或等于当前页时为无操作）
            direction: +1 = 新页在右（视口右移，新页从右侧进场）/ -1 反之
            on_switched: 段间回调（换页后、滑入前执行；重活放这里）

        Returns:
            True 表示已接手切换（调用方**不要**再自行 setCurrentIndex）；
            False 表示条件不满足（无方向 / 系统要求减少动态效果 / 无操作），
            调用方按原逻辑直切。
        """
        stack = self._stack
        if not (0 <= index < stack.count()):
            return False
        if direction == 0 or not self.isVisible_stack() or not Animations.motion_enabled():
            return False
        if self._phase:
            if index == self._target:
                return True
            current = index == stack.currentIndex()
            outgoing = self._phase in ("out", "back")
            self._target = index
            self._on_switched = None if current else on_switched
            self._pending_dir = 1 if direction > 0 else -1
            if outgoing:
                self._phase = "back" if current else "out"
            else:
                self._phase = "in" if current else "back_in"
            reverse = self._phase in ("back", "back_in")
            direction_enum = QAbstractAnimation.Direction
            self._anim.setDirection(direction_enum.Backward if reverse else direction_enum.Forward)
            if self._anim.state() != QAbstractAnimation.State.Running:
                self._anim.start()
            return True
        if index == stack.currentIndex():
            return False
        self._target = index
        self._dir = 1 if direction > 0 else -1
        self._pending_dir = self._dir
        self._on_switched = on_switched
        self._phase = "out"
        self._detach()
        self._start_anim()
        return True

    def finish_now(self, *, commit: bool = True) -> None:
        """隐藏或布局变化时完成切页。新目标直接接管时取消未交接的页面及其刷新。"""
        if self._phase:
            self._finish(interrupted=commit)

    # ── 内部 ──

    def _detach(self) -> None:
        """从布局摘除并锁定当前几何，动画期间由本类手动摆放"""
        stack = self._stack
        self._geo = stack.geometry()
        self._layout_index = self._layout.indexOf(stack)
        self._stretch = self._layout.stretch(self._layout_index) if self._layout_index >= 0 else 0
        self._layout.removeWidget(stack)
        stack.setGeometry(self._geo)
        stack.raise_()

    def _reattach(self) -> None:
        """按摘除前的布局次序放回"""
        stack = self._stack
        idx = self._layout_index
        if idx >= 0 and idx <= self._layout.count():
            self._layout.insertWidget(idx, stack, self._stretch)
        else:
            self._layout.addWidget(stack, self._stretch)
        self._layout_index = -1
        stack.setGeometry(self._geo)

    def _start_anim(self) -> None:
        anim = self._anim
        # 切段时仍持有上一段的结束时间，屏蔽配置引发的伪帧。
        with QSignalBlocker(anim):
            anim.setDirection(QAbstractAnimation.Direction.Forward)
            entering = self._phase == "in"
            anim.setDuration(self.SLIDE_IN_MS if entering else self.SLIDE_OUT_MS)
            anim.setEasingCurve(Animations.EASE_ENTER if entering else Animations.EASE_IN_OUT)
            anim.setCurrentTime(0)
        anim.start()

    def _travel(self) -> int:
        return tab_slide_distance(self._geo.width())

    def _on_tick(self, t: float) -> None:
        w = self._travel()
        if self._phase in ("out", "back"):
            # 旧页画面向出场侧滑出；back 为离场倒放，t 递减回 0 即原位
            self._stack.move(self._geo.x() - round(w * self._dir * t), self._geo.y())
        elif self._phase in ("in", "back_in"):
            # 新页从进场侧滑入；back_in 为倒放，t 递减回 0 即回到交接点
            self._stack.move(self._geo.x() + round(w * self._dir * (1.0 - t)), self._geo.y())

    def _on_phase_done(self) -> None:
        if self._phase == "back":
            # 倒放归位完成：全程未换页，直接收尾（不触发 on_switched）
            self._finish(interrupted=False)
            return
        if self._phase in ("out", "back_in"):
            # 到达交接点，此时才采用最后一次选择的进场方向。
            self._dir = self._pending_dir
            self._phase = "in"
            self._swap_page()
            if self._phase != "in":  # 刷新回调可能已经取消或替换此次切页
                return
            if not self.isVisible_stack():
                # 面板在槽间被隐藏/销毁：不再做滑入，直接收敛
                self._finish(interrupted=True)
                return
            self._stack.move(self._geo.x() + self._travel() * self._dir, self._geo.y())
            self._start_anim()
            return
        self._finish(interrupted=False)

    def isVisible_stack(self) -> bool:
        """栈是否仍可安全动画（探活 + 可见性）；面板隐藏时补间无意义"""
        try:
            return self._stack.isVisible()
        except RuntimeError:
            return False

    def _swap_page(self) -> None:
        """段间：换页并执行数据刷新回调"""
        cb = self._on_switched
        self._on_switched = None
        try:
            self._stack.setCurrentIndex(self._target)
        except RuntimeError:
            return
        if cb is not None:
            cb()

    def _finish(self, interrupted: bool) -> None:
        """收尾（幂等）：停动画、必要时补换页、按原布局位置放回并归位"""
        self._anim.stop()
        self._anim.setDirection(QAbstractAnimation.Direction.Forward)
        # 主动收尾才补换页；被新目标取代的旧页不该再刷新。
        need_swap = interrupted and self._phase in ("out", "back_in") and self._target >= 0
        target = self._target
        cb = self._on_switched
        self._phase = ""
        self._on_switched = None
        self._target = -1
        self._dir = 0
        self._pending_dir = 0
        try:
            self._reattach()
        except RuntimeError:
            return
        if need_swap:
            # 段1 被打断：仍完成换页，杜绝「高亮/信号已切、内容未切」的状态漂移
            try:
                if 0 <= target < self._stack.count():
                    self._stack.setCurrentIndex(target)
                    if cb is not None:
                        cb()
            except RuntimeError:
                pass
