# -*- coding: utf-8 -*-
"""刻度点击 → 用户批次定位的健壮性回归。

背景（真机症状）：提问刻度偶发「点了没反应」。刻度行数按 session.messages
计，批次结构由 `_sync_batch_structures` 在发送/流式完成时同步；两条序列
只要有一拍不同步，`_jump_to_history_question(index)` 的 index 就越界，
旧实现两段查找全落空后静默 return。

这里的用例锁定修复后的契约：
1. 结构同步时直接定位，不触发批次重建；
2. 结构落后时先重建再定位（而不是静默放弃）；
3. 批次序列与刻度行错位时按行 key 命中内容，不按序号跳到相邻提问。
"""

import types
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def _messages(questions: int):
    rows = []
    for i in range(questions):
        rows.append({"role": "user", "content": f"第 {i} 问"})
        rows.append({"role": "assistant", "content": f"第 {i} 答"})
    return rows


def _host(messages, batch):
    container = QWidget()
    layout = QVBoxLayout(container)
    session = SimpleNamespace(session_id="s", messages=messages)
    host = SimpleNamespace(
        _question_edge=SimpleNamespace(rows=[object() for _ in range(len(messages) // 2)]),
        session_manager=Mock(),
        _message_batch=batch,
        _batch_cards=[None for _ in batch],
        _visible_batch_start=0,
        _visible_batch_end=len(batch),
        chat_layout=layout,
        _test_container=container,
    )
    host.session_manager.get_current_session.return_value = session
    # 桩实例直接调用类里的批次同步实现（SimpleNamespace 不会自动带方法）
    host._sync_batch_structures = types.MethodType(
        OpenAIChatToolWindow._sync_batch_structures, host
    )
    host._build_user_prefix_cache = types.MethodType(
        OpenAIChatToolWindow._build_user_prefix_cache, host
    )
    host._clamp_visible_batch_window = types.MethodType(
        OpenAIChatToolWindow._clamp_visible_batch_window, host
    )
    located = []
    host._locate_and_scroll_to_batch = lambda idx: located.append(idx) or True
    host._scroll_to_target_node_index = Mock()
    host._start_question_card_jump = Mock()
    return host, located


def test_jump_locates_batch_when_structure_in_sync(qapp):
    messages = _messages(3)
    batch = [
        [messages[0]], [messages[1]],
        [messages[2]], [messages[3]],
        [messages[4]], [messages[5]],
    ]
    host, located = _host(messages, batch)
    host._sync_batch_structures = Mock()

    OpenAIChatToolWindow._jump_to_history_question(host, 2)

    assert located == [4], "第 3 问应落在 batch 4（user 批次索引 = 2*问号）"
    host._sync_batch_structures.assert_not_called(), "结构已同步时不得重建"


def test_jump_rebuilds_lagging_batch_structure_and_retries(qapp):
    messages = _messages(3)
    # 落后一拍：session 有 3 问，批次只同步到第 2 问（含尾部 assistant）。
    batch = [
        [messages[0]], [messages[1]],
        [messages[2]], [messages[3]],
    ]
    host, located = _host(messages, batch)

    OpenAIChatToolWindow._jump_to_history_question(host, 2)

    assert len(host._message_batch) == 6, "重建后批次应覆盖全部 3 问"
    assert located == [4], "重试必须定位到重建后的第 3 问批次"


def test_jump_warns_when_row_cannot_be_resolved(qapp, caplog=None):
    messages = _messages(1)
    host, located = _host(messages, [[messages[0]], [messages[1]]])
    layout = host.chat_layout
    assert layout.count() == 0

    # 越界行号：三段查找与重建都无法命中 → 必须留下 warning 而不是静默返回
    from loguru import logger

    records = []
    sink_id = logger.add(lambda message: records.append(str(message)), level="WARNING")
    try:
        OpenAIChatToolWindow._jump_to_history_question(host, 9)
    finally:
        logger.remove(sink_id)

    assert located == []
    assert any("[QuestionEdge]" in text and "未命中" in text for text in records)

def test_jump_matches_row_key_when_batch_sequence_drifted(qapp):
    """批次里残留一条 user 批次使序号整体后移：按序号会跳到上一问。"""
    from plugins.qt_frontend.widgets.question_edge_navigator import question_previews

    messages = _messages(3)
    host, located = _host(messages, [[messages[0]], [messages[1]], [messages[2]], [messages[3]]])
    host._question_edge.rows = question_previews(messages)
    stray = {"role": "user", "content": "已删除但残留的提问"}
    host._message_batch = [
        [stray],
        [messages[0]],
        [messages[1]],
        [messages[2]],
        [messages[3]],
        [messages[4]],
        [messages[5]],
    ]
    host._locate_and_scroll_to_batch = lambda idx: (located.append(idx), True)[1]

    OpenAIChatToolWindow._jump_to_history_question(host, 1)

    assert located == [3], "第 2 问必须落在内容对应的 batch 3，而不是序号 batch 1"

def test_jump_distinguishes_duplicate_questions_by_occurrence(qapp):
    """相同内容重复提问按出现序号区分，不能都落在第一处。"""
    from plugins.qt_frontend.widgets.question_edge_navigator import question_previews

    messages = [
        {"role": "user", "content": "同一个问题"},
        {"role": "assistant", "content": "答 1"},
        {"role": "user", "content": "同一个问题"},
        {"role": "assistant", "content": "答 2"},
    ]
    host, located = _host(messages, [
        [messages[0]], [messages[1]], [messages[2]], [messages[3]],
    ])
    host._question_edge.rows = question_previews(messages)
    host._locate_and_scroll_to_batch = lambda idx: (located.append(idx), True)[1]

    OpenAIChatToolWindow._jump_to_history_question(host, 1)

    assert located == [2], "重复提问的第 2 次必须落在第二个用户批次"

def test_keyed_jump_loads_matched_batch_even_when_row_order_drifted(qapp):
    from plugins.qt_frontend.widgets.question_edge_navigator import question_previews

    messages = _messages(2)
    messages[2]["_turn_id"] = "second"
    host, located = _host(messages, [[{"role": "user", "content": "旧卡"}], *([m] for m in messages)])
    host._question_edge.rows = question_previews(messages)
    host._visible_batch_start = 4
    host._locate_and_scroll_to_batch = lambda idx: located.append(idx) or False

    OpenAIChatToolWindow._jump_to_history_question(host, 1)

    assert located == [3]
    host._scroll_to_target_node_index.assert_called_once_with(1, 3, question_key="turn:second")


def test_missing_key_never_selects_replacement_at_same_row(qapp):
    from plugins.qt_frontend.widgets.question_edge_navigator import question_previews

    messages = _messages(1)
    host, located = _host(messages, [[m] for m in messages])
    host._question_edge.rows = question_previews([{"role": "user", "content": "已撤回", "_turn_id": "gone"}])

    OpenAIChatToolWindow._jump_to_history_question(host, 0)
    assert located == []
    host._start_question_card_jump.assert_not_called()


def test_same_text_turn_survives_reload_and_previous_turn_removal():
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_backend.core.conversation.message_content import find_turn_index, group_messages_for_display, to_api_message
    from plugins.qt_frontend.widgets.question_edge_navigator import locate_question_batch, question_previews

    session = ChatSession()
    session.add_user_message("继续")
    session.add_user_message("继续")
    restored = ChatSession.from_dict(session.to_dict())
    first, second = restored.messages
    assert first["_turn_id"] != second["_turn_id"]
    assert second["_turn_id"] == session.messages[1]["_turn_id"]
    assert "_turn_id" not in to_api_message(second)
    key = question_previews(restored.messages)[1].key
    card = SimpleNamespace(_round_index=1, _turn_id=second["_turn_id"])
    restored.set_messages([second])
    assert locate_question_batch(group_messages_for_display(restored.messages), key) == 0
    assert find_turn_index(restored.messages, first["_turn_id"]) is None
    from importlib import import_module

    assert import_module("plugins.system-file-changes.ui.card_diff").find_card_round(restored, card) == 0


def test_undo_with_removed_turn_id_leaves_replacement_intact():
    session = SimpleNamespace(session_id="s", messages=[{"role": "user", "content": "继续", "_turn_id": "new"}])
    host = SimpleNamespace(session_manager=Mock(), _current_session_id="s", _truncate_session_from_user_round=Mock())
    host._withdraw_pending_card = OpenAIChatToolWindow._withdraw_pending_card.__get__(host)
    host.session_manager.get_current_session.return_value = session
    card = SimpleNamespace(role="user", _turn_id="removed", _round_index=0)
    OpenAIChatToolWindow._undo_from_message(host, card)
    host._truncate_session_from_user_round.assert_not_called()
    assert session.messages[0]["_turn_id"] == "new"


def test_clicked_diff_resolves_current_index_from_original_turn(monkeypatch):
    from importlib import import_module

    plugin = import_module("plugins.system-file-changes.ui.card_diff")
    session = SimpleNamespace(messages=[
        {"role": "user", "content": "继续", "_turn_id": "remaining"},
        {"role": "user", "content": "继续", "_turn_id": "next"},
    ])
    host = SimpleNamespace(session_manager=Mock())
    host.session_manager.get_current_session.return_value = session
    card = SimpleNamespace(_turn_id="remaining", _message_index=3, _resolve_footer_host=lambda: host,
                           get_inline_panel=lambda _: None)
    show = Mock()
    monkeypatch.setattr(plugin, "_on_card_diff_requested", show)
    plugin.open_card_diff({"card": card})
    show.assert_called_once_with(host, 0, 3)
