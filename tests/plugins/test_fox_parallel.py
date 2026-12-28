"""Fox 同一模型响应的多工具配对。只允许在发送副本消除已知重复的推理字段。"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.workers.runtime_strategy import Strategy


def response(*ids):
    seq = []
    calls = {}
    for i, cid in enumerate(ids):
        call = {
            "id": cid,
            "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
        }
        calls[i] = call
        seq.extend(
            [
                {
                    "role": "assistant",
                    "reasoning_content": "共享内容",
                    "tool_calls": [call],
                },
                {"role": "tool", "tool_call_id": cid, "content": f"结果 {i}"},
            ]
        )
    return seq, calls


def test_same_response_only_and_no_changes_to_storage():
    strategy = Strategy(SimpleNamespace())
    items, calls = response("a", "b", "c")
    items[0]["content"] = "正文"
    prior, _ = response("old1", "old2")
    later, other = response("x", "y")
    full = prior + items + [{"role": "user", "content": "继续"}] + later
    before = deepcopy(full)
    assert strategy.request_messages(full) is full
    strategy.record_parallel(calls)
    strategy.record_parallel(other)
    wire = strategy.request_messages(full)
    assert full == before
    assert wire[:4] == prior
    assert wire[4] == dict(items[0], tool_calls=list(calls.values()))
    assert wire[5:8] == items[1::2]
    assert wire[8]["content"] == "继续"
    assert wire[9] == dict(later[0], tool_calls=list(other.values()))
    assert wire[10:] == later[1::2]
    assert strategy.request_messages(wire) is wire
    assert strategy.request_messages(full) == wire
    strategy.invalidate()
    assert strategy.request_messages(full) is full


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "extra",
        "text",
        "reasoning",
        "no_reasoning",
        "signature",
        "id",
        "reordered",
        "clash",
        "interject",
    ],
)
def test_incomplete_or_ambiguous_pairs_are_left_intact(change):
    s = Strategy(SimpleNamespace())
    items, calls = response("a", "b")
    s.record_parallel(calls)
    if change == "missing":
        items.pop()
    elif change == "extra":
        items[2]["tool_calls"].append(calls[0])
    elif change == "text":
        items[2]["content"] = "中途输出"
    elif change == "reasoning":
        items[2]["reasoning_content"] = "另一份"
    elif change == "no_reasoning":
        for i in [0, 2]:
            items[i].pop("reasoning_content")
    elif change == "signature":
        items[2]["tool_calls"][0]["thought_signature"] = "other"
    elif change == "id":
        items[0]["tool_calls"][0]["id"] = "unrelated"
    elif change == "reordered":
        items[1], items[3] = items[3], items[1]
    elif change == "clash":
        items.extend(deepcopy(items))
    elif change == "interject":
        items.insert(2, {"role": "user", "content": "停"})
    assert s.request_messages(items) is items


def test_parallel_requires_distinct_ids_and_multiple_calls():
    s = Strategy(SimpleNamespace())
    for calls in (
        None,
        {},
        {0: {}},
        {0: {"id": "a"}, 1: {"id": "a"}},
        {0: {"id": "b"}, 1: {"id": None}},
    ):
        s.record_parallel(calls)
    assert not s.batches
