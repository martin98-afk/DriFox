from __future__ import annotations

from PyQt5.QtCore import QPoint, QVariantAnimation, Qt, QTimer
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import QWidget

from ..utils.design_tokens import Animations
from ..utils.motion import retarget


class HoverPreviewOverlay(QWidget):
    """侧栏 hover 悬浮预览浮层：Qt.Tool 顶层 owned 窗口（路线 C）。

    为什么是独立顶层窗口（决策 D025）：路线 A 的 WA_NativeWindow 原生**子**
    HWND 常驻在 frameless 主窗口客户区内，会整体击穿 qframelesswindow 的边缘
    WM_NCHITTEST（四边 resize 全废）。路线 C 改为独立顶层 HWND：

    - 构造传 parent + Qt.Tool → owned 顶层窗口：z-order 恒在 owner 之上，
      能压住对话区 QWebEngineView（原生 HWND）不穿透；
    - 不占主窗口客户区 → 不干扰边缘命中测试，frameless resize 完好；
    - 按需 show/hide 不常驻（hover 期间才存在），进一步远离 A 路线死结；
    - Qt.Tool 不进任务栏；owner 最小化时系统自动连带隐藏本浮层；
    - WA_ShowWithoutActivating：hover 弹出不抢焦点。

    跟随策略：place() 用 mapToGlobal 换算屏幕坐标定位；主窗口 moveEvent /
    resizeEvent 时宿主调 sync_to_window() 重定位。已知代价：预览期拖动主窗口
    存在一帧滞后（hover 预览是临时态，用户此时通常不拖窗口，可接受）。

    展开语义是 reveal（揭示）而非 slide（滑动）：动画期内容 frame 固定在最终
    屏幕位置不动，浮层自身从窗口右缘向左扩展，像幕布从右缘向左拉开逐渐
    "揭示"内容。若让内容跟随浮层左缘一起移动/重排，观感是整块面板从屏幕
    右缘外飞进来（用户实测否决），故内容定位采用右对齐负偏移方案。
    """

    EDGE_INSET = 8
    # 预览高度上限：工作台内容（插件卡/待办/团队）常超过 520，取 720 让常见
    # 窗口高度下基本铺满可用区；实际高度仍被 wh - titlebar - 2*EDGE_INSET 钳制。
    MAX_HEIGHT = 720

    def __init__(self, window: QWidget, side: str, titlebar_h: int):
        super().__init__(window, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        assert side in ("left", "right")
        self._side = side
        self._titlebar_h = titlebar_h
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_Hover, True)  # 浮层自身接收 HoverEnter/Leave
        self.setMouseTracking(True)
        self.setObjectName("hoverPreviewOverlay")
        # 不用 layout：动画期内容 frame 由 _place_at_width 手动右对齐定位
        # （reveal 语义，见类 docstring），layout 会强制 frame 等于浮层宽导致内容跟滑
        self._content: QWidget | None = None
        self._slide: QVariantAnimation | None = None
        self._target_w = 0
        self._requested_w = 0
        self._current_w = 0  # 当前呈现宽度（动画逐帧更新，sync_to_window 用）
        self.hide()

    # ── 定位：主窗口局部坐标 → 全局屏幕坐标 ──

    def _place_at_width(self, w: int) -> None:
        """把浮层摆到主窗口边缘：标题栏下方留白，预览高度受可用空间限制（全局坐标）。

        reveal 语义：内容 frame 固定在最终屏幕位置（右缘贴浮层右缘、宽度等于
        目标宽，左缘伸出浮层左侧被裁剪），浮层宽度从 0 → 目标宽只改变可见范围，
        内容在屏幕上的坐标全程静止。"""
        win = self.parentWidget()
        if win is None:
            return
        ww, wh = win.width(), win.height()
        top = self._titlebar_h + self.EDGE_INSET
        h = max(0, min(self.MAX_HEIGHT, wh - top - self.EDGE_INSET))
        # 独立于窗口临时裁剪保存动画进度，缩窄后再次拉宽可恢复原宽。
        self._requested_w = int(w)
        w = max(0, min(self._requested_w, ww - self.EDGE_INSET))
        local_x = (ww - self.EDGE_INSET - w) if self._side == "right" else self.EDGE_INSET
        g = win.mapToGlobal(QPoint(local_x, top))
        self._current_w = w
        self.setGeometry(g.x(), g.y(), w, h)
        self._layout_content(h)

    def _layout_content(self, h: int) -> None:
        """reveal 定位：内容固定宽 _target_w、右缘贴浮层右缘（左缘负偏移被裁剪）。

        内容屏幕坐标 = 浮层全局x + (_current_w - _target_w) = 窗口右缘-EDGE_INSET
        -_target_w，与浮层当前宽无关 → 全程静止。稳定态 _current_w == _target_w
        时偏移归 0。左侧面板展开方向相反时改此处符号即可。"""
        c = self._content
        if c is None:
            return
        target = max(1, min(self._target_w, self.parentWidget().width() - self.EDGE_INSET))
        if self._side == "right":
            c.setGeometry(self._current_w - target, 0, target, h)
        else:
            c.setGeometry(0, 0, target, h)

    def place(self, width: int) -> None:
        """按窗口当前尺寸与目标宽度定位浮层。"""
        self._target_w = int(width)
        self._place_at_width(width)

    def sync_to_window(self) -> None:
        """主窗口 move/resize 后重定位（保持当前宽度；动画期每帧自跟随，无需调用）。"""
        if self.isVisible():
            self._place_at_width(self._requested_w)

    def set_content(self, widget: QWidget, *, target_width: int | None = None) -> None:
        """把侧栏外层 frame 挂入浮层（reveal 手动定位，见 _layout_content）。"""
        if self._content is widget:
            return
        self.clear_content()
        widget.setParent(self)
        widget.setMouseTracking(True)
        self._content = widget
        if target_width is None:
            self._layout_content(self.height())
        else:
            # 显示前先给出最终尺寸，避免首次挂载从 1px 重排。
            self._target_w = target_width
            self._place_at_width(self._current_w)
        widget.show()

    def clear_content(self) -> None:
        """从浮层摘出内容 widget。

        ★ 只清引用、不动 parent：宿主滑出回调里是「clear_content → frame.hide()
        → reparent 回 splitter」的顺序，若此处 setParent(None)，可见的 frame 会
        闪现成独立顶层窗口一帧。parent 交调用方 reparent。"""
        if self._slide is not None:
            self._slide.stop()
        self._current_w = self._requested_w = 0
        self._content = None

    # ── 显隐（fade 语义保留为直切，动画走 slide_in/slide_out 几何滑入滑出） ──

    def fade_in(self) -> None:
        """直接显出并提到最顶（owned 顶层窗口天然盖住主窗口与 WebEngine）。"""
        self.show()
        self.raise_()

    # ── 几何滑入/滑出（逐帧全局坐标 setGeometry） ──

    def _slide_anim(self) -> QVariantAnimation:
        """取（或惰性创建）几何滑入滑出动画

        ★ 必须复用同一个动画对象：hover 反复进出时若每次 new 一个且不停旧的，
        两条动画会同时 ``valueChanged`` 写同一宽度 → 面板来回抽搐。
        """
        anim = getattr(self, "_slide", None)
        if anim is None:
            anim = QVariantAnimation(self)
            anim.valueChanged.connect(self._on_frame)
            self._slide = anim
        return anim

    def _on_frame(self, value):
        width = round(value)
        if width != self._requested_w:
            self._place_at_width(width)

    def _duration(self, full_ms, distance):
        # 快速反向只走剩余路程，保留极短过渡，避免在边缘慢慢磨完一个完整周期。
        fraction = min(1.0, abs(distance) / max(1, self._target_w))
        return max(Animations.PRESS_MS, round(full_ms * fraction))

    def slide_in(self, target_w: int, on_done=None) -> None:
        """滑入到 target_w（ENTER_MS + EASE_ENTER），**从当前宽度续接**

        ★ 不能先 ``_place_at_width(0)`` 再启动动画：上一次滑出未跑完时（宽度
        还剩一截）会先跳到 0 再滑入 —— 肉眼可见的回抽。起点统一取实测的
        ``_current_w``。
        """
        self._target_w = int(target_w)
        self._place_at_width(self._current_w)
        self.show()
        self.raise_()
        if not retarget(
            self._slide_anim(),
            float(self._current_w),
            float(self._target_w),
            duration=self._duration(Animations.ENTER_MS, self._target_w - self._current_w),
            curve=Animations.EASE_ENTER,
            on_finished=on_done,
        ):
            self._place_at_width(self._target_w)
            if on_done is not None:
                on_done()

    def slide_out(self, on_done=None) -> None:
        """滑回贴边外缘（EXIT_MS + EASE_EXIT），结束调 on_done（交宿主 reparent 回挂）

        退出比进入短一档是刻意的：收起阶段用户注意力已经移开，拖长了显得黏。
        """
        if not retarget(
            self._slide_anim(),
            float(self._current_w),
            0.0,
            duration=self._duration(Animations.EXIT_MS, self._current_w),
            curve=Animations.EASE_EXIT,
            on_finished=on_done,
        ):
            self._place_at_width(0)
            if on_done is not None:
                on_done()


class HoverPreviewController:
    """hover 悬浮预览状态机：按钮/浮层的进出事件 + 可取消的缓开/缓收计时。

    进入按钮不立即展开（show_delay_ms 延时），鼠标划过即取消，避免误触发；
    预览中离开走 hide_delay_ms 缓收。不持有业务数据、不读写显隐记忆；通过
    回调把「进入/退出预览」的具体动作（reparent、落位、还原 splitter）交给宿主。
    """

    def __init__(
        self,
        overlay,
        can_preview,
        on_enter,
        on_leave,
        hide_delay_ms=300,
        show_delay_ms=250,
        button=None,
    ):
        self._overlay = overlay
        self._can_preview = can_preview
        self._on_enter = on_enter
        self._on_leave = on_leave
        self._previewing = False
        self._show_pending = False  # 挂起的展开意图（_do_enter 的判据，防迟到触发）
        self._hide_timer = QTimer(self._overlay)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(int(hide_delay_ms))
        self._hide_timer.timeout.connect(self._do_leave)
        self._show_timer = QTimer(self._overlay)
        self._show_timer.setSingleShot(True)
        self._show_timer.setInterval(int(show_delay_ms))
        self._show_timer.timeout.connect(self._do_enter)
        self._button = button
        self._reconcile_timer = QTimer(self._overlay)
        self._reconcile_timer.setInterval(80)
        self._reconcile_timer.timeout.connect(self._reconcile_hover)

    def is_previewing(self) -> bool:
        return self._previewing

    def on_button_hover(self, on: bool) -> None:
        if on:
            self._cancel_hide()
            # ★ 只启动一次：_reconcile_timer 每 80ms 会补发一次 True，若无条件
            #   start() 会把 250ms 的延时不断重置，计时器永不 timeout——
            #   表现为 hover 按钮一直不展开（实测 show_timer 常驻 active）。
            if not self._previewing and not self._show_pending and self._can_preview():
                self._show_pending = True
                self._show_timer.start()  # 延时展开：划过不触发，停稳才出
            self._reconcile_timer.start()
        else:
            self._cancel_show()
            self._start_hide_if_previewing()
            if not self._previewing:
                self._reconcile_timer.stop()

    def on_overlay_hover(self, on: bool) -> None:
        if on:
            self._cancel_hide()
        else:
            self._start_hide_if_previewing()

    def reset(self) -> None:
        """宿主切换会话或显式开关时，取消预览及其待执行的计时。"""
        self._cancel_show()
        self._cancel_hide()
        self._previewing = False
        self._reconcile_timer.stop()

    def on_clicked(self) -> None:
        self._cancel_hide()
        self._cancel_show()  # 点击转显式开关，取消挂起的 hover 展开
        if self._previewing:
            self._do_leave()

    def _start_hide_if_previewing(self) -> None:
        # ★ 计时器已在跑时不重置：_reconcile_timer 每 80ms 会补发一次 False，
        #   无条件 start() 会让 300ms 的缓收永不 timeout——表现为预览展开后
        #   离开也不收回。真实往返仍正确：回到按钮/浮层走 _cancel_hide()，
        #   再次离开时计时器未启动，会重新计满 300ms。
        if self._previewing and not self._hide_timer.isActive():
            self._hide_timer.start()

    def _cancel_hide(self) -> None:
        self._hide_timer.stop()

    def _cancel_show(self) -> None:
        self._show_pending = False
        self._show_timer.stop()

    def _do_enter(self) -> None:
        # 延时窗口内状态可能已变（划过取消/点击已展开常驻），二次确认
        if self._show_pending:
            self._show_pending = False
            if not self._previewing and self._can_preview():
                self._previewing = True
                self._on_enter()

    def _do_leave(self) -> None:
        self._hide_timer.stop()
        if self._previewing:
            self._previewing = False
            self._on_leave()
        if not self._show_pending:
            self._reconcile_timer.stop()

    def _reconcile_hover(self) -> None:
        """用全局光标位置补齐顶层窗口切换时丢失的 hover 事件。"""
        cursor = QCursor.pos()
        button_hover = False
        button = self._button
        if button is not None and button.isVisible():
            button_hover = button.rect().contains(button.mapFromGlobal(cursor))
        overlay_hover = self._overlay.isVisible() and self._overlay.frameGeometry().contains(cursor)
        if button_hover:
            self.on_button_hover(True)
        elif overlay_hover:
            self.on_overlay_hover(True)
        else:
            self.on_button_hover(False)
            self.on_overlay_hover(False)
