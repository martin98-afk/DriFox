"""同一探针可在基线和候选分支运行。"""

from time import perf_counter

import pytest
from PyQt5.QtWidgets import QListWidget, QScrollArea, QWidget

from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel
from tests.utils.wheel_probe import replay, send


@pytest.mark.perf
@pytest.mark.parametrize("count", [1, 12, 80])
def test_list_notches(qtbot, count):
    area = QListWidget()
    qtbot.addWidget(area)
    area.resize(360, 260)
    area.addItems([f"Item {i:04}" for i in range(2000)])
    install_fast_wheel(area, native_scrollbar=False)
    area.show()
    qtbot.waitExposed(area)
    bar = area.verticalScrollBar()
    bar.setSingleStep(20)
    bar.setValue(bar.maximum() // 2)
    qtbot.wait(50)
    report = replay(area, qtbot, "list", count=count, interval=16 if count == 80 else 40)
    assert report["bottom_relative_error"] == 0
    assert report["paints"] > 0


@pytest.mark.perf
def test_outer_rebound(qtbot):
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(340, 240)
    body = QWidget()
    body.setFixedSize(200, 3000)
    area.setWidget(body)
    install_fast_wheel(area, native_scrollbar=False)
    area.show()
    qtbot.waitExposed(area)
    start = perf_counter()
    send(area, 120)
    qtbot.waitUntil(lambda: body.y() > 0, timeout=500)
    peak = body.y()
    while body.y() and perf_counter() - start < 1:
        peak = max(peak, body.y())
        qtbot.wait(8)
    print("BOUNCE", peak, "px", round((perf_counter() - start) * 1000, 1), "ms")
    assert 0 < peak <= 48 and body.y() == 0 and area.verticalScrollBar().value() == 0
