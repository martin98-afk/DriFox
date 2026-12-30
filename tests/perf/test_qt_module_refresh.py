"""只测 Qt 对已发布普通模块函数的响应，不包含文件监听和编译。"""

import ast
import tracemalloc
import types
from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtWidgets import QLabel, QWidget

from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui


@pytest.mark.perf
def test_module_refresh_with_idle_widgets(qtbot):
    root = QWidget()
    qtbot.addWidget(root)
    labels = [QLabel(str(i), root) for i in range(5000)]
    module = types.ModuleType("plugins.qt_frontend.widgets.example")
    first, second = ast.parse("def helper(): return 0\ndef helper(): return 1").body
    changes = [Change(module, module, "helper", first, second)]

    def refresh():
        with ReloadTransaction() as tx:
            live_ui.refresh(changes, tx)
            tx.commit()

    for _ in range(6):
        refresh()
    samples = []
    for _ in range(60):
        start = perf_counter_ns()
        refresh()
        samples.append((perf_counter_ns() - start) / 1e6)
    peak = None
    if not tracemalloc.is_tracing():
        tracemalloc.start()
        try:
            refresh()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert all(label.text() == str(i) for i, label in enumerate(labels))
    print(f"qt-5000 median_ms={median(samples):.4f} p95_ms={sorted(samples)[56]:.4f} peak_bytes={peak}")
