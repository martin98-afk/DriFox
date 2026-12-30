"""页签条溢出后连续跨槽位拖动的同步派发成本，不含动画等待。"""

from statistics import median
from time import perf_counter_ns, thread_time_ns

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from tests.widgets.test_workbench_tab_drag import _make_panel

pytestmark = pytest.mark.perf


def test_drag_shift(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(640, 450)
    panel.setGeometry(0, 0, 480, 400)
    with panel.batch_tab_updates():
        for i in range(117):
            panel.open_card_tab(str(i), f"记录 {i:03}", QWidget(), activate=False)
    host.show()
    panel.set_current_tab(0)
    qapp.processEvents()
    panel._sync_tab_scroll()
    btn = panel._tab_buttons[0]
    state = {"btn": btn, "tab_id": btn.tab_id, "start": btn.mapToGlobal(btn.rect().center())}
    panel._tab_drag = state
    panel._begin_tab_drag(state)
    samples = []
    cpu = []
    for _ in range(24):
        start = perf_counter_ns()
        cpu_start = thread_time_ns()
        for target in (*range(1, 21), *range(19, -1, -1)):
            panel._set_tab_drag_target(state, target)
            panel._tab_shift.setCurrentTime(panel._tab_shift.duration())
        cpu.append((thread_time_ns() - cpu_start) / 1e6)
        samples.append((perf_counter_ns() - start) / 1e6)
        assert state["target"] == 0
        assert state["placeholder"].x() == btn.x()
        assert not state["anims"]
        qapp.processEvents()
    panel._finish_tab_drag()
    times = sorted(samples[4:])
    print(
        f"120 页签，往返 40 次相邻让位，P50 {median(times):.3f} ms，P95 {times[-2]:.3f} ms，"
        f"主线程 CPU 中位 {median(cpu[4:]):.3f} ms"
    )
