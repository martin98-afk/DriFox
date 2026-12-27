"""切回标签恢复用户卡时，仍有效的占位也可能排在流式回复之后。"""

import pytest

from plugins.qt_frontend.widgets.message_card import MessageCard
from tests.widgets.test_virtual_scroll_recycle_rebuild_loop import BATCH, win  # noqa: F401


@pytest.mark.parametrize("misplaced", [False, True])
def test_restore_question_before_streaming_reply(qapp, win, misplaced):  # noqa: F811
    layout = win.chat_layout
    idx = BATCH - 2
    original = win._batch_cards[idx][0]
    reply = win._batch_cards[idx + 1][0]
    win._current_assistant_card = reply
    win._message_batch[idx] = [{"role": "user", "content": "问题", "_turn_id": "turn"}]
    win._remember_reading_offset = lambda ph: None
    win._should_follow_bottom = lambda: True

    def add_question(content, *, insert_index, **kwargs):
        card = MessageCard(role="user", parent=win.chat_container)
        card.setFixedHeight(120)
        card._lazy_rendered = True
        win._add_chat_widget(card, insert_index=insert_index)
        return card

    layout.removeWidget(original)
    original.hide()
    question = add_question("问题", insert_index=idx)
    question._message_index = idx
    question.is_layout_height_settled = lambda: True
    win._batch_cards[idx] = [question]
    win._append_user_message = add_question
    win.chat_scroll_area.hide()
    win._unload_batch(idx)
    ph = win._batch_placeholders[idx]
    if misplaced:
        # 注入错位：保留有效占位和批次映射，仅改变占位在布局中的位置。
        layout.removeWidget(ph)
        layout.addWidget(ph)
        assert layout.indexOf(ph) > layout.indexOf(reply)
    win.chat_scroll_area.show()
    win._restore_pending_placeholder_batches([(idx, layout.indexOf(ph))])
    qapp.processEvents()
    restored = win._batch_cards[idx][0]
    assert idx not in win._batch_placeholders
    assert layout.indexOf(restored) == idx
    assert layout.indexOf(reply) == idx + 1
    assert restored.y() < reply.y()
