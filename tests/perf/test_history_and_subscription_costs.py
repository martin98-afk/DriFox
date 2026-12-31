"""长会话切换、提问定位和插件订阅资源的离屏基准。"""

import tracemalloc
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace
from weakref import ref

import pytest

from drifox_zero.capabilities.providers._subscriptions import listen
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.storage_backend.store import message_log
from tests.core.test_message_log import store  # noqa: F401

pytestmark = pytest.mark.perf


def _measure(label, run):
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        result = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        del result
    tracemalloc.start()
    try:
        result = run()
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f"{label} median_ms={median(samples[2:]):.3f} peak_bytes={peak} retained_bytes={retained}")
    return result


@pytest.mark.parametrize("legacy", [False, True])
def test_question_navigation(qapp, legacy):
    from plugins.qt_frontend.widgets.question_edge_navigator import (
        QuestionBatchIndex,
        locate_question_batch,
        question_previews,
    )

    messages = []
    for i in range(4000):
        question = {"role": "user", "content": f"第 {i} 个问题"}
        if not legacy:
            question["_turn_id"] = str(i)
        messages.extend([question, {"role": "assistant", "content": f"回复 {i}"}])
    rows = _measure(f"previews legacy={legacy}", lambda: question_previews(messages))
    assert rows[-1].excerpt == "回复 3999"
    batches = [[msg] for msg in messages]
    index = QuestionBatchIndex(batches)
    target = rows[-1].key
    result = _measure(f"jump legacy={legacy}", lambda: locate_question_batch(batches, target, batch_index=index))
    assert result == len(messages) - 2


@pytest.mark.parametrize("extra", [False, True])
def test_light_read(store, extra):  # noqa: F811
    messages = [{"role": "assistant", "content": f"回复 {i}"} for i in range(3600)]
    if extra:
        for i, msg in enumerate(messages):
            msg["reasoning_content"] = "独立保存的过程文本" * 50 + str(i)
    assert store.save_session({"session_id": "read", "messages": messages})
    conn = store._db._conn
    head = message_log.revision(conn.execute("SELECT messages FROM sessions WHERE session_id='read'").fetchone()[0])
    rows = _measure(f"light extra={extra}", lambda: message_log.read_messages(conn, "read", head, 3))
    assert len(rows) == len(messages) and rows[-3:] == messages[-3:]
    assert ("_x_ref" in rows[0]) is extra
    assert "reasoning_content" not in rows[0]


def test_queued_callbacks():
    class Permission:
        def __call__(self):
            pass

    registry = CapabilityRegistry()
    ctx = SimpleNamespace(registry=registry, plugin="bench", surface="ui")
    queue = []

    def connect(deliver):
        queue.append(deliver)
        return lambda: None

    def subscribe():
        return [listen(ctx, "stream", str, connect) for _ in range(4096)]

    try:
        ctx.check_access = Permission()
        guard = ref(ctx.check_access)
        tracemalloc.start()
        try:
            handles = subscribe()
            print(f"4096 subscriptions retained_bytes={tracemalloc.get_traced_memory()[0]}")
        finally:
            tracemalloc.stop()
        assert queue[0](42) == "42"
        for close in handles:
            assert close is not None
            close()
        del ctx.check_access
        assert guard() is None
        assert not registry._effects and all(deliver(42) is None for deliver in queue)
    finally:
        registry.clear()


def test_long_history_undo_and_compact(store):  # noqa: F811
    messages = [{"role": "user", "content": str(i)} for i in range(12000)]
    sid = "undo"
    assert store.save_session({"session_id": sid, "messages": messages})
    conn = store._db._conn
    previous = message_log.replay(conn, sid, 1)
    current = previous[:-2]

    def undo():
        conn.execute("SAVEPOINT undo")
        try:
            return message_log.append_change(conn, sid, 1, previous, current, messages, ())
        finally:
            conn.execute("ROLLBACK TO undo")
            conn.execute("RELEASE undo")

    assert _measure("undo", undo) == 2
    edited = [*messages[:-1], {"role": "user", "content": "替换最后一条"}]
    changed = [*previous[:-1], message_log.digest(edited[-1])]

    def replace_tail():
        conn.execute("SAVEPOINT edit")
        try:
            return message_log.append_change(conn, sid, 1, previous, changed, edited, ())
        finally:
            conn.execute("ROLLBACK TO edit")
            conn.execute("RELEASE edit")

    assert _measure("replace-tail", replace_tail) == 2
    assert store.save_session({"session_id": sid, "messages": messages[:-2]})

    def compact():
        conn.execute("SAVEPOINT compact")
        try:
            return message_log.compact_session(conn, sid, 2, keep=1)
        finally:
            conn.execute("ROLLBACK TO compact")
            conn.execute("RELEASE compact")

    assert _measure("compact", compact) == 2
    assert message_log.replay(conn, sid, 2) == current
