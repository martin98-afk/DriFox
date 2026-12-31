"""历史节点跳转、问题定位、滚动锚点和扩展可见范围。"""

from __future__ import annotations

import sys
import time
from typing import Optional

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import Qt, QThread, QTimer
from PyQt5.QtWidgets import QStyle, QStyleOptionSlider

from ...dependencies import engine_messages
from ...utils import memory_governor
from ...utils.scroll_tuning import set_anchored_value
from ..chat_viewport import reading_bounds, restored_offset
from ..message_card import MessageCard
from ..question_edge_navigator import locate_question_batch, question_previews
from ..ui_helpers import build_node_preview_from_session
from .constants import JUMP_SETTLE_INTERVAL_MS, JUMP_SETTLE_MAX_TRIES
from .message_batches_mixin import _defer_placeholder_layout
from .window_host import ConversationHost


class HistoryNavigationMixin(ConversationHost):
    def _update_node_preview(self):
        preview = self.__dict__.get("node_preview")
        if preview is None or memory_governor._is_sip_deleted(preview):
            return
        if QThread.currentThread() != preview.thread():
            # 后台保存完成也会经过这里。读取视图状态和刷新导航都交回主线程。
            preview.refreshRequested.emit()
            return

        self._update_history_questions_badge()
        if preview.isHidden():
            return
        session = self.session_manager.get_current_session()
        if not session:
            preview.clear_nodes()
            return
        version = (session.session_id, id(session), session._messages_version)
        if preview._session_version == version:
            return
        preview.update_nodes(build_node_preview_from_session(session, engine_messages.content_to_text, max_len=30))
        preview._session_version = version

    def _scroll_to_target_node_index(self, target_index: int, target_batch_index=None, *, question_key=None):
        """
        滚动到指定节点索引的位置。如果目标卡片未渲染，先加载历史批次。

        Args:
            target_index: 目标节点索引（0-based）
        """
        session = self.session_manager.get_current_session()
        if not session:
            return

        # 🐛 先上跳转锁再走任何分支：目标批次不在已加载窗口时，本方法会转去
        # `_load_history_to_index` 分批 prepend，最终由 `_scroll_to_pending_target`
        # 落地。那条路径**不经过** `_locate_and_scroll_to_batch`，历史上因此从未
        # 上锁 → 落点后懒渲染排空照样把视口拽回底部（「跳转后一帧看到目标，
        # 加载完又跑到底」的真机主路径：长会话跳靠前的历史问题必走这里）。
        self._lock_scroll_after_jump()

        # 将节点索引转换为 _message_batch 索引（与 build_node_preview_data 对齐）
        if target_batch_index is None:
            target_batch_index = self._get_batch_index_from_node_index(target_index)
        if target_batch_index < 0:
            logger.warning(f"[NodePreview] Cannot find batch for target_index={target_index}")
            return

        # 检查目标 batch 是否已经加载（可见）
        if target_batch_index >= self._visible_batch_start:
            # 已加载，直接滚动到目标位置
            self._scroll_to_batch_index(target_batch_index, node_index=target_index)
            return

        # 需要加载更多历史批次
        # 计算需要加载的起始位置（预留一些缓冲批次）
        new_start = max(0, target_batch_index - self._incremental_visible_batch_count // 2)

        # 标记要滚动的目标索引，以便加载完成后使用
        self._pending_scroll_to_index = target_index
        self._pending_scroll_to_batch = target_batch_index
        self._pending_question_key = question_key

        # 加载历史批次到目标位置
        self._load_history_to_index(new_start)

    def _load_history_to_index(self, target_batch_start: int):
        """
        加载历史批次直到到达目标 batch 起始位置

        Args:
            target_batch_start: 目标批次起始索引
        """
        token = self.__dict__.get("_jump_token")
        if target_batch_start >= self._visible_batch_start:
            # 已经到达目标位置，滚动到目标节点
            self._scroll_to_pending_target()
            return

        # 分拍插入等高占位，保留取消与二次点击的机会。到达目标后由统一定位入口建卡。
        step = max(1, int(getattr(self, "_incremental_visible_batch_count", 8) or 8))
        self._extend_jump_scroll_lock()
        old_start = self._visible_batch_start
        chunk_start = max(target_batch_start, old_start - step)
        if chunk_start < old_start:
            scroll_bar = self.chat_scroll_area.verticalScrollBar()
            previous_value = scroll_bar.value()
            previous_height = self.chat_container.sizeHint().height()
            self._prepend_history_batches(chunk_start, old_start, eager_height=0)

            def _restore_prepend_anchor():
                if token is not self.__dict__.get("_jump_token"):
                    return
                try:
                    new_height = self.chat_container.sizeHint().height()
                    delta = max(0, new_height - previous_height)
                    # 上界可能还没传播：先校正，否则 setValue 会被钳到旧上界
                    self._scroll_max_cache = None
                    self._sync_scroll_maximum()
                    if delta:
                        # 包 _programmatic_scroll：程序补偿不得被记成用户滚离底部
                        with self._programmatic_scroll():
                            scroll_bar.setValue(previous_value + delta)
                except RuntimeError:
                    pass

            QTimer.singleShot(0, _restore_prepend_anchor)

            # 延迟检查是否需要继续加载（使用 QTimer.singleShot 避免重复）
            def continue_load():
                if token is self.__dict__.get("_jump_token"):
                    self._load_history_to_index(target_batch_start)

            QTimer.singleShot(8, continue_load)

    def _scroll_to_pending_target(self):
        """滚动到待处理的目标节点"""
        if self._pending_scroll_to_index is None:
            return

        target_index = self._pending_scroll_to_index
        target_batch_index = self._pending_scroll_to_batch
        self._pending_scroll_to_index = None
        self._pending_scroll_to_batch = None

        question_key = self.__dict__.pop("_pending_question_key", None)
        if question_key is not None:
            target_batch_index = locate_question_batch(
                self._message_batch, question_key, batch_index=self.__dict__.get("_question_batch_index")
            )
            if target_batch_index is None:
                return
            if target_batch_index < self._visible_batch_start:
                self._scroll_to_target_node_index(target_index, target_batch_index, question_key=question_key)
                return
        elif target_batch_index is None:
            target_batch_index = self._get_batch_index_from_node_index(target_index)

        if target_batch_index < 0:
            return

        if not self._locate_and_scroll_to_batch(target_batch_index):
            logger.warning(f"[NodePreview] Card not found after history load, index={target_index}")

    def _restore_batch_ui(self, batch_idx: int) -> bool:
        """把已卸载（只留等高占位）的批次原位重建为卡片。

        虚拟滚动卸载离屏批次后把 `_batch_cards[idx]` 置 None、布局里换成等高
        占位 —— 此时跳转定位既在卡片表里找不到、遍历布局也只剩占位，于是直接
        放弃跳转（真机表现：刚跳到过顶部、底部批次被全部卸载后，再点「最后一
        个历史问题」毫无反应）。这里按占位原位重建**单批**，高度由
        `_apply_placeholder_height` 守恒，定位后视口不漂。

        Returns:
            是否重建出卡片。
        """
        if getattr(self, "_is_virtual_recycling", False):
            return False
        if not (0 <= batch_idx < len(self._batch_cards)) or self._batch_cards[batch_idx] is not None:
            return False
        message_batch = getattr(self, "_message_batch", None) or []
        if batch_idx >= len(message_batch) or not message_batch[batch_idx]:
            return False
        self._expand_history_at(batch_idx)
        ph = self._batch_placeholders.get(batch_idx)
        if ph is None:
            return False
        # [T29] 活性守卫：同 _recycle/_restore 两处，已析构占位不可访问。
        if not self._is_widget_alive(ph):
            return False
        anchor = self.chat_layout.indexOf(ph)
        if anchor < 0:
            return False
        with _defer_placeholder_layout(self):
            self._render_message_to_card(
                message_batch[batch_idx : batch_idx + 1],
                batch_offset=batch_idx,
                anchor_layout_index=anchor,
            )
        return bool(self._batch_cards[batch_idx])

    def _materialize_placeholder_batches_for_rebuild(self) -> int:
        """结构重排（删除轮次/清幽灵插话）前，把所有「已卸载留占位」的批次原位实化为卡片。

        为什么必须这么做（2026-11-08 真机：删除+撤销后用户气泡永久丢失 / 顺序错乱）：
        `_rebuild_batch_cards_from_layout` 按「布局存活卡顺序」重排 `_batch_cards`，
        隐含前提是布局内容 == 批次全量。虚拟滚动下大量批次处于卸载态（只有等高
        占位没有卡），且所有重建路径（`_restore_placeholders_in_viewport` /
        `_recycle_out_of_view_batches` 第 1.5 步 / `_restore_batch_ui`）都以
        「占位存在」为触发条件。重排把占位全摘掉之后：

        1. 卸载批次数据槽位变 ``None`` 且无占位 → 永远失去重建入口（该批次
           的用户气泡/回复永久丢失）；
        2. 存活卡被按顺序塞进前面空出的槽位 → ``_message_index`` /
           ``_round_index`` 整体错位，后续回收按错位下标销毁别人的卡
           （丢失扩大）、跳转与撤销定位全部打偏。

        删除 UI 前先原位建卡（<1ms/张，删除是低频操作），让重排前提重新成立。

        Returns:
            实化的批次数（0 = 无占位，无需处理）。
        """
        # 🛡️ 经 __dict__ 直读：测试用 __new__ 桩实例上 getattr 走 sip 属性转发会
        # 抛 RuntimeError（见 _safe_instance_attr 注释），不能裸读属性。
        placeholders = self._safe_instance_attr(self, "_batch_placeholders")
        if not placeholders:
            return 0
        restored = 0
        for batch_idx in sorted(placeholders.keys()):
            if self._restore_batch_ui(batch_idx):
                restored += 1
        if restored:
            logger.debug(f"[virtual-scroll] 结构重排前实化 {restored} 个占位批次（防卸载批次永久丢失）")
        return restored

    def _locate_and_scroll_to_batch(self, batch_index: int) -> bool:
        """把视口定位到指定批次的 user 卡片顶部（全项目唯一跳转落点）。

        Args:
            batch_index: `_message_batch` 下标。

        Returns:
            是否找到目标卡片并发起了定位。

        为什么必须收敛成公共出口：三处调用点（历史问题弹窗 / 节点预览 / 分页
        历史加载后定位）此前各自复制了一段「查 `_batch_cards` → 回退扫布局 →
        `setValue(card.y())`」，重复的不只是代码，还有三个共同缺陷：

        1. **同栈读 y 是陈旧几何**。卡片刚建/刚重建时布局尚未传播，
           `card.y()` 还是插入前的值（探针实测 0，收敛后 1232）→ 第一次跳转
           差出上千 px，用户必须再点一次才到对的位置。
        2. **没有收敛复核**。卡片重建走懒渲染，之后 viewer 高度异步上报会持续
           改变上方内容总高，落点跟着漂。单次 `setValue` 之后就没人管了。
        3. **不做钳制**。`card.y()` 可能超过当前 `maximum`（高度还没上报完），
           `setValue` 会被 Qt 静默钳到旧上界。

        修复方式：发起定位后挂一个短收敛链（`_schedule_jump_settle`），逐拍重读
        几何并补正，直到两次落点一致或预算耗尽。全部 `setValue` 包
        `_programmatic_scroll`，不得被误判成用户滚离底部。
        """
        if not (0 <= batch_index < len(self._batch_cards)):
            return False

        # 🐛 目标批次已卸载（只剩占位）时先原位重建。历史实现只在
        # `_scroll_to_batch_index` 里调 `_restore_batch_ui`，而
        # `_scroll_to_pending_target`（分批加载完成后落地）直接调本方法 ——
        # 目标批次在加载途中被虚拟滚动回收时，两条查找路径全部落空，
        # 于是静默失败（真机日志 `[NodePreview] Card not found after history
        # load, index=0`：跳最前面的消息永远失败）。
        # 收进公共出口后，所有调用点自动获得重建能力。
        card = self._ensure_question_card(batch_index)
        if card is None:
            return False

        self._start_question_card_jump(card)
        return True

    def _ensure_question_card(self, batch_index):
        """按提问身份复用或原位恢复用户卡。切回会话只需建卡，不发起滚动。"""
        card = self._find_jump_target_card(batch_index)
        if card is None and self._restore_batch_ui(batch_index):
            card = self._find_jump_target_card(batch_index)
        if card is None and batch_index >= self._visible_batch_start:
            card = self._rebuild_missing_question_card(batch_index)
        return card

    def _rebuild_missing_question_card(self, batch_index):
        """窗口内出现空洞时，在后继卡片或占位之前补回目标提问。"""
        batch = self._message_batch[batch_index]
        if not batch or batch[0].get("role") != "user" or self.__dict__.get("_is_virtual_recycling"):
            return None
        if any(
            self._is_widget_alive(w) and self.chat_layout.indexOf(w) >= 0 for w in self._batch_cards[batch_index] or ()
        ):
            # 存活卡由回收器管理。不能覆盖其登记，否则会生成重复气泡。
            return None
        owners = {w: i for i, w in self._batch_placeholders.items()}
        anchor = self.chat_layout.count()
        for pos in range(anchor):
            widget = self.chat_layout.itemAt(pos).widget()
            owner = owners.get(widget, getattr(widget, "_message_index", None))
            if isinstance(owner, int) and owner >= batch_index:
                anchor = pos
                break
        # 查找已排除本轮全部存活用户卡。清除过期登记，渲染器才能按原位置建卡。
        self._batch_cards[batch_index] = None
        self._render_message_to_card([batch], batch_offset=batch_index, anchor_layout_index=anchor)
        return self._find_jump_target_card(batch_index)

    @staticmethod
    def _reading_message_key(message):
        # 优先用消息创建时间 timestamp 标识「同一条消息」：流式 partial 的
        # ts_ms 与 content 每次追加都会变，只有 timestamp 建消息后不变。
        # 带 ts_ms/content hash 的旧口径会让后台仍在输出的会话切回时位置 key
        # 失配 → 阅读位置不恢复（切回后台运行中会话时位置漂移）。
        role = message.get("role")
        timestamp = message.get("timestamp")
        if isinstance(timestamp, str) and timestamp:
            return (role, timestamp)
        ts_ms = message.get("ts_ms")
        if isinstance(ts_ms, (int, float)) and not isinstance(ts_ms, bool) and ts_ms > 0:
            return (role, int(ts_ms))
        content = message.get("content")
        if isinstance(content, list):
            content = tuple(
                block["text"] for block in content if isinstance(block, dict) and isinstance(block.get("text"), str)
            )
        return (role, hash(content) if isinstance(content, (str, tuple)) else None)

    def _start_question_card_jump(self, card, offset=None):
        self._lock_scroll_after_jump()
        self._jump_reading_card = card
        # 主动跳转时把卡片落在标题栏下方，恢复阅读位置时沿用保存的偏移。
        session_bar = self.__dict__.get("_session_bar")
        self._jump_reading_offset = getattr(session_bar, "message_overlap", 0) if offset is None else offset
        # 上下两批高度互相抵消时容器尺寸可保持不变，目标卡的 Move 才是实际落点。
        if card.parentWidget() is self.chat_container:
            card.installEventFilter(self)
        self._jump_target_card = card
        self._jump_settle_left = JUMP_SETTLE_MAX_TRIES
        self._jump_settle_last_geom = None
        # 先上锁再落点：落点本身是程序滚动，紧接着的懒渲染排空/锚定重试
        # 都必须被压住，否则视口会被拽回底部
        self._apply_jump_target_now()
        self._schedule_jump_settle()

    def _remember_reading_offset(self, placeholder, *, prefer_bottom: bool = False) -> int | None:
        """保留当前阅读锚点。视口上沿落在待替换的占位内时，将偏移交给新卡。"""
        if (
            self.__dict__.get("_viewport_reading_anchor")
            or self.__dict__.get("_thumb_dragging")
            or not self.__dict__.get("_user_intentionally_away_from_bottom")
            or self.__dict__.get("_jump_token") is not None
            or not self.chat_container.isVisible()
        ):
            return
        bar = self.chat_scroll_area.verticalScrollBar()
        origin = bar.value()
        if origin == 0:
            return
        top, bottom = reading_bounds(self, origin)
        if self._is_widget_alive(placeholder) and placeholder.isVisible():
            offset = placeholder.y() - top
            # 上沿也可能正好落在两行之间，保留下一个占位到上沿的间距。
            if -placeholder.height() < offset <= max(0, self.chat_layout.spacing()):
                return placeholder.y() - origin
        layout = self.chat_layout
        if callable(getattr(type(layout), "message_widgets", None)):
            # 大步滚动跨过候选区时，按最新坐标重选。成员顺序由布局失效机制维护。
            members = layout.message_widgets()
            candidates = reversed(members) if prefer_bottom else members
        else:
            indices = range(layout.count() - 1, -1, -1) if prefer_bottom else range(layout.count())
            candidates = (layout.itemAt(i).widget() for i in indices)
        for card in candidates:
            if (
                isinstance(card, MessageCard)
                and card.isVisible()
                and (y := card.y()) < bottom
                and y + card.height() > top
            ):
                self._viewport_reading_anchor = (card, y - origin)
                card.installEventFilter(self)
                return

    def _restore_reading_offset(self) -> None:
        reading = self.__dict__.get("_viewport_reading_anchor")
        if reading is None:
            return
        card, offset = reading
        if not self._is_widget_alive(card) or card.parentWidget() is not self.chat_container:
            self._forget_reading_offset()
            return
        bar = self.chat_scroll_area.verticalScrollBar()
        corrected = restored_offset(self, offset, card.height())
        if corrected != offset:
            offset = corrected
            self._viewport_reading_anchor = (card, offset)
        target = max(0, min(bar.maximum(), card.y() - offset))
        if target != bar.value():
            with self._programmatic_scroll():
                set_anchored_value(self.chat_scroll_area, target)

    def _forget_reading_offset(self) -> None:
        reading = self.__dict__.pop("_viewport_reading_anchor", None)
        if reading and self._is_widget_alive(reading[0]):
            reading[0].removeEventFilter(self)

    def _realign_history_question(self):
        """历史卡片异步落高后，按已经排版的目标卡补正阅读位置。"""
        card = self._jump_reading_card
        if card is None:
            return
        if not self._is_widget_alive(card) or card.parentWidget() is not self.chat_container:
            self._unlock_scroll_after_jump()
            return
        bar = self.chat_scroll_area.verticalScrollBar()
        target = min(max(0, card.y() - self.__dict__.get("_jump_reading_offset", 0)), bar.maximum())
        if bar.value() != target:
            with self._programmatic_scroll():
                bar.setValue(target)

    def _find_jump_target_card(self, batch_index: int):
        """找出批次对应的 user 卡片（`_batch_cards` 优先，布局遍历兜底）。"""
        batches = self.__dict__.get("_message_batch", ())
        target = batches[batch_index][0] if 0 <= batch_index < len(batches) and batches[batch_index] else None
        turn_id = engine_messages.user_turn_id(target)

        def matches(card):
            if not isinstance(card, MessageCard) or card.role != "user" or card.isHidden():
                return False
            if getattr(card, "_is_welcome", False):
                return False
            if turn_id:
                return getattr(card, "_turn_id", None) == turn_id
            if getattr(card, "_turn_id", None):
                return False
            if getattr(card, "_message_index", None) != batch_index:
                # 旧会话中，实时提问可能先出现，之后才同步批次。核对轮号和正文。
                live_round = getattr(card, "_question_live_round", None)
                return (
                    target is not None
                    and live_round is not None
                    and live_round == self._get_user_round_index_for_batch_index(batch_index)
                    and card.get_plain_text() == engine_messages.content_to_text(target.get("content"))
                )
            source = getattr(card, "_source_message", None)
            return (
                not source
                or not target
                or (
                    source.get("timestamp") == target.get("timestamp")
                    and source.get("content") == target.get("content")
                )
            )

        cards = self._batch_cards[batch_index] if 0 <= batch_index < len(self._batch_cards) else None
        for card in cards or ():
            if self._is_widget_alive(card) and matches(card) and self.chat_layout.indexOf(card) >= 0:
                return card
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if item and matches(card := item.widget()):
                return card
        return None

    def _apply_jump_target_now(self) -> bool:
        """按当前几何把视口落到目标卡片顶部（收敛链与首次落点共用）。"""
        card = getattr(self, "_jump_target_card", None)
        if card is None or not self._is_widget_alive(card):
            return False
        target = self._resolve_jump_target_value(card)
        if target is None:
            return False
        try:
            sb = self.chat_scroll_area.verticalScrollBar()
            if target == sb.value():
                return True
            with self._programmatic_scroll():
                sb.setValue(target)
            return True
        except RuntimeError:
            return False

    def _resolve_jump_target_value(self, card) -> Optional[int]:
        """算出本次跳转应该落到哪个滚动值（已钳制到合法上界）。

        ⚠️ 用 ``card.y()``，不要用「布局项高度累加」：卡片的 ``height()`` 在
        布局里可能被压（stretch/最小尺寸协商），与真实占位高度不一致 ——
        探针实测同一条链里 ``height()`` 报 300 而实际 y 差只有 62，累加会算出
        1232，真实位置只有 247。``card.y()`` 虽然要等布局传播，但它一旦有效
        就是权威值；传播延迟由收敛链（`_jump_settle_step`）负责追平。

        上界可能因卡片高度尚未上报而偏低：先按即时布局补一次
        （`_sync_scroll_maximum`），否则 `setValue` 会被 Qt 静默钳到旧上界。

        Returns:
            合法滚动值；几何不可读（对象销毁 / 类型异常）时返回 None。
        """
        try:
            self._sync_scroll_maximum()
            raw = int(card.y()) - self.__dict__.get("_jump_reading_offset", 0)
            upper = int(self.chat_scroll_area.verticalScrollBar().maximum())
        except RuntimeError, TypeError, ValueError:
            return None
        return max(0, min(raw, upper))

    def _schedule_jump_settle(self) -> None:
        """挂下一拍收敛复核（目标卡销毁 / 会话切换即自行终止）。"""
        if self._jump_settle_left <= 0:
            self._jump_target_card = None
            return
        self._jump_settle_left -= 1
        token = self.__dict__.get("_jump_token")

        def settle_if_current():
            if token is self.__dict__.get("_jump_token"):
                self._jump_settle_step()

        QTimer.singleShot(JUMP_SETTLE_INTERVAL_MS, settle_if_current)

    def _jump_settle_step(self) -> None:
        """收敛拍：布局传播后重读几何，稳定即停。

        🐛 停止条件不能只看「连续两拍读到同一 y」：跳转落点后布局还在传播
        （prepend 完成、卡片逐个落高、上界扩张），`card.y()` 会在一段**中间态**
        上停留数拍。探针实测：目标卡最终 y=247，而收敛链在 1232 上连读两拍就
        收手 → 落点偏差近千 px。

        稳定判据用「容器**实际**高度 + 目标 y」两者都没变：
        - `card.y()`：目标自身位置
        - `container.height()`：上方内容总高（真实几何，不是 sizeHint；
          sizeHint 在布局未跑时是陈旧值，会被中间态骗过）

        任一变化就继续补正。预算耗尽则停在最后一次落点（不会比不补正好）。
        """
        # 每拍续期置底压制：跳转还在收敛，锁就必须还活着（见 _is_jump_scroll_locked）
        self._extend_jump_scroll_lock()
        card = getattr(self, "_jump_target_card", None)
        if card is None:
            return
        if not self._is_widget_alive(card):
            self._jump_target_card = None
            self._jump_settle_last_geom = None
            return
        target = self._resolve_jump_target_value(card)
        if target is None:
            self._jump_target_card = None
            self._jump_settle_last_geom = None
            return

        container = self.chat_scroll_area.widget()
        try:
            geom = (target, int(container.height()) if container is not None else 0)
        except RuntimeError:
            self._jump_target_card = None
            self._jump_settle_last_geom = None
            return

        last_geom = getattr(self, "_jump_settle_last_geom", None)
        if geom == last_geom:
            # 目标 y 与容器实际高度都两拍未变 → 布局已稳定，收敛完成
            self._jump_target_card = None
            self._jump_settle_last_geom = None
            return
        self._jump_settle_last_geom = geom

        try:
            with self._programmatic_scroll():
                self.chat_scroll_area.verticalScrollBar().setValue(target)
        except RuntimeError:
            self._jump_target_card = None
            self._jump_settle_last_geom = None
            return
        self._schedule_jump_settle()

    def _scroll_to_batch_index(self, batch_index: int, node_index: int = -1):
        """
        滚动到指定 batch 索引的位置。

        重建已卸载批次、收敛落点等全部由 `_locate_and_scroll_to_batch` 负责。
        """
        if self._locate_and_scroll_to_batch(batch_index):
            return

        logger.warning(f"[NodePreview] Cannot find card for batch_index={batch_index}, node_index={node_index}")

    def _build_node_to_batch_mapping(self) -> list:
        """
        构建 timeline 节点索引 → _message_batch 索引的映射列表。

        与 build_node_preview_data 的节点创建逻辑保持一致：
        - user batch 后面跟着 assistant/tool batch → 生成节点
        - 连续 user 中只有最后一个有 assistant 配对的生成节点
        - _message_batch 中最后一个 user batch 也生成节点（trailing check）

        返回: mapping[node_index] = batch_index

        [T5-5] 滚动 tick 内高频调用。原实现对每个 user batch 向后线性扫描
        配对（O(B²)）；现改为指纹缓存 + 倒序单 pass：命中走 O(B) 指纹校验
        （小常数，消除重建 O(B²) 尖峰），失效重建 O(B)。
        指纹 = 各 batch 首消息 role 序列（映射输出仅依赖它）。
        """
        batches = self._message_batch
        fingerprint = tuple(b[0].get("role") if b else None for b in batches)
        cache = self._node_batch_map_cache
        if cache is not None and cache[0] == fingerprint:
            return cache[1]

        mapping = []
        last_user_batch_idx = -1
        # 倒序单 pass：decisive_after = i 之后首个 role ∈ {assistant, tool, user}
        # 的 batch 的 role。与旧扫描语义一致：空 batch 与 role 为 None/其他值的
        # batch 不参与配对判定也不终止扫描（继续向后找）。
        decisive_after = None
        for i in range(len(batches) - 1, -1, -1):
            batch = batches[i]
            role = batch[0].get("role") if batch else None
            if role == "user":
                # 倒序遍历：首个遇到的 user 即最大 index（last_user），
                # 后续（更小 index）的 user 不得覆盖
                if last_user_batch_idx < 0:
                    last_user_batch_idx = i
                if decisive_after in ("assistant", "tool"):
                    mapping.append(i)
            if role in ("assistant", "tool", "user"):
                decisive_after = role
        mapping.reverse()

        # 最后一个 user（即使是无配对的）也生成节点
        if last_user_batch_idx >= 0 and (not mapping or mapping[-1] != last_user_batch_idx):
            mapping.append(last_user_batch_idx)

        self._node_batch_map_cache = (fingerprint, mapping)
        return mapping

    def _get_batch_index_from_node_index(self, node_index: int) -> int:
        """将 timeline 节点索引转换为 _message_batch 索引。"""
        mapping = self._build_node_to_batch_mapping()
        if 0 <= node_index < len(mapping):
            return mapping[node_index]
        return -1

    def _update_history_questions_badge(self, *, previews=None):
        """按会话消息版本更新导航，悬停和动画均不扫描会话。"""
        edge = getattr(self, "_question_edge", None)
        if edge is None or memory_governor._is_sip_deleted(edge):
            return
        if QThread.currentThread() != edge.thread():
            edge.refreshRequested.emit()
            return
        session = self.session_manager.get_current_session()
        key = (getattr(session, "session_id", None), id(session), getattr(session, "_messages_version", None))
        if key == getattr(self, "_last_question_edge_key", None):
            return
        if previews is None:
            messages = engine_messages.consolidate_messages(session.messages, owner=session) if session else []
            previews = question_previews(messages)
        edge.set_questions(previews, key[0])
        self._last_question_edge_key = key

    def _jump_to_history_question(self, index: int):
        """按提问身份定位；有分页需求时保留命中的批次。"""
        edge = self.__dict__.get("_question_edge")
        rows = getattr(edge, "rows", None) or ()
        target_key = getattr(rows[index], "key", None) if 0 <= index < len(rows) else None

        def locate() -> bool:
            if target_key is not None:
                batch_idx = locate_question_batch(
                    self._message_batch, target_key, batch_index=self.__dict__.get("_question_batch_index")
                )
            else:
                users = (i for i, b in enumerate(self._message_batch) if b and b[0].get("role") == "user")
                batch_idx = next((i for row, i in enumerate(users) if row == index), None)
            if batch_idx is not None and self._locate_and_scroll_to_batch(batch_idx):
                return True

            # 尚未生成刻度键的实时提问，可以直接定位到布局中刚出现的用户卡。
            if target_key is None:
                for pos in range(self.chat_layout.count() - 1, -1, -1):
                    card = self.chat_layout.itemAt(pos).widget()
                    if (
                        getattr(card, "role", None) == "user"
                        and getattr(card, "_question_live_round", None) == index
                        and not card.isHidden()
                    ):
                        self._start_question_card_jump(card)
                        return True
            if batch_idx is not None and batch_idx < self._visible_batch_start:
                self._scroll_to_target_node_index(index, batch_idx, question_key=target_key)
                return True
            return False

        if locate():
            return
        self._sync_batch_structures()
        if locate():
            logger.info(f"[QuestionEdge] jump row={index} 在重建批次结构后命中")
            return
        logger.warning(
            f"[QuestionEdge] jump row={index} 未命中任何批次："
            f"batches={len(self._message_batch)}, "
            f"rows={len(getattr(getattr(self, '_question_edge', None), 'rows', None) or ())}"
        )

    def _on_node_preview_clicked(self, index: int):
        """
        点击时间线节点，滚动到对应的 user 卡片。
        """
        target_batch_index = self._get_batch_index_from_node_index(index)
        if target_batch_index < 0:
            return

        if self._locate_and_scroll_to_batch(target_batch_index):
            return

        # 目标 batch 未渲染，触发加载
        self._scroll_to_target_node_index(index)

    def _is_jump_in_flight(self) -> bool:
        """跳转是否还在进行中（分批加载 + 落点收敛链未结束）。

        供虚拟滚动回收器与 LRU 淘汰器避让：跳转期间的布局是**中间态**
        （目标批次刚 prepend、视口还没移动），此时按视口判「远近」必然把
        刚建好的目标批次判成离屏 → 拆掉 → 跳转失败。

        ⚠️ 桩实例（`__new__` 未调 super().__init__）上带默认值的 getattr 也会抛
        RuntimeError，全部包在 try 里。
        """
        try:
            if self._jump_target_card is not None:
                return True
        except AttributeError, RuntimeError:
            pass
        try:
            if self._pending_scroll_to_index is not None:
                return True
        except AttributeError, RuntimeError:
            pass
        return False

    def _hold_viewport_on_shrink(self, over_px: int, keep_value: int) -> None:
        """上界收缩时保住阅读位置：把被收缩的高度垫到容器最小高度上。

        Qt 会在 setRange 后把超界的 value 钳到新上界（= 视口被拽到列表底）。
        收缩来源（卡片矮化/占位回收）发生在视口下方时，这段高度对用户本就不
        可见——垫到容器尾部（视觉上等价于把卡内空白挪到列表底）就能让 value
        保持不动。释放点：`_release_viewport_hold`（滚到底/发消息/切会话）。
        """
        if self.__dict__.get("_thumb_dragging"):
            return
        if self.__dict__.get("_programmatic_scroll_depth", 0) > 0:
            return
        # 跟随时（视口本就在底）直接让 Qt 钳到新底即可：垫高反而会在底部留白。
        if self._should_follow_bottom():
            return
        # 内容本身已不足一屏：垫高只会把空白垫进列表尾部，之后还得靠
        # `_align_chat_messages` 释放；在源头直接跳过，避免「释放→再垫高」抖动。
        if self._chat_content_fits_viewport():
            return
        try:
            container = self.chat_scroll_area.widget()
        except AttributeError, RuntimeError:
            return
        if container is None:
            return
        try:
            natural = int(container.sizeHint().height())
            viewport_h = int(self.chat_scroll_area.viewport().height())
            # 以「当前自然高 + 本次被收缩量」与「原阅读点所需最低高」取最大值。
            # 基数是自然高而非 container.minimumHeight()：旧公式把上一轮已垫入的
            # 最小高度当成基数再累加 over_px，多拍收缩回调会让 minimumHeight 自我
            # 膨胀（实测 6 拍累加 775px+），在最后一条消息下方垫出大片死白。
            target_min = int(max(natural + int(over_px), int(keep_value) + viewport_h + 2))
            container.setMinimumHeight(target_min)
            self._scroll_max_cache = None
            bar = self.chat_scroll_area.verticalScrollBar()
            with self._programmatic_scroll():
                bar.setValue(keep_value)
        except Exception:  # noqa: BLE001 — 滚动保位不得反噬主链（测试桩/析构窗口）
            pass

    def _release_viewport_hold(self) -> None:
        """释放 `_hold_viewport_on_shrink` 垫出的高度（幂等）。"""
        try:
            container = self.chat_scroll_area.widget()
        except AttributeError, RuntimeError:
            return
        if container is None:
            return
        try:
            if int(container.minimumHeight()) > 0:
                container.setMinimumHeight(0)
                self._scroll_max_cache = None
        except Exception:  # noqa: BLE001 — 同垫高：测试桩/析构窗口不得反噬
            pass
        # 🐛 本方法**不再关闭** `_ensure_ab_active`（原有两处关闭：`else` 分支的
        # 「已贴底即关窗」，以及重试耗尽分支）。它们都基于「贴底/重试用尽 =
        # 收敛结束」这个错误假设：历史会话的卡片高度由 WebEngine 异步上报，
        # 持续数秒、每张一次，任何一次重试恰好贴底或重试用尽都只是**中间态**。
        # 窗口一关，`_on_scroll_range_changed` 首行就 return，剩余落高无人贴底
        # → 长会话停在消息列表中间（用户报障：加载历史经常卡在中间而非置底）。
        #
        # 确定性复现（tests/debug 同款桩，真实实现驱动）：
        #   15 张卡 5.3s 陆续落高 → baseline 停在 gap=10800px
        #   24 张卡 8.5s 陆续落高 → baseline 停在 gap=14000px
        #
        # 关窗入口因此只剩跳转锁（`_lock_scroll_after_jump`）：它表达「用户正在
        # 看别处的历史问题，别抢视口」，与落高进度无关。开窗由本方法负责，
        # 保险丝时长由 `_on_scroll_range_changed` 按真实落高续期。

    def _align_chat_messages(self, minimum: int, maximum: int) -> None:
        # 长列表收起一张卡后，容器要晚一拍才缩短。顶对齐把这段临时空白留在末尾。
        #
        # 🐛 但「滚动条有行程」不等于「内容真的超一屏」：收缩保位会把被收缩
        # 的高度垫到 container.minimumHeight（_hold_viewport_on_shrink），
        # 滚动条 range 随之为正。中断/折叠后内容已不足一屏时若仍按 range 判
        # 顶对齐，消息会停在列表顶部、下方留一大片垫出来的空白（用户报障
        # 「中断后没有底部对齐」）。此时必须释放垫高并回到贴底。
        alignment = Qt.AlignTop if maximum > minimum else Qt.AlignBottom
        if self._welcome_layout_active:
            alignment = Qt.Alignment()
        elif maximum > minimum and self._chat_content_fits_viewport():
            self._release_viewport_hold()
            alignment = Qt.AlignBottom
        if self.chat_layout.alignment() != alignment:
            self.chat_layout.setAlignment(alignment)
            if alignment == Qt.AlignBottom:
                # rangeChanged 发出时容器已按旧的顶对齐排完。仅 setAlignment 不会重排，
                # 图表接收进度等内容等高更新时，最后一张卡会一直停在上方。
                self.chat_layout.invalidate()
                self.chat_layout.activate()

    def _chat_content_fits_viewport(self) -> bool:
        """真实内容是否不足一屏（忽略收缩保位垫出的最小高度）。"""
        try:
            container = self.chat_scroll_area.widget()
            if container is None:
                return False
            viewport_h = int(self.chat_scroll_area.viewport().height())
            if int(container.minimumHeight()) > 0:
                # 垫高保位期间容器几何被撑到最小高度，只有 sizeHint 是内容真高
                return int(container.sizeHint().height()) <= viewport_h
            return int(container.height()) <= viewport_h
        except AttributeError, RuntimeError:
            return False

    def _mark_chat_wheel_input(self, event):
        pixel = event.pixelDelta()
        dy = event.angleDelta().y() if pixel.isNull() else pixel.y()
        if not dy:
            return  # 手势结束的零位移事件不能释放刚建好的阅读锚点
        fine_start = not pixel.isNull() and abs(dy) < 24 and not self._has_recent_user_scroll_input()
        self._mark_user_scroll_input()
        if sys.platform in ("win32", "linux"):
            self._fine_wheel_until = self._user_scroll_input_until if fine_start else 0
            if (batch := self._ensure_height_batch()) is not None:
                batch.begin_wheel(self._user_scroll_input_until)
        self.__dict__.pop("_history_seed_token", None)
        bar = self.chat_scroll_area.verticalScrollBar()
        if not pixel.isNull() and getattr(self.__dict__.get("chat_container"), "_servo_paired_surface", False):
            # 从真实输入预估下个网页可用之前还会跨过的距离，不把落高补偿计作滚动。
            now = time.monotonic()
            last, speed = self.__dict__.get("_history_motion", (0, 0))
            dt = now - last
            sample = dy / (dt if 0.008 <= dt <= 0.1 else 0.020)
            if self.chat_container.__dict__.get("_retained_handoff"):
                recent = () if speed * dy <= 0 or dt > 0.1 else self.__dict__.get("_history_travel", ())
                self._history_travel = (*recent[-3:], abs(dy))
            speed = sample if speed * dy <= 0 or dt > 0.1 else speed * 0.6 + sample * 0.4
            self.__dict__.pop("_after_history_drain", None)
            self._history_motion = (now, speed)
            if (
                self.chat_container.__dict__.get("_frame_budget")
                and (bar.value() > bar.minimum() if dy > 0 else bar.value() < bar.maximum())
                and self.__dict__.get("_history_drag_full")
                and not self.__dict__.get("_thumb_dragging")
                and self._history_fast_input(self.chat_scroll_area.viewport().height())
            ):
                watch = self.chat_container.__dict__.get("_servo_scroll_watch")
                if watch is not None and not watch.__dict__.get("_checked_mix"):
                    from ..history_scene import reserve_mixed_rows

                    reserve_mixed_rows(self, self._viewport_batch_range())
        if dy > 0 and bar.maximum() > bar.minimum():
            # 触控板第一步常只有 1–3px。即使重排暂时把滑块钳到底，也保留上滚意图。
            self._history_wheel_up = True
        elif dy < 0:
            self._history_wheel_up = False
            if self._is_view_at_bottom():
                # 已在下边界继续下滚时不会再发 valueChanged。
                self._user_intentionally_away_from_bottom = False
                self._forget_reading_offset()
                self._release_viewport_hold()

    def _prepare_history_drag_range(self):
        """为未建卡的历史前缀分段占位，每个批次只占一次滚动高度。"""
        end = self._visible_batch_start
        if end <= 0 or self.__dict__.get("_history_drag_full"):
            return
        bar = self.chat_scroll_area.verticalScrollBar()
        previous_max, previous_value = bar.maximum(), bar.value()
        # 从最近批次采样估高，未测量的前缀使用同一刻度。
        sample = self._message_batch[end : end + 8] or self._message_batch[max(0, end - 8) : end]
        step = max(48, sum(self._estimate_batch_height(batch) for batch in sample) // max(1, len(sample)))
        # 限制单行估高，避免超长样本占用过多滑块行程。
        step = min(step, max(96, self.chat_scroll_area.viewport().height() // 2), max(1, 8_000_000 // end))
        # 发新消息后可见窗口可能已推进，先排除布局里实际存在的批次。
        from itertools import islice

        occupied = {i for i in self._batch_placeholders if 0 <= i < end}
        # 首屏的历史前缀通常全为空槽，避免逐项进入 Python 做字典查询。
        if any(islice(self._batch_cards, end)):
            occupied.update(i for i, cards in enumerate(islice(self._batch_cards, end)) if cards)
        runs = []
        first = 0
        for idx in sorted(occupied):
            if first < idx:
                runs.append((first, idx))
            first = idx + 1
        if first < end:
            runs.append((first, end))
        with _defer_placeholder_layout(self):
            for first, stop in reversed(runs):
                after = self._batch_placeholders.get(stop)
                if after is None and stop < len(self._batch_cards) and self._batch_cards[stop]:
                    after = self._batch_cards[stop][0]
                layout_index = max(0, self.chat_layout.indexOf(after)) if after is not None else 0
                # 分段保留布局高度，松手时只拆开视口附近的行。
                chunk = 2048
                for start in reversed(range(first, stop, chunk)):
                    self._insert_history_span(start, min(stop, start + chunk), step, layout_index)
            self._visible_batch_start = 0
            self._history_drag_full = True
            self.__dict__.pop("_history_motion", None)
            self.__dict__.pop("_history_travel", None)
            self.__dict__.pop("_after_history_drain", None)
        from ..history_prefetch import seed_history

        seed_history(self)
        self._scroll_max_cache = None
        maximum = self._sync_scroll_maximum()
        with self._programmatic_scroll():
            bar.setValue(previous_value + maximum - previous_max)

    def _insert_history_span(self, first, stop, step, layout_index):
        """一段连续批次共用一个布局槽，切开之后总高度含间距守恒。"""
        if first >= stop:
            return
        from ..history_span import HistorySpan

        widget = HistorySpan(self.chat_container)
        widget._placeholder_batch_hint = first
        widget.set_extent(stop - first, step, self.chat_layout.spacing())
        self.chat_layout.insertWidget(layout_index, widget)
        if self.chat_container.isVisible():
            widget.show()
        self._batch_placeholders[first] = widget

    def _split_history_span(self, first, widget, start, stop):
        count, step = widget._history_span
        # 原槽留在布局中承载前缀。若从第一行开始切，则直接把它缩成单行。
        head_end = max(first + 1, start)
        layout_index = self.chat_layout.indexOf(widget) + 1
        with _defer_placeholder_layout(self):
            widget.set_extent(head_end - first, step, self.chat_layout.spacing())
            self._insert_history_span(stop, first + count, step, layout_index)
            for idx in range(stop - 1, head_end - 1, -1):
                self._insert_history_span(idx, idx + 1, step, layout_index)

    def _expand_history_at(self, idx):
        if self.__dict__.get("_history_drag_full"):
            for first, widget in self._batch_placeholders.items():
                span = widget.__dict__.get("_history_span")
                if span and first <= idx < first + span[0]:
                    self._split_history_span(first, widget, idx, idx + 1)
                    return

    def _history_lookahead(self, height, direction):
        last, speed = self.__dict__.get("_history_motion", (0, 0))
        if direction * speed >= 0 or time.monotonic() - last > 0.1:
            return 2 * height
        body = self.__dict__.get("chat_container")
        watch = getattr(body, "_servo_scroll_watch", None)
        cost = getattr(watch, "_frame_cost", None)
        if getattr(body, "_retained_handoff", False) and self._history_fast_input(height):
            # 从物理输入到视口扫描、排版、合成和 Qt 曝光可能跨越多个事件循环。
            # 用最近四个同方向输入覆盖真实路程，不能让某张轻页的低延迟耗尽下一张的提前量。
            travel = sum(self.__dict__.get("_history_travel", ()))
            estimate = height + int(abs(speed) * (cost if isinstance(cost, float) else 0.24))
            # 已连续跨过半屏且实际交接慢时，给冷页再留一屏。仍受原有槽位和总页数限制。
            slow = abs(speed) * 0.24 <= 2 * height or (isinstance(cost, float) and cost >= 0.1)
            mixed = watch is not None and watch.__dict__.get("_mixed_rows")
            minimum = 3 * height if mixed and slow and travel * 2 >= height else 2 * height + 1
            return min(5 * height, max(minimum, travel + height, estimate))
        if isinstance(cost, float) and abs(speed) * 0.24 > 2 * height:
            # 从实际卡片创建到正文像素验收，额外留一屏反应空间。
            return min(4 * height, max(2 * height + 1, height + int(abs(speed) * cost)))
        return min(4 * height, max(2 * height, int(abs(speed) * 0.24)))

    def _expand_history_at_viewport(self):
        if not self.__dict__.get("_history_drag_full"):
            return
        top = self.chat_scroll_area.verticalScrollBar().value()
        height = self.chat_scroll_area.viewport().height()
        bottom = top + height
        # 预取器只能访问单个槽。将合并占位沿滚动方向提前切开，否则它永远
        # 只能在内容进入视口之后才开始建页。切分保持总高，滑块拖动不预建。
        # 未启用历史帧缓存时也有同一条预取链；只在真实滚动期间提前拆槽，
        # 仍由 _restore_history_slots 按原来的单拍预算建卡。
        if not self.__dict__.get("_thumb_dragging") and (
            self.chat_container.__dict__.get("_servo_history_frames") or self._has_recent_user_scroll_input()
        ):
            delta = top - self.__dict__.get("_history_prefetch_top", top)
            if delta < 0:
                top -= self._history_lookahead(height, -1)
            elif delta > 0:
                bottom += self._history_lookahead(height, 1)
        splits = []
        for first, widget in self._batch_placeholders.items():
            span = widget.__dict__.get("_history_span")
            if span is None:
                continue
            y = widget.y()
            if y <= bottom and y + widget.height() >= top:
                count, step = span
                start = max(0, min(count - 1, (top - y) // step) - 1)
                stop = min(count, (bottom - y) // step + 2)
                splits.append((first, widget, first + start, first + stop))
        if splits:
            # 视口横跨多个占位时只提交一次布局，不暴露拆到一半的几何。
            with _defer_placeholder_layout(self):
                for args in splits:
                    self._split_history_span(*args)

    def _align_held_history_thumb(self, bar, grip) -> None:
        """重排时用鼠标握点和当前轨道几何恢复位置，保留偏心按住的距离。"""
        option = QStyleOptionSlider()
        bar.initStyleOption(option)
        style = bar.style()
        groove = style.subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarGroove, bar)
        handle = style.subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarSlider, bar)
        top = bar.mapFromGlobal(grip[1]).y() - min(grip[2], handle.height() - 1)
        value = QStyle.sliderValueFromPosition(
            bar.minimum(), bar.maximum(), top - groove.top(), groove.height() - handle.height(), option.upsideDown
        )
        self._held_thumb_value = value
        if bar.value() != value:
            with self._programmatic_scroll():
                bar.setValue(value)

    def _on_message_group_toggle(self):
        """在折叠改变布局前，以点击时的阅读位置决定是否继续贴底。"""
        # 键盘或面板按钮可能在首屏遮罩退出前触发。让位给当前操作，避免整段动画被挡住，
        # 也避免稍后揭罩再次贴底，覆盖用户选择的阅读位置。
        card = self.sender()
        if isinstance(card, MessageCard) and card.isVisible() and self.chat_container.isAncestorOf(card):
            self._cancel_history_first_paint()
        # 让手动开合的每一帧共用一次布局和滚动修正，避免先预抬滚动条再移动卡片。
        batch = self._ensure_height_batch()
        if batch is not None:
            batch.begin()
        if not self._is_view_at_bottom():
            self._user_intentionally_away_from_bottom = True
            self._scroll_bottom_timer.stop()
            self._pending_scroll_to_bottom = False
        # 用户主动改变可见内容时，释放历史卡异步落高留下的尾部占位。
        # setMinimumHeight 可能同步触发 rangeChanged，避免它把刚释放的高度再垫回来。
        with self._programmatic_scroll():
            self._release_viewport_hold()

    def _on_message_card_height_changed(self, _height: int):
        """卡片高度变化时的滚动处理
        仅当卡片 _content_just_loaded 标记为 True 时触发滚动并清除标记。
        这样内容加载触发的高度变化会滚底，而用户折叠操作不会。

        修复规则：
        1. 如果正在往顶部加载历史批次（用户主动向上滚动） → 不滚动
        2. 如果这是整个会话最后一张卡片 → 强制滚动到底（初始加载完成保证到最底端）
        3. 如果正在流式输出 → 滚动到底
        4. 如果滚动条已经在底部附近 → 滚动到底
        """
        sender = self.sender()
        if not isinstance(sender, MessageCard) or memory_governor._is_sip_deleted(sender):
            return
        # 高度落定后只复核淘汰配额。完整的滚动空闲处理还会预建附近网页，
        # 在密集落高时反复触发，已离开视口的卡反而迟迟不能释放。
        if self.__dict__.get("_quota_waiting_for_height"):
            self._quota_waiting_for_height = False
            self._schedule_quota_recheck(16)
        # 🐛 滚动锚定补偿（v3）：Qt 滚动区没有 scroll anchoring——卡片高度变化时
        # value 不动、视口内内容整体位移。补偿**只在增量确实发生在视口上方**
        # 时才能执行，否则补偿本身会变成反向拖拽。
        #
        # ⚠️ 但补偿同时是流式期间**唯一的跟底通道**：下方滚底逻辑被
        # `_content_just_loaded` 挡着，而流式 chunk / 工具·思考更新**故意**不置
        # 该标记（见 message_card 注释「不应触发外部消息列表滚动」）。贴底时
        # `value += delta` 恒等于滚到新的 maximum —— 跟底正是靠它维持的。
        # 一刀切关掉补偿 → 视口停在原地、内容在下方越长越多 = 中途「置顶」。
        #
        # 因此补偿成立只需两个理由之一：
        #   A. `card_bottom <= value`：整张卡片都在视口上方 → 增量必然在视口
        #      之上，锚定补偿（覆盖懒渲染/异步高度上报顶走下方内容的场景）。
        #   B. `_should_follow_bottom()`：视口处于跟随态 → 补偿 == 保持贴底。
        #
        # 用户已上滚阅读（非跟随态）且卡片跨视口顶部时一律不动：此时正文在
        # 卡片**底部**增长，增量在视口之下，补偿会把视口每 ~80ms 下拽 Δ →
        # 内容持续从用户眼下漂走（「滚轮位置反复被重置到奇怪位置」的根因）。
        # 代价：非跟随态下跨视口顶部的折叠框展开不再补偿，会有一次性位移。
        try:
            delta = int(getattr(sender, "_last_height_delta", 0) or 0)
            # 增量是一次性令牌：读取即清零。否则后续任何一次 heightChanged
            # （如动画结束回调）都会把同一个 delta 再补偿一遍 → 视口累加漂移。
            sender._last_height_delta = 0
            if self.__dict__.get("_thumb_dragging"):
                self._scroll_max_cache = None
                return
            # 🐛 卡片变矮未必伴随 rangeChanged：收缩保位垫高期间容器上界被
            # minimumHeight 钉住，卡片收缩不改变滚动条 range（实测 max 不动），
            # rangeChanged 不触发 → 对齐不重算，内容已不足一屏仍停在顶部。
            # 只在收缩方向复核：增高不会让内容变得「不足一屏」，而流式增高
            # 每拍都跑 sizeHint 是全量布局计算（见 _sync_scroll_maximum 注释）。
            if delta < 0:
                try:
                    _sb = self.chat_scroll_area.verticalScrollBar()
                    self._align_chat_messages(_sb.minimum(), _sb.maximum())
                except AttributeError, RuntimeError:
                    pass
            # [T23 改动1b] 高度真变化 → 主动失效滚动上界缓存。delta 非零才走到这里
            # （卡片等值上报在 message_card._apply_viewer_height 已被挡），
            # 因此不会引入高频写。TTL 放宽到 0.12s 后，这是「不读到陈旧上界」的保证。
            #
            # [T29 改动] 上界校正改 O(1) 增量，不再每次回调都跑 container.sizeHint()。
            # sizeHint() 是 O(卡片数) 的完整布局计算，而本回调在流式期间以
            # 12.5Hz（打字机节流 ≥80ms）触发 × 长会话数百张卡 = 主线程被这条线
            # 单独占满 → 卡片高度台阶式落地（顿挫感）与滚动不跟手。
            # 语义上「某张卡增高 delta」⇔「内容总高增高 delta」，故上界直接 +delta
            # 即可；Qt 随后自己算出的上界会覆盖它，不需要我们精确。
            container = self.chat_scroll_area.widget()
            if delta and container is not None and sender.parentWidget() is container:
                sb = self.chat_scroll_area.verticalScrollBar()
                # 🆕 简洁模式流式卡：**不预抬**上界。该模式下高度是内容驱动的
                # 连续流，每拍手工 `maximum + delta` 与 Qt 下一拍才落地的真实值
                # 之间总有几 px 的缝 —— 滚动条 thumb / 折叠栏的可见抖动正是它。
                # 交给 Qt 维护上界，跟底仍由下方 queued 贴底（_landed_bottom_value）
                # 保证；判据见 MessageCard.wants_outer_max_prelift。
                if delta > 0 and sender.wants_outer_max_prelift():
                    with self._programmatic_scroll():
                        sb.setMaximum(max(0, sb.maximum() + delta))
                    # 缓存同步抬到新上界（而非置 None）：贴底/锚定拍与兑底链随后
                    # 读取时命中缓存即可，不再触发全量 sizeHint，O(1) 优化不白做。
                    self._scroll_max_cache = (time.monotonic(), sb.maximum())
                else:
                    # 收缩方向无法用增量表达（Qt 会自行压低上界）；简洁流式卡同理
                    # 交给 Qt。不在此处补偿：setValue 会被 Qt 自动钳到新上界，
                    # 语义等价。仅失效缓存，让下一次读取（锚定拍/兑底链）落到
                    # Qt 的真实值，避免读到陈旧上界抵消本优化的收益。
                    self._scroll_max_cache = None
                value = sb.value()
                # 🐛 重建卡的位置判定：重建刚 insertWidget 时 Qt 布局未传播，
                # mapTo 会读到 y=0，把视口内/下方的卡误判成「整卡在视口上方」，
                # 于是对 delta 施加 value += delta 把视口拽走（滚动时反复发生）。
                # `_rebuild_above_px` 由 `_apply_placeholder_height` 在重建侧写入
                # （插入位置之前的累计布局高度，只读已落定的其它控件），一次性令牌。
                above_px = getattr(sender, "_rebuild_above_px", None)
                if above_px is not None:
                    try:
                        sender._rebuild_above_px = None
                    except RuntimeError, AttributeError:
                        pass
                    card_top = int(above_px)
                else:
                    card_top = sender.mapTo(container, sender.rect().topLeft()).y()
                card_bottom = card_top + sender.height()
                follow = self._should_follow_bottom()
                if not follow and delta < 0:
                    # [scroll-yank 诊断] 非跟随态下卡片收缩：若距底不足收缩量，
                    # Qt 会把 value 钳到新上界（= 视口被拽回底部，用户报障
                    # 「滚几下又置回底部」）。只留现场，不改变行为。
                    try:
                        sb_now = self.chat_scroll_area.verticalScrollBar()
                        gap = sb_now.maximum() - sb_now.value()
                    except RuntimeError:
                        gap = -1
                    if gap >= 0 and -delta > gap:
                        logger.warning(
                            f"[scroll-shrink] 卡片收缩 delta={delta}px 距底={gap}px "
                            f"card_top={card_top} card_bottom={card_bottom} value={value} "
                            f"→ 将钳位回底（away={self.__dict__.get('_user_intentionally_away_from_bottom')}）"
                        )
                if follow:
                    # [T32] 跟随态直接贴底，不用「value + delta」累加。
                    # 累加有两个系统性偏差 Qt 永不纠正：
                    #   ① 手工上界（maximum + delta）是估计值，与 Qt 布局传播后的
                    #      真实上界常有数 px~十几 px 的差（实测稳定欠 12px）；
                    #   ② 追踪 tick 收尾拍会把 _last_height_delta 清零，最后一拍
                    #      增量无人补偿。二者叠加 = 视口长期停在离底十几 px，
                    #      且每次高度变化都在这个缝里浮动 → 用户看到的"轻微抖动"。
                    # 贴底改为「每拍都取当前上界」，误差不累积。
                    # 🐛 但「当前上界」在上一行刚被 +delta 预抬，widget 实际高度
                    # 下一拍布局周期才落地：贴预抬值 = 视口底露一帧背景色，流式
                    # 每拍重复 = 置底页脚轻微波动（探针实证）。改贴「已落地」底。
                    # 🐛 又：同步贴底读到的 landed 仍是上一拍的（布局未传播），
                    # 视口内容突跳本拍 delta → 折叠栏频繁抖动（见
                    # _schedule_bottom_snap 注释）。投递到布局落地后贴底。
                    self._schedule_bottom_snap(wait_for_compact_layout=not sender.wants_outer_max_prelift())
                elif (
                    card_bottom <= value
                    and self.__dict__.get("_jump_reading_card") is None
                    and not self.__dict__.get("_viewport_reading_anchor")
                ):
                    # 非跟随态：卡片整体在视口上方 → 锚定补偿，保持其相对位置。
                    # 落点同样钳到已落地底：上界可能刚被预抬，value+delta 落在
                    # 预抬区间时 widget 还没长高，视口底部同样露白。
                    with self._programmatic_scroll():
                        target = min(max(0, value + delta), self._landed_bottom_value())
                        set_anchored_value(self.chat_scroll_area, target)
        except RuntimeError:
            return  # 拆卸过程中不要再读取已失效的卡片，也不要给新会话排队滚底。
        if not sender._content_just_loaded:
            return

        # 如果正在往顶部加载历史批次（用户主动向上滚动触发），不滚动到底部
        # 空闲预取替换的是已存在的历史槽位，不能为它排队滚底。排队到执行
        # 之间窗口可能已经切走，之后的后台增长需留给重新激活时校准。
        # _seeding_history 的值是帧预算开关，只有键的存在表示正在预取。
        if self._is_loading_history_batches or "_seeding_history" in self.__dict__:
            sender._content_just_loaded = False
            return

        # 检查是否是整个会话的最后一张卡片
        is_last_card = False
        if hasattr(self, "_batch_cards") and self._batch_cards:
            # 遍历最后一个非空批次
            for batch in reversed(self._batch_cards):
                if batch is not None and batch:
                    # 过滤掉已删除的卡片，防止 sender in batch 触发 RuntimeError
                    alive_batch = [w for w in batch if not sip.isdeleted(w)]
                    if not alive_batch:
                        continue
                    # 检查当前 sender 是否在最后批次中
                    if sender in alive_batch:
                        # 检查是否是最后批次的最后一张卡片
                        if sender is alive_batch[-1]:
                            is_last_card = True
                    break

        # 判断规则
        # 🐛 原实现里 `is_last_card` 完全绕过 away 守卫：卡片高度变化回调在流式中
        # 每 ~80ms 一次，最后一张卡几乎恒为真 → 用户上滚后必然被拽回。
        # 现在「是否跟随底部」由 `_should_follow_bottom()` 单点裁决：
        #   - 用户未滚离底部（含刚发送、内容不足一屏）→ 跟随
        #   - 用户明确滚离 → 不跟随，位置保持
        # is_last_card 只影响「初始加载完成必须到底」这一类一次性场景，同样纳入守卫，
        # 因为「用户正在读历史时又有新卡片渲染完成」不应当抢走视口。
        # 🐛 卡片内阅读守卫：用户在 WebEngine 内部（正文/工具区）上滚
        # 阅读时 Qt 滚动条纹丝不动，away 守卫对此失明。若不拦，流式中每次高度
        # 变化（chunk 增高/工具块注入）都走下面的滚底 → 卡片被钉回「底部对齐」
        # 姿态 → 正文视口每拍被推回同一固定位置。
        _reading_inside = sender.is_user_reading_inside()
        if self._should_follow_bottom() and (is_last_card or self._is_streaming) and not _reading_inside:
            self._scroll_to_bottom()
        elif self._is_view_at_bottom() and not _reading_inside:
            # 视口已经在底部附近 → 补一次滚底，吸收卡片高度增量（阈值统一）
            self._scroll_to_bottom()
        self._scroll_diag(
            "card-height",
            delta=delta,
            throttle=0.2,
        )
        sender._content_just_loaded = False
