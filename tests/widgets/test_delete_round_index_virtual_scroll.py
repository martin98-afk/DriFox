# -*- coding: utf-8 -*-
"""回归：长会话（只渲染尾部窗口）删除轮次不得错位/只删 UI。

## 用户可见现象（2026-12-24）

「删除消息有时候只有 UI 生效，发送的消息还是会带删除的消息」：
长会话里删掉一张 user 卡片（UI 卡片消失），但 session.messages 里那轮仍在，
下次发送给模型仍带上被删内容；同时更早的一轮被静默删掉。

## 根因

1. 长会话加载只渲染尾部窗口（`_visible_batch_start.._visible_batch_end`），
   前面批次的 `_batch_cards[i] = None` 且无占位（从未渲染）。
2. `_delete_user_round` 删除后调 `_rebuild_batch_cards_from_layout`，它按
   「布局存活卡顺序」从 batch 0 开始编号 —— 布局只有尾部窗口的卡，于是所有
   存活卡的 `_message_index` / `_round_index` 整体错位（偏小）。
3. 删除路径只信 `card._round_index`（撤销路径 2026-11-06 已改 session 优先），
   第二次删除按错位的 round_index 截断 session → 删错轮，被删轮仍在 session。

运行: uv run pytest tests/widgets/test_delete_round_index_virtual_scroll.py -v
"""

import sys
import inspect
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import plugins.qt_frontend.main_widget as mw
from plugins.conversation_engine.core.conversation.chat_session import ChatSession, SessionManager
from plugins.qt_frontend.widgets.message_card import MessageCard

BATCH_H = 200


def _round_msgs(i: int):
    return [
        {"role": "user", "content": f"问题{i}", "timestamp": f"2026-12-24 10:{i:02d}:00"},
        {"role": "assistant", "content": f"回答{i}", "timestamp": f"2026-12-24 10:{i:02d}:30"},
    ]


class _LongWin:
    """长会话宿主：只把尾部窗口的批次建卡进布局，前面批次既无卡也无占位。"""

    def __init__(self, n_rounds: int = 20, tail_batches: int = 12):
        self.win = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
        w = self.win
        w.session_manager = SessionManager()
        messages = []
        for i in range(n_rounds):
            messages.extend(_round_msgs(i))
        session = ChatSession(messages=messages)
        w.session_manager.sessions.append(session)
        w.session_manager.current_index = 0
        w.history_manager = MagicMock()
        w._current_session_id = session.session_id
        w._current_project = None
        w._is_streaming = False
        w._truncation_sentinel = None
        w._is_virtual_recycling = False
        w._is_loading_history_batches = False
        w._batch_placeholders = {}
        w._batch_placeholder_overhead = {}
        w._pending_lazy_cards = []
        w._lazy_batch_timer_active = False
        w._last_visible_card_ids = set()
        w._resize_preview_active = False
        w._user_intentionally_away_from_bottom = False
        w._history_drag_full = False
        w._visible_batch_end = n_rounds * 2
        w._visible_batch_start = max(0, w._visible_batch_end - tail_batches)

        w.chat_scroll_area = QScrollArea()
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        w.chat_scroll_area.setWidget(container)
        w.chat_container = container
        w.chat_layout = layout

        w.virtual_scroll_timer = MagicMock()
        w._virtual_scroll_timer = MagicMock()
        w._sync_single_card_width = MagicMock()
        w._persist_session_after_mutation = MagicMock()
        w._finalize_local_session_mutation = MagicMock()
        w._update_history_questions_badge = MagicMock()
        w._recount_rendered_cards = MagicMock()
        w._get_load_msg_extras_fn = MagicMock(return_value=None)
        w._restore_meta_from_batch = MagicMock()
        w._enqueue_card_diff_stats = MagicMock()
        w._update_node_preview = MagicMock()
        w._should_follow_bottom = MagicMock(return_value=False)
        w._refresh_context_usage_indicator = MagicMock()
        w._build_undo_entry = MagicMock(return_value=None)

        def fake_append_user(content, **kwargs):
            card = MessageCard(role="user", parent=w.chat_container)
            card._round_index = kwargs.get("user_round_index")
            idx = kwargs.get("insert_index")
            if idx is not None:
                w.chat_layout.insertWidget(idx, card, 0, Qt.AlignRight)
            else:
                w.chat_layout.addWidget(card, 0, Qt.AlignRight)
            return card

        def fake_append_assistant(**kwargs):
            card = MessageCard(role="assistant", parent=w.chat_container)
            card._round_index = kwargs.get("round_index")
            idx = kwargs.get("insert_index")
            if idx is not None:
                w.chat_layout.insertWidget(idx, card, 0, Qt.AlignLeft)
            else:
                w.chat_layout.addWidget(card, 0, Qt.AlignLeft)
            return card

        w._append_user_message = fake_append_user
        w._append_assistant_message = fake_append_assistant

        from plugins.conversation_engine.core.conversation.message_content import group_messages_for_display

        w._message_batch = group_messages_for_display(session.messages)
        n = len(w._message_batch)
        w._batch_cards = [None] * n
        self.cards = {}
        for idx in range(w._visible_batch_start, n):
            batch = w._message_batch[idx]
            role = batch[0].get("role")
            card = MessageCard(role=role, parent=container)
            card.setFixedHeight(BATCH_H)
            card._message_index = idx
            card._round_index = idx // 2
            card._lazy_rendered = True
            card._turn_id = f"turn-{idx // 2}"
            if role == "user":
                layout.addWidget(card, 0, Qt.AlignRight)
            else:
                layout.addWidget(card, 0, Qt.AlignLeft)
            w._batch_cards[idx] = [card]
            self.cards[idx] = card
        w._build_user_prefix_cache()


def test_delete_after_windowed_load_keeps_round_index_aligned():
    """长会话只渲染尾部窗口时，删除一轮后存活卡片的 _round_index 不得错位。"""
    env = _LongWin(n_rounds=20, tail_batches=12)
    w = env.win
    target = env.cards[38]  # 第 20 轮 user 卡（round_index=19）
    assert target._round_index == 19

    w._delete_user_round(target)

    # 删除本身正确：第 19 轮从 session 移除
    session = w.session_manager.get_current_session()
    assert len(session.messages) == 38, f"session 应剩 19 轮 38 条，实际 {len(session.messages)}"
    # 存活卡片（尾部窗口内的第 14..19 轮）的 _round_index 必须仍等于真实轮次
    for idx in range(w._visible_batch_start, 38):
        card = env.cards.get(idx)
        if card is None:
            continue
        assert card._round_index == idx // 2, (
            f"批次 {idx} 的卡 _round_index={card._round_index}，应为 {idx // 2}（重排错位）"
        )


def test_second_delete_removes_clicked_round_not_earlier_round():
    """连续两次删除：第二次必须删掉用户点的那一轮，而不是错位后的更早轮次。"""
    env = _LongWin(n_rounds=20, tail_batches=12)
    w = env.win

    # 第一次：删最后一轮（round 19）
    w._delete_user_round(env.cards[38])
    session = w.session_manager.get_current_session()
    assert len(session.messages) == 38

    # 第二次：删第 19 轮（原批次 36，round 18）
    target2 = env.cards[36]
    w._delete_user_round(target2)

    contents = [m.get("content") for m in session.messages]
    assert "问题18" not in contents, f"被删除的第 19 轮仍在 session：{contents[-6:]}"
    assert "回答18" not in contents
    assert "问题4" in contents, "更早的第 5 轮被误删（错位 round_index 指向了它）"
    assert len(session.messages) == 36, f"应剩 18 轮 36 条，实际 {len(session.messages)}"


def test_delete_does_not_remove_ui_when_round_unlocatable():
    """定位失败时不得先删 UI 卡片（否则只有 UI 生效、session 未变）。"""
    env = _LongWin(n_rounds=20, tail_batches=12)
    w = env.win
    target = env.cards[38]
    # 卡片簿记失效：round_index 越界、无 session 可定位、批次登记也失效
    target._round_index = 999
    target._message_index = 999
    target._turn_id = None
    target.get_plain_text = lambda: "不存在的内容"
    w._batch_cards[38] = None

    before_layout = w.chat_layout.count()
    w._delete_user_round(target)
    assert w.chat_layout.count() == before_layout, "定位失败时不应删除 UI 卡片"
    session = w.session_manager.get_current_session()
    assert len(session.messages) == 40
    assert len(session.messages) == 40


def test_delete_keeps_truncation_sentinel_for_late_finalize():
    """源码契约：非流式删除不得清空截断哨兵。

    停止后 finalize 仍在后台跑（_is_streaming 已 False），旧 worker 的
    _on_finalize_complete 迟到时若无哨兵，会用旧快照合并回 session →
    已删消息复活（UI 卡片已删但发送仍带上）。
    """
    src = inspect.getsource(mw.OpenAIChatToolWindow._delete_message)
    assert "self._truncation_sentinel = None" not in src, (
        "删除后清哨兵会让后台 finalize 的旧快照合并回 session → 已删消息复活"
    )

if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
