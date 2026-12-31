"""与独立桌面测量共用同一组流式输入，pytest 始终使用离屏平台。"""

import json

from PyQt5.QtWidgets import QScrollArea
import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tools.bench_servo_stream import measure


@pytest.mark.perf
@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_stream_resources(qtbot):
    area = QScrollArea()
    qtbot.addWidget(area)
    results = measure(area)
    print("STREAM_RESULT", json.dumps(results), flush=True)
    assert results["platform"] == "offscreen"
    assert results["frames"][-1] > 0
    assert min(results["peak"]) > 0
