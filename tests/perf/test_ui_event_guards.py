"""比较全局守卫逐个注册和按事件分发时，一组表单连续重排的同步成本。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QGridLayout, QLabel, QLineEdit, QWidget

from plugins.qt_frontend.utils.click_focus_guard import _ClickFocusGuard
from plugins.qt_frontend.utils.scrollbar_guard import _ResizeTypeGuard
from plugins.qt_frontend.utils.ui_event_guard import _EventGuards
from plugins.qt_frontend.utils.wheel_guard import _SpinBoxWheelGuard


@pytest.mark.perf
def test_form_relayout_cost(qapp, qtbot):
    page = QWidget()
    qtbot.addWidget(page)
    grid = QGridLayout(page)
    for i in range(60):
        grid.addWidget(QLabel(f"设置 {i}"), i // 3, 2 * (i % 3))
        grid.addWidget(QLineEdit(), i // 3, 2 * (i % 3) + 1)
    page.resize(720, 780)
    page.show()
    qapp.processEvents()
    guards = {
        QEvent.Resize: _ResizeTypeGuard(),
        QEvent.Wheel: _SpinBoxWheelGuard(),
        QEvent.FocusIn: _ClickFocusGuard(),
    }
    router = _EventGuards(page)
    router.handlers = {kind: guard.eventFilter for kind, guard in guards.items()}

    def resize(filters):
        for guard in filters:
            qapp.installEventFilter(guard)
        try:
            t = perf_counter_ns()
            for width in (740, 760, 780, 800, 780, 760, 740, 720):
                page.resize(width, 780)
            return (perf_counter_ns() - t) / 1e6
        finally:
            for guard in filters:
                qapp.removeEventFilter(guard)

    samples = {"独立过滤": [], "按事件分发": []}
    pairs = [("独立过滤", list(guards.values())), ("按事件分发", [router])]
    for _ in range(24):
        pairs.reverse()
        for name, filters in pairs:
            samples[name].append(resize(filters))
    for name, times in samples.items():
        print(f"120 控件连续调宽 8 次 {name} P50/P95 ms", median(times[4:]), sorted(times[4:])[-2])
    assert page.width() == 720
