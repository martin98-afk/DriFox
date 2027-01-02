"""真实视口输入回放。记录 Qt 值变化和首次重绘，离屏无法测量显示器合成。"""

import json
from time import perf_counter

from PyQt5.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QScrollArea


def send(area, angle=0, pixel=0, phase=Qt.NoScrollPhase, modifiers=Qt.NoModifier, horizontal=0):
    view = area.viewport()
    pos = view.rect().center()
    event = QWheelEvent(
        pos, view.mapToGlobal(pos), QPoint(0, pixel), QPoint(horizontal, angle), Qt.NoButton, modifiers, phase, False
    )
    QApplication.sendEvent(view, event)


def _summary(values):
    values = sorted(values)
    if not values:
        return None
    return [round(values[round(q * (len(values) - 1))], 3) for q in (0.5, 0.95, 1)]


def replay(area, qtbot, label, *, count=12, interval=40):
    """从当前值向上滚。测量前由调用者选好起点，回放期间不直接写滚动条。"""
    bar = area.verticalScrollBar()
    start = bar.value()
    maximum = bar.maximum()
    lines = QApplication.wheelScrollLines()
    expected = int(count * bar.singleStep() * (lines if lines > 0 else 3) * 1.5)
    assert start - bar.minimum() > expected > 0
    inputs, changes, paints, beats = [], [], [], []

    def changed(value):
        changes.append((perf_counter(), value))

    class PaintProbe(QObject):
        seen = 0

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint and self.seen != len(changes):
                self.seen = len(changes)
                paints.append(perf_counter())
            return False

    probe = PaintProbe()
    target = area.widget() if isinstance(area, QScrollArea) else area.viewport()
    target.installEventFilter(probe)
    bar.valueChanged.connect(changed)
    pulse = QTimer()
    pulse.setTimerType(Qt.PreciseTimer)
    pulse.timeout.connect(lambda: beats.append(perf_counter()))
    wheel = QTimer()
    wheel.setTimerType(Qt.PreciseTimer)

    def notch():
        inputs.append(perf_counter())
        if len(inputs) == count:
            wheel.stop()
        send(area, angle=120)

    wheel.timeout.connect(notch)
    try:
        pulse.start(8)
        wheel.start(interval)
        qtbot.waitUntil(lambda: len(inputs) == count, timeout=10000)
        qtbot.wait(350)
    finally:
        wheel.stop()
        pulse.stop()
        bar.valueChanged.disconnect(changed)
        target.removeEventFilter(probe)

    def gaps(times):
        return _summary([(b - a) * 1000 for a, b in zip(times, times[1:])])

    assert changes and beats
    # 固定 16ms 窗口的位移差衡量速度波动，包含未移动的窗口。排除起停段。
    samples = []
    cursor, value = 0, start
    stamp = inputs[0]
    while stamp <= inputs[-1]:
        while cursor < len(changes) and changes[cursor][0] <= stamp:
            value = changes[cursor][1]
            cursor += 1
        if stamp >= inputs[0] + 0.16:
            samples.append(value)
        stamp += 0.016
    steps = [a - b for a, b in zip(samples, samples[1:])]
    report = {
        "scene": label,
        "count": count,
        "first_change_ms": round((changes[0][0] - inputs[0]) * 1000, 3),
        "first_paint_ms": round((paints[0] - inputs[0]) * 1000, 3) if paints else None,
        "input_gap_ms": gaps(inputs),
        "change_gap_ms": gaps([t for t, _ in changes]),
        "paint_gap_ms": gaps(paints),
        "heartbeat_ms": gaps(beats),
        "changes": len(changes),
        "paints": len(paints),
        "stationary_bins": steps.count(0),
        "bins": len(steps),
        "velocity_jump_px_per_16ms": _summary([abs(a - b) for a, b in zip(steps, steps[1:])]),
        "start": start,
        "end": bar.value(),
        "expected_travel": expected,
        "range_shift": bar.maximum() - maximum,
        "bottom_relative_error": start - bar.value() + bar.maximum() - maximum - expected,
    }
    print("WHEEL", json.dumps(report))
    return report
