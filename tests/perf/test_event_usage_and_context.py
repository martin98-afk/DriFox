"""同机测量订阅、上下文投影和离屏动画。用功能断言约束结果，不设机器相关的耗时阈值。"""

import json
from importlib import import_module
from statistics import median
from time import perf_counter_ns

import pytest

from drifox_zero import Context

pytestmark = pytest.mark.perf


def _measure(label, run):
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        run()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(samples[2:]):.3f}")


def test_plugin_events():
    def subscribe():
        ctx = Context()
        try:
            for i in range(1024):
                ctx.on("chunk", lambda i=i: i, prepend=True)
            assert ctx.emit("chunk") == list(reversed(range(1024)))
        finally:
            ctx.dispose()

    _measure("1024 prepend + emit + dispose", subscribe)
    for count in (1, 32):
        ctx = Context()
        try:
            for _ in range(count):
                ctx.on("chunk", lambda value: value)
            expected = ["a"] * count

            def dispatch():
                for _ in range(1000):
                    assert ctx.emit("chunk", "a") == expected

            _measure(f"1000 emits to {count}", dispatch)
        finally:
            ctx.dispose()


def test_json_output(monkeypatch):
    from plugins.conversation_engine.core.context.view import ContextView

    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    tier = shape.ToolResultShapeTier()
    monkeypatch.setattr(tier, "_limit", lambda: 8000)
    rows = [{"id": i, "value": "短字段" * 50} for i in range(2400)]
    for extra in ("", "长内容" * 5000):
        raw = json.dumps([*rows, extra], ensure_ascii=False)
        msg = {"role": "tool", "content": raw, "tool_call_id": "read"}
        view = ContextView([msg], stage="ingest")
        expected = tier.apply(view).messages[0]["content"]
        assert (expected != raw) == bool(extra)

        def project():
            shape._shape_memo.clear()
            apply = tier.should_apply(view)
            assert apply == bool(extra)
            if apply:
                assert tier.apply(view).messages[0]["content"] == expected
            assert msg["content"] == raw

        _measure(f"JSON rows=2400 extra={len(extra)}", project)


def test_usage_wave(qapp, qtbot):
    from PyQt5.QtCore import QPointF
    from PyQt5.QtGui import QImage, QPainter

    from plugins.qt_frontend.widgets.context_usage_ring import ContextUsageRing

    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    target = QImage(26, 26, QImage.Format_ARGB32_Premultiplied)
    center = QPointF(13, 13)
    ring._wave_timer.start()
    painter = QPainter(target)
    painter.setRenderHint(QPainter.Antialiasing)
    try:
        for value in (0.65, 1.0):
            ring._cache_hit_rate = ring._water_level = value

            def paint():
                for i in range(100):
                    target.fill(0)
                    ring._wave_phase = i * 0.1
                    ring._paint_water(painter, center)

            _measure(f"100 frames rate={value}", paint)
            assert target.pixelColor(13, 15).alpha() > 0
    finally:
        painter.end()
        ring._wave_timer.stop()
