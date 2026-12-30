"""长会话切换的 CPU 路径。分开记录规范化、分批、提问导航，避免把写盘耗时算进首屏。"""

from statistics import median
from time import perf_counter_ns

import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.conversation_engine.core.conversation.message_content import group_messages_for_display
from plugins.qt_frontend.widgets.question_edge_navigator import question_previews


def _messages(style, size):
    messages = []
    for i in range(size):
        user: dict = {"role": "user", "content": f"第 {i} 个问题，当前进度如何？", "timestamp": "2026-12-01 11:10:01"}
        reply: dict = {
            "role": "assistant",
            "model_name": "bench",
            "content": f"回复 {i}。" + "本轮进度说明。\n" * 60,
            "timestamp": "2026-12-01 11:10:02",
        }
        if style != "legacy":
            user.update(_turn_id=f"turn-{i}", ts_ms=1800000000000 + i, params={})
            reply.update(ts_ms=1800000000001 + i, provider_name="bench")
        if style == "tools":
            reply.update(
                _output_phase="process",
                reasoning_content="需要查看进度",
                tool_calls=[{"id": str(i), "type": "function", "function": {"name": "check", "arguments": "{}"}}],
            )
            messages.extend(
                [
                    user,
                    reply,
                    {"role": "tool", "content": "已完成", "tool_call_id": str(i), "arguments": {"item": i}},
                    {"role": "assistant", "content": "已检查", "_output_phase": "final"},
                ]
            )
        else:
            messages.extend([user, reply])
    return messages


@pytest.mark.perf
@pytest.mark.parametrize("style", ["legacy", "modern", "tools"])
def test_history_message_preparation(style):
    size = 2000
    source = _messages(style, size)
    normalize, group, question = [], [], []
    for _ in range(12):
        start = perf_counter_ns()
        session = ChatSession(messages=source)
        normalized = perf_counter_ns()
        batches = group_messages_for_display(session.messages, consolidated=True)
        grouped = perf_counter_ns()
        previews = question_previews(session.messages)
        end = perf_counter_ns()
        assert len(batches) == 2 * size and len(previews) == size
        assert previews[-1].title == f"第 {size - 1} 个问题，当前进度如何？"
        assert previews[-1].excerpt.startswith("已检查" if style == "tools" else "回复")
        normalize.append((normalized - start) / 1e6)
        group.append((grouped - normalized) / 1e6)
        question.append((end - grouped) / 1e6)
        del session, batches, previews
    print(
        f"{style} {size} 轮，规范化 {median(normalize[2:]):.3f} ms，"
        f"分批 {median(group[2:]):.3f} ms，提问预览 {median(question[2:]):.3f} ms"
    )


@pytest.mark.perf
def test_restored_question_jump(qapp):
    """相同的提问、批次与定位键，交替测量逐条查找和预建索引查找。"""
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets.question_edge_navigator import QuestionBatchIndex, locate_question_batch
    from plugins.qt_frontend.widgets.ui_helpers import prepare_history_display

    messages = []
    for i in range(4000):
        messages.append({"role": "user", "content": f"第 {i} 个问题" + "这是一段粘贴的说明。" * 115})
        messages.append({"role": "assistant", "content": f"回复 {i}"})
    prepared = prepare_history_display(SimpleNamespace(messages=messages, _messages_version=1), consolidated=True)
    batches = prepared.batches
    key = prepared.previews[-1].key
    indexes = (QuestionBatchIndex(batches), prepared.batch_index)
    samples = ([], [])
    for run in range(12):
        for mode in (0, 1) if run % 2 else (1, 0):
            start = perf_counter_ns()
            result = locate_question_batch(batches, key, batch_index=indexes[mode])
            elapsed = (perf_counter_ns() - start) / 1e6
            assert result == len(batches) - 2
            if run >= 2:
                samples[mode].append(elapsed)
    print(f"4000 轮旧会话末问定位，普通索引 {median(samples[0]):.3f} ms，恢复索引 {median(samples[1]):.3f} ms")
