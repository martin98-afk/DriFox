"""分开记录片段恢复、行高修正和页面源码编译，不用机器耗时作为断言。"""

import sqlite3
import sys
import threading
import tracemalloc
from contextlib import closing, nullcontext
from importlib import import_module
from pathlib import Path
from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest

from plugins.extension_host.loaders import tool_preflight as prep
from plugins.storage_backend.store import message_log

pytestmark = pytest.mark.perf


def _median_ms(fn):
    fn()
    samples = []
    for _ in range(7):
        start = perf_counter()
        fn()
        samples.append((perf_counter() - start) * 1000)
    return median(samples)


def _peak(fn):
    if tracemalloc.is_tracing():
        return "外部跟踪中"
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_recover_interleaved_partial():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE sessions(session_id TEXT, messages TEXT)")
        message_log.initialize_message_log(SimpleNamespace(atomic_write=lambda: nullcontext(conn)))
        conn.execute("INSERT INTO session_message_events VALUES ('s',1,0,0,X'')")
        pieces = [("content" if i % 3 else "reasoning_content", f"{i}片段F") for i in range(60_000)]
        conn.executemany(
            "INSERT INTO session_stream_parts(session_id,revision,field,piece,stamp,model,config) "
            "VALUES('s',1,?,?,'2026-01-03 02:05:07.999','abc','123')",
            pieces,
        )

        def read():
            return message_log.read_messages(conn, "s", 1, 3)

        (partial,) = read()
        for key in ("content", "reasoning_content"):
            assert partial[key] == "".join(piece for field, piece in pieces if field == key)
        print(f"6 万片段恢复中位 {_median_ms(read):.2f} ms，Python 新增分配峰值 {_peak(read)} 字节")


def test_update_measured_rows(qapp):
    viewport = import_module("plugins.share-history.ui.record_viewport").RecordViewport
    records = [{"id": i} for i in range(100_000)]
    state = SimpleNamespace(_GAP=4, _estimate=96, _sizes={}, _records=records)
    peak = _peak(lambda: viewport._index_rows(state))
    samples = []
    for start in range(0, len(records), 1000):
        before = perf_counter()
        for i in range(start, start + 8):
            state._sizes[id(records[i])] = 140
            state._offsets.add(i, 140 - state._estimate)
        samples.append((perf_counter() - before) * 1000)
    assert state._offsets[-1] == 10_035_206
    print(f"10 万行建索引峰值 {peak} 字节，每次修正 8 行中位 {median(samples):.4f} ms")


def test_compiled_panel_cost(monkeypatch):
    folder = Path(__file__).resolve().parents[2] / "plugins/share-history/ui"
    path = folder / "cards.py"
    source = path.read_bytes()
    monkeypatch.setattr(prep, "_panels", {})
    monkeypatch.setattr(prep, "_pending", {})
    packed = prep._compile_bytes(source, str(path), sys.flags.optimize)
    assert packed is not None
    monkeypatch.setattr(prep, "_compile_child", lambda *a, **kw: packed)

    batch = threading.Event()
    with prep.startup_compiler(batch):
        prep._prepare_child(path, folder, packed=True)
    prep.finish_startup(batch)
    item = prep._panels.pop(path)

    def decode():
        prep._panels[path] = item
        return prep.take_child_code(path, source)

    def fresh():
        return compile(source, str(path), "exec", dont_inherit=True)

    assert decode() == fresh()
    print(f"分享记录模块重新编译 {_median_ms(fresh):.2f} ms，校验并展开 {_median_ms(decode):.2f} ms")
