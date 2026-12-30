# -*- coding: utf-8 -*-
"""滚动贴底跟随 Mixin（OpenAIChatToolWindow 拆分 3/N）。

贴底判定/跟随（事件驱动 + 时间驱动兜底）、跳转置底锁、用户滚动输入标记、
回到底部胶囊与滚动条上界校正。状态字段在宿主实例上
（`_user_intentionally_away_from_bottom` / `_jump_scroll_lock_until` 等）。
"""
from __future__ import annotations

import contextlib
import time as _stdlib_time


def _time_module():
    """取 time 模块；优先取 ``plugins.qt_frontend.main_widget.time``（测试 patch 点）。"""
    import sys

    mw = sys.modules.get("plugins.qt_frontend.main_widget")
    t = getattr(mw, "time", None) if mw is not None else None
    return t if t is not None else _stdlib_time


class _TimeProxy:
    __slots__ = ()

    def __getattr__(self, name):
        return getattr(_time_module(), name)


time = _TimeProxy()
from loguru import logger
from PyQt5.QtCore import QMetaObject, QTimer, Qt, pyqtSlot

from ...utils.scroll_tuning import cancel_wheel_animation, has_wheel_input_hook, set_anchored_value, set_wheel_input_hook
from ..chat_viewport import restored_offset
from .constants import (
    AT_BOTTOM_TOLERANCE,
    JUMP_SCROLL_LOCK_HARD_CAP_MS,
    JUMP_SCROLL_LOCK_TAIL_MS,
    SCROLL_DIAG,
    SCROLL_JUMP_SHOW_THRESHOLD,
    SCROLL_MAX_CACHE_TTL,
    STREAM_BOTTOM_EVENT_DRIVEN,
)


def _schedule_bottom_recheck(host, delay_ms, retries=None):
    """只允许最近一次置底的补偿回调生效，旧会话的延迟检查不得重启跟随。"""
    token = host._bottom_recheck = object()
    following = host.__dict__.get("_ensure_ab_active", False)

    def check():
        if host.__dict__.get("_bottom_recheck") is not token:
            return
        host._bottom_recheck = None
        # 排队后已停止跟随时，旧的高度补偿不能再把阅读位置拉到底部。
        # 尚未开启跟随的首次校准仍需执行。
        if following and not host.__dict__.get("_ensure_ab_active", False):
            return
        host._ensure_at_bottom(retries=retries)

    QTimer.singleShot(delay_ms, check)


class ScrollFollowMixin:

    def _flush_queued_history(self):
        self._history_queued = False
        timer = self._scroll_sync_timer
        if (
            timer.isActive() and timer.interval() == 0
            and (motion := self.__dict__.get("_history_motion")) is not None
            and self.__dict__.get("_scheduled_motion") is motion
            and not self.__dict__.get("_thumb_dragging") and not self._is_jump_in_flight()
            and self._is_lazy_render_page_active()
        ):
            timer.stop()
            self._sync_visible_cards_on_scroll()

    def _history_fast_input(self, height):
        # 主线程繁忙时，两次回调之间的时间还包含排版与合成等待。连续四次
        # 同向且每步至少八分之一屏时，按实际位移预取，不能把掉帧误判为慢滚。
        if abs(self._history_motion[1]) * 0.24 > 2 * height:
            return True
        travel = self.__dict__.get("_history_travel", ())
        if len(travel) < 4 or min(travel) * 8 < height:
            return False
        # 首次大步让预取器识别混排。已确认等高的历史沿用原节奏，避免多拆一屏占位。
        body = self.__dict__.get("chat_container")
        watch = getattr(body, "_servo_scroll_watch", None)
        return bool(watch and (not watch.__dict__.get("_checked_mix") or watch.__dict__.get("_mixed_rows")))

    def _on_chat_scrolled(self, value):
        """聊天区域滚动时，触发虚拟滚动回收并通知所有 MessageCard 更新浮动头"""
        self._virtual_scroll_timer.start()

    def _on_scroll_changed(self, value):
        scroll_bar = self.chat_scroll_area.verticalScrollBar()
        held = self.__dict__.get("_held_thumb_value")
        if held is not None and value != held and scroll_bar.minimum() <= held <= scroll_bar.maximum():
            # 重排后仍握住同一点，忽略迟到的旧 value。下一次真实 move 会先解除保护。
            if scroll_bar.value() != held:
                with self._programmatic_scroll():
                    scroll_bar.setValue(held)
            return
        # 一次 valueChanged 内使用同一份用户意图。避免本轮处理途中越过输入时间窗，
        # 前半段记为用户离底，后半段却跳过阅读锚点。
        recent = self._has_recent_user_scroll_input()
        # 滑块拖动、平滑滚动的后续拍、外部直接定位均应释放前一次重建的阅读位置。
        if (
            self.__dict__.get("_viewport_reading_anchor")
            and self._programmatic_scroll_depth <= 0
            and not recent
        ):
            self._forget_reading_offset()
        # 跳转锁**不**在 valueChanged 里解锁。
        #
        # 🐛 为什么不能靠「非程序滚动 = 用户滚动」来解锁：跳转后的数百 ms 内，
        # Qt 布局传播会持续调整 value（上界扩张后的钳制、prepend 锚点回补、
        # 卡片落高引起的位置修正），这些变化**都不经** `_programmatic_scroll`，
        # 会被误判成用户滚动 → 锁被立刻解掉 → 紧接着的懒渲染排空又把视口
        # 拽回底部。这是「跳转后一帧看到目标，加载完又跑到底」反复复现的最后一环。
        #
        # 解锁只走显式意图（见 `_unlock_scroll_after_jump` 的调用点）：
        #   1. 点「回到底部」胶囊 —— 最直接的「我要看最新」
        #   2. `_reset_bottom_follow`（发送 / 切会话 / 清空聊天区）
        # 其余情况由跳转结束 + 尾巴期到期自动失效。窗口期内用户仍可自由
        # 上下滚动（锁只压「自动置底」，从不阻止用户移动视口），只是这段时间
        # 内程序不会抢他的位置 —— 这正是跳转后应有的行为。
        if self._bottom_anchor_deadline > 0:
            if value < scroll_bar.maximum() and self._programmatic_scroll_depth <= 0:
                # 程序自身的补偿落后于 maximum 不算「用户滚离」：否则终渲染期间
                # 锚定会被自己的欠补偿一脚踹掉。
                self._bottom_anchor_deadline = 0.0
                self._bottom_anchor_timer.stop()
        # 向上滚轮优先于贴底容差，防止布局钳位被当成用户滚回底部。
        # 程序置底（setValue(maximum)）会同步触发本回调 → 自动复位 away，
        # 所以 `_do_scroll_to_bottom` 里不需要（也绝不能再）手动复位。
        # 旧实现 `elif scroll_bar.maximum() > 0` 在「内容不足一屏」(maximum==0)
        # 时不复位，会把 away 永久卡在 True —— 这里用 _is_view_at_bottom 覆盖。
        # 加载中同样尊重真实上滚。布局补偿由程序滚动深度和输入标记区分。
        at_bottom = self._is_view_at_bottom()
        if at_bottom and not self.__dict__.get("_history_wheel_up"):
            self._user_intentionally_away_from_bottom = False
            if self.__dict__.get("_viewport_reading_anchor"):
                self._forget_reading_offset()
            # 用户真滚到（含保位垫高的）底端 → 释放收缩保位，回到真实底。
            # 仅限用户本人输入 / 非程序滚动：程序置底路径由 _do_scroll_to_bottom
            # 自行释放，避免每次贴底都重算。
            if (
                not self._loading_session
                and self.__dict__.get("_programmatic_scroll_depth", 0) <= 0
                and recent
            ):
                self._release_viewport_hold()
        elif self._programmatic_scroll_depth <= 0 and recent:
            # 记录流式期间的实际滚动落点。停止前一批文字可能在原地把底部推远几屏。
            if self.__dict__.get("_is_streaming"):
                self._stream_scroll_position = (value, scroll_bar.maximum() - value)
            # 只有「真实用户输入导致的离底」才算用户意图。
            # - 程序置底 / 补偿落点落后：由 `_programmatic_scroll` 豁免；
            # - Qt 自发的 value 变化（切回标签页重算上界、分栏 / 宽度重排、
            #   卡片收缩钳制）：没有滚轮 / 拖动 / 键盘输入，一律不算 —— 旧判据
            #   把它们记成「用户滚离底部」，away 随后只能在「再次 valueChanged
            #   且贴底」时复位，后台标签页里这两种事件都可能不再发生 → 标志
            #   永久卡死，切回后校准被 `_should_follow_bottom()` 静默拦下。
            self._user_intentionally_away_from_bottom = True
            self._bottom_recheck = None
            # [T29 B1] 用户已明确滚离 → 取消挂起的程序置底请求。否则「点击发送 /
            # 切会话」排入的 _scroll_bottom_timer（50ms）仍会在用户上滚后触发
            # _do_scroll_to_bottom，把视口从阅读位置强行拽回底部（T26 已论证
            # 安全：程序置底路径 depth>0 不进本分支，不会误伤自身置底）。
            # try/except 兜底：测试桩（裸 __new__ 实例）未装配 timer 时访问属性
            # 抛 RuntimeError（sip wrapper 语义，getattr 带默认值同样会抛）。
            try:
                self._scroll_bottom_timer.stop()
            except (AttributeError, RuntimeError):
                pass
            self._pending_scroll_to_bottom = False
        if value <= self._history_load_threshold and not self.__dict__.get("_jump_token"):
            self._load_more_history_batches()
            # 补入历史会移动滚动条，也可能重入本回调。锚点使用补入后的实况。
            at_bottom = self._is_view_at_bottom()
            recent = self._has_recent_user_scroll_input()
        if self.__dict__.get("_thumb_dragging"):
            # 拖动滑块可能直接跨过数百轮，松手时优先加载落点。
            self._scroll_sync_timer.start(90)
        elif (
            self._programmatic_scroll_depth <= 0 and self.__dict__.get("_history_motion")
            and self.__dict__.get("_batch_placeholders") and recent
            and self.chat_container.__dict__.get("_scene_replay")
            and self._history_fast_input(self.chat_scroll_area.viewport().height())
        ):
            # 真实输入抢占低频布局同步。同一个输入只提交一次，让本轮绘制前拿到回复。
            motion = self._history_motion
            if self.__dict__.get("_scheduled_motion") is not motion:
                self._scheduled_motion = motion
                self._scroll_sync_timer.start(0)
                if self.chat_container.__dict__.get("_retained_handoff") and not self.__dict__.get("_history_queued"):
                    # 低优先级的整窗更新可能早于零毫秒定时器。先合并同一轮输入，
                    # 在首轮绘制前替换等高槽位，避免同一位置连续重画两次。
                    self._history_queued = True
                    QTimer.singleShot(0, self._flush_queued_history)
                if (idle := self.chat_container.__dict__.get("_scene_idle")) is not None and idle.isActive():
                    idle.start()
        else:
            # 布局可能已预约了 100ms 后的同步。滚进占位区时只提前截止时间，
            # 不推迟正在等待的滚轮帧、松手定位或首屏交接。
            timer = self._scroll_sync_timer
            restore = self.__dict__.get("_batch_placeholders") and recent
            if not timer.isActive():
                timer.start(16 if restore else 100)
            elif restore and timer.remainingTime() > 16:
                timer.start(16)
        # 用户刚移动视口后，把当前可见消息的位置记为锚点。后续 WebEngine
        # 高度回报、懒加载重建或列表回收改变布局时，按这条消息复位视口，避免
        # 用「距底距离」猜测收缩发生在哪一侧。输入钩子先于 setValue 调用，
        # 因此此处读取的是本次滚动已经落地的位置。
        if (
            self._user_intentionally_away_from_bottom
            and self._programmatic_scroll_depth <= 0
            and recent
            and not self.__dict__.get("_thumb_dragging")
        ):
            try:
                self._capture_scroll_reading_anchor(prefer_bottom=at_bottom)
            except (AttributeError, RuntimeError):
                # 精简测试桩没有真实消息布局，不参与阅读锚点维护。
                pass
        self._scroll_diag("scroll-changed", throttle=0.2)

    def _restore_scroll_value(self, value: int):
        """把对话滚动条还原到指定位置（越界自动夹紧）"""
        try:
            bar = self.chat_scroll_area.verticalScrollBar()
            bar.setValue(max(0, min(value, bar.maximum())))
        except (RuntimeError, AttributeError):
            pass

    def _scroll_diag(self, tag: str, delta: int = 0, throttle: float = 0.0) -> None:
        """滚动贴底诊断快照（DRIFOX_SCROLL_DIAG=1 时输出，默认零成本）。

        只在真机才复现的欠收敛上用：一条日志同时给出「滚动条上界 / 已落地底 /
        容器实际高度 / sizeHint / 视口高 / 跟随态 / away」，可区分三类现场——
          ① max 高但 landed 低：布局滞后，贴底值被 landed 卡住；
          ② landed 高但 value 低：贴底动作没执行（被 away / 锁 / 窗口关掉）；
          ③ value 已贴 landed，但 landed 本身小于视觉内容底：口径问题。
        throttle 按 tag 独立计时，避免用户滚动时刷屏。
        """
        if not SCROLL_DIAG:
            return
        now = time.monotonic()
        if throttle > 0:
            ts_map = getattr(self, "_scroll_diag_ts_map", None)
            if ts_map is None:
                ts_map = {}
                self._scroll_diag_ts_map = ts_map
            if now - ts_map.get(tag, 0.0) < throttle:
                return
            ts_map[tag] = now
        try:
            area = self.chat_scroll_area
            sb = area.verticalScrollBar()
            container = area.widget()
            logger.info(
                f"[scroll-diag] {tag} value={sb.value()} max={sb.maximum()} "
                f"landed={self._landed_bottom_value()} "
                f"container_h={container.height() if container is not None else -1} "
                f"hint={container.sizeHint().height() if container is not None else -1} "
                f"vp={area.viewport().height()} follow={self._should_follow_bottom()} "
                f"away={self._user_intentionally_away_from_bottom} "
                f"depth={self._programmatic_scroll_depth} ab={self._ensure_ab_active} "
                f"sticky={max(0.0, self._bottom_anchor_deadline - now):.2f} delta={delta}"
            )
        except Exception:  # noqa: BLE001 — 诊断不得影响滚动主链
            pass

    def _is_view_at_bottom(self, tolerance: int = AT_BOTTOM_TOLERANCE) -> bool:
        """视口是否贴在底部（全项目唯一权威判定）。

        锚定「已落地底」（_landed_bottom_value）而非滚动条预抬上界：预抬上界
        领先布局一拍，程序置底后视口贴的是「未来底」，用它判定会把贴底误判
        离底 → away 误置位 → 跟随失效 + 取消挂起置底。视觉底语义对所有
        调用点（away 状态机 / 跟底守卫）均更正确。

        Args:
            tolerance: 距底部多少 px 内算「贴底」，默认 `AT_BOTTOM_TOLERANCE`。

        Returns:
            True = 视口在底部附近（或内容不足一屏，无处可滚）。
        """
        try:
            landed = self._landed_bottom_value()
            value = self.chat_scroll_area.verticalScrollBar().value()
        except RuntimeError:
            # 析构窗口保守判贴底：不再触发任何 away 翻转 / 取消挂起置底
            return True
        return abs(landed - value) <= tolerance

    @contextlib.contextmanager
    def _programmatic_scroll(self):
        """标记其间的 setValue 为程序行为（非用户意图）。

        终渲染那一次全量重渲染会在数百毫秒内连续推高内容高度，程序按「单卡
        delta」补偿的落点必然一度落后于真实 maximum。若让这次 valueChanged 参与
        away 判定，就会被记成「用户主动滚离底部」，随后所有跟底守卫静默失效。
        """
        self._programmatic_scroll_depth += 1
        try:
            yield
        finally:
            self._programmatic_scroll_depth -= 1

    def _sync_scroll_maximum(self) -> int:
        """把滚动条上界校正到**真实**内容高度，返回校正后的 maximum。

        🐛 卡片 `setFixedHeight` 之后，Qt 布局要到下一次事件循环才传播：这段窗口里
        `container.height()` 与 `scrollBar.maximum()` 都还是旧值（实测滞后可达数千
        px —— 流式结束那一次高度收敛会让视口停在消息列表中间）。而
        `layout.sizeHint()` 是即时计算的，可以拿来当真实内容高度。

        只**抬高**不压低：Qt 随后自己算出的上界会覆盖它，不会互相打架。

        [PERF][历史] `container.sizeHint()` 是一次 O(卡片数) 的完整布局计算。
        本函数曾挂在 `_is_view_at_bottom`（滚动信号路径）上形成 20Hz 级自激
        回路（程序置底 → valueChanged → _on_scroll_changed → 判定 → 本函数），
        长会话下把主线程占满 → 「滚动不跟手」；a88072ea 起判定换锚 landed
        value、本函数退出该路径，回路已断（现存触发源：锚定拍 / 兜底重试链）。
        复用窗口现为 0.12s（SCROLL_MAX_CACHE_TTL，[T23] 0.03→0.12 覆盖 100ms
        锚定拍间隔）：窗口内直接返回当前 maximum（Qt 自己算的新上界只会更大，
        与「只抬高」语义一致）。高度收敛的及时性由 `_ensure_at_bottom` 重试链兜底。
        """
        scroll_bar = self.chat_scroll_area.verticalScrollBar()
        now = time.monotonic()
        cache = getattr(self, "_scroll_max_cache", None)
        if cache is not None and (now - cache[0]) < SCROLL_MAX_CACHE_TTL:
            # 命中窗口：跳过布局计算，返回「Qt 现值」与「上次抬高值」的较大者
            return max(scroll_bar.maximum(), cache[1])
        try:
            container = self.chat_scroll_area.widget()
            if container is None:
                return scroll_bar.maximum()
            real = container.sizeHint().height() - self.chat_scroll_area.viewport().height()
            if real > scroll_bar.maximum():
                with self._programmatic_scroll():
                    scroll_bar.setMaximum(max(0, real))
        except RuntimeError:
            pass
        self._scroll_max_cache = (now, scroll_bar.maximum())
        return scroll_bar.maximum()

    @pyqtSlot()
    def _snap_bottom_queued(self):
        """跟随态贴底的延迟执行体：此时布局已传播，landed 即时准确。

        🐛 执行前必须重过 `_should_follow_bottom()`：本槽是队列化投递，
        投递到执行之间用户可能已滚开、或跳转锁已生效。不复查就会在跳转后
        由「目标批次重建卡的高度回调」把视口贴回底部。
        """
        self._bottom_snap_queued = False
        # 🐛 跳转锁单点收紧：`_should_follow_bottom()` 只认 `until` 未过期，
        # 尾巴（TAIL_MS=1200）过期但收敛链未结束时它会放行——#45 实测跳转
        # 3.1s 后卡片落高的本槽投递撞进该空窗，setValue(landed) 把刚落好的
        # 跳转落点拽回底部。`_is_jump_scroll_locked()` 过期后还查
        # `_is_jump_in_flight()` 且自带 10s hard cap，复用它即获得兜底，
        # 不动公共判据（其余 17 个调用点零变化，「回到底部」显式解锁链不受影响）。
        if not self._should_follow_bottom() or self._is_jump_scroll_locked():
            self._bottom_snap_retries_left = 0
            return
        try:
            if self.__dict__.get("_bottom_snap_retries_left", 0) > 0:
                self._bottom_snap_retries_left -= 1
                QMetaObject.invokeMethod(self, "_snap_bottom_queued", Qt.QueuedConnection)
                self._bottom_snap_queued = True
                return
            sb = self.chat_scroll_area.verticalScrollBar()
            with self._programmatic_scroll():
                sb.setValue(self._landed_bottom_value())
        except RuntimeError:
            # 会话/窗口切换中对象已销毁，放弃本次贴底
            self._bottom_snap_retries_left = 0

    def _schedule_bottom_snap(self, *, wait_for_compact_layout=False):
        """跟随态贴底：投递到事件队列，等布局传播落地后一次贴准。

        🐛 折叠栏抖动修复（2026-10-15，探针 tests/debug/dock_jitter_probe2.py 实测）。
        setFixedHeight 只改尺寸约束，container 实际高度要下一轮 LayoutRequest 才
        传播 → 在 heightChanged 回调里同步贴底，读到的 landed 是上一拍的底 →
        视口内容突跳本拍 delta，下一拍追踪 tick 补偿才弹回。折叠栏贴卡片底，
        每个高度台阶都是一次「凸出-弹回」（实测 dev 0→261→0 循环、16 次翻转）；
        内容超过 viewer MAX_HEIGHT 卡片高度钳停后脉冲消失，抖动随之停止
        （与用户观察一致）。

        时机选择：invokeMethod(QueuedConnection) 是 posted event，与 LayoutRequest
        同队列 FIFO —— 执行顺序 LayoutRequest（布局落地）→ 本任务（贴底）→
        paint（画的是贴底后状态），用户看不到中间帧。
        ⚠️ 实测淘汰的两个替代：
        - 回调内同步贴底：landed 滞后一拍，即本 bug 本身；
        - QTimer.singleShot(0)：零毫秒定时器在窗口系统事件之后才执行，
          中间帧照样被画出来（探针 dev 仍 558/261 脉冲、5 次翻转）；
        - 回调内 invalidate+activate+resize 强制同步落地布局：QWebEngineView
          的大小协商使卡片 sizeHint 相对 viewer 约束滞后一拍，前几拍无效。
        """
        if getattr(self, "_bottom_snap_queued", False):
            return
        self._bottom_snap_retries_left = 2 if wait_for_compact_layout else 0
        self._bottom_snap_queued = True
        QMetaObject.invokeMethod(self, "_snap_bottom_queued", Qt.QueuedConnection)

    def _landed_bottom_value(self) -> int:
        """「已落地」的贴底 value：只认布局已真正落地的内容底。

        滚动条上界会被预抬（高度回调的 delta 增量补偿 / 本类 sizeHint 校正，
        都抢在 Qt 布局传播之前），而 widget 实际高度要下一拍布局周期才落地。
        贴到预抬上界时视口底部露出一帧背景色，布局落地后才被填上 —— 流式
        16ms tick 每拍重复一次，即置底状态下页脚轻微波动、画面不稳的根因
        （2026-10-12 探针 tests/debug/probe_bottom_stick_flash.py 实证：
        贴预抬上界后 value + viewport 超出 container 实际高度 40px+）。

        container.height() 与 widget 实际几何同源同步，用它换算的上界与视口
        可见内容底严格对齐，贴底动作本身不产生任何露白。a88072ea 起
        `_is_view_at_bottom` 判定也换锚本值（预抬「未来底」会把贴底误判
        离底 → away 误置位）；预抬上界仅保留给滚动条 range 本身。布局未
        落地的余量由锚定拍 / `_ensure_at_bottom` 重试链在落地后继续追平。
        """
        scroll_bar = self.chat_scroll_area.verticalScrollBar()
        container = self.chat_scroll_area.widget()
        if container is None:
            return scroll_bar.maximum()
        try:
            landed = container.height() - self.chat_scroll_area.viewport().height()
        except RuntimeError:
            return scroll_bar.maximum()
        return max(0, min(scroll_bar.maximum(), landed))

    def _should_follow_bottom(self) -> bool:
        """程序是否应该把视口拽回底部。

        语义：用户**明确**滚离底部阅读历史时不跟随；除此之外（含视口本来就贴底、
        用户刚发送消息、内容不足一屏）都跟随。

        ⚠️ 所有自动滚底调用点都必须先过这道守卫。此前多处绕过它（见
        `_do_scroll_to_bottom` / `_ensure_at_bottom` 的修改记录），正是
        「流式输出时无法自由阅读」的根因。

        🐛 跳转锁优先级最高：点历史问题跳转后，目标批次重建会进懒渲染队列，
        排空时懒渲染链**无条件**置底，把刚落好的视口拽回底部。跳转本身是
        程序滚动，`away` 置不上（`_on_scroll_changed` 对 `_programmatic_scroll`
        豁免），所以必须由独立锁裁决。锁只作用「自动置底」，不影响用户手动
        滚动与「回到底部」按钮（后者显式解锁）。

        读字段而非调 `_is_jump_scroll_locked()`：本方法被大量 `__new__` 桩实例
        复用（测试载体只挂几个方法），方法调用会 AttributeError，而字段读取
        经 getattr 兜底天然安全。
        """
        if self.__dict__.get("_history_wheel_up"):
            return False
        if self.__dict__.get("_thumb_dragging") or self.__dict__.get("_jump_reading_card") is not None:
            return False
        try:
            until = self._jump_scroll_lock_until
        except (AttributeError, RuntimeError):
            until = 0.0
        if until > 0.0 and time.monotonic() < until:
            return False
        if not self._user_intentionally_away_from_bottom:
            return True
        # 兜底：away 标志与实际位置不一致时以实际位置为准，避免标志卡死
        return self._is_view_at_bottom()

    def _is_jump_scroll_locked(self) -> bool:
        """跳转置底压制是否生效。

        🐛 判据从「固定时间窗」改为「跳转是否仍在进行」：

        - `_is_jump_in_flight()` 为真（分批加载 / 落点收敛链 / 目标卡引用未清）
          → 锁始终有效，并在 `_jump_settle_step` 每拍续期
        - 跳转已结束后，再保留 `JUMP_SCROLL_LOCK_TAIL_MS` 的尾巴，覆盖
          「高度上报晚到」的空档

        固定 3s 的结构性缺陷：大卡片（一份回复 3000px+，几十张卡）懒渲染
        远超 3 秒，锁到期时队列还没排空，排空置底照样把视口拽走 —— 用户
        「消息数高的卡片死活跳不过去」正是撞在这里。改为跟随实际工作量。
        """
        try:
            until = self._jump_scroll_lock_until
        except (AttributeError, RuntimeError):
            return False
        if until <= 0.0:
            return False
        # 硬上限：异常情况下（收敛链卡死 / 目标卡永不销毁）不允许无限压制，
        # 否则「回到底部」以外的自动跟底永久失效。超过即强制解除。
        if time.monotonic() > until + JUMP_SCROLL_LOCK_HARD_CAP_MS / 1000.0:
            self._jump_scroll_lock_until = 0.0
            return False
        if time.monotonic() < until:
            return True
        # 已过尾巴期但仍未结束 → 继续锁（进行中的链会持续续期）
        return self._is_jump_in_flight()

    def _extend_jump_scroll_lock(self) -> None:
        """续期：跳转相关的每一步进展都调用，把尾巴窗口重新推满。"""
        try:
            until = self._jump_scroll_lock_until
        except (AttributeError, RuntimeError):
            # 属性未装配（测试桩）或 wrapper 已析构：无从续期，视为锁未开
            return
        if until <= 0.0:
            return
        self._jump_scroll_lock_until = time.monotonic() + JUMP_SCROLL_LOCK_TAIL_MS / 1000.0

    def _lock_scroll_after_jump(self) -> None:
        """跳转开始时开启置底压制。

        时长为 `JUMP_SCROLL_LOCK_TAIL_MS`（尾巴），由 `_extend_jump_scroll_lock`
        在跳转期间持续续期；跳转结束后自然过期。这样压制窗口与实际工作量
        成正比，不再假设「3 秒一定够」。
        """
        cancel_wheel_animation(self.__dict__.get("chat_scroll_area"))
        self._unlock_scroll_after_jump()
        self._jump_token = object()
        self._bottom_recheck = None
        self._jump_scroll_lock_until = time.monotonic() + JUMP_SCROLL_LOCK_TAIL_MS / 1000.0
        # 撤销进行中的置底请求与 sticky 锚定：它们会在窗口内反复把视口往下拉
        self._pending_scroll_to_bottom = False
        self._bottom_anchor_deadline = 0.0
        try:
            self._scroll_bottom_timer.stop()
            self._bottom_anchor_timer.stop()
        except (AttributeError, RuntimeError):
            pass
        self._ensure_ab_active = False

    def _unlock_scroll_after_jump(self) -> None:
        """解除跳转置底压制（用户显式要求回到底部 / 用户真实滚动时调用）。"""
        self.__dict__.pop("_thumb_release_position", None)
        if self.__dict__.get("_viewport_reading_anchor"):
            self._forget_reading_offset()
        pinned = self.__dict__.get("_jump_reading_card")
        if pinned is not None:
            try:
                pinned.removeEventFilter(self)
            except RuntimeError:
                pass  # 切会话时卡片可能已销毁
        self._jump_token = None
        self._jump_target_card = self._jump_reading_card = None
        self._pending_scroll_to_index = self._pending_scroll_to_batch = None
        self.__dict__.pop("_pending_question_key", None)
        self._jump_settle_left = 0
        self._jump_scroll_lock_until = 0.0

    def _reset_bottom_follow(self):
        """用户明确表达「我要看最新内容」→ 恢复自动跟随。

        调用点：用户点击发送 / 会话加载 / 清空聊天区。不在这里复位的话，
        用户上滚看过历史后再发消息，新回复会因为 away 守卫而不滚底
        —— 表现为「发了消息没反应」。守卫越强，这个复位点就越不能少。

        同时解除跳转置底压制：这些都是「主动要求看最新」的语义，与跳转后
        停留阅读位置的意图相反。跳转锁只该拦「跳转后自发触发的自动置底」。
        """
        cancel_wheel_animation(self.__dict__.get("chat_scroll_area"))
        self._bottom_recheck = None
        self.__dict__.pop("_stream_scroll_position", None)
        self._user_scroll_input_until = 0.0
        self._history_wheel_up = False
        self._user_intentionally_away_from_bottom = False
        _release = getattr(self, "_release_viewport_hold", None)
        if callable(_release):  # 测试桩（只挂部分方法的 __new__ 实例）没有该方法
            _release()
        self._unlock_scroll_after_jump()

    def _update_scroll_to_bottom_button(self):
        """同步「回到底部」浮动胶囊的显隐。

        由滚动条的 valueChanged（用户滚动）与 rangeChanged（内容高度变化）驱动：
        后者覆盖「内容撑高把用户推离底部」这一场景 —— 此时 value 并没变，
        只监听 valueChanged 会漏掉。
        """
        btn = getattr(self, "_scroll_to_bottom_button", None)
        if btn is None:
            return
        try:
            scroll_bar = self.chat_scroll_area.verticalScrollBar()
            # 跟随逻辑按已经排版的内容底对齐。滚动条预留的下一帧高度尚不可读，
            # 若按 maximum 判定，会在仍然贴底时交替触发淡入和淡出。
            away = self._landed_bottom_value() - scroll_bar.value() > SCROLL_JUMP_SHOW_THRESHOLD
            btn.set_visible_pref(away)
        except RuntimeError:
            pass

    def _on_scroll_to_bottom_clicked(self):
        """点击「回到底部」胶囊：恢复跟随并滚到底。

        sticky 900ms 与懒渲染批次结束的 sticky 一致，覆盖后续卡片高度上报
        把视口重新推离底部的那段窗口。

        🐛 必须先解跳转锁：用户显式要求回到底部是最强的意图表达，被 3s
        置底压制拦下会表现为「点了按钮不动」。
        """
        self._unlock_scroll_after_jump()
        self._reset_bottom_follow()
        self._scroll_to_bottom(sticky_ms=900)

    def _scroll_to_bottom(self, sticky_ms: int = 0):
        if sticky_ms > 0:
            self._bottom_anchor_deadline = max(
                self._bottom_anchor_deadline,
                time.monotonic() + sticky_ms / 1000.0,
            )
        # 合并到已经排队的这一拍。连续高度回报不能反复重置 50ms 倒计时。
        if not self._pending_scroll_to_bottom:
            self._bottom_recheck = None
            self._pending_scroll_to_bottom = True
            self._scroll_bottom_timer.start()

    def _calibrate_scroll_on_reshow(self):
        """切回标签页时的滚动校准（由 ``showEvent`` 延迟一拍调用）。

        驻留会话切回（`_restore_kept_session`）无离底阅读位置时也复用：
        滚动条 value 还是上一个会话的残留值，后台静默时又没有高度事件
        兜底贴底。

        背景（离屏 Qt 探针实测）：QStackedWidget 隐藏页里 Qt 完全停更滚动条
        —— ``maximum()`` 冻结在切走时的值、``setValue()`` 被静默钳制
        （``setValue(9999)`` 后 ``value`` 仍为 0），而容器 ``sizeHint()``
        依旧准确。于是切走期间卡片高度增长不会反映到滚动条上，切回的瞬间
        ``value`` 停在旧位置，距底 gap 可达数千 px。

        负责追平的调用点此前不存在：``TabManagerWindow._on_tab_selected``
        只做浮动卡投影/主题补刷/工作台；补渲路径
        （``_render_deferred → showEvent → _schedule_render``）不置
        ``_content_just_loaded``，heightChanged 只走单卡 delta 增量补偿，
        追不上一整段积压。

        away 守卫：切走前用户正在读历史时保持其阅读位置，不打扰。
        """
        if getattr(self, "_is_destroyed", False):
            return
        if not self._should_follow_bottom():
            return
        # 先校正上界（Qt 切回时可能还没算到真实高度），再起 sticky 置底：
        # 复用既有 _maintain_bottom_anchor + _ensure_at_bottom(retries=8) 收敛链，
        # 覆盖补渲期间异步到达的卡片高度。
        self._scroll_max_cache = None
        self._sync_scroll_maximum()
        self._scroll_to_bottom(sticky_ms=900)

    def _do_scroll_to_bottom(self):
        # 窗口已销毁时跳过：避免 QTimer 回调在 closeEvent 之后访问已释放的 chat_scroll_area
        if getattr(self, "_is_destroyed", False):
            return
        if not self._pending_scroll_to_bottom:
            return
        # 🐛 执行前必须过统一守卫（含跳转锁 + away）：本方法直写 setValue，
        # 是全项目最强的置底动作。原来只查 `_pending_scroll_to_bottom` 就动手，
        # 导致任何一次在跳转之前排入的置底请求（发送消息 / 懒渲染排空 /
        # 锚定接力）都会在跳转后照样执行 —— 跳转锁拦不住它，因为锁只挂在
        # `_should_follow_bottom()` 上。这是「跳到最前面又弹回底部」的最后一环。
        if not self._should_follow_bottom():
            self._pending_scroll_to_bottom = False
            return
        # 显式置底 = 用户要看到真正底部：先收回收缩期间的保位空白。
        self._release_viewport_hold()
        scroll_bar = self.chat_scroll_area.verticalScrollBar()
        # sizeHint 校正保留（滚动条 range 需反映真实内容高），但贴底 value
        # 只贴已落地底：布局未落地的余量由下方锚定/重试链追平，不在本拍
        # 抢跑贴上（露白一帧）。
        self._sync_scroll_maximum()
        with self._programmatic_scroll():
            scroll_bar.setValue(self._landed_bottom_value())
            # 再次设置确保卡片高度变化后仍在底部
            scroll_bar.setValue(self._landed_bottom_value())
        # 立即让 rangeChanged / 容器 Resize 接管已落地的高度。等到 150ms
        # 兜底回调再开启，会在锚定结束与回调之间漏掉一帧屏外消息的增高。
        if STREAM_BOTTOM_EVENT_DRIVEN:
            self._ensure_ab_active = True
            self._ensure_ab_active_until = time.monotonic() + 2.4
        self._scroll_diag("do-scroll-to-bottom")
        self._pending_scroll_to_bottom = False
        # 🐛 原此处无条件 `self._user_intentionally_away_from_bottom = False`：
        # 任何一次程序置底都会清空用户的「我在读历史」意图，于是守卫形同虚设
        # （下一次 token 批/工具回调立刻把视口拽回）。away 只由两处驱动：
        #   1. 用户真实滚动 → `_on_scroll_changed` 按 AT_BOTTOM_TOLERANCE 置/复位
        #   2. 用户点击发送 / 切会话 / 清空 → `_reset_bottom_follow`
        # 程序置底本身会触发 valueChanged → _on_scroll_changed → 自动复位 away，
        # 因此这里不需要（也绝不能再）手动复位。
        if self._bottom_anchor_deadline > time.monotonic():
            self._bottom_anchor_timer.start()
        else:
            # 即使anchor到期，也再延迟多次检查，防止多批懒渲染卡片撑开高度导致没到底
            # [P1 步骤6] 盲重试 8 改 2，剩余高度变化由 rangeChanged 事件即时贴底
            _schedule_bottom_recheck(self, 150, retries=2)

    def _ensure_at_bottom(self, retries: int = None):
        """确保滚动条在底部，用于懒渲染卡片高度变化后的二次修正

        Args:
            retries: 剩余重试次数。None（默认）按开关取值：事件驱动 2 拍
                （rangeChanged 接管剩余高度变化），关闭时保持原 8 次 × 300ms。
        """
        # 窗口已销毁时跳过：避免 QTimer.singleShot 回调在 closeEvent 之后
        # 访问已释放的 chat_scroll_area 触发 RuntimeError
        if getattr(self, "_is_destroyed", False):
            return
        # 🐛 原此处有「流式结束 2s 宽限期」例外：用户流式中途上滚后，
        # 结束时的兜底滚底会强行覆盖其阅读位置。用户意图已由
        # `_user_intentionally_away_from_bottom` 精确表达，不需要宽限期来猜。
        if not self._should_follow_bottom():
            return
        # [P1 步骤6] 事件驱动窗口：链活跃期间 rangeChanged 即时贴底；
        # until 与原 8×300ms 同窗（2.4s）作保险丝。
        self._ensure_ab_active = True
        self._ensure_ab_active_until = time.monotonic() + 2.4
        # None 默认值按开关分派（修复 767bdb19 遗留：无参重入 None 流入
        # retries > 0 抛 TypeError，重试链静默中断）
        if retries is None:
            retries = 2 if STREAM_BOTTOM_EVENT_DRIVEN else 8
        scroll_bar = self.chat_scroll_area.verticalScrollBar()
        self._sync_scroll_maximum()
        self._scroll_diag("ensure-at-bottom")
        if not self._is_view_at_bottom():
            with self._programmatic_scroll():
                # 贴已落地底：判定仍用预抬上界（欠贴 → 继续重试），贴则只贴
                # 布局真正落地的高度，消除抢跑露白。
                scroll_bar.setValue(self._landed_bottom_value())
            # 懒渲染可能需要更长时间，延迟再次检查
            # 如果还有重试次数，即使 bottom anchor 过期也继续重试
            if retries > 0:
                _schedule_bottom_recheck(self, 300, retries - 1)
            elif self._bottom_anchor_deadline > time.monotonic():
                _schedule_bottom_recheck(self, 300)

    def _wire_scroll_range_changed(self):
        """[P0 修复] rangeChanged 事件驱动贴底接线：必须在 chat_scroll_area 创建后调用。

        __init__ 早期装配区早于 _setup_ui 对话区创建——兜底装配与
        chat_area_module.build 两分支各自收尾时调用本方法，互斥不重入。
        """
        bar = self.chat_scroll_area.verticalScrollBar()
        bar.rangeChanged.connect(self._align_chat_messages)
        self._align_chat_messages(bar.minimum(), bar.maximum())
        bar.rangeChanged.connect(self._on_scroll_range_changed)
        self._wire_user_scroll_input()

    def _wire_user_scroll_input(self):
        """把「真实用户滚动输入」接入 away 状态机（幂等）。

        away 置位只认这条链（见 `_on_scroll_changed`）：
        - 滚轮 / 触控板：视口由接管器通知，滚动条直接捕获 Wheel 事件。
        - 卡片转发的滚轮：viewer / MessageCard 到边界后直接调
          ``scroll_wheel_to`` 滚外层，**不经过** viewport 过滤器 —— 靠接管器
          上的输入回调补上（漏掉这一条时，鼠标停在卡片上滚轮永远不算用户
          意图，away 永不置位 → 任何内容更新都把视口拽回底部）；
        - 拖滑块 / 点页槽 / 键盘翻页：QAbstractSlider.actionTriggered
          （程序 `setValue` 不触发本信号）。

        背景：旧判据是「非程序的 valueChanged = 用户滚动」。Qt 自己也会挪
        value（切回标签页重算上界、分栏 / 宽度重排、卡片收缩钳制），一次
        误判就置位 away，而 away 只能靠「再次 valueChanged 且贴底」复位
        —— 后台标签页里这两种事件都可能不再发生，标志永久卡死。
        """
        if getattr(self, "_user_scroll_input_wired", False):
            return
        try:
            bar = self.chat_scroll_area.verticalScrollBar()
            bar.installEventFilter(self)
            # 转发路径（卡片转外层）不经事件过滤器，单独挂输入回调
            set_wheel_input_hook(self.chat_scroll_area, self._mark_chat_wheel_input, with_event=True)
            bar.actionTriggered.connect(self._on_scroll_action_triggered)
            bar.sliderPressed.connect(self._on_scroll_slider_pressed)
            bar.sliderReleased.connect(self._on_scroll_slider_released)
            self.chat_scroll_area.viewport().installEventFilter(self)
            self._user_scroll_input_wired = True
        except (AttributeError, RuntimeError):
            # 装配期对象未就绪 / 桩实例：留待下次调用重试
            return

    def _mark_user_scroll_input_if_scroll_bar(self, obj, include_viewport: bool = True) -> None:
        """eventFilter 归属过滤：只有本窗口聊天滚动区收到的输入才算。"""
        try:
            area = self.chat_scroll_area
        except (AttributeError, RuntimeError):
            return
        try:
            # 接管器会在移动前通知宿主。原生滚动条和没有接管器的视口仍由此处兜底。
            if obj is area.verticalScrollBar() or (
                include_viewport and obj is area.viewport() and not has_wheel_input_hook(area)
            ):
                self._mark_user_scroll_input()
        except RuntimeError:
            return

    def _mark_user_scroll_input(self, hold_ms: int = 600) -> None:
        """记录一次真实用户滚动输入，`hold_ms` 内到达的 valueChanged 都算意图。

        600ms 覆盖平滑滚动的 400ms 尾段；连续滚轮会逐拍续期。
        """
        self.__dict__.pop("_thumb_release_position", None)
        if self.__dict__.get("_jump_token") is not None:
            self._unlock_scroll_after_jump()
        # 用户接管视口后立即让开，滚动时不在新消息上叠着旧画面。
        gate = self.__dict__.get("_history_first_paint_controller")
        if gate is not None:
            gate.cancel()
        if self.__dict__.get("_chat_viewport") is not None:
            self.chat_scroll_area.verticalScrollBar().reveal_thumb()
        self._user_scroll_input_until = time.monotonic() + hold_ms / 1000.0

    def _has_recent_user_scroll_input(self) -> bool:
        try:
            until = self._user_scroll_input_until
        except (AttributeError, RuntimeError):
            return False
        return until > 0.0 and time.monotonic() < until

    def _on_scroll_action_triggered(self, _action: int) -> None:
        """滚动条 action 触发 = 键盘翻页 / 点页槽 / 拖滑块等真实交互。"""
        self._history_wheel_up = False
        self._mark_user_scroll_input()

    def _on_scroll_slider_pressed(self) -> None:
        # 拖动期间 value 持续变化且时长不可控，按长窗口续期（松手后收回 600ms）
        self.__dict__.pop("_thumb_drag_range", None)
        self._thumb_dragging = True
        self._history_wheel_up = False
        self._mark_user_scroll_input(hold_ms=10_000)
        self._prepare_history_drag_range()
        if self.__dict__.get("_history_drag_full"):
            bar = self.chat_scroll_area.verticalScrollBar()
            self._thumb_drag_range = (bar.minimum(), bar.maximum())

    def _on_scroll_slider_released(self) -> None:
        self.__dict__.pop("_history_thumb_grip", None)
        self.__dict__.pop("_held_thumb_value", None)
        self._thumb_dragging = False
        self.__dict__.pop("_thumb_drag_range", None)
        self._mark_user_scroll_input()
        bar = self.chat_scroll_area.verticalScrollBar()
        if self._batch_placeholders and 0 < bar.value() and not self._is_view_at_bottom():
            # 下一拍布局可能已受屏外卡片落高影响，松手这一拍的消息位置才是用户落点。
            position = self._viewport_reading_position()
            if position is not None:
                self._thumb_release_position = (self._message_batch, position)
        self._scroll_sync_timer.start(0)

    def _on_scroll_range_changed(self, _mn: int, _mx: int):
        """rangeChanged 事件驱动的贴底跟随（P1 步骤6）。

        终渲染把 maximum 推高时即时贴底（早于原 500ms 盲滚底）；range 未变
        时不空跑。程序预抬 setMaximum 同样触发本 handler，靠 follow 守卫 +
        landed setValue 幂等兑底；实测空转显著则再加节流。
        """
        # [scroll-yank 诊断] 记录上一拍 range，用于识别「上界收缩把视口钳回底部」。
        # QAbstractSlider::setRange 先发 rangeChanged、后钳 value，本回调内读到的
        # bar.value() 还是钳位前的旧值，正好能量出「会被钳掉多少 px」。
        prev_range = self.__dict__.get("_prev_scroll_range")
        self._prev_scroll_range = (_mn, _mx)
        if prev_range is not None and _mx < prev_range[1]:
            try:
                area = self.chat_scroll_area
                bar_now = area.verticalScrollBar()
                if bar_now is None:
                    return
                value = bar_now.value()
            except RuntimeError:
                return
            over = value - _mx
            wheel_up = self.__dict__.get("_history_wheel_up", False)
            reading = self.__dict__.get("_viewport_reading_anchor")
            if over > 0 or (over == 0 and wheel_up) or reading is not None:
                try:
                    viewport = area.viewport()
                    viewport_h = viewport.height() if viewport is not None else 0
                except (AttributeError, RuntimeError):
                    viewport_h = 0
                follow = self._should_follow_bottom()
                reading_target = None
                if reading is not None:
                    try:
                        card, offset = reading
                        if self._is_widget_alive(card) and card.parentWidget() is self.chat_container:
                            corrected = restored_offset(self, offset, card.height())
                            if corrected != offset:
                                offset = corrected
                                self._viewport_reading_anchor = (card, offset)
                            reading_target = max(0, int(card.y()) - int(offset))
                        else:
                            self._forget_reading_offset()
                    except (AttributeError, RuntimeError, TypeError, ValueError):
                        reading_target = None

                # Qt 即将把越界的旧 value 钳到新底。存在消息锚点时，先确保锚点
                # 仍落在有效滚动范围内，后续统一由 _restore_reading_offset 对齐。
                # 只有没有可见卡片锚点时，才退回到距底补偿或收缩垫高策略。
                gap = prev_range[1] - value
                keep_gap = False
                hold = False
                if reading_target is not None:
                    anchor_over = max(0, reading_target - _mx)
                    hold = anchor_over > 0 and not follow
                    if hold:
                        self._hold_viewport_on_shrink(anchor_over, reading_target)
                else:
                    keep_gap = (
                        wheel_up
                        and not self.__dict__.get("_viewport_reading_anchor")
                        and not self.__dict__.get("_thumb_dragging")
                        and self.__dict__.get("_jump_token") is None
                        and 0 < gap <= _mx - _mn
                    )
                    hold = not keep_gap and 0 < over <= max(600, viewport_h) and not follow
                    if keep_gap:
                        with self._programmatic_scroll():
                            set_anchored_value(area, _mx - gap)
                    elif hold:
                        self._hold_viewport_on_shrink(over, value)
                    elif (
                        follow
                        and not self.__dict__.get("_thumb_dragging")
                        and self.__dict__.get("_programmatic_scroll_depth", 0) <= 0
                    ):
                        self._release_viewport_hold()
                # 惰性格式化：loguru 只在记录真正落盘时才 format，关闭 DEBUG 时
                # 连 f-string 的拼接与 5 次 dict.get 都不发生。滚动是高频路径，
                # 每次 range 收缩都走这里。
                logger.debug(
                    "[scroll-yank] 上界收缩 max {}→{} 越界 {}px hold={} keep_gap={} "
                    "gap={}px follow={} away={} depth={}",
                    prev_range[1],
                    _mx,
                    over,
                    hold,
                    bool(keep_gap),
                    gap,
                    follow,
                    self.__dict__.get("_user_intentionally_away_from_bottom"),
                    self.__dict__.get("_programmatic_scroll_depth"),
                )
        if self.__dict__.get("_thumb_dragging"):
            previous = self.__dict__.get("_thumb_drag_range")
            if previous is not None:
                self._thumb_drag_range = (_mn, _mx)
                grip = self.__dict__.get("_history_thumb_grip")
                if grip:
                    self._align_held_history_thumb(grip[0], grip)
                    return
                old_min, old_max = previous
                if old_max > old_min:
                    # Qt 先发 rangeChanged 再钳 value。按住长历史的滑块时保持轨道位置。
                    bar = self.chat_scroll_area.verticalScrollBar()
                    fraction = (bar.sliderPosition() - old_min) / (old_max - old_min)
                    with self._programmatic_scroll():
                        bar.setValue(round(_mn + fraction * (_mx - _mn)))
            return
        if self.__dict__.get("_jump_reading_card") is not None:
            # 卡片 Move 可能先于 Qt 更新滚动上界，那一拍只能贴到旧上界。
            # rangeChanged 仍在布局提交内，用新范围立即补齐，不能等定时器（绘制可能先到）。
            self._realign_history_question()
        elif self.__dict__.get("_viewport_reading_anchor"):
            self._restore_reading_offset()
        else:
            self._follow_landed_bottom()
        self._scroll_diag("range-changed")

    def _follow_landed_bottom(self) -> None:
        """在滚动上界与容器几何都落地的这一拍贴底。"""
        if not STREAM_BOTTOM_EVENT_DRIVEN or self._is_destroyed:
            return
        now = time.monotonic()
        if self._ensure_ab_active:
            # 长历史的高度可异步上报数秒，按实际布局活动续期。
            self._ensure_ab_active_until = now + 2.4
        elif self._bottom_anchor_deadline <= now:
            return
        if self._should_follow_bottom() and not self._is_jump_scroll_locked():
            bar = self.chat_scroll_area.verticalScrollBar()
            landed = self._landed_bottom_value()
            if bar.value() != landed:
                with self._programmatic_scroll():
                    bar.setValue(landed)

    def _maintain_bottom_anchor(self):
        # 窗口已销毁时跳过：避免 _bottom_anchor_timer 回调在 closeEvent 之后
        # 访问已释放的 chat_scroll_area 触发 RuntimeError
        if getattr(self, "_is_destroyed", False):
            return
        # 🐛 跳转锁期间不锚定：本方法是 sticky 置底的逐拍驱动，
        # 无条件 setValue(landed_bottom)，跳转后会把视口逐拍往下拉。
        # 上锁时已 stop 本 timer，这里再兜一层（timer 可能在锁生效前已 start）。
        if self._is_jump_scroll_locked():
            self._bottom_anchor_deadline = 0.0
            return
        # 🐛 away 守卫：sticky 窗口内用户滚离底部时，`_scroll_bottom_timer` 被
        # 停但本 timer 不停，逐拍 setValue(landed_bottom) 把视口拽回底部——
        # 与 `_do_scroll_to_bottom` 的 away 守卫（同款判据）不对齐的漏网。
        # 拦截时清 deadline 并停 timer；用 _scroll_diag 节流记录（每秒一条）。
        if not self._should_follow_bottom():
            self._bottom_anchor_deadline = 0.0
            self._bottom_anchor_timer.stop()
            self._scroll_diag("anchor-away", throttle=1.0)
            return
        if self._bottom_anchor_deadline <= time.monotonic():
            self._bottom_anchor_deadline = 0.0
            # 🐛 anchor 到期 ≠ 卡片高度稳定：WebEngine 高度异步上报可能晚于
            # sticky 窗口（大会话/慢机器常态），视口随后被顶离底部且无人再
            # 追平 → 「加载历史会话偶尔停在消息列表中间」。到期接力与非
            # sticky 路径（_do_scroll_to_bottom else 分支）同款的
            # _ensure_at_bottom 兜底窗口；away 守卫保证不打扰用户主动阅读。
            _schedule_bottom_recheck(self, 150, retries=8)
            self._scroll_diag("anchor-expired", throttle=1.0)
            return
        scroll_bar = self.chat_scroll_area.verticalScrollBar()
        # 🐛 原此处直接 setValue(scroll_bar.maximum())：卡片 setFixedHeight 后 Qt
        # 的 maximum 要下一轮事件循环才更新，锚定期一直拿旧上界置底 → 追不上
        # 终渲染的高度暴涨。与 _do_scroll_to_bottom 对齐，先用 sizeHint 校正上界。
        # sizeHint 校正保留，贴底 value 换已落地底（同 _do_scroll_to_bottom）。
        self._sync_scroll_maximum()
        with self._programmatic_scroll():
            scroll_bar.setValue(self._landed_bottom_value())
        self._bottom_anchor_timer.start()
        self._scroll_diag("anchor")
