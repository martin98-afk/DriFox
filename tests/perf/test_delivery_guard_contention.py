"""仅测本地账本竞争。以状态和最终笔数为断言，耗时随平台输出。"""

import sqlite3
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from app.core.services import delivery_guard as ledger


def _cycle(i):
    identity = ledger._digest(["session", "project", "plugin", "book", "ref", str(i)])
    payload = ledger._digest(dict(ref=str(i)))
    start = time.perf_counter_ns()
    phase, generation = ledger._begin(identity, payload)
    assert phase == "submit" and ledger._update(identity, generation, "running", "sent") == ("sent",)
    sent = time.perf_counter_ns()
    phase, row = ledger._begin(identity, None)
    assert phase == "probe" and isinstance(row, tuple)
    assert ledger._update(identity, row[0], row[1], "complete") == ("complete",)
    checked = time.perf_counter_ns()
    assert ledger._begin(identity, payload)[0] == "duplicate"
    return [(sent - start) / 1e6, (checked - sent) / 1e6, (time.perf_counter_ns() - checked) / 1e6]


def _report(workers, rows):
    for name, samples in zip(("reserve+sent", "read+confirm", "skip"), zip(*rows, strict=True), strict=True):
        p95 = sorted(samples)[int(len(samples) * 0.95) - 1]
        print(
            f"{workers} workers {name} n={len(samples)} "
            f"median={statistics.median(samples):.3f} p95={p95:.3f} max={max(samples):.3f} ms"
        )


@pytest.mark.perf
def test_delivery_ledger_under_contention(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "get_app_data_dir", lambda: tmp_path)
    for i in range(-10, 0):
        _cycle(i)
    _report(1, [_cycle(i) for i in range(500)])
    with ThreadPoolExecutor(8) as pool:
        _report(8, list(pool.map(_cycle, range(500, 1000))))
    with closing(sqlite3.connect(tmp_path / "delivery-guard.sqlite3")) as db:
        assert db.execute("SELECT phase, COUNT(*) FROM operations GROUP BY phase").fetchall() == [("complete", 1010)]
