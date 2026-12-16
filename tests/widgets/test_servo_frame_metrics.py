"""Servo 帧链路遥测仅在显式启用时输出。"""

import json

from app.widgets.servo_view import ServoView


def test_qimage_stage_metrics_are_bounded_and_reported(qtbot, monkeypatch):
    monkeypatch.setenv("DRIFOX_SERVO_FRAME_METRICS", "1")
    view = ServoView()
    qtbot.addWidget(view)
    monkeypatch.setattr(view, "_send", lambda *args, **kwargs: None)
    reports = []
    view.diagnosticMessage.connect(lambda level, text: reports.append((level, json.loads(text))))

    pixels = bytes((10, 20, 30, 255)) * 4
    for _ in range(120):
        view._present_frame(pixels, 2, 2, generation=1)

    assert len(reports) == 1
    level, summary = reports[0]
    assert level == "frame_metrics"
    assert summary["pipeline"] == "qt"
    assert summary["frames"] == 120
    assert summary["qimage_update"]["count"] == 120
    assert summary["qimage_update"]["max_us"] >= 0
    assert "qt_paint" in summary
    assert len(view._frame_metrics_samples) == 0


def test_host_frame_metrics_are_forwarded_to_devtools_signal(qtbot):
    view = ServoView()
    qtbot.addWidget(view)
    events = []
    view.diagnosticMessage.connect(lambda level, text: events.append((level, json.loads(text))))

    payload = {"event": "frame_metrics", "view_id": 4, "frames": 120, "servo_paint": {"p95_us": 5}}

    view._dispatch(payload)

    assert events == [("frame_metrics", payload)]


def test_live_frame_metrics_cover_servo_and_transport(qtbot, monkeypatch):
    import pytest

    from app.widgets.servo_view import servo_host_path

    host = servo_host_path()
    if host is None:
        pytest.skip("需要构建 Servo 宿主")
    monkeypatch.setenv("DRIFOX_SERVO_FRAME_METRICS", "1")
    view = ServoView(executable=host)
    qtbot.addWidget(view)
    metrics = []
    view.diagnosticMessage.connect(
        lambda level, value: metrics.append(json.loads(value)) if level == "frame_metrics" else None
    )

    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.setHtml(
            "<body style='margin:0'><script>"
            "let n=0; function tick(){n++;document.body.style.backgroundColor="
            "'rgb('+((n%255)|0)+',0,0)';requestAnimationFrame(tick)} requestAnimationFrame(tick)"
            "</script></body>"
        )
    qtbot.waitUntil(lambda: any("view_id" in item for item in metrics), timeout=30000)

    host_summary = next(item for item in metrics if "view_id" in item)
    assert host_summary["frames"] >= 120
    assert host_summary["servo_paint"]["max_us"] >= 0
    assert host_summary["gpu_readback"]["max_us"] >= 0
    assert host_summary["dirty_compare_and_copy"]["max_us"] >= 0
    assert host_summary["ipc_write_and_flush"]["max_us"] >= 0
    view.shutdownRenderer()
