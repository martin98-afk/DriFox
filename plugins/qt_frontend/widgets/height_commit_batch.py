"""resize 恢复期的高度提交协调器（Height Commit Batch）。

背景
----
每张消息卡片的高度由内嵌 ``QWebEngineView`` 通过
``console.log('pywebview_height:<h>|...')`` **异步**回传。一次窗口 resize 会让
N 张卡片各自 relayout 并各自回传（甚至多次：显式 ``reportHeight`` +
ResizeObserver + 解锁补报）。旧链路是「谁先回来谁立刻 ``setFixedHeight``」：

* ``chat_container`` 的总高在数百毫秒内被改动 N 次；
* 每次改动都让 ``QScrollArea`` 的 scrollbar maximum 变化；
* 滚动位置靠「每张卡的 ``_last_height_delta`` 逐次累加」补偿 —— **顺序敏感**，
  且 resize 占位恢复路径还把这个 delta 显式清零 → 恢复期全程零补偿。

表现就是「一 resize，画面内部 WebView 同步得非常乱」。

本模块做两件事
--------------
1. **合并**：极短时间内到达的多次上报按卡片去重，只应用最后一次，避免同一张卡
   连续 ``setFixedHeight`` 抖动。
2. **锚定**：整轮恢复的滚动修正改成「锚点卡片 + 相对视口偏移」，与到达顺序、
   到达次数**完全无关**；期间所有 per-card 增量补偿一律关闭（delta 清零）。

用法::

    batch = HeightCommitBatch(
        scroll_area,
        container,
        follow_bottom_fn,
        programmatic_scroll_fn=main_widget._programmatic_scroll,
    )
    batch.begin()                 # resize 恢复开始
    batch.submit(card, height)    # 卡片高度上报的统一出口
    batch.end()                   # 收尾（自动 flush + 复位锚点）
"""

import contextlib
import time
from typing import TYPE_CHECKING, Callable, Optional

from PyQt5.QtCore import QEvent, QPoint, QTimer
from PyQt5.QtWidgets import QApplication, QWidget

from ..utils.scroll_tuning import set_anchored_value

if TYPE_CHECKING:  # pragma: no cover - 仅类型检查
    from .message_card import MessageCard

# 空闲关闭间隔：最后一次 submit 之后这么久没有新提交，就认为本轮恢复结束。
# 离屏卡片分批恢复是 20 张 / 30ms，150ms 足够覆盖两批之间的空档。
_IDLE_CLOSE_MS = 150


SELF_WRITE_GUARD_S = 0.08


def write_viewer_height(card: "MessageCard", height: int) -> None:
    """在控件真正落高时解除占位并记账，供同步提交和批量提交共用。"""
    if card.viewer is None:
        return
    unpin = getattr(card, "_unpin_layout_height", None)
    if callable(unpin):
        unpin()
    card.viewer.setFixedHeight(height)
    card._last_applied_viewer_height = height
    card._viewer_write_guard_until = time.monotonic() + SELF_WRITE_GUARD_S
    card.heightChanged.emit(height)


class HeightCommitBatch:
    """把一轮 resize 恢复中的 N 次高度提交收敛为一次锚定修正。

    Args:
        scroll_area: 聊天区的 ``QScrollArea``。
        container: ``scroll_area.widget()``，卡片的直接父容器。
        follow_bottom_fn: 返回当前视口是否处于「跟随底部」状态的回调。
        programmatic_scroll_fn: 程序滚动豁免上下文工厂（如 ``MainWidget._programmatic_scroll``）。
            flush 末尾的置底/锚定 ``setValue`` 会包进它，使这些程序行为不参与 away 判定。
            ``None`` 兼容旧调用方与测试桩（退化为 ``contextlib.nullcontext``）。
    """

    def __init__(
        self,
        scroll_area,
        container: QWidget,
        follow_bottom_fn: Callable[[], bool],
        programmatic_scroll_fn: Optional[Callable[[], contextlib.AbstractContextManager]] = None,
        reading_card_fn: Callable[[], QWidget | None] | None = None,
        reading_bounds_fn: Callable[[int], tuple[int, int]] | None = None,
    ):
        self._sa = scroll_area
        self._container = container
        self._follow_bottom = follow_bottom_fn
        # T9 away-set 死锁修复：程序滚动豁免上下文工厂（None 兼容测试桩）
        self._prog_ctx = programmatic_scroll_fn
        self._reading_card = reading_card_fn
        self._reading_bounds = reading_bounds_fn
        self._pending: dict[int, tuple["MessageCard", QWidget | None, int]] = {}
        self._scheduled = False
        self._active = False
        self._wheel_until = 0.0
        # 父对象挂 scroll_area：随聊天区一起销毁，避免定时器泄漏到已释放对象
        self._idle_timer = QTimer(scroll_area)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self.end)

    # ── 生命周期 ────────────────────────────────────────────────────

    def begin(self) -> None:
        """开启一轮批量提交（幂等）。"""
        # 显式开始 resize 时，滚轮期间暂存的高度也交给本轮统一结算。
        self._wheel_until = 0.0
        self._active = True
        self._idle_timer.start(_IDLE_CLOSE_MS)

    def begin_wheel(self, until: float) -> None:
        """沿用首拍手势的截止时间。后续滚轮只复查有无卡片进入视口，不延长期限。"""
        if not self._wheel_until:
            self._wheel_until = until
            self._active = True
            self._idle_timer.start(max(1, round((until - time.monotonic()) * 1000)))
        if self._pending:
            self._schedule_flush()

    def _can_wait(self, card, viewer, top: int) -> bool:
        # flush 当拍复查位置，已进入视口、流式或交互折叠的卡片不等。
        with contextlib.suppress(RuntimeError, AttributeError):
            return (
                viewer is not None
                and card.viewer is viewer
                and viewer.__dict__.get("_is_history", False)
                and not viewer.__dict__.get("_streaming")
                and viewer.__dict__.get("_confirmed_toggle_height") is None
                and card.parentWidget() is self._container
                and card.y() + card.height() <= top
            )
        return False

    def end(self) -> None:
        """收尾：先 flush 掉余量，再复位锚点与激活标志。"""
        self._idle_timer.stop()
        self._wheel_until = 0.0
        self.flush()
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    # ── 提交 ────────────────────────────────────────────────────────

    def submit(self, card: "MessageCard", height: int) -> None:
        """登记一次卡片高度。真正的 ``setFixedHeight`` 推迟到本轮事件循环末尾。"""
        if not self._active:
            return
        viewer = getattr(card, "viewer", None)
        self._pending[id(card)] = (card, viewer, height)
        card._queued_height_batch = self
        if not self._wheel_until:
            self._idle_timer.start(_IDLE_CLOSE_MS)
        self._schedule_flush()

    def _schedule_flush(self) -> None:
        # 注：_last_applied_viewer_height 必须在 flush **真正应用后**才写。
        # 提前写会让后续同值上报被 _apply_viewer_height 的等值短路吞掉；本条一旦
        # 在 flush 里因卡片被回收而作废，该高度就永久丢失（无重试）。
        if not self._scheduled:
            self._scheduled = True
            QTimer.singleShot(0, self.flush)

    def discard(self, card: "MessageCard") -> None:
        self._pending.pop(id(card), None)
        card._queued_height_batch = None

    def flush(self, *, panel: QWidget | None = None) -> None:
        """应用缓冲中的所有高度，并在末尾做**一次**锚定修正。"""
        self._scheduled = False
        if not self._pending and panel is None:
            return
        keys = list(self._pending)

        with contextlib.suppress(RuntimeError):
            sb = self._sa.verticalScrollBar()
            if panel is None and self._wheel_until and time.monotonic() < self._wheel_until:
                top = sb.value()
                keys = [k for k in keys if not self._can_wait(*self._pending[k][:2], top)]
                if not keys:
                    return
            follow = bool(self._follow_bottom())
            # submit 到 flush 之间也可能滚动，锚定本拍修改布局前的阅读位置。
            anchor = None if follow else self._capture_anchor()
            # 本轮只同步传播布局，不泵绘制事件。让 Qt 合并脏区；关闭再开启整区更新
            # 会使屏外卡片的一次高度回报也触发整个视口和所有可见子控件重绘。
            try:
                for key in keys:
                    entry = self._pending.pop(key, None)
                    if entry is None:
                        continue
                    card, viewer, height = entry
                    card._queued_height_batch = None
                    # suppress 必须含 AttributeError：卡片在本轮 submit 之后、flush 之前
                    # 被虚拟滚动池化摘走时 viewer 为 None（detach_viewer 显式置 None），
                    # 旧实现只 suppress RuntimeError → AttributeError 直接穿出于本循环，
                    # 同批后面所有卡片的高度全部不应用（表现为 resize 后一片空白）。
                    with contextlib.suppress(RuntimeError, AttributeError):
                        if viewer is None or card.viewer is not viewer:
                            # 本条作废：卡片重新渲染后会自行上报正确高度
                            continue
                        # 本轮统一走锚定，关闭 per-card 增量补偿
                        card._last_height_delta = 0
                        # viewer 真实高度到达 → 解除 T42 起步高度钉死（幂等）：
                        # 不解除的话卡片 min=max=占位高度，与内容的差被布局压给
                        # 气泡 + 页脚（页脚模型胶囊拉伸成竖条的画面畸变）
                        confirmed = viewer.__dict__.get("_confirmed_toggle_height") == height
                        previous_height = viewer.height() if confirmed and follow else None
                        pinned = card.__dict__.get("_layout_height_pinned")
                        write_viewer_height(card, height)
                        # 换行或折叠后子控件已变矮，父卡若仍占旧高度，视口会落在正文下方。
                        # 和混排首帧一样，先从内到外传播，再统一激活列表并恢复阅读位置。
                        reserved = viewer.__dict__.get("_frame_budget") and viewer.__dict__.get("_reserve_rows")
                        # 刚解除占位的历史卡也要在本拍传递正文高度，否则父布局会读到 40px 骨架。
                        if pinned or confirmed or reserved or viewer.__dict__.get("_reflow_frame") is not None:
                            self._activate_card_layouts(viewer.parentWidget())
                        if confirmed and follow:
                            viewer.align_fold_frame_to_bottom(previous_height)
                if panel is not None:
                    # 面板已改变最大高度，绘制前同步传播到气泡、卡片和外层滚动区。
                    self._activate_card_layouts(panel)
            finally:
                # T9 away-set 死锁修复：follow 置底与锚定修正都是程序行为，必须包进
                # 程序滚动豁免上下文，否则这些 setValue 参与 away 判定 → resize 恢复期
                # 把用户误判为「主动滚离」→ 滚底守卫卡死。
                with self._prog_ctx() if self._prog_ctx else contextlib.nullcontext():
                    # 新高度已写入 viewer，同一帧内排好卡片并让滚动区更新容器尺寸，
                    # 再按实际位置贴底或恢复阅读偏移。预抬上界会让正文提前移动一帧。
                    layout = self._container.layout()
                    if layout is not None:
                        layout.activate()
                        alignment = layout.alignment()
                        QApplication.sendEvent(self._sa, QEvent(QEvent.Type.LayoutRequest))
                        # 卡片或面板收回一屏时 rangeChanged 会把顶对齐切回底对齐。
                        # 同帧按新对齐重排，避免页脚先随滚动条归零、下一帧才归位。
                        if layout.alignment() != alignment:
                            layout.invalidate()
                            layout.activate()
                    if follow:
                        sb.setValue(sb.maximum())
                    elif anchor is not None:
                        widget, offset = anchor
                        with contextlib.suppress(RuntimeError):
                            if widget.parentWidget() is self._container:
                                set_anchored_value(self._sa, max(0, widget.y() - offset))

    # ── 内部 ────────────────────────────────────────────────────────

    def _activate_card_layouts(self, widget: QWidget | None) -> None:
        while widget is not None and widget is not self._container:
            if (layout := widget.layout()) is not None:
                layout.activate()
            widget = widget.parentWidget()

    def _capture_anchor(self) -> tuple[QWidget, int] | None:
        """记录锚点：视口顶部所在的那张卡 + 它相对视口顶部的偏移。

        之后无论卡片高度怎么变、按什么顺序变，都把这张卡拉回同一偏移，
        等价于浏览器原生的 scroll anchoring。
        """
        try:
            origin = self._sa.verticalScrollBar().value()
            # 标题和输入栏下方仍会绘制消息，但被遮住的卡片不应覆盖真实阅读锚点。
            if self._reading_bounds:
                top, bottom = self._reading_bounds(origin)
            else:
                top, bottom = origin, origin + self._sa.viewport().height()
            if self._reading_card and (card := self._reading_card()) is not None:
                # 使用当拍实际偏移，避免顶部估高卡覆盖滚动期间的真实阅读点。
                if card.y() + card.height() > top and card.y() < bottom:
                    return card, card.y() - origin
            layout = self._container.layout()
            if layout is None:
                return
            for i in range(layout.count()):
                item = layout.itemAt(i)
                widget = item.widget() if item is not None else None
                if widget is None:
                    continue
                y = widget.mapTo(self._container, QPoint(0, 0)).y()
                if y + widget.height() > top and y < bottom:
                    return widget, y - origin
        except RuntimeError:
            pass
        return None
