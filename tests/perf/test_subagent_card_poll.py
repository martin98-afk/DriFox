"""不同轮次共用子线程。对比完整重读和同一张会话卡反复轮询，使用真实插件数据库代理。"""

import tracemalloc
from statistics import median
from time import perf_counter
from types import SimpleNamespace

import orjson
import pytest

from tests.plugins.test_subagent_threads import runtime, start, store  # noqa: F401
from tests.plugins.test_system_subagent_session_card import card  # noqa: F401


@pytest.mark.perf
def test_card_poll(store, card):
    first = ""
    for i in range(12):
        turn = f"turn-{i}"
        start(store, turn, first)
        store.execute_many(
            [
                (
                    f"INSERT INTO {store.events} (turn_id,kind,payload) VALUES (?,?,?)",
                    (
                        turn,
                        "ai_response",
                        orjson.dumps({"type": "ai_response", "content": f"{i}-{j}" + "正文" * 250}).decode(),
                    ),
                )
                for j in range(400)
            ]
        )
        if i < 11:
            assert store.finish_if_drained(turn, "ok")
        first = turn
    card._task_id = first
    facade = SimpleNamespace(thread_store=store)
    full = SimpleNamespace(thread_store=SimpleNamespace(history=store.history, turn_headers=store.turn_headers))
    tail = [{"type": "thinking", "content": "尚未写入"}]

    def poll(source):
        return card._merge_thread_logs(source, "session", "first", tail)

    expected = poll(full)
    assert len(expected) == 4813
    peaks = {}
    for label, source in [("full", full), ("poll", facade)]:
        samples = []
        for i in range(7):
            t0 = perf_counter()
            result = poll(source)
            samples.append((perf_counter() - t0) * 1000)
            assert result == expected
        tracemalloc.start()
        try:
            result = poll(source)
            peak = peaks[label] = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        print(
            f"{label} first_ms={samples[0]:.3f} median_ms={median(samples[1:]):.3f} peak_bytes={peak} rows={len(result)}"
        )
    assert peaks["poll"] * 10 < peaks["full"]
    store.event(first, "ai_response", {"type": "ai_response", "content": "追加"})
    t0 = perf_counter()
    appended = poll(facade)
    print(f"append_ms={(perf_counter() - t0) * 1000:.3f}")
    assert appended == poll(full) and len(appended) == 4814

    task = runtime.SubAgentTaskStore(store.db)
    assert task.save(first, "explore", "question", event_logs=True, session_id="session")
    tail = task.get(first)["logs"]
    assert len(tail) == 200
    expected = poll(full)
    assert len(expected) == 4813
    assert poll(facade) == expected
    samples = []
    for _ in range(7):
        t0 = perf_counter()
        tail = task.get(first)["logs"]
        result = poll(facade)
        samples.append((perf_counter() - t0) * 1000)
        assert result == expected
    print(f"with_task_store_ms={median(samples):.3f}")
