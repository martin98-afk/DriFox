"""比较管道帧移交和持久化快照的 Python 额外分配。输入和 Qt 原生分配不计入。"""

import tracemalloc
from statistics import median
from time import perf_counter_ns

import pytest

from plugins.qt_frontend.widgets import servo_view
from plugins.session_storage.store import message_log, session_repository

pytestmark = pytest.mark.perf


def _allocations(run):
    own = not tracemalloc.is_tracing()
    if own:
        tracemalloc.start()
    try:
        start = tracemalloc.get_traced_memory()[0]
        if own:
            tracemalloc.reset_peak()
        result = run()
        retained, peak = tracemalloc.get_traced_memory()
        return result, retained - start, peak - start
    finally:
        if own:
            tracemalloc.stop()


def test_pixel_packet_peak():
    pixels = bytes((0, 77, 91, 255)) * 1920 * 1080
    data = b"HEADER" + pixels + b"tail"
    end = 6 + len(pixels)

    def copy(buffer):
        payload = buffer[6:end]
        del buffer[:end]
        return payload, buffer

    def handoff(buffer):
        return servo_view._take_packet(buffer, 6, end, True)

    for take in (copy, handoff):
        timings = []
        for _ in range(13):
            buffer = bytearray(data)
            started = perf_counter_ns()
            payload, tail = take(buffer)
            timings.append((perf_counter_ns() - started) / 1e6)
            assert payload == pixels and tail == b"tail"
            del payload, tail
        buffer = bytearray(data)
        result, retained, peak = _allocations(lambda: take(buffer))
        assert result[0] == pixels and result[1] == b"tail"
        print(f"1920x1080 {take.__name__} median_ms={median(timings[2:]):.4f} retained={retained} peak={peak}")
        if take is handoff:
            assert retained < 8192


@pytest.mark.parametrize("light", [False, True], ids=["complex", "light"])
def test_large_snapshot_costs(monkeypatch, light):
    if light:
        messages = [{"role": "assistant", "content": "A test of light content " * 1600 + str(i)} for i in range(180)]
    else:
        messages = [
            {
                "role": "assistant",
                "content": "结果" * 200,
                "arguments": {
                    "entries": [{"index": j, "file": f"/foo/bar/test{j}.py", "field": i} for j in range(680)]
                },
            }
            for i in range(180)
        ]
    expected = [message_log.digest({**m, "diff": "补丁"} if light else m) for m in messages]
    reused: dict[int, bytes | None] = dict(enumerate(expected)) if light else {}

    def plain(raw, *, light=False):
        compact = memoryview(raw).tobytes()
        return compact if light else session_repository._PackedSnapshot(compact)

    def build():
        repo = session_repository.SessionRepository(None)
        assert repo._compute_digests("bench", messages, reused) == expected
        return repo

    costs = []
    for pack in (plain, session_repository._snapshot_bytes):
        monkeypatch.setattr(session_repository, "_snapshot_bytes", pack)
        initial, repeated = [], []
        for _ in range(9):
            start = perf_counter_ns()
            repo = build()
            middle = perf_counter_ns()
            assert repo._compute_digests("bench", messages, reused) == expected
            end = perf_counter_ns()
            initial.append((middle - start) / 1e6)
            repeated.append((end - middle) / 1e6)
        repo, retained, _ = _allocations(build)
        assert all(item is not None for item in repo._digest_snapshot["bench"][0])
        costs.append(retained)
        print(
            f"{light=} {pack.__name__} initial_ms={median(initial[2:]):.3f} "
            f"repeat_ms={median(repeated[2:]):.3f} retained={retained}"
        )
    assert costs[1] < costs[0] // 4


def test_subagent_cold_schema_cost(tmp_path, monkeypatch):
    from plugins.session_storage.capabilities.db_guard import PluginDBProxy
    from plugins.session_storage.store.session_store import SessionStore
    from plugins.session_storage.utils.db_manager import DatabaseManager
    from tests.plugins.test_subagent_threads import AgentThreadStore

    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda self: None)
    samples = {True: [], False: []}
    for i in range(9):
        for batch in (True, False) if i % 2 else (False, True):
            # 正式会话库会切换为 64 KiB 页和 FULL 同步。直接连接空文件会沿用 NORMAL。
            db = SessionStore(str(tmp_path / f"cold-{batch}-{i}"))
            assert db.is_initialized
            try:
                proxy = PluginDBProxy("system-subagent")
                if not batch:
                    monkeypatch.setattr(proxy, "ensure_schema", None)
                store = AgentThreadStore(proxy, "bench")
                started = perf_counter_ns()
                store.ensure()
                samples[batch].append((perf_counter_ns() - started) / 1e6)
                assert store.ready
            finally:
                db.close()
    print(f"schema individual_ms={median(samples[False][2:]):.3f} batch_ms={median(samples[True][2:]):.3f}")
