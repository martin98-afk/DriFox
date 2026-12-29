"""同一组实际守卫、绘制统计和分栏监听下的离屏事件分发成本。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QEvent
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QGridLayout, QLabel, QLineEdit, QWidget

from plugins.qt_frontend.utils import paint_profiler, ui_event_guard
from plugins.qt_frontend.utils.scrollbar_guard import _ResizeTypeGuard
from plugins.qt_frontend.widgets.splitter_corners import SplitterCornerController


@pytest.mark.perf
def test_desktop_filter_cost(qapp, qtbot, monkeypatch):
    window = QWidget()
    qtbot.addWidget(window)
    grid = QGridLayout(window)
    for i in range(60):
        grid.addWidget(QLabel(f"设置 {i}"), i // 3, 2 * (i % 3))
        grid.addWidget(QLineEdit(), i // 3, 2 * (i % 3) + 1)
    window.resize(720, 780)
    window.show()
    window.setFocus()
    qapp.processEvents()
    monkeypatch.setenv("DRIFOX_PAINT_PROFILE", "1")
    router = ui_event_guard._EventGuards(qapp)
    monkeypatch.setattr(qapp, "_drifox_event_guards", router, raising=False)
    qapp.installEventFilter(router)
    guard = _ResizeTypeGuard()
    ui_event_guard.install_event_guard(qapp, QEvent.Type.Resize, guard)
    shared = ui_event_guard.observe_events

    def separate(app, kinds, observer):
        app.installEventFilter(observer)
        return lambda: app.removeEventFilter(observer)

    def resize(install, grab=False):
        monkeypatch.setattr(ui_event_guard, "observe_events", install)
        assert paint_profiler.start()
        controller = SplitterCornerController(window)
        try:
            start = perf_counter_ns()
            for width in (740, 760, 780, 800, 780, 760, 740, 720):
                window.resize(width, 780)
            elapsed = (perf_counter_ns() - start) / 1e6
            return window.grab().toImage() if grab else elapsed
        finally:
            controller.stop()
            paint_profiler.stop()

    try:
        cases = [("独立", separate), ("共享", shared)]
        samples = {key: [] for key, _ in cases}
        for _ in range(24):
            cases.reverse()
            for key, install in cases:
                samples[key].append(resize(install))
                assert window.width() == 720 and not router.observers
        baseline = resize(separate, grab=True)
        assert isinstance(baseline, QImage) and not baseline.isNull()
        assert baseline == resize(shared, grab=True)
        for key, timings in samples.items():
            print(f"{key}过滤器，120 控件连续调宽 8 次，中位 {median(timings[4:]):.3f} ms")
    finally:
        qapp.removeEventFilter(router)
        router.deleteLater()
