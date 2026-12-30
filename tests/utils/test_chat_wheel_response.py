"""整格滚轮的首帧须同步可见，过渡结束时总距离保持不变。"""

from typing import cast

import pytest
from PyQt5.QtCore import QObject
from PyQt5.QtWidgets import QAbstractScrollArea, QApplication

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.utils.scroll_tuning import _FastWheelFilter
from plugins.qt_frontend.widgets.modules.chat_area_module import _CHAT_WHEEL_MS
from tests.utils.test_scroll_tuning import _advance, _FakeArea, _FrameClock, _wheel


@pytest.mark.parametrize("hz", [60, 120, 144])
@pytest.mark.parametrize("delta", [120, -120])
def test_immediate_frames_keep_notch_distance(qapp, monkeypatch, delta, hz):
    class Screen:
        def refreshRate(self):
            return hz

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(QApplication, "wheelScrollLines", staticmethod(lambda: 3))
    area = _FakeArea()
    monkeypatch.setattr(area, "screen", Screen)
    parent = QObject()
    flt = _FastWheelFilter(cast(QAbstractScrollArea, area), parent=parent)
    monkeypatch.setattr(flt, "_elapsed", _FrameClock())
    flt._smooth_ms = _CHAT_WHEEL_MS
    flt._immediate_frame = True
    flt._step_ratio = 20
    direction = -1 if delta > 0 else 1
    start = area.vbar.value()
    for _ in range(2):
        before = area.vbar.value()
        assert flt.handle_wheel(_wheel(angle=delta))
        assert 0 < (area.vbar.value() - before) * direction < 60
    positions = [area.vbar.value()] + [_advance(flt, ms) for ms in range(8, _CHAT_WHEEL_MS, 8)]
    assert all((b - a) * direction >= 0 for a, b in zip(positions, positions[1:]))
    assert _advance(flt, _CHAT_WHEEL_MS) == start + 120 * direction
    assert flt._timer is not None and not flt._timer.isActive()
