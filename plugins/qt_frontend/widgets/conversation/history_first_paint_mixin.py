# -*- coding: utf-8 -*-
"""历史会话首屏揭示 Mixin（OpenAIChatToolWindow 拆分 1/N）。

状态机本体在 ``plugins/qt_frontend/widgets/history_first_paint.py``（只认宿主采集的状态），
本 Mixin 只做宿主胶水：给遮罩找父控件、采集「屏内落地度 + 首屏几何 + 贴底」、
揭示时补一次贴底。仅历史重建等待首屏，驻留恢复直接过渡。
"""

from __future__ import annotations

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QProcess
from PyQt5.QtGui import QPixmap

from .constants import STREAM_BOTTOM_EVENT_DRIVEN
from ..history_first_paint import HistoryFirstPaintGate, capture_chat_frame
from ..servo_features import session_rows_enabled


def _message_card_cls():
    """取 MessageCard 类；优先取 ``plugins.qt_frontend.main_widget.MessageCard``（测试 patch 点）。"""
    import sys

    mw = sys.modules.get("plugins.qt_frontend.main_widget")
    cls = getattr(mw, "MessageCard", None) if mw is not None else None
    if cls is not None:
        return cls
    from ..message_card import MessageCard

    return MessageCard


class HistoryFirstPaintMixin:
    # ── 历史会话首屏一次揭示（2026-11-28）──────────────────────────
    def _history_first_paint_gate(self) -> HistoryFirstPaintGate:
        """惰性装配首屏揭示状态机（无属性依赖，可安全用于 __new__ 测试桩）。"""
        gate = self.__dict__.get("_history_first_paint_controller")
        if gate is None:
            gate = HistoryFirstPaintGate(
                cover_parent=self._history_first_paint_cover_parent,
                state_provider=self._history_first_paint_state,
                on_reveal=self._reveal_history_first_paint,
                parent=self,
            )
            self.__dict__["_history_first_paint_controller"] = gate
        return gate

    def _history_first_paint_cover_parent(self):
        """遮罩父控件 = 聊天滚动区 viewport（盖住内容区，随窗口尺寸自适应）。"""
        try:
            return self.chat_scroll_area.viewport()
        except (AttributeError, RuntimeError):
            return None

    def _capture_session_frame(self, target_id: str) -> QPixmap | None:
        """在旧卡片摘除前取一帧。连续切换时不把未排好的中间会话带到下一屏。"""
        if self.__dict__.get("_displayed_session_id") in (None, target_id):
            return None
        try:
            if self._history_first_paint_gate().is_waiting:
                return None
            viewport = self._history_first_paint_cover_parent()
            if viewport is not None:
                return capture_chat_frame(viewport)
        except Exception as exc:
            logger.debug(f"[first-paint] 跳过旧会话快照: {exc}")
        return None

    def _begin_history_first_paint(self, session_id, previous_frame: QPixmap | None = None) -> None:
        """历史重建开始：上罩并等待首屏就绪。失败一律静默（不得影响会话显示）。"""
        try:
            self._history_first_paint_gate().begin(session_id, previous_frame)
        except Exception as exc:  # noqa: BLE001 — 观感增强失败不得影响加载主链
            logger.debug(f"[first-paint] 开始等待失败: {exc}")

    def _cancel_history_first_paint(self) -> None:
        """撤销当前等待（切会话 / 清理）。未激活时零开销。"""
        gate = self.__dict__.get("_history_first_paint_controller")
        if gate is None:
            return
        try:
            gate.cancel()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[first-paint] 取消等待失败: {exc}")

    def _history_first_paint_theme_changed(self) -> None:
        """主题切换：等待中的遮罩就地重刷配色（未激活时零开销）。"""
        gate = self.__dict__.get("_history_first_paint_controller")
        if gate is None:
            return
        try:
            gate.on_theme_changed()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[first-paint] 遮罩重刷主题失败: {exc}")

    def _reveal_history_first_paint(self, stick_bottom: bool = True) -> None:
        """揭示动作：屏内正文已落地，补一次贴底锁住落点（屏外落高由既有贴底链兜住）。"""
        if not stick_bottom:
            return
        try:
            if getattr(self, "_user_intentionally_away_from_bottom", False):
                return
            self._scroll_to_bottom(sticky_ms=600)
            watch = getattr(self.chat_container, "_servo_scroll_watch", None)
            if watch is not None and self.chat_container.__dict__.get("_adaptive_rows"):
                watch.close_opening(self._history_first_paint_gate())
        except (AttributeError, RuntimeError):
            pass

    def _history_first_paint_state(self):
        """采集就绪判定输入。

        返回 None = 几何不可用（窗口未完成布局 / 离屏），状态机只等硬超时。

        只统计**当前视口内**的卡片：屏外（上方的旧消息）继续后台落高，不参与
        判定 —— 否则「等整段历史加载完」会把揭示无限推迟（spec：屏外不阻塞）。

        屏内某卡是否落地取 ``MessageCard.is_layout_height_settled()``（正文已
        呈现 + 高度已提交布局），**不用** ``_lazy_rendered`` 当完成信号：它只
        代表 viewer 已建，正文与高度都可能还在路上。该标志仅作反面信号（未置位
        = viewer 还没派发），用于禁止「长时间静止」兜底误判。
        """
        try:
            session = self.session_manager.get_current_session()
            session_id = getattr(session, "session_id", None) if session else None
        except (AttributeError, RuntimeError):
            session_id = None
        try:
            area = self.chat_scroll_area
            layout = self.chat_layout
            viewport = area.viewport()
            bar = area.verticalScrollBar()
            viewport_top = int(bar.value())
            viewport_height = int(viewport.height())
        except (AttributeError, RuntimeError, TypeError):
            return None
        if viewport_height <= 0:
            return None  # 窗口几何没就绪（最小化/离屏）：下一拍再看
        try:
            at_bottom = bool(self._is_view_at_bottom())
        except (AttributeError, RuntimeError):
            at_bottom = False
        away = bool(getattr(self, "_user_intentionally_away_from_bottom", False))
        viewport_bottom = viewport_top + viewport_height
        try:
            container = area.widget()
            layout_height = int(container.height()) if container is not None else 0
        except (AttributeError, RuntimeError, TypeError):
            container = None
            layout_height = 0

        from ..history_span import HistorySpan
        from .reading_position_mixin import _chat_layout_widgets

        visible_placeholder = False
        visible_cards = 0
        pending_cards = 0
        offscreen_pending = False
        opening_pending = False
        opening_ready = False
        opening_launch = False
        unrendered_cards = 0
        signature = []
        card_cls = _message_card_cls()
        try:
            for widget in _chat_layout_widgets(
                layout, viewport_top, viewport_bottom - 1, self.__dict__.get("_batch_placeholders")
            ):
                if isinstance(widget, HistorySpan):
                    # 只算与视口有实际交集的占位。屏外历史继续按需加载。
                    top = widget.y()
                    if top < viewport_bottom and top + widget.height() > viewport_top and not widget.isHidden():
                        visible_placeholder = True
                        pending_cards += 1
                        unrendered_cards += 1
                    continue
                if not isinstance(widget, card_cls):
                    continue
                top = int(widget.y())
                height = int(widget.height())
                # 首组共享同一表面，尺寸到达与正文提交可以相隔多拍。只让在途的首组
                # 退出两拍快揭路径，分开计算启动与排版时长，滚轮始终可以接管。
                handle = widget.__dict__.get("_opening_cover")
                cover = handle() if handle else None
                awaiting = cover is not None and not sip.isdeleted(cover) and not cover.isHidden()
                opening_pending |= awaiting
                if handle and not opening_ready:
                    viewer = widget.__dict__.get("viewer")
                    opening_ready = bool(getattr(viewer, "_is_js_ready", False))
                    if awaiting and not opening_ready and not opening_launch and session_rows_enabled():
                        process = getattr(viewer, "_process", None)
                        opening_launch = (
                            isinstance(process, QProcess) and not sip.isdeleted(process)
                            and not getattr(process, "remote", False) and not getattr(process, "retiring", False)
                            and process.state() in (QProcess.ProcessState.Starting, QProcess.ProcessState.Running)
                        )
                if top + height <= viewport_top or top >= viewport_bottom:
                    if not offscreen_pending:
                        offscreen_pending = not widget.is_layout_height_settled()
                    continue  # 不等这张卡；仅防止误把分批落高之间的间隙当成静止
                visible_cards += 1
                # 首屏几何用**屏幕坐标**（容器 y − 滚动值）而非容器绝对 y：
                # 上方旧卡片落高会把屏内卡片整体下移，贴底跟随让它们在屏幕上
                # 原地不动 —— 只有屏幕位置才是用户真正看到的「稳定」。
                signature.append((id(widget), height, top - viewport_top))
                try:
                    settled = not awaiting and bool(widget.is_layout_height_settled())
                except (AttributeError, RuntimeError):
                    settled = False
                if settled:
                    continue
                pending_cards += 1
                viewer = getattr(widget, "viewer", None)
                # JS 就绪只代表骨架可用。首份正文高度提交前，40px 起步值和
                # 回收时钉住的占位都可能连续多帧静止，不能据此提前撤罩。
                if getattr(widget, "role", None) != "user" and (
                    not getattr(widget, "_lazy_rendered", False)
                    or not getattr(viewer, "_is_js_ready", True)
                    or getattr(widget, "_layout_height_pinned", False)
                    or (
                        getattr(widget, "_viewer_async_height", False)
                        and getattr(widget, "_last_applied_viewer_height", 40) == 40
                        and getattr(viewer, "_last_reported_target", None) != 40
                    )
                ):
                    unrendered_cards += 1
        except (AttributeError, RuntimeError, TypeError):
            return None
        # 尾部真实卡片连续铺满视口时，上方旧卡落高只改变文档坐标。
        # 要求滚动值、Qt 上界和容器实际高度同时贴底，排除预抬上界与未落地布局。
        from ..modules.chat_area_module import ChatMessageLayout

        batches = self.__dict__.get("_batch_cards")
        fills_bottom = False
        if (
            STREAM_BOTTOM_EVENT_DRIVEN
            and isinstance(layout, ChatMessageLayout)
            and self._should_follow_bottom()
            and signature
            and pending_cards == 0
            and not self.__dict__.get("_loading_session")
            and batches
            and batches[-1]
            and signature[-1][0] == id(batches[-1][-1])
            and viewport_top == bar.maximum() == layout_height - viewport_height
        ):
            gap = max(0, layout.spacing())
            _, last_height, last_top = signature[-1]
            # 短会话也可以两拍揭示。首尾均在屏内、没有占位且所有卡片已提交时，
            # 列表顶部的空白来自底对齐，无需再等屏外卡片的静默窗口。
            complete = (
                viewport_top == 0
                and not offscreen_pending
                and not self.__dict__.get("_batch_placeholders")
                and bool(batches[0])
                and signature[0][0] == id(batches[0][0])
                and len(signature) == layout.count()
            )
            fills_bottom = (
                (signature[0][2] <= gap if viewport_top > 0 else complete)
                and last_top + last_height == viewport_height - layout.contentsMargins().bottom()
                and all(
                    top == prev_top + prev_height + gap
                    for (_, prev_height, prev_top), (_, _, top) in zip(signature, signature[1:])
                )
            )
        pinned = self.__dict__.get("_jump_reading_card")
        reading_target = pinned.y() - self.__dict__.get("_jump_reading_offset", 0) if (
            pinned is not None and self._is_widget_alive(pinned)
        ) else None
        at_reading_position = reading_target is not None and viewport_top == max(0, min(bar.maximum(), reading_target))
        fills_reading = False
        if (
            isinstance(layout, ChatMessageLayout) and at_reading_position
            and reading_target == viewport_top and pinned is not None
            and container is not None and pinned.parentWidget() is container
            and 0 < viewport_top < bar.maximum() == layout_height - viewport_height
            and signature and pending_cards == 0
            and not opening_pending and not self.__dict__.get("_loading_session")
            and any(card_id == id(pinned) and top < viewport_height and top + height > 0
                    for card_id, height, top in signature)
        ):
            # 不依赖屏外总高度静止，但不能用占位、未落地上界或半屏内容充当已就绪首屏。
            gap = max(0, layout.spacing())
            _, last_height, last_top = signature[-1]
            fills_reading = (
                signature[0][2] <= gap and last_top + last_height >= viewport_height - gap
                and all(top == prev_top + prev_height + gap
                        for (_, prev_height, prev_top), (_, _, top) in zip(signature, signature[1:]))
            )
        if visible_placeholder and (at_bottom or at_reading_position):
            # 一屏放得下时滚动条不会发 valueChanged。复用滚动同步，在布局遍历结束后补建。
            if not self._scroll_sync_timer.isActive():
                self._scroll_sync_timer.start(0)
        return {
            "session_id": session_id,
            "at_reading_position": at_reading_position,
            "visible_cards": visible_cards,
            "pending_cards": pending_cards,
            "offscreen_pending": offscreen_pending,
            "settled_bottom_viewport": fills_bottom and not opening_pending,
            "settled_reading_viewport": fills_reading,
            "opening_pending": opening_pending,
            "opening_ready": opening_ready,
            "opening_launch": opening_launch,
            "unrendered_cards": unrendered_cards,
            "at_bottom": at_bottom,
            # 恢复阅读位置也会设置 away。用户主动滚动会解除定位锁，届时才应立即撤罩。
            "away": away and pinned is None,
            # 屏内几何：揭示后用户看到的就是这几张卡，它们的屏幕位置不变才算稳定
            "visible_geometry": (viewport_height, tuple(signature)),
            # 整屏内容高度：屏外卡片落高会改它；揭示时它必须已静止（否则顶走可见内容）
            "layout_height": layout_height,
        }
