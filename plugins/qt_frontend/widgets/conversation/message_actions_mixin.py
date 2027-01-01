"""分享与导出、删除与撤销、分支和文件操作。"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import Qt, QTimer, QUrl
from PyQt5.QtGui import QDesktopServices

from ...dependencies import engine_messages, history_edits
from ...qt.info_bar import InfoBar, InfoBarPosition
from ..cards.floating.undo_delete_store import KIND_DELETE_ROUND, KIND_UNDO_TO_ROUND, UndoDeleteStore, UndoEntry
from ..message_card import MessageCard
from ..tab_manager_window import TabManagerWindow
from ..ui_helpers import (
    collect_operations_for_round,
    collect_tool_call_ids,
    format_file_list,
    get_default_save_filename,
    get_first_file_operation,
    get_language_extension,
    get_round_message_indices,
    log_deletion_stats,
    read_backup_files,
    restore_input_from_card,
    truncate_and_remove_round,
)
from .session_support import _bottom_notice, _edit_session, _guard_truncation
from .window_host import ConversationHost


class MessageActionsMixin(ConversationHost):
    def _on_share_clicked(self):
        """在主窗口遮罩中选择要分享的轮次。"""
        if self._share_card_content is not None and self._share_card_content.isVisible():
            self._share_card_content.reject()
            return

        session = self.session_manager.get_current_session()
        if not session:
            from ...qt.info_bar import InfoBar, InfoBarPosition

            InfoBar.warning(
                title="",
                content="没有当前会话，无法分享",
                duration=2000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self.window(),
            )
            return

        record = self._load_session_export_record(session)
        if not record.get("messages"):
            from ...qt.info_bar import InfoBar, InfoBarPosition

            InfoBar.warning(
                title="",
                content="当前会话无消息，无法分享",
                duration=2000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self.window(),
            )
            return

        def refresh_record():
            current = self.session_manager.get_current_session()
            if current is None or current.session_id != session.session_id:
                return {}
            return self._load_session_export_record(current)

        self._ensure_share_card()
        self._share_card_content.set_record_provider(refresh_record)
        self._share_card_content.set_messages(record, session.name or "")
        # macOS 的 QDialog.open() 会将嵌入遮罩转换成独立的 Sheet。
        self._share_card_content.show()
        self._share_card_content.setFocus(Qt.PopupFocusReason)

    def _load_session_export_record(self, session) -> dict:
        """读取最新消息并构建分享记录，供打开分享卡及实际导出时共用。"""

        messages = self._load_full_messages_for_export(session) or engine_messages.consolidate_messages(
            session.messages
        )
        return self._build_session_export(session, messages) if messages else {}

    def _load_full_messages_for_export(self, session) -> list:
        """导出用全量消息：从存储合并 extras；不可用/落后于内存时返回 []（回退内存）。

        DB 全量条数 >= 内存条数才采用（流式中最新一轮尚未落盘的场景回退内存）。
        """
        try:
            sid = getattr(session, "session_id", "")
            if not sid:
                return []
            from ...dependencies import session_queries

            storage = session_queries()
            fn = getattr(storage, "get_full_messages", None)
            if not callable(fn):
                return []
            msgs = fn(sid) or []
            mem = getattr(session, "messages", None) or []
            if len(msgs) >= len(mem):
                return engine_messages.consolidate_messages(msgs)
        except Exception:
            logger.warning("[Share] 全量消息读取失败，回退内存消息", exc_info=True)
        return []

    def _build_session_export(self, session, merged_messages: list) -> dict:
        """构建与归档（archive）一致的完整 session 记录字典，供分享导出（JSON/HTML）使用。

        与 history_manager.build_export_record 产出相同的字段结构，
        因此分享的 JSON 即为「归档生成的完整 JSON」，而非仅消息列表。
        """
        if self.history_manager is not None:
            try:
                return self.history_manager.build_export_record(
                    merged_messages=merged_messages,
                    title=session.name or "",
                    session_id=session.session_id,
                    compaction_state=session.compaction_state,
                    compaction_cache=session.compaction_cache,
                    system_prompt=session.system_prompt,
                    project=session.originating_project or "默认项目",
                    worktree_path=(session.metadata or {}).get("worktree_path", ""),
                )
            except Exception:
                pass
        # 兜底：history_manager 不可用时构造基础记录
        return {
            "session_id": getattr(session, "session_id", ""),
            "title": getattr(session, "name", "") or "",
            "project": getattr(session, "originating_project", "") or "默认项目",
            "last_time": getattr(session, "last_updated", ""),
            "messages": merged_messages,
            "message_count": len(merged_messages),
            "compaction_state": getattr(session, "compaction_state", {}) or {},
            "compaction_cache": getattr(session, "compaction_cache", {}) or {},
            "system_prompt": getattr(session, "system_prompt", "") or "",
            "user_edited_title": getattr(session, "user_edited_title", False),
            "context_usage": getattr(session, "context_usage", 0) or 0,
        }

        # for card in self.findChildren(MessageCard):
        #     card._scroll_position_changed(value)

    def _truncate_session_from_user_round(self, round_index: int, card: MessageCard = None) -> bool:
        """
        截断 session 数据到指定 round 之前，并删除 UI 卡片

        UI 删除策略：基于 card widget 对象在 chat_layout 中的位置精准删除，
        不依赖 round_index 遍历（解决懒加载时卡片序号对不上的问题）
        """

        session = self.session_manager.get_current_session()
        if not session:
            return False

        # === 1. 删除 UI 卡片：从 card 到末尾 ===
        if card is not None:
            # 找到 card 在 chat_layout 中的索引
            card_layout_idx = -1
            for i in range(self.chat_layout.count()):
                item = self.chat_layout.itemAt(i)
                if item and item.widget() is card:
                    card_layout_idx = i
                    break

            if card_layout_idx >= 0:
                # 收集要删除的 widgets：从 card 到末尾（撤销 = 删除之后所有）
                widgets_to_remove = []
                for i in range(card_layout_idx, self.chat_layout.count()):
                    item = self.chat_layout.itemAt(i)
                    if item and item.widget():
                        w = item.widget()
                        if hasattr(w, "_is_welcome") and w._is_welcome:
                            continue
                        widgets_to_remove.append(w)

                from ..ui_helpers import delete_widgets_from_layout

                # 注意：不调用 cleanup，因为撤销操作需要在删除后仍能访问卡片数据
                delete_widgets_from_layout(widgets_to_remove, self.chat_layout, call_cleanup=False)

                # 清理 _batch_cards 中对已删除卡片的引用，防止后续遍历时 RuntimeError
                for batch_idx in range(len(self._batch_cards)):
                    batch = self._batch_cards[batch_idx]
                    if not batch:
                        continue
                    alive = [w for w in batch if not sip.isdeleted(w)]
                    if len(alive) != len(batch):
                        self._batch_cards[batch_idx] = alive if alive else None

        # === 2. 基于 session.messages 计算截断位置 ===
        canonical_messages = engine_messages.consolidate_messages(session.messages)
        round_ranges = engine_messages.get_user_round_ranges(canonical_messages)

        if round_index < 0 or round_index >= len(round_ranges):
            return False

        cutoff_index = round_ranges[round_index][0]

        # === 3. 截断 session.messages ===
        # 🛡️ 使用 canonical_messages 而非 session.messages，确保 cutoff_index（来自
        # canonical 的 round_ranges）与截断目标一致。consolidate_messages 可能过滤掉
        # 非标准消息，直接对 session.messages 切片会导致取错位置。
        session.set_messages(canonical_messages[:cutoff_index], preserve_compaction=False)
        self._session_dirty = True  # 🛡️ 截断修改了消息列表，脏标记兜底
        # [T23 改动3] 截断 = 尾部卡片离场，节点定位结构变化

        # === 4. 同步 _message_batch 和 _batch_cards 到 session 的新状态 ===
        self._message_batch = engine_messages.group_messages_for_display(
            session.messages, compaction_cache=getattr(session, "compaction_cache", None)
        )
        # 同步裁剪 _batch_cards 长度，防止旧引用残留
        new_len = len(self._message_batch)
        if new_len > len(self._batch_cards):
            self._batch_cards.extend([None] * (new_len - len(self._batch_cards)))
        elif new_len < len(self._batch_cards):
            self._batch_cards = self._batch_cards[:new_len]
        # 🛡️ 越界占位必须一并摘除：截断只移除尾部，生存批次的占位仍然有效，
        # 但 idx >= new_len 的占位已无对应数据 —— 留着只会在
        # `_viewport_batch_range` 里制造幽灵批次映射（同一 idx 既无卡也无数据，
        # 却仍被算进可视区间，进而把回收范围算错）。
        self._expand_history_at(new_len)
        try:
            stale_placeholders = [i for i in self._batch_placeholders if i >= new_len]
        except AttributeError, RuntimeError:
            stale_placeholders = []
        for batch_idx in stale_placeholders:
            widget = self._batch_placeholders.pop(batch_idx, None)
            try:
                self._batch_placeholder_overhead.pop(batch_idx, None)
            except AttributeError, RuntimeError:
                pass
            if widget is not None:
                self._remove_placeholder_widget(widget)
        # 🛡️ 截断后窗口残留旧大值会把回收器 fallback 推出界，夹回
        self._clamp_visible_batch_window()
        # 重建 user 前缀和缓存
        self._build_user_prefix_cache()

        # === 5. 保存 session ===
        self._persist_session_after_mutation()

        # === 6. 刷新剩余卡片的 round_index ===
        self._refresh_all_cards_round_index()

        # === 7. 收尾 ===
        self._finalize_local_session_mutation()

        return True

    def _delete_message(self, card: MessageCard):
        if card.role != "user":
            return

        if self._withdraw_pending_card(card, restore=False):
            return

        session = self.session_manager.get_current_session()
        was_streaming = self._is_streaming

        # 🛡️ 设置截断哨兵，必须领先于 _on_stop_clicked，防止 worker 的 finished_with_messages
        # 信号在 _delete_user_round 截断 session 后到达并覆盖新消息。
        # 哨兵由 _on_messages_updated 识别新 worker 时清除（或 _on_finalize_complete 未命中时清除）。
        if was_streaming and session:
            _guard_truncation(self, session)
            self._on_stop_clicked()

        # === 抓取回退锚点（必须在删除前，删除后 widget 已从布局摘除）===
        # layout_index 记录被删区域在 chat_layout 中的起始位置，恢复时原位插回；
        # 旧实现恢复一律走全量重建，滚动位置和阅读锚点全部丢失。
        # 轮次定位 session 优先：card._round_index 在虚拟滚动重排后会错位（2026-12-24）
        round_index = self._resolve_card_round_index(card, session)
        entry = self._build_undo_entry(
            session=session,
            round_index=round_index,
            kind=KIND_DELETE_ROUND,
            layout_index=self._layout_index_of_card(card),
        )

        before_len = len(session.messages) if session else 0

        # 执行删除（卡片自身的可见性全部由 CardManager 驱动，无需再预清理状态）
        self._delete_user_round(card, round_index=round_index)

        # 🛡️ 不清除截断哨兵：停止后 finalize 仍在后台跑（_is_streaming 已 False），
        # 旧 worker 的 _on_finalize_complete / finished_with_messages 迟到时若无哨兵，
        # 会用旧快照合并回 session → 已删消息复活（UI 卡片已删但发送仍带上，2026-12-24）。
        # 哨兵由 _on_messages_updated 识别出新 worker 时清除（_on_send_clicked 设 pending 标志）。

        # 删除未生效（round_index 失效 / 卡片不在布局中）时不入栈，避免"幽灵条目"
        if entry is None or not session or len(session.messages) >= before_len:
            # 🛡️ 幽灵插话卡（session 无对应消息）兜底：删除语义 = 移除 UI 卡片 +
            # 摘除队列中尚未被 worker 消费的插话条目，不回填输入框。
            # 不处理的后果：卡片删了但队列残留 → 下一个 worker 当新插话消费 →
            # 消息复活 + 与重发消息形成两张卡片（2026-10-29）。
            ghost_text = card.get_plain_text()
            if ghost_text and getattr(card, "_interject_pending", False):
                backend = self._safe_instance_attr(self, "backend")
                withdraw = getattr(backend, "withdraw_interject", None)
                if callable(withdraw):
                    try:
                        withdraw(ghost_text)
                    except Exception as e:
                        logger.warning(f"[DELETE] 摘除队列插话失败: {e}")
                self._remember_withdrawn_interject(card, ghost_text)
                if self._remove_interject_ghost_card(ghost_text, turn_id=getattr(card, "_turn_id", None)):
                    logger.info("[DELETE] 幽灵插话卡片已移除（session 无对应消息）")
                return
            if entry is not None:
                logger.warning("[DELETE] 删除未改变会话内容，跳过撤销条目入栈")
            return

        self._undo_store().push(entry)
        logger.debug(
            f"[DELETE] Undo entry pushed: kind={entry.kind}, count={entry.count}, "
            f"insert_index={entry.insert_index}, layout_index={entry.layout_index}, depth={self._undo_store().depth}"
        )
        self._show_undo_delete_card()

    # ───────────────────────────────────────────────────────────
    # 撤销删除：条目仓库 / 卡片显隐 / 恢复
    # ───────────────────────────────────────────────────────────

    @staticmethod
    def _safe_instance_attr(obj, name, default=None):
        """安全读取实例属性（**不要**用 getattr(obj, name, default)）

        ⚠️ PyQt 对象在 ``__init__`` 未执行时（测试用 ``__new__`` 构造的桩实例、
        构造中途的实例）执行 ``getattr(obj, name, default)`` 会抛
        ``RuntimeError: super-class __init__() ... was never called`` 而不是返回
        default —— 直接把调用方打断（2026-09-11 实测：_display_current_session 的
        会话切换钩子让一批 __new__ 桩测试集体报错）。直接读实例 ``__dict__``
        可绕开 sip 的属性转发。
        """
        try:
            return obj.__dict__.get(name, default)
        except Exception:
            return default

    def _undo_store(self) -> UndoDeleteStore:
        """获取撤销条目仓库（惰性创建，兼容 __new__ 构造的测试桩实例）"""
        store = self._safe_instance_attr(self, "_undo_delete_store")
        if store is None:
            store = UndoDeleteStore()
            self._undo_delete_store = store
            # 启动时清一次崩溃残留的旧快照（内存治理：快照已落盘）
            try:
                from ..cards.floating.undo_delete_store import (
                    cleanup_stale_snapshots,
                )

                cleanup_stale_snapshots()
            except Exception:  # noqa: BLE001 - 清理失败不影响功能
                pass
        return store

    def _build_undo_entry(
        self,
        session,
        round_index: Optional[int],
        kind: str,
        layout_index: Optional[int] = None,
    ) -> Optional[UndoEntry]:
        """构造一条可回退条目（必须在删除动作之前调用，删除后 session 已变）

        Args:
            session: 当前会话
            round_index: 目标轮次（卡片上的 _round_index）
            kind: KIND_DELETE_ROUND（删单轮，移除中间一段）
                / KIND_UNDO_TO_ROUND（撤销到该轮，移除该轮及其之后全部）
            layout_index: 被移除区域在 chat_layout 中的起始下标（仅删单轮需要）

        Returns:
            UndoEntry；round_index 失效 / 无可移除消息时返回 None
        """
        if session is None or round_index is None:
            return None
        try:
            canonical = engine_messages.consolidate_messages(session.messages)
            round_ranges = engine_messages.get_user_round_ranges(canonical)
            if not (0 <= round_index < len(round_ranges)):
                return None
            start_idx, end_idx = round_ranges[round_index]
            if kind == KIND_UNDO_TO_ROUND:
                end_idx = len(canonical)
            removed = list(canonical[start_idx:end_idx])
            if not removed:
                return None
            return UndoEntry(
                session_id=session.session_id,
                messages=removed,
                insert_index=start_idx,
                count=len(removed),
                kind=kind,
                layout_index=layout_index if kind == KIND_DELETE_ROUND else None,
                note=self._summarize_removed_messages(removed),
            )
        except Exception as e:
            logger.warning(f"[UNDO] 构造回退条目失败: {e}")
            return None

    @staticmethod
    def _summarize_removed_messages(messages: List[Dict[str, Any]]) -> str:
        """被删内容摘要（卡片 tooltip）：取首条 user 消息前 80 字

        跳过 hook 注入消息；user 内容混入的 <system-reminder> 注入段一并剥离，
        只显示用户实际输入。
        """
        for msg in messages:
            if msg.get("role") != "user" or engine_messages.is_hook_message(msg):
                continue
            # content 可能是 multimodal list（视觉模型附件消息），先转纯文本再喂正则，
            # 否则 re 收到 list 直接抛 "expected string or bytes-like object"（2026-09-17）
            text = " ".join(
                engine_messages.strip_system_reminder(engine_messages.content_to_text(msg.get("content") or "")).split()
            )
            if text:
                return text[:80] + ("…" if len(text) > 80 else "")
        return ""

    def _layout_index_of_card(self, card) -> Optional[int]:
        """card 在 chat_layout 中的下标（不在布局中返回 None）"""
        try:
            for i in range(self.chat_layout.count()):
                item = self.chat_layout.itemAt(i)
                if item and item.widget() is card:
                    return i
        except RuntimeError, AttributeError:
            pass
        return None

    def _show_undo_delete_card(self):
        """按栈顶条目刷新并显示撤销卡片（CardManager 为唯一显隐真源）"""
        card = self._safe_instance_attr(self, "_undo_delete_card")
        card_manager = self._safe_instance_attr(self, "_card_manager")
        if card is None or card_manager is None:
            return
        store = self._undo_store()
        entry = store.peek()
        if entry is None:
            self._hide_undo_delete_card()
            return
        card.set_entry(entry.label, store.depth, entry.note)
        # 只触发层级重算：undo_delete 的 visible_when 谓词（回退栈非空）决定显隐
        card_manager.refresh_layer(self._window_id, "status")
        # 条目内容变化时 TTL 需要重新起算
        card.restart_ttl()

    def _hide_undo_delete_card(self):
        """隐藏撤销卡片（回退条目保留 —— 遮挡 ≠ 放弃撤销）"""
        card_manager = self._safe_instance_attr(self, "_card_manager")
        if card_manager is not None and card_manager.is_card_visible("undo_delete", self._window_id):
            card_manager.hide_card("undo_delete", self._window_id)
            return
        card = self._safe_instance_attr(self, "_undo_delete_card")
        if card is not None and card.isVisible():
            card.setVisible(False)

    def _on_undo_dismiss_requested(self):
        """撤销窗口关闭（用户点 ✕ / TTL 到期）→ 回退条目整体失效"""
        dropped = self._undo_store().clear("dismiss")
        logger.debug(f"[UNDO-DISMISS] 窗口关闭，丢弃 {dropped} 条回退条目")
        self._hide_undo_delete_card()

    def _on_undo_delete_dismissed(self):
        """卡片被 CardManager 隐藏 —— 仅记录，**不清空**回退条目

        旧实现把「被别的卡片遮挡」当作「用户放弃撤销」，于是每次删除前都得先
        hide_card 清残留状态，否则会误清新写的缓存 —— 这是双状态源问题的放大器。
        现在卡片显隐完全由 CardManager 驱动，条目失效只由 ✕ / TTL / 会话切换触发。
        """
        logger.debug("[UNDO-DISMISS] 卡片隐藏，回退条目保留")

    def _clear_undo_store_for_session_switch(self):
        """会话切换：回退条目绑定具体 session，跨会话一律失效"""
        store = self._safe_instance_attr(self, "_undo_delete_store")
        if not store:
            return
        top = store.peek()
        if top is None:
            return
        session = self.session_manager.get_current_session()
        if session is None or top.session_id != session.session_id:
            store.clear("session-switch")
            self._hide_undo_delete_card()

    # ── 恢复 ──────────────────────────────────────────────

    def _restore_deleted_message(self):
        """恢复最近一次被删除 / 撤销的消息（弹出栈顶条目）"""
        store = self._undo_store()
        entry = store.peek()
        if entry is None:
            return

        session = self.session_manager.get_current_session()
        if session is None or session.session_id != entry.session_id:
            logger.warning(
                "[RESTORE] 会话已切换，回退条目失效: "
                f"entry_session_id={entry.session_id!r}, "
                f"current_session_id={session.session_id if session else None!r}, "
                f"kind={entry.kind}, count={entry.count}"
            )
            store.clear("session-mismatch")
            self._hide_undo_delete_card()
            _bottom_notice(self, InfoBar.warning, "无法恢复", "当前会话已切换，被删除的消息无法恢复", duration=4000)
            return

        entry = store.pop()
        if not self._restore_undo_entry(session, entry):
            store.push(entry)
            self._show_undo_delete_card()
            return

        # 栈里还有更早的条目 → 卡片继续驻留，支持逐步回退
        if store:
            self._show_undo_delete_card()
        else:
            self._hide_undo_delete_card()

    def _restore_undo_entry(self, session, entry: UndoEntry) -> bool:
        """把一条回退条目写回：会话 → 视图 → 磁盘"""
        # 中部恢复要保留阅读位置：插入点上方的卡片高度不受影响，记下当前滚动值
        # 回填后复用即可；尾部恢复（用户本来就在末尾）才回到底部。
        anchor_scroll = None
        if not entry.appends_at_tail:
            try:
                anchor_scroll = self.chat_scroll_area.verticalScrollBar().value()
            except RuntimeError, AttributeError:
                anchor_scroll = None

        if not self._apply_file_restore_ops(entry):
            return False

        # ── 1. 消息回填 ──
        messages = list(session.messages)
        insert_at = max(0, min(entry.insert_index, len(messages)))
        messages[insert_at:insert_at] = entry.messages
        session.set_messages(messages, preserve_compaction=False)
        _edit_session(self, session, "replace_messages", messages=messages)
        self._session_dirty = True  # 🛡️ 消息被恢复，脏标记兜底

        if self._current_session_id != session.session_id:
            self._current_session_id = session.session_id

        # ── 2. 视图：优先原位增量插回，异常时回退全量重建 ──
        rendered = False
        try:
            rendered = self._render_restored_undo_region(insert_at, entry.layout_index)
        except Exception as e:
            logger.error(f"[RESTORE] 增量恢复失败，回退全量重建: {e}")
        if not rendered:
            self._full_rebuild_after_restore()

        # ── 3. 落盘 ──
        self._persist_restored_session(session)

        # ── 4. 收尾：节点预览 / 上下文占用 / 历史徽章 / 滚动 ──
        # 会话此时必然非空（刚回填了消息），_finalize_local_session_mutation
        # 走非空分支：只做引用与预览同步，不会清空对话区。
        try:
            self._finalize_local_session_mutation()
        except Exception as e:
            logger.error(f"[RESTORE] 收尾刷新失败: {e}")
        self._update_history_questions_badge()

        if anchor_scroll is None:
            QTimer.singleShot(200, self._scroll_to_bottom)
        else:
            # 两次设值：抵消 WebEngine 异步上报卡片高度引起的一次视口漂移
            self._restore_scroll_value(anchor_scroll)
            QTimer.singleShot(120, lambda value=anchor_scroll: self._restore_scroll_value(value))
        return True

    def _render_restored_undo_region(self, insert_at: int, layout_anchor: Optional[int]) -> bool:
        """增量恢复：只重建被恢复的批次，卡片原位插回（保留滚动锚点）

        与删除路径镜像：删除是「摘掉若干批次 + 重建 _message_batch/_batch_cards」，
        恢复就是「插回若干批次 + 原位补上卡片」。只有增量路径失败时才回退全量重建。

        Returns:
            True 表示增量渲染完成；False 表示调用方应回退到全量重建。
        """
        session = self.session_manager.get_current_session()
        if session is None:
            return False

        old_batch_count = len(self._message_batch)
        compaction_cache = getattr(session, "compaction_cache", None)
        all_batches = engine_messages.group_messages_for_display(session.messages, compaction_cache=compaction_cache)
        batch_index = len(
            engine_messages.group_messages_for_display(
                list(session.messages[:insert_at]), compaction_cache=compaction_cache
            )
        )
        restored_count = len(all_batches) - old_batch_count
        if restored_count <= 0:
            # 回填的消息不产生新的展示批次（如全是 hook 消息）：只同步结构
            self._message_batch = all_batches
            self._sync_batch_structures()
            self._build_user_prefix_cache()
            self._refresh_all_cards_round_index()
            return True

        batch_index = max(0, min(batch_index, len(self._batch_cards)))
        restored_batches = all_batches[batch_index : batch_index + restored_count]

        self._expand_history_at(batch_index)
        # _batch_cards 原位插入占位，其后存活卡片整体后移并同步 _message_index
        old_cards = list(self._batch_cards)
        new_cards: List[Optional[List[MessageCard]]] = (
            old_cards[:batch_index] + [None] * restored_count + old_cards[batch_index:]
        )
        self._message_batch = all_batches
        self._batch_cards = new_cards
        self._build_user_prefix_cache()
        for idx in range(batch_index + restored_count, len(new_cards)):
            for card in new_cards[idx] or []:
                if self._is_widget_alive(card):
                    card._message_index = idx

        # 占位控件必须随批次下标整体后移：否则后续回收/重建会按错位的
        # batch_idx 取到别人的占位，把消息插到错误位置。
        if self._batch_placeholders:
            self._batch_placeholders = {
                (k + restored_count if k >= batch_index else k): v for k, v in self._batch_placeholders.items()
            }
            # K 表与占位表同源，必须一起重映射（否则重建时拿不到开销 → 增量口径失真）
            try:
                overheads = self._batch_placeholder_overhead
            except AttributeError, RuntimeError:
                overheads = None
            if overheads:
                self._batch_placeholder_overhead = {
                    (k + restored_count if k >= batch_index else k): v for k, v in overheads.items()
                }

        # 可见窗口同步：
        # - 视口本来就在底部（end == 原总数）→ 跟随到新底部，否则刚渲染的
        #   恢复批次会被当作"离屏"立即回收掉；
        # - 恢复点在窗口之前 → 窗口整体后移；
        # - 恢复点落在窗口中间 → 只扩窗口末尾。
        if self._visible_batch_end >= old_batch_count:
            self._advance_visible_batch_window()
        elif self._visible_batch_start >= batch_index:
            self._visible_batch_start += restored_count
            self._visible_batch_end += restored_count
        elif self._visible_batch_end > batch_index:
            self._visible_batch_end += restored_count

        # 删除至空会话时展示过欢迎卡片，恢复到非空需要让它让位
        self._hide_welcome_cards()

        self._render_message_to_card(
            restored_batches,
            batch_offset=batch_index,
            anchor_layout_index=layout_anchor,
        )
        self._refresh_all_cards_round_index()
        logger.debug(
            f"[RESTORE] 增量恢复完成: batch_index={batch_index}, batches={restored_count}, anchor={layout_anchor}"
        )
        return True

    def _full_rebuild_after_restore(self):
        """全量重建兜底（增量渲染抛异常时使用）"""
        session = self.session_manager.get_current_session()
        if session is None or getattr(self, "_is_destroyed", False):
            return
        try:
            self._invalidate_current_session_card_cache()
            self._clear_chat_area()
            self._message_batch = engine_messages.group_messages_for_display(
                session.messages, compaction_cache=getattr(session, "compaction_cache", None)
            )
            self._batch_cards = [None] * len(self._message_batch)
            self._build_user_prefix_cache()
            if self._message_batch:
                self._visible_batch_end = len(self._message_batch)
                self._visible_batch_start = max(0, self._visible_batch_end - self._initial_visible_batch_count)
                self._load_message_batch(initial=True)
        except Exception as e:
            logger.error(f"[RESTORE] 全量重建失败: {e}")

    def _persist_restored_session(self, session):
        """恢复后落盘（更新 / 重建 / 兜底三分支）"""
        try:
            if not self.history_manager:
                return
            created = self._persist_authority(session, mode="restore")
            if created is None:
                self._current_session_id, created = history_edits(
                    "restore",
                    self.history_manager,
                    session,
                    self._current_session_id,
                    self._current_project,
                    self._get_current_worktree_path(),
                )
            if created:
                self._notify_history_data_changed()
                self._refresh_chat_tree()
            self._session_dirty = False
        except OSError:
            self._report_history_write_failure()
        except Exception as e:
            logger.error(f"[RESTORE] Failed to persist session: {e}")

    def _apply_file_restore_ops(self, entry: UndoEntry) -> bool:
        """重做同样校验工作区，冲突时保留失败项供用户处理后重试。"""
        from ..cards.floating.undo_delete_store import release_ops

        ops = entry.file_restore_ops
        if not ops:
            return True
        result = self.backend.file_recorder.rollback_operations(ops, keep_backups=True)
        failed = set(result.failed_files)
        release_ops([op for op in ops if op["file_path"] not in failed])
        entry.file_restore_ops = [op for op in ops if op["file_path"] in failed]
        self._show_undo_result(result)
        return not failed

    # 只限制文本差异页面的大小，文件版本和恢复能力不受此限制。
    FILE_SNAPSHOT_MAX_BYTES = 5 * 1024 * 1024

    def _resolve_card_round_index(self, card, session=None, round_ranges=None) -> Optional[int]:
        """定位 user 卡片对应的 session 轮次索引（删除/撤销共用口径）。

        定位优先级：session 精确匹配（turn_id / 文本+时间戳）> 批次下标反算 >
        card._round_index。虚拟滚动/窗口加载下 `_message_index` 与 `_round_index`
        会被重排改错，不能作为首选（2026-11-06 撤销事故、2026-12-24 删除事故）。
        """
        session = session or self.session_manager.get_current_session()
        if session is None:
            return None
        canonical = engine_messages.consolidate_messages(session.messages)
        if round_ranges is None:
            round_ranges = engine_messages.get_user_round_ranges(canonical)
        total = len(round_ranges)

        turn_id = getattr(card, "_turn_id", None)
        session_round = None
        if isinstance(turn_id, str) and turn_id:
            session_round = engine_messages.find_turn_index(canonical, turn_id)
        else:
            session_round = self._find_user_round_index_from_session(
                session,
                card.get_plain_text(),
                getattr(card, "timestamp", ""),
                getattr(card, "_source_message", None),
            )
        if session_round is not None and not (0 <= session_round < total):
            session_round = None

        batch_round = self._find_user_round_index_for_card(card)
        if batch_round is not None and not (0 <= batch_round < total):
            batch_round = None

        if session_round is not None and batch_round is not None and session_round != batch_round:
            logger.warning(
                "[DELETE] 轮次定位分歧，以会话消息为准: "
                f"session={session_round}, batch={batch_round}, "
                f"message_index={getattr(card, '_message_index', None)}, "
                f"round_index={getattr(card, '_round_index', None)}, rounds={total}"
            )

        resolved = session_round if session_round is not None else batch_round
        if resolved is None:
            fallback = getattr(card, "_round_index", None)
            if isinstance(fallback, int) and 0 <= fallback < total:
                resolved = fallback
        return resolved

    def _delete_user_round(self, card: MessageCard, round_index: Optional[int] = None):
        """
        删除单个 round：找到 card 在 chat_layout 中的位置，
        删除该 user card 及其后直到下一个 user card 之间的所有卡片
        """
        from loguru import logger

        session = self.session_manager.get_current_session()
        if not session:
            logger.error("[DELETE] No session found")
            return

        canonical_messages = engine_messages.consolidate_messages(session.messages)
        round_ranges = engine_messages.get_user_round_ranges(canonical_messages)

        # 🛡️ 先定位并校验，再删 UI：定位失败时不得先删卡片，否则 UI 卡片消失但
        # session 未变，后续发送仍带上「已删」消息（2026-12-24）。
        if round_index is None:
            round_index = self._resolve_card_round_index(card, session, round_ranges=round_ranges)
        if round_index is None or round_index < 0 or round_index >= len(round_ranges):
            logger.warning(
                f"[DELETE] Invalid round_index: {round_index} (card._round_index={getattr(card, '_round_index', None)})"
            )
            return

        logger.info(f"[DELETE] Starting deletion for card at round_index={round_index}")

        self._prepare_round_removal(card)

        # [DEBUG-diagnose-welcome] 记录删除前状态
        logger.info(
            f"[DEBUG-diagnose-welcome] _delete_user_round BEFORE: session.messages count = {len(session.messages) if session else 0}"
        )
        logger.info(
            f"[DEBUG-diagnose-welcome] _delete_user_round BEFORE: chat_layout.count = {self.chat_layout.count()}"
        )

        # === 1. 删除 UI 卡片：基于 card widget 对象在 layout 中的位置 ===
        # 找到 card 在 chat_layout 中的索引
        card_layout_idx = -1
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if item and item.widget() is card:
                card_layout_idx = i
                break

        if card_layout_idx < 0:
            logger.warning("[DELETE] Card not found in layout")
            return

        # 收集要删除的 widgets：从 card 开始，直到下一个 user card 或末尾
        widgets_to_remove = [card]
        for i in range(card_layout_idx + 1, self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if not item or not item.widget():
                continue
            w = item.widget()
            # 遇到下一个 user card 就停止
            if hasattr(w, "role") and w.role == "user" and not getattr(w, "_is_welcome", False):
                break
            widgets_to_remove.append(w)

        # 被删卡片的旧批次下标：供重排精确摘槽位（窗口加载下布局只有尾部卡片）
        removed_batches = [
            idx for w in widgets_to_remove if isinstance((idx := getattr(w, "_message_index", None)), int)
        ]

        from ..ui_helpers import delete_widgets_from_layout

        delete_widgets_from_layout(widgets_to_remove, self.chat_layout)
        logger.info(f"[DELETE] Removed {len(widgets_to_remove)} cards from UI")

        # [DEBUG-diagnose-welcome] 记录删除 UI 后状态
        logger.info(
            f"[DEBUG-diagnose-welcome] _delete_user_round AFTER UI delete: chat_layout.count = {self.chat_layout.count()}"
        )

        # === 2. 更新 session 数据 ===
        success, old_count, new_count = truncate_and_remove_round(session, round_index, round_ranges)
        if not success:
            # [DEBUG-diagnose-welcome] 记录 truncate 失败
            logger.info("[DEBUG-diagnose-welcome] _delete_user_round: truncate_and_remove_round FAILED")
            return

        log_deletion_stats(round_index, len(widgets_to_remove), old_count, new_count)

        # [DEBUG-diagnose-welcome] 记录 truncate 成功后的 session 状态
        logger.info(
            f"[DEBUG-diagnose-welcome] _delete_user_round AFTER truncate: session.messages count = {len(session.messages)}, new_count = {new_count}"
        )

        # === 3. 同步 _message_batch 和 _batch_cards 到 session 的新状态 ===
        self._message_batch = engine_messages.group_messages_for_display(
            session.messages, compaction_cache=getattr(session, "compaction_cache", None)
        )
        # 重建 _batch_cards：按被删槽位精确前移（未渲染槽位保持 None）。
        # 不能按布局顺序从 0 编号：长会话只渲染尾部窗口，前面批次无卡 → 整体错位。
        self._rebuild_batch_cards_from_layout(removed_batches=removed_batches)
        # 重建 user 前缀和缓存
        self._build_user_prefix_cache()

        # === 4. 保存 session ===
        if self._current_session_id != session.session_id:
            self._current_session_id = session.session_id

        try:
            self._persist_session_after_mutation()
        except Exception as e:
            logger.error(f"[DELETE] Failed to persist session: {e}")

        # 同步剩余卡片的 _round_index（删除后后面卡片的 round 会偏移）
        self._refresh_all_cards_round_index()
        self._finalize_local_session_mutation()

        # 显式更新历史问题徽章（_finalize_local_session_mutation 通过 _update_node_preview
        # 间接调用，但异常路径可能跳过，此处确保徽章同步）
        self._update_history_questions_badge()

    def _undo_from_message(self, card: MessageCard, *, selected_ops=None):
        if card.role != "user":
            return

        if self._withdraw_pending_card(card, restore=True):
            return

        session = self.session_manager.get_current_session()
        if not session:
            return

        # 同步 _current_session_id（与 _delete_user_round 保持一致）
        if self._current_session_id != session.session_id:
            self._current_session_id = session.session_id

        # 获取当前 session 的 round_ranges，用于验证 round_index
        canonical_now = engine_messages.consolidate_messages(session.messages)
        round_ranges_now = engine_messages.get_user_round_ranges(canonical_now)

        # 定位优先级：session 精确匹配（文本+时间戳）> 批次下标反算 > card 自带值。
        #
        # ⚠️ 为什么 session 优先（2026-11-06 真机：撤销内容不对 / 差异统计混入撤销点
        # 之前的改动）：`_message_index` 由 `_rebuild_batch_cards_from_layout` 在删除
        # 单轮后按「布局中存活卡片顺序」重新编号，而虚拟滚动下布局里只剩视口附近几张卡，
        # 编号必然整体偏小 → 反算出的 round_index 偏小 → 撤销删错轮、diff 统计带上更早
        # 轮次的文件改动。session.messages 是唯一权威数据源，不依赖任何 UI 簿记。
        # 两路不一致时以 session 为准并告警（保留告警以便定位簿记继续腐化的点）。
        turn_id = getattr(card, "_turn_id", None)
        if isinstance(turn_id, str) and turn_id:
            session_round = engine_messages.find_turn_index(canonical_now, turn_id)
            if session_round is None:
                if getattr(card, "_interject_pending", False) and self._remove_interject_ghost_card(
                    card.get_plain_text(), turn_id=turn_id
                ):
                    self._withdraw_interject_to_input(card)
                    return
                logger.warning("[UNDO] 提问已失效，无法定位撤销起点")
                return
        else:
            session_round = self._find_user_round_index_from_session(
                session,
                card.get_plain_text(),
                card.timestamp,
                getattr(card, "_source_message", None),
            )
        if session_round is not None and (session_round < 0 or session_round >= len(round_ranges_now)):
            session_round = None

        batch_round = self._find_user_round_index_for_card(card)
        if batch_round is not None and (batch_round < 0 or batch_round >= len(round_ranges_now)):
            batch_round = None

        if session_round is not None and batch_round is not None and session_round != batch_round:
            logger.warning(
                "[UNDO] 定位分歧，以会话消息为准: "
                f"session={session_round}, batch={batch_round}, "
                f"message_index={card._message_index}, round_index={card._round_index}, "
                f"rounds={len(round_ranges_now)}"
            )

        round_index = session_round if session_round is not None else batch_round

        if round_index is None and card._round_index is not None:
            # 降级：文本与批次都失败时才回落到 card 自带值
            if 0 <= card._round_index < len(round_ranges_now):
                round_index = card._round_index
                logger.warning(f"[UNDO] session/批次定位均失败，回落 card._round_index={round_index}")

        if round_index is None or round_index < 0 or round_index >= len(round_ranges_now):
            # 🛡️ 幽灵卡片兜底：全部定位失败 + 文本匹配确认 session 中无此消息
            # （典型：插话被停止回收后遗留的卡片）。撤回语义 = 仅移除 UI 卡片，
            # 无需截断 session。只处理带 _interject_pending 标记的卡片（语义
            # 确定），其余情况维持告警不误删。
            if self._remove_interject_ghost_card(card.get_plain_text()):
                logger.info("[UNDO] 幽灵插话卡片已移除（session 无对应消息），撤回完成")
                # 🛡️ 撤回语义 = 取回输入：插话文本回输入框（2026-10-10 撤销不回填根因），
                # 并登记已撤回文本，防止 worker 取消排空的 stash 迟到后
                # take_recovered_interjects 重复回填。
                self._withdraw_interject_to_input(card)
                return
            logger.warning("[UNDO] Cannot determine valid round_index for card")
            return

        if selected_ops is None:
            pending = self.__dict__.get("_pending_file_undo")
            if pending is not None:
                pending.close_review()
            call_ids = self._get_all_tool_call_ids_from_round(round_index)
            if call_ids and self.backend.tool_resources and self.backend.file_recorder:
                operations = collect_operations_for_round(self.backend.file_recorder, session.session_id, call_ids)
                if operations:
                    from ..file_undo_review import FileUndoReview

                    version = session._messages_version
                    review = FileUndoReview(TabManagerWindow.get_instance(), self, operations)

                    def confirm(selected):
                        if (
                            self.session_manager.get_current_session() is not session
                            or session._messages_version != version
                            or not self._is_widget_alive(card)
                        ):
                            InfoBar.warning(
                                "撤销范围已变化",
                                "请从目标消息重新打开撤销更改。",
                                parent=self.window(),
                                duration=4000,
                                position=InfoBarPosition.BOTTOM,
                            )
                            return
                        self._undo_from_message(card, selected_ops=selected)

                    review.confirmed.connect(confirm)
                    self._pending_file_undo = review
                    review.open()
                    return

        # === 构造回退条目（本地持有，截断成功后才入栈）===
        # 🛡️ 索引口径基于 canonical_now 而非 session.messages：consolidate_messages
        # 可能过滤掉非标准消息，长度不一致时直接切片会取错位置（见 _build_undo_entry）。
        # 撤销移除的是尾部（该轮及其之后全部），恢复时直接追加 → layout_index=None。
        undo_entry = self._build_undo_entry(
            session=session,
            round_index=round_index,
            kind=KIND_UNDO_TO_ROUND,
        )
        if undo_entry is None:
            logger.warning(f"[UNDO] 无法构造回退条目: round_index={round_index}")
            return
        logger.debug(
            "[UNDO] Entry prepared: "
            f"session_id={session.session_id!r}, "
            f"start_idx={undo_entry.insert_index}, "
            f"msg_count={undo_entry.count}, "
            f"session_messages_len={len(session.messages)}, "
            f"canonical_len={len(canonical_now)}"
        )

        # 确认后才停止生成。先设截断哨兵，防止迟到的 finalize 写回旧消息。
        if self._is_streaming:
            _guard_truncation(self, session)
            self._on_stop_clicked()

        # 🛡️ 截断前捕获原始输入元数据：_truncate_session_from_user_round 内部会
        # 重建 _message_batch（被撤回的 round 已移除），之后再按 card._message_index
        # 查批次必然落空 → 静默降级成纯文本回填（2026-09-17 撤回丢 chips 根因）
        undo_raw_text, undo_atts = self._extract_undo_input_meta(card)

        if not self._truncate_session_from_user_round(round_index=round_index, card=card):
            return

        if selected_ops:
            result = self.backend.file_recorder.rollback_operations(selected_ops, keep_backups=True, capture_redo=True)
            undo_entry.file_restore_ops.extend(result.redo)
            self._show_undo_result(result)

        # 入栈并显示撤销卡片（显隐统一由 CardManager 驱动）
        self._undo_store().push(undo_entry)
        logger.debug(
            f"[UNDO] Entry pushed: kind={undo_entry.kind}, count={undo_entry.count}, "
            f"insert_index={undo_entry.insert_index}, file_ops={len(undo_entry.file_restore_ops)}, "
            f"depth={self._undo_store().depth}"
        )
        self._show_undo_delete_card()

        # 恢复输入框内容（优先按发送时保存的原始输入元数据保真回填）
        self._restore_input_after_undo(card, undo_raw_text, undo_atts)

        # 撤销后消息数变化，显式刷新历史问题徽章
        self._update_history_questions_badge()

    def _extract_undo_input_meta(self, card: MessageCard) -> tuple:
        """截断前提取被撤回 user 消息的原始输入元数据

        Returns:
            (raw_text, attachments)：来自消息上的 ``_raw_input_text`` /
            ``_input_attachments`` 标记；旧消息无标记时返回 (None, None)。
        """
        idx = getattr(card, "_message_index", None)
        if isinstance(idx, int) and 0 <= idx < len(self._message_batch):
            entry = self._message_batch[idx]
            if entry and entry[0].get("role") == "user":
                msg = entry[0]
                return msg.get("_raw_input_text"), msg.get("_input_attachments")
        return None, None

    def _restore_input_after_undo(
        self,
        card: MessageCard,
        raw_text: Optional[str] = None,
        atts: Optional[list] = None,
    ) -> None:
        """撤回（撤销到这里）后回填输入框

        带附件的消息其 content 已被发送构建替换成「完整路径内联」的终态文本，
        直接回填（旧行为）会丢失附件 chips 与占位符结构，再次编辑发送必然与
        原消息偏离（2026-09-16 撤回渲染异常根因）。发送链路会在消息上挂
        ``_raw_input_text``（占位符形式正文）+ ``_input_attachments``（全量附件
        路径），优先依此保真还原；旧消息无标记时降级为纯文本回填。

        Args:
            card: 被撤回的 user 消息卡片
            raw_text: 调用方在截断**前**预取的 ``_raw_input_text``（截断会重建
                _message_batch，事后查必落空）；None 时降级判断按无标记处理。
            atts: 同上，``_input_attachments``。
        """
        if not raw_text and not atts:
            restore_input_from_card(self.input_area, card)
            return

        # 恢复附件 chips（失效路径跳过，与历史模式附件恢复同口径）
        self._clear_attachments()
        valid_paths: list = []
        for p in atts or []:
            if os.path.exists(p):
                self._add_attachment(p)
                valid_paths.append(p)
        self._rebuild_attachment_chips()

        # 回填占位符形式正文 + 占位符转胶囊（依有效路径还原）
        from PyQt5.QtGui import QTextCursor

        text = str(raw_text or "")
        if text.strip().startswith("/"):
            self.input_area._suppress_slash_trigger = True
        self.input_area.setPlainText(text)
        refs = getattr(card, "_session_refs", None)
        if isinstance(refs, list) and refs:
            self.input_area.convert_placeholders_to_mentions(valid_paths, refs)
        else:
            self.input_area.convert_placeholders_to_mentions(valid_paths)
        if valid_paths:
            self._restore_inline_files(valid_paths)
        self.input_area._on_text_changed()
        cursor = self.input_area.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.input_area.setTextCursor(cursor)
        self.input_area.setFocus()

    def _get_all_tool_call_ids_from_round(self, round_index: int) -> List[str]:
        """获取从指定 round 到最后的所有 tool_call_id"""
        session = self.session_manager.get_current_session()
        if not session:
            return []

        start_idx, _ = get_round_message_indices(session, round_index)
        if start_idx is None:
            return []

        canonical_messages = engine_messages.consolidate_messages(session.messages)

        # 使用辅助函数收集剩余的 tool_call_id
        return collect_tool_call_ids(canonical_messages, start_idx, len(canonical_messages))

    def _show_undo_result(self, result):
        """显示撤销结果"""
        if result.failed_count > 0:
            failed_list = format_file_list(result.failed_files, max_count=5)
            if reasons := getattr(result, "reasons", None):
                failed_list += "\n" + next(iter(reasons.values()))
            _bottom_notice(
                self,
                InfoBar.warning,
                "部分文件回滚失败",
                f"成功: {result.success_count}, 失败: {result.failed_count}\n{failed_list}",
                duration=5000,
            )
        elif result.success_count > 0:
            _bottom_notice(self, InfoBar.success, "文件已回滚", f"已恢复 {result.success_count} 个文件", duration=3000)

    def _on_open_file_requested(self, path: str, tool_call_id: str = ""):
        """工具完成框里的文件地址点击：按会话 workdir 解析后交给系统程序打开

        工具参数里的 path 可能是相对路径（工具执行时以 workdir 为基准解析），
        渲染层原样携带完整路径；解析与存在性检查都在宿主做，失败给可见提示
        （旧实现静默吞异常，点了没反应无从排查）。

        ★ 交系统程序之前先问插件接管方（``file.open``）：
          文件树等插件可把可预览的文件（代码 / md / json / 图片）直接开在自己的
          预览页里，不跳出应用。无人接管（或接管失败）时行为与改动前完全一致。

        ★ 带 tool_call_id（编辑类工具的路径链接）时顺带取出该次调用的 unified
          diff 一起投递：接管方可据此跳到变更行并渲染差异。diff 取不到（历史消息
          已被清理 / 非编辑类工具）就只带 call_id，不影响打开本身。
        """
        raw = (path or "").strip()
        if not raw:
            return
        try:
            target = Path(os.path.expandvars(raw)).expanduser()
            if not target.is_absolute():
                workdir = ""
                try:
                    if self.backend is not None and self.backend.tool_resources is not None:
                        workdir = self.backend.tool_resources.get_workdir() or ""
                except Exception:
                    workdir = ""
                target = (Path(workdir) if workdir else Path.cwd()) / target
            if not target.exists():
                InfoBar.warning(
                    title="文件不存在",
                    content=str(target),
                    orient=Qt.Horizontal,
                    isClosable=True,
                    duration=4000,
                    parent=TabManagerWindow.get_instance() or self.window(),
                )
                return
            call_id = (tool_call_id or "").strip()
            meta = {"tool_call_id": call_id} if call_id else None
            if call_id:
                meta["diff"] = self._resolve_tool_diff_text(call_id)
            from drifox_zero.sdk import caps_for

            files = caps_for("file.open", surface="ui")
            opened = (
                files["open"](str(target), meta=meta)
                if files
                else QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
            )
            if not opened:
                raise OSError(f"系统未能打开 {target.name}，请检查是否已安装对应的应用。")
        except Exception as e:
            logger.error(f"[MainWidget] 打开工具卡路径失败: {raw} -> {e}")
            InfoBar.error(
                title="打开失败",
                content=str(e),
                orient=Qt.Horizontal,
                isClosable=True,
                duration=3000,
                parent=TabManagerWindow.get_instance() or self.window(),
            )

    def _resolve_tool_diff_text(self, tool_call_id: str) -> str:
        """按 tool_call_id 取该次工具调用的 unified diff 文本（取不到返回空串）

        两级取值规则与 system-file-changes 插件的工具差异弹窗一致：优先会话消息里
        tool 条目内嵌的 ``diff``（工具结果自带 unified diff，随消息落库），缺失时用
        file_recorder 的备份重新生成。全部失败返回空串——调用方按「无差异」
        处理，打开本身不受影响。本方法服务于「工具卡路径点击 → 文件树插件接管
        打开」的 meta["diff"]，弹窗展示本身已迁入 system-file-changes 插件。
        """
        if not tool_call_id:
            return ""
        try:
            session = self.session_manager.get_current_session() if self.session_manager else None
        except Exception:
            session = None
        if session is None:
            return ""
        for msg in getattr(session, "messages", None) or []:
            if not isinstance(msg, dict) or msg.get("role") != "tool":
                continue
            if msg.get("tool_call_id") != tool_call_id:
                continue
            diff = msg.get("diff")
            if isinstance(diff, str) and diff.strip():
                return diff
            break
        # 消息里没有内嵌 diff：按备份重新生成（备份缺失 / 读失败都返回空串）
        try:
            import difflib

            if not (self.backend and self.backend.tool_resources and self.backend.file_recorder):
                return ""
            operations = self.backend.file_recorder.get_operations_for_preview(
                session_id=session.session_id, call_id=tool_call_id
            )
            ok, backup_path, operation = get_first_file_operation(operations)
            if not ok:
                return ""
            old_content, new_content, _backup = read_backup_files(backup_path)
            return "\n".join(
                difflib.unified_diff(
                    str(old_content or "").splitlines(),
                    str(new_content or "").splitlines(),
                    fromfile=str((operation or {}).get("file_path") or ""),
                    tofile=str((operation or {}).get("file_path") or ""),
                    lineterm="",
                )
            )
        except Exception as e:
            logger.debug(f"[MainWidget] 取工具差异文本失败（按无差异处理）: {e}")
            return ""

    def branch_session_from_message(self, message_index: int, source_window=None):
        """消息级「从这里分支」：以**选中的那一条消息**为界复制成新会话。

        与 :meth:`_on_branch_from_card_requested` 的区别：后者以「整轮」为界
        （复制到该轮结束），本方法精确到单条消息，供轨迹面板「从这里分支」用 ——
        用户在轨迹里指哪条就切到哪条。

        工具对不会被切坏：``truncate_messages_at`` 会丢掉找不到声明者的孤立
        ``tool`` 消息，并从 assistant 上剥掉结果落在截断点之后的 ``tool_calls``
        （全被剥光且无正文的 assistant 整条丢弃）。否则新会话带悬空调用，
        下次请求会被 API 拒绝。

        Args:
            message_index: 消息在 **session.messages 原始空间**的索引（含该条）。
                轨迹面板投影的正是原始空间（collector 直接把 ``session.messages``
                逐条投影，不做合并），而分支要在 canonical 空间切 —— 两空间在
                ``normalize_message`` 丢弃非法条目（非法 role / 空 assistant /
                缺 tool_call_id 的 tool）时会错位，故此处先做索引换算。
            source_window: 源窗口（默认 self）；轨迹面板从插件侧调用时传宿主窗口。

        Returns:
            新窗口实例；失败返回 None。
        """
        session = self.session_manager.get_current_session()
        if not session:
            return None

        raw = list(getattr(session, "messages", None) or [])
        canonical = engine_messages.consolidate_messages(session.messages)
        if not canonical:
            return None
        # 原始下标 → canonical 下标。
        # ⚠️ 必须单趟 O(n)：曾写成「对每个 probe 重扫 raw[:probe+1] 并逐条
        # normalize_message」，那是 O(n²) 次 normalize —— 3000 条会话点一下
        # 分支就是数百万次调用，UI 直接卡死。
        # 非法条目（非法 role / 空 assistant / 缺 tool_call_id 的 tool）在
        # canonical 里不存在，映射落到**前一条有效消息**（也就是「切到最后一条
        # 真实存在的消息」），这是安全回退而非错位。
        idx = max(0, min(int(message_index), len(raw) - 1)) if raw else 0
        canon_index = 0
        seen = -1
        for i, m in enumerate(raw):
            if engine_messages.normalize_message(m) is not None:
                seen += 1
            if i == idx:
                canon_index = max(0, seen)
                break
        branch_messages = [copy.deepcopy(m) for m in engine_messages.truncate_messages_at(canonical, canon_index)]
        if not branch_messages:
            logger.warning(f"[msg-branch] 截断后消息为空，取消分支: index={message_index}")
            return None

        src = source_window or self
        base_name = (session.name or "对话").replace(" [分支]", "")
        tm = TabManagerWindow.get_instance() or TabManagerWindow.create_instance()
        try:
            new_window = tm.spawn_tab(
                src,
                branch=True,
                branch_messages=branch_messages,
                branch_name=f"{base_name} [分支]",
                project=getattr(src, "_current_project", None),
            )
        except TypeError:
            new_window = tm.spawn_tab(src, branch=True)
        if new_window is None:
            logger.warning("[msg-branch] spawn_tab 返回 None，分支未创建")
            return None
        logger.info(f"[msg-branch] 已在 messages[{message_index}] 处分支，消息数 {len(branch_messages)}")
        return new_window

    def _on_branch_from_card_requested(self, round_index: int, message_index: int = -1):
        """页脚「分支」按钮：以该条助手消息为界，把之前的消息复制成新会话

        与 tab 级分支的区别：tab 级复制整个会话，本方法只复制到**该条消息所在
        round 结束处**（含该条助手回复），用户可在任意一轮历史处开叉。

        Args:
            round_index: 该消息所属 user round 索引
            message_index: 消息在 _message_batch 中的索引（round_index 失效时的 fallback）
        """
        if round_index < 0 and message_index < 0:
            return

        session = self.session_manager.get_current_session()
        if not session:
            return

        canonical_messages = engine_messages.consolidate_messages(session.messages)
        round_ranges = engine_messages.get_user_round_ranges(canonical_messages)

        resolved_round = round_index
        if resolved_round < 0 or resolved_round >= len(round_ranges):
            # 从消息批次位置反推所属回合。
            resolved_round = -1
        if resolved_round < 0 and message_index >= 0:
            computed = 0
            for idx in range(message_index):
                if (
                    idx < len(self._message_batch)
                    and self._message_batch[idx]
                    and self._message_batch[idx][0].get("role") == "user"
                ):
                    computed += 1
            if computed < len(round_ranges):
                resolved_round = computed

        if resolved_round < 0 or resolved_round >= len(round_ranges):
            logger.warning(f"[card-branch] cannot determine valid round_index: {round_index}/{message_index}")
            return

        # 含该 round 的全部消息（含本条助手回复）→ 新会话的初始上下文
        cutoff = round_ranges[resolved_round][1]
        branch_messages = canonical_messages[:cutoff]
        if not branch_messages:
            return

        base_name = (session.name or "对话").replace(" [分支]", "")
        branch_name = f"{base_name} [分支]"
        if self._prepare_large_branch(branch_messages, branch_name):
            return
        project = self._current_project

        tm = TabManagerWindow.get_instance() or TabManagerWindow.create_instance()
        try:
            new_window = tm.spawn_tab(
                self,
                branch=True,
                branch_messages=branch_messages,
                branch_name=branch_name,
                project=project,
            )
        except TypeError:
            # 兼容：spawn_tab 未接受 branch_messages 时回退为整会话分支
            new_window = tm.spawn_tab(self, branch=True, project=project)

        if new_window is None:
            logger.warning("[card-branch] spawn_tab 返回 None，分支未创建")
            return
        logger.info(f"[card-branch] 已在 round {resolved_round} 处分支，消息数 {len(branch_messages)}")

    def _on_save_file_requested(self, code: str, lang: str):
        """
        处理保存文件请求

        Args:
            code: 代码内容
            lang: 代码语言
        """
        # 使用辅助函数获取默认文件名和扩展名
        ext = get_language_extension(lang)
        default_name = get_default_save_filename(lang, code)

        # 弹出文件保存对话框
        from PyQt5.QtWidgets import QFileDialog

        file_path, _ = QFileDialog.getSaveFileName(
            self, "保存代码文件", default_name, f"代码文件 (*{ext});;所有文件 (*.*)"
        )

        if not file_path:
            return

        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(code)
            _bottom_notice(self, InfoBar.success, "文件已保存", file_path, duration=3000)
        except Exception as e:
            logger.error(f"[LLMChatter] 保存文件失败: {e}")
            _bottom_notice(self, InfoBar.error, "保存失败", str(e), duration=3000)

    def _on_code_action(self, code: str, action: str = "copy"):
        from loguru import logger

        try:
            logger.info(f"[_on_code_action] action={action}, code_len={len(code)}")
            if action == "insert":
                self.insertResponse.emit(code)
            elif action == "create":
                self.createResponse.emit(code)
            elif action == "quote":
                area = getattr(self, "input_area", None)
                if area is not None:
                    area.insert_quote(code)
            elif action == "copy":
                from PyQt5.QtWidgets import QApplication

                clipboard = QApplication.clipboard()
                clipboard.setText(code)
                # 复制成功提示 - 使用 self 作为 parent
                logger.info("[_on_code_action] showing InfoBar")
                _bottom_notice(self, InfoBar.success, "已复制", "", duration=1500)
        except Exception as e:
            logger.error(f"[_on_code_action] 异常: {e}")
