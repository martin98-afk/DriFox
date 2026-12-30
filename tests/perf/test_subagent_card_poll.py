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

    # 连续轮询保留最后一次页面快照，包含任务表反序列化和全线程合并。
    def refresh():
        nonlocal tail
        tail = task.get(first)["logs"]
        card._logs = poll(facade)
        assert card._logs == expected

    tracemalloc.start()
    try:
        for _ in range(10):
            refresh()
        warmed = tracemalloc.get_traced_memory()[0]
        for _ in range(1000):
            refresh()
        growth = tracemalloc.get_traced_memory()[0] - warmed
    finally:
        tracemalloc.stop()
    print(f"polls=1000 retained_delta_bytes={growth}")
    assert growth < peaks["full"] // 10


@pytest.mark.perf
@pytest.mark.parametrize("count", [200, pytest.param(4800, marks=pytest.mark.perf_long)])
def test_card_render_preparation(card, monkeypatch, count):
    """隔离页面准备耗时。调用同一个 MessageCard 块转换器，排除异步布局和绘制波动。"""
    card._agent_name = "agent"
    card._summary = {"status": "running"}
    card._logs = [{"type": "ai_response", "content": str(i) + "正文" * 250} for i in range(count)]
    outputs = []
    monkeypatch.setattr(card, "_sync_message_card", lambda: outputs.append(card._logs_to_message_blocks()))
    peaks = {}
    for mode in ("html", "card"):
        # 旧版 WebView 声明 setHtml 时仍然生成原样页面。
        received = []
        card._web_view = (
            SimpleNamespace(setHtml=lambda html: received.append(len(html))) if mode == "html" else object()
        )
        samples = []
        for _ in range(3):
            t0 = perf_counter()
            card._render_logs()
            samples.append((perf_counter() - t0) * 1000)
        tracemalloc.start()
        try:
            card._render_logs()
            peaks[mode] = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert bool(received) == (mode == "html")
        print(f"{mode} rows={count} prepare_ms={median(samples):.3f} peak_bytes={peaks[mode]}")
    assert len(outputs) == 8 and len(outputs[0]) == count
    assert all(rows == outputs[0] for rows in outputs)
    assert peaks["card"] * 5 < peaks["html"]
