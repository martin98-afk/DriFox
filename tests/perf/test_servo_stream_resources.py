"""与独立桌面测量共用同一组流式输入，pytest 始终使用离屏平台。"""

import json

from PyQt5.QtWidgets import QScrollArea
import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tools.bench_servo_stream import _thread_deltas, measure


def test_thread_totals_match_only_persistent_workers():
    start = {1: ("Script", 30), 2: ("Script", 100), 3: ("StyleThread", 0), 4: ("WRWorker", 400)}
    end = {1: ("Script", 1_000_030), 2: ("Script", 300_100), 3: ("WRWorker", 10), 4: ("WRWorker", 50), 5: ("Script", 8)}
    assert _thread_deltas(start, end) == {"Script": 1.3}
    assert _thread_deltas({}, end) == {}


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
