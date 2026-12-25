"""真实助手卡片、Qt 滚动区和 drifox-servo-host 的同机对照。"""

import json
import os
from pathlib import Path
import statistics
import sys
import time

import psutil
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget
import pytest

from app.widgets.message_card import MessageCard
from app.widgets.servo_view import servo_host_path
from tools.perf.benchmark_core import footprint_mb

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(sys.platform != "darwin" or not os.getenv("DRIFOX_CANVAS_CARDS"), reason="显式运行共享画布基准"),
]


def p95(items):
    assert items
    return round(sorted(items)[int((len(items) - 1) * 0.95)], 2)


def cpu_ms(proc):
    t = proc.cpu_times()
    return int(1000 * (t.user + t.system))


def test_history_scroll_and_stream(qtbot):
    count = int(os.environ["DRIFOX_CANVAS_CARDS"])
    assert count >= 8
    enabled = os.environ.get("DRIFOX_SERVO_SHARED_CANVAS", "1") != "0"
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(820, 660)
    area.setWidgetResizable(True)
    body = QWidget()
    layout = QVBoxLayout(body)
    area.setWidget(body)
    area.show()
    cards, views, frames, reads = [], [], [], []

    def watch(view):
        dispatch = view._dispatch

        def receive(event):
            if event["event"] == "frame":
                full = event["width"] * event["height"]
                reads.append((event.get("read_pixels", full), full))
            dispatch(event)

        view._dispatch = receive
        view.framePresented.connect(lambda: frames.append((view, time.perf_counter())))

    try:
        for i in range(count):
            card = MessageCard("assistant", animate_entry=False)
            layout.addWidget(card)
            cards.append(card)
            if i < count - 1:
                card.set_content(
                    f"第 {i} 条历史回复\n\n" + "共享画布的中文滚动测试，包含 **加粗** 和 `inline`。\n\n" * 4
                )
            card.ensure_rendered()
            view = card.viewer
            views.append(view)
            watch(view)
            if i % 4 == 3:
                qtbot.wait(30)
        layout.addStretch()
        qtbot.waitUntil(lambda: all(v._is_js_ready for v in views), timeout=45000)
        qtbot.wait(1400)
        assert all(v._shared_canvas == enabled for v in views)
        pids = {int(v._process.processId()) for v in views}
        assert len(pids) == 1
        host = psutil.Process(pids.pop())
        assert Path(host.exe()).samefile(servo_host_path())
        parent = psutil.Process()
        bar = area.verticalScrollBar()
        print("各页高度", [v.height() for v in views], flush=True)
        assert all(c.is_layout_height_settled() for c in cards[:-1])
        assert len({v.height() for v in views[:-1]}) == 1
        assert bar.maximum() > area.height()
        scroll_range = bar.maximum()
        bar.setValue(0)
        qtbot.wait(400)
        for i, v in enumerate(views[:-1]):
            v.runJavaScript(f"window.canvasIndex={i}")
        qtbot.waitUntil(lambda: not views[0]._image.isNull(), timeout=5000)
        parked = sum(v._frames_paused for v in views)
        print("画布", enabled, "暂停", parked, "高度", bar.maximum(), "宿主", host.exe(), flush=True)
        if enabled:
            assert parked > 0
            stats = []
            views[0].requestDebugStats(stats.append)
            qtbot.waitUntil(lambda: bool(stats), timeout=3000)
            slots = stats[0]["views"]
            assert all(slot["shared_canvas"] for slot in slots)
            assert any(slot["viewport"][1] > 0 for slot in slots)
            assert any(slot["canvas_size"] == [1, 1] and slot["paused"] for slot in slots)
            assert all(slot["frame_buffer_bytes"] == 0 for slot in slots if slot["paused"])
        marker = views[0]
        marker.runJavaScript(
            "let dot=document.createElement('div');dot.style='position:fixed;top:0;left:0;width:24px;"
            "height:24px;z-index:2147483647;background:rgb(20,40,230)';document.body.appendChild(dot)"
        )

        def blue():
            return not marker._image.isNull() and marker._image.pixelColor(5, 5).getRgb()[:3] == (20, 40, 230)

        qtbot.waitUntil(blue, timeout=6000)
        assert views[1]._image.isNull() or views[1]._image.pixelColor(5, 5).getRgb()[:3] != (20, 40, 230)
        memory = []
        gaps = []
        missing = 0
        cpu = [cpu_ms(p) for p in (host, parent)]
        last = start = time.perf_counter()
        for step in [*range(1, 101), *range(99, -1, -1), *range(1, 101)]:
            bar.setValue(round(bar.maximum() * step / 100))
            qtbot.wait(16)
            now = time.perf_counter()
            gaps.append((now - last) * 1000)
            last = now
            missing += any(v._image.isNull() and not v.visibleRegion().isEmpty() for v in views[:-1])
            if step % 10 == 0:
                memory.append([footprint_mb(host.pid), footprint_mb()])
            if step == 0:
                qtbot.waitUntil(
                    lambda: (
                        blue() and not marker._frames_paused and marker._image_generation == marker._frame_generation
                    ),
                    timeout=5000,
                )
                assert marker._run_js_sync("String(window.canvasIndex)") == "0"
                last = time.perf_counter()
        qtbot.wait(300)  # 停滚后的回收及恢复也计入 CPU，避免把代价推到下个阶段。
        assert bar.maximum() == scroll_range
        assert all(not v._frames_paused for v in views if not v.visibleRegion().isEmpty())
        scroll = {
            "range": scroll_range,
            "seconds": round(time.perf_counter() - start, 3),
            "tick_p95_ms": p95(gaps),
            "tick_max_ms": round(max(gaps), 2),
            "missing_ticks": missing,
            "cpu_ms": [cpu_ms(p) - t for p, t in zip((host, parent), cpu)],
            "host_mib": round(statistics.median(x[0] for x in memory), 2),
            "host_peak_mib": round(max(x[0] for x in memory), 2),
            "qt_mib": round(statistics.median(x[1] for x in memory), 2),
        }
        card, view = cards[-1], views[-1]
        js = view._run_js_sync
        card.start_streaming_anim()
        js("""window.sizes=[];window.observer=new MutationObserver(()=>{
            const n=document.querySelector('.v2-live-text')?.textContent.length;
            if(n && n!==sizes.at(-1)?.[1]) sizes.push([performance.now(),n])});
            observer.observe(document.body,{subtree:true,characterData:true,childList:true});""")
        chunks = [chr(0x4E00 + i) * 4 for i in range(80)]
        frames.clear()
        reads.clear()
        cpu = [cpu_ms(p) for p in (host, parent)]
        start = time.perf_counter()
        for chunk in chunks:
            card.append_text(chunk)
            bar.setValue(bar.maximum())
            last = time.perf_counter()
            qtbot.wait(35)
        qtbot.waitUntil(
            lambda: js("document.querySelector('.v2-live-text')?.textContent") == "".join(chunks), timeout=10000
        )
        drain = time.perf_counter() - last
        qtbot.wait(200)
        sizes = js("window.sizes")
        paints = [t for v, t in frames if v is view]
        assert len(paints) > 1 and sizes[-1][1] == 320
        stream = {
            "seconds": round(time.perf_counter() - start, 3),
            "cpu_ms": [cpu_ms(p) - t for p, t in zip((host, parent), cpu)],
            "host_mib": round(footprint_mb(host.pid), 2),
            "qt_mib": round(footprint_mb(), 2),
            "frames": len(paints),
            "other_frames": len(frames) - len(paints),
            "present_gap_p95_ms": p95([(b - a) * 1000 for a, b in zip(paints, paints[1:])]),
            "dom_gap_p95_ms": p95([b[0] - a[0] for a, b in zip(sizes, sizes[1:])]),
            "partial": sum(p < f for p, f in reads),
            "read_ratio": round(sum(p for p, _ in reads) / sum(f for _, f in reads), 3),
            "last_chunk_to_check_ms": round(1000 * drain, 2),
        }
        if enabled:
            assert stream["partial"] > 0
        assert scroll["missing_ticks"] == 0
        card.finish_streaming()
        assert all(not v._error for v in views)
        print(
            "CANVAS_RESULT",
            json.dumps(
                dict(
                    cards=count,
                    dpr=marker.devicePixelRatioF(),
                    shared=enabled,
                    parked=parked,
                    scroll=scroll,
                    stream=stream,
                )
            ),
            flush=True,
        )
    finally:
        for c in cards:
            c.cleanup()
        area.close()


def test_light_card_budget(qtbot):
    """单独测连续新增轻量页，统计跨组新建画布和组内复用两种成本。"""
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(820, 660)
    area.setWidgetResizable(True)
    body = QWidget()
    layout = QVBoxLayout(body)
    area.setWidget(body)
    area.show()
    cards, samples = [], []
    enabled = os.environ.get("DRIFOX_SERVO_SHARED_CANVAS", "1") != "0"
    try:
        for i in range(13):
            card = MessageCard("assistant", animate_entry=False)
            cards.append(card)
            layout.addWidget(card)
            card.set_content(f"第 {i} 页，测试 **轻量消息**。")
            card.ensure_rendered()
            view = card.viewer
            qtbot.waitUntil(lambda: view._is_js_ready and card.is_layout_height_settled(), timeout=15000)
            bar = area.verticalScrollBar()
            bar.setValue(bar.maximum())
            qtbot.wait(600)
            assert view._shared_canvas == enabled and not view._image.isNull()
            pid = int(view._process.processId())
            assert pid == int(cards[0].viewer._process.processId())
            assert Path(psutil.Process(pid).exe()).samefile(servo_host_path())
            sample = [footprint_mb(pid), footprint_mb()]
            assert min(sample) > 0
            samples.append(sample)
        # 进程物理内存是净增量，保留回收产生的负数。预算按十进制 MB。
        delta = [
            [round((b - a) * 1048576 / 1e6, 3) for a, b in zip(old, new)] for old, new in zip(samples, samples[1:])
        ]
        print("BUDGET_RESULT", json.dumps(dict(shared=enabled, delta_mb=delta)), flush=True)
    finally:
        for c in cards:
            c.cleanup()
        area.close()
