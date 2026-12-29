"""真实输入区源码与一个待修复主窗口，用独立的映射模拟冷、热两种分组。"""

import json
import statistics
import time
import tracemalloc
from pathlib import Path

import pytest

from drifox_zero.loaders import _reload_groups as groups
from drifox_zero.loaders._source_snapshot import pack_source


@pytest.mark.perf
def test_pending_window_and_input_group(monkeypatch):
    folder = Path(__file__).resolve().parents[2] / "plugins/qt_frontend"
    rules = json.loads((folder / ".drifox-plugin/plugin.json").read_bytes())["reload_groups"]
    held = folder / "main_widget.py"
    source = folder / "widgets/bottom_input_area.py"
    paths = {folder / file for files in rules.values() for file in files} | {held}
    snapshots = {path: pack_source(path.read_bytes()) for path in paths}
    monkeypatch.setattr(groups, "_dependencies", {})

    def partition():
        batches, checked = groups.partition(
            folder, {held, source}, rules, snapshots, 4 * 1024 * 1024, deferred=({held},)
        )
        assert batches == [{held}, {source}]
        assert set(checked) == {source}

    for cold in (True, False):
        elapsed = []
        for _ in range(9):
            if cold:
                groups._dependencies.clear()
            start = time.perf_counter_ns()
            partition()
            elapsed.append((time.perf_counter_ns() - start) / 1e6)
        if cold:
            groups._dependencies.clear()
        tracemalloc.start()
        try:
            partition()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        print(f"cold={cold} median_ms={statistics.median(elapsed):.3f} peak_bytes={peak}")
