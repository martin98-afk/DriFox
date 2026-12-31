"""独立测量服务视图、流式切段与历史分页。计时和 Python 内存峰值分开采集。"""

import random
import tracemalloc
from statistics import median
from time import perf_counter_ns

import pytest

from drifox_zero import Context
from drifox_zero.capabilities.pool import _ServiceView
from plugins.storage_backend.store import message_log
from tests.core.test_message_log import store  # noqa: F401

pytestmark = pytest.mark.perf


def _measure(label, run, check):
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        result = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        check(result)
        del result
    print(f"{label} median_ms={median(samples[2:]):.3f}")
    if not tracemalloc.is_tracing():
        tracemalloc.start()
        try:
            result = run()
            current, peak = tracemalloc.get_traced_memory()
            print(f"{label} live_bytes={current} peak_bytes={peak}")
            check(result)
        finally:
            tracemalloc.stop()


def test_service_view_costs():
    ctx = Context()
    ctx.provide("ready", lambda: 42)
    ids = ("service.root:ready", "service.root:later")

    def build():
        with ctx.registry._lock:
            return [_ServiceView.from_services(ctx.registry, ctx._scope, ids) for _ in range(4096)]

    def check(pools):
        assert len(pools) == 4096
        assert pools[0][ids[0]]() == 42 and ids[1] not in pools[-1]

    try:
        _measure("service-views", build, check)
    finally:
        ctx.dispose()


def test_stream_source_costs(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _extract_closed_segments
    from plugins.qt_frontend.widgets.stream_scan import StreamScan

    block = "```py\n" + "    if value < limit: process(value)\n" * 20000 + "```"
    message = "说明\n\n" + block + "\n\n继续"

    def check(segments):
        assert segments == (len(message) - 2, ["说明", block])

    _measure("closed-code", lambda: _extract_closed_segments(message), check)
    code = block[:-3] + "<think>待续"

    def check_scan(scan):
        assert scan.tags == ("think",) and scan.tail_cut == code.index("<think>")
        assert scan.fence == ("```", 0)

    _measure("scan-source", lambda: StreamScan.full(code), check_scan)


def test_window_costs(store):  # noqa: F811
    rng = random.Random(37)
    records = [{"role": "assistant", "content": str(i), "diff": rng.randbytes(32768).hex()} for i in range(96)]
    assert store.session_repo.save({"session_id": "page", "messages": records})
    conn = store._db._conn

    def read_history():
        return message_log.read_messages(conn, "page", 1, 3, full=True)

    def check_history(rows):
        assert [row["diff"] for row in rows] == [row["diff"] for row in records]
        assert rows[0]["_x_idx"] == 0 and "_x_idx" not in rows[-1]
        assert all("_x_ref" not in row and "message_index" not in row for row in rows)

    _measure("complete-history", read_history, check_history)
    for full in (True, False):

        def read():
            return message_log.read_message_window(conn, "page", 1, 80, 60, 3, full=full)["messages"]

        def check(rows):
            assert [row["message_index"] for row in rows] == list(range(20, 80))
            for i, row in enumerate(rows, 20):
                assert row["content"] == str(i)
                assert row.get("diff") == (records[i]["diff"] if full else None)
                assert row["_x_idx"] == i and row["message_id"] == f"{i}:{row['_x_ref']}"

        _measure(f"page-full={full}", read, check)


def test_render_probe_costs(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _content_needs_webengine

    def plain(value):
        assert not value

    for name, text in (("open-formula", "$$\n" + "x" * 4000), ("open-brackets", "\\[" * 2000)):
        _measure(name, lambda: _content_needs_webengine(text), plain)
