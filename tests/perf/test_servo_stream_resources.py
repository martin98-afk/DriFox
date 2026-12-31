"""用真实 Servo 记录流式工具与正文交替期间的资源、帧间隔及历史页提交次数。"""

import json
import statistics
import time

import psutil
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget
import pytest

from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.modules.chat_area_module import install_chat_scrolling
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tools.perf.benchmark_core import footprint_mb

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


def test_stream_resources(qtbot, monkeypatch):
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(820, 740)
    area.setWidgetResizable(True)
    body = QWidget()
    layout = QVBoxLayout(body)
    area.setWidget(body)
    install_chat_scrolling(area)
    area.show()
    cards = []
    timer = QTimer(area)
    try:
        for i in range(5):
            card = MessageCard("assistant", animate_entry=False)
            cards.append(card)
            layout.addWidget(card)
            if i < 4:
                card.set_content(f"第 {i} 条历史回复\n\n" + "对照历史数据，包含 **加粗** 和 `inline`。\n\n" * 5)
            card.ensure_rendered()
        layout.addStretch()
        views = [c.viewer for c in cards]
        qtbot.waitUntil(lambda: all(v._is_js_ready for v in views), timeout=20000)
        bar = area.verticalScrollBar()
        bar.rangeChanged.connect(lambda low, high: bar.setValue(high))
        bar.setValue(bar.maximum())
        qtbot.wait(1100)
        view = views[-1]
        js = view._run_js_sync
        assert len({v._process.processId() for v in views}) == 1
        processes = [psutil.Process(int(view._process.processId())), psutil.Process()]
        frames = [[] for _ in views]
        for v, stamps in zip(views, frames):
            v.framePresented.connect(lambda stamps=stamps: stamps.append(time.perf_counter()))
        sizes = []
        send = view._send

        def record(command, **fields):
            if command == "resize":
                sizes.append(fields["height"])
            return send(command, **fields)

        monkeypatch.setattr(view, "_send", record)
        samples = []
        metric = "footprint" if footprint_mb() else "rss"

        def sample():
            samples.append([footprint_mb(p.pid) if metric == "footprint" else p.memory_info().rss / 2**20
                            for p in processes])

        def cpu():
            return [sum(p.cpu_times()[:2]) for p in processes]

        timer.timeout.connect(sample)
        timer.start(25)
        sample()
        initial = cpu()
        start = time.perf_counter()
        card.start_streaming_anim()
        for i in range(6):
            key = f"read-{i}"
            args = {"path": f"records-{i}.csv"}
            for j in range(10):
                card.append_text("记录与原始数据相符，", output_phase="process")
                qtbot.wait(40)
            card.update_tool_streaming(key, "read", args)
            qtbot.wait(340)
            card.finish_tool_streaming(key, "read", args)
            card.append_tool_result("read", args, result="已核对，共 24 条记录。", tool_call_id=key)
            qtbot.wait(190)
        card.append_text("核对完成。", output_phase="final")
        qtbot.waitUntil(lambda: js("document.querySelector('#content-placeholder').textContent.includes('核对完成。')"),
                        timeout=5000)
        card.finish_streaming()
        qtbot.wait(600)
        used = cpu()
        duration = time.perf_counter() - start
        timer.stop()
        active = frames[-1]
        gaps = [1000 * (b - a) for a, b in zip(active, active[1:])]
        assert gaps and not view._image.isNull()
        qtbot.wait(2000)
        idle = cpu()
        idle_duration = time.perf_counter() - start - duration
        sample()
        print("STREAM_RESULT", json.dumps(dict(
            metric=metric, dpr=view.devicePixelRatioF(), seconds=round(duration, 3),
            cpu=[round((b - a) * 100 / duration, 2) for a, b in zip(initial, used)],
            idle_cpu=[round((b - a) * 100 / idle_duration, 2) for a, b in zip(used, idle)],
            peak=[round(max(series), 1) for series in zip(*samples)],
            mean=[round(statistics.mean(series), 1) for series in zip(*samples[:-1])],
            settled=[round(x, 1) for x in samples[-1]], combined_peak=round(max(map(sum, samples)), 1),
            frames=[len(f) for f in frames], resizes=len(sizes),
            p95_ms=round(statistics.quantiles(gaps, n=20, method="inclusive")[-1], 2),
            flags=[view.__dict__.get(k) for k in ("_full_card_height","_shared_canvas","_retained_handoff","_compact_canvas")],
        )), flush=True)
    finally:
        timer.stop()
        for card in cards:
            card.cleanup()
        area.close()
