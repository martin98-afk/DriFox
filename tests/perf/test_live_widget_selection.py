"""同一事件循环中保留大量无关控件，仅修改一处现有控件的展示属性。"""

from statistics import median, quantiles
from time import perf_counter_ns

import pytest
from PyQt5.QtWidgets import QLabel, QWidget

from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui


@pytest.mark.perf
def test_sparse_widget_refresh(qtbot):
    class Target(QLabel):
        def refresh_live(self, *, undo):
            undo.callback(self.setText, self.text())
            self.setText(str(version))

    class Derived(Target):
        pass

    host = QWidget()
    qtbot.addWidget(host)
    labels = [QLabel("unrelated", host) for _ in range(6000)]
    target = Derived("initial", host)
    change = Change(live_ui, Target, "refresh_live", None, None)
    times = []
    for version in range(55):
        start = perf_counter_ns()
        with ReloadTransaction() as undo:
            live_ui.refresh((change,), undo)
            undo.commit()
        times.append((perf_counter_ns() - start) / 1e6)
        assert target.text() == str(version)
    assert all(label.text() == "unrelated" for label in labels)
    p95 = quantiles(times[5:], n=100, method="inclusive")[94]
    print(f"widget 1/6001 p50_ms={median(times[5:]):.4f} p95_ms={p95:.4f}")
