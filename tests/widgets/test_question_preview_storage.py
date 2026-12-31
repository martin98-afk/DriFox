"""提问刻度的惰性回复列表与旧版书签定位。"""

from plugins.qt_frontend.widgets.question_edge_navigator import (
    QuestionBatchIndex,
    QuestionPreview,
    locate_question_batch,
    question_previews,
)


def test_preview_preserves_mutable_lists_and_nested_reply_boundaries():
    content = [{"type": "text", "text": "第一段"}]
    messages = [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": content},
        {"role": "user", "content": "空白"},
    ]
    first, empty = question_previews(messages)
    assert first.replies == [content] and first.replies[0] is content
    first.replies.append("新回复")
    assert first.excerpt == "新回复" and empty.replies == []
    replies = ["第一段"]
    preview = QuestionPreview("问题", "key", replies)
    assert preview.replies is replies
    preview.replies = ["替换"]
    assert preview.excerpt == "替换"
    messages[2:] = [
        {"role": "assistant", "content": "第二段"},
        {"role": "assistant", "content": "<think>隐藏</think>"},
    ]
    row = question_previews(messages)[0]
    assert row.excerpt == "第二段"
    assert row.replies == [content, "第二段", "<think>隐藏</think>"]


def test_legacy_jump_counts_only_visible_matches_with_same_stamp():
    msg = {"role": "user", "content": "同一问题", "timestamp": "2026/12/01 10:11:12"}
    messages = [
        msg,
        {**msg, "_hook_injected": True},
        {**msg, "_turn_id": "modern"},
        {**msg, "timestamp": "2026"},
        {**msg, "content": "另一问题"},
        msg.copy(),
    ]
    batches = [[m] for m in messages]
    index = QuestionBatchIndex(batches)
    rows = question_previews(messages)
    assert rows[-1].key == rows[0].key[:-1] + "2"
    assert [locate_question_batch(batches, r.key, batch_index=index) for r in rows] == [0, 2, 3, 4, 5]
    assert locate_question_batch(batches, rows[0].key[:-1] + "02") is None
