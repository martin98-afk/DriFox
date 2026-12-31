"""隔离测量 Servo 进程写入前的命令编码、帧复制与更新请求，不要求启动原生宿主。"""

import json
from statistics import median
from time import perf_counter_ns, thread_time_ns

import pytest
from PyQt5.QtCore import QProcess

from plugins.qt_frontend.widgets.servo_view import ServoView

pytestmark = pytest.mark.perf


def _measure(label, run):
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        run()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(samples[2:]):.3f}")


def test_script_transfer(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    packets = []
    script = 'append("章节🦊", "<em>正文 & 数字 12</em>");\n' * 100
    batch = [f"// {i}\n" + script for i in range(96)]
    with monkeypatch.context() as patch:
        patch.setattr(view._process, "state", lambda: QProcess.ProcessState.Running)
        patch.setattr(view._process, "write", packets.append)
        patch.setattr(view, "_view_id", 5)

        def transfer():
            packets.clear()
            for item in batch:
                view._send("evaluate", id=0, script=item, silent=True)

        def history():
            packets.clear()
            view._send("evaluate_batch", scripts=batch)

        _measure("96 script commands", transfer)
        assert [json.loads(data)["script"] for data in packets] == batch
        _measure("96 batched scripts", history)
        assert json.loads(packets[0]) == {"command": "evaluate_batch", "scripts": batch, "view_id": 5}


def test_frame_rows(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    monkeypatch.setattr(view, "_send", lambda *a, **k: None)
    width, height = 1280, 800
    black = bytes((0, 0, 0, 255)) * (width * height)
    red = bytes((255, 0, 0, 255)) * (width * height)
    view._present_frame(black, width, height, generation=1)

    def update():
        for i in range(100):
            view._present_frame(black if i % 2 == 0 else red, width, height, 400, 416, 1)

    _measure("100 full-width stripes", update)
    for y in (399, 400, 415, 416):
        assert view._image.pixelColor(900, y).red() == (255 if 400 <= y < 416 else 0)


def test_input_transfer(qtbot, monkeypatch):
    """固定 1000 组移动和滚轮事件，单独记录 Qt 主线程 CPU，避免把等待调度算入。"""
    from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent, QWheelEvent
    from PyQt5.QtWidgets import QApplication

    view = ServoView()
    qtbot.addWidget(view)
    packets = []
    pos = QPointF(101.5, 200.25)
    move = QMouseEvent(QEvent.MouseMove, pos, Qt.NoButton, Qt.NoButton, Qt.NoModifier)
    wheel = QWheelEvent(pos, pos, QPoint(0, -7), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    samples = []
    with monkeypatch.context() as patch:
        patch.setattr(view._process, "state", lambda: QProcess.Running)
        patch.setattr(view._process, "write", packets.append)
        patch.setattr(view, "_view_id", 7)
        for _ in range(13):
            packets.clear()
            start = thread_time_ns()
            for _ in range(1000):
                QApplication.sendEvent(view, move)
                QApplication.sendEvent(view, wheel)
            samples.append((thread_time_ns() - start) / 1e6)
            assert len(packets) == 2000
    assert [json.loads(p)["command"] for p in packets] == ["move", "wheel"] * 1000
    print(f"1000 组移动与像素滚轮 CPU 中位 {median(samples[2:]):.3f} ms")
