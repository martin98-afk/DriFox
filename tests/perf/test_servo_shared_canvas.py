"""真实助手卡片、Qt 滚动区和 drifox-servo-host 的同机对照。"""

import json
import os
from pathlib import Path
import statistics
import sys
from threading import Event, Thread
import time

import psutil
from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget
import pytest

from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path
from tools.perf.benchmark_core import footprint_mb as mac_footprint

MEMORY_METRIC = "phys_footprint" if sys.platform == "darwin" else "rss"


def footprint_mb(pid=None):
    if sys.platform == "darwin":
        return mac_footprint(pid)
    return psutil.Process(pid).memory_info().rss / 1024**2


def canvas_platform():
    return sys.platform == "darwin" or (
        sys.platform in ("win32", "linux") and os.getenv("DRIFOX_SERVO_SHARED_CANVAS") == "1"
    )


pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not canvas_platform() or not os.getenv("DRIFOX_CANVAS_CARDS"), reason="显式运行共享画布基准"),
]


def p95(items):
    assert items
    return round(sorted(items)[int((len(items) - 1) * 0.95)], 2)


def cpu_ms(proc):
    t = proc.cpu_times()
    return int(1000 * (t.user + t.system))


@pytest.mark.skipif(sys.platform != "darwin", reason="短正文软件画布限 macOS")
def test_mixed_raster_canvas(qtbot):
    """交错借用设备，检查独立表面、原生组、页面销毁和下一次调尺寸。"""
    if os.getenv("DRIFOX_SERVO_SHARED_CANVAS") == "0":
        pytest.skip("需要共享画布")

    class Native(ServoView):
        _canvas_candidate = True
        _paired_canvas = True

    class Raster(Native):
        _raster_canvas = True

    owner = QWidget()
    qtbot.addWidget(owner)
    owner.show()
    pages = []
    try:
        for cls in (Raster, Native, Raster, Native):
            pages.append(cls(owner, chat_owner=owner, transparent=True))
        for phase in range(3):
            for i, view in enumerate(pages):
                view.resize(295 + 17 * i, 154 + 25 * phase)
                view.show()
                view.setHtml(f"<style>html{{background:rgb({phase * 68 + 11 * i},40,120)}}</style>消息 {i}")
            qtbot.waitUntil(lambda: all(
                not v._image.isNull() and v._image.pixelColor(5, 5).getRgb()[:3] == (phase * 68 + 11 * i, 40, 120)
                for i, v in enumerate(pages)
            ), timeout=10000)
            results = []
            pages[0].requestDebugStats(results.append)
            qtbot.waitUntil(lambda: bool(results), timeout=3000)
            slots = {v["view_id"]: v for v in results[0]["views"]}
            if "raster_canvas" not in slots[pages[0]._view_id]:
                pytest.skip("旧宿主未声明软件画布")
            native = set()
            software = set()
            for view in pages:
                slot = slots[view._view_id]
                assert slot["raster_canvas"] == isinstance(view, Raster)
                if slot["raster_canvas"]:
                    assert slot["canvas_capacity"] == slot["canvas_admission_limit"] == 1
                    software.add(slot["surface_owner"])
                else:
                    native.add(slot["surface_owner"])
                if os.getenv("DRIFOX_CANVAS_VERIFY_READ"):
                    assert slot["verified_native_reads"] > 0
            assert len(native) == 1 and len(software) == len(pages) - 2
            assert native.isdisjoint(software)
            if phase == 1:
                pages.pop(0).shutdownRenderer()
    finally:
        for page in pages:
            page.shutdownRenderer()


@pytest.mark.parametrize("dense", (False, True))
def test_compact_canvas_wrap_and_recycle(qtbot, dense):
    """八或十六张窄长页的总高超过纹理边界，检查横向分区、恢复与回收。"""
    if os.getenv("DRIFOX_SERVO_SHARED_CANVAS") == "0":
        pytest.skip("需要共享画布")

    class NarrowView(ServoView):
        _canvas_candidate = True
        _compact_canvas = True
        _dense_canvas = dense

    count = 16 if dense else 8
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.show()
    views = []

    def add_page(i):
        view = NarrowView(owner, chat_owner=owner, transparent=True)
        views.append(view)
        view.resize(56 + i, round((2300 + i * 40) / view.devicePixelRatioF()))
        view.show()
        view.setHtml(f"<style>html{{background:rgb({15 * i},40,120)}}</style>")

    def ready():
        return all(
            not view._image.isNull() and view._image.pixelColor(5, 5).getRgb()[:3] == (15 * i, 40, 120)
            for i, view in enumerate(views)
        )

    def stats():
        results = []
        views[0].requestDebugStats(results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=3000)
        return results[0]

    try:
        for i in range(count):
            add_page(i)
        qtbot.waitUntil(ready, timeout=15000)
        data = stats()
        if "canvas_count" not in data:
            pytest.skip("旧宿主未声明紧凑画布能力")
        if dense and "surface_owner" not in data["views"][0]:
            pytest.skip("旧宿主未声明双组紧凑画布能力")
        if os.getenv("DRIFOX_CANVAS_VERIFY_READ") and "verified_native_reads" in data["views"][0]:
            assert all(v.__dict__.get("_native_rows") for v in views)
            assert all(slot["verified_native_reads"] > 0 for slot in data["views"])
            print("已比对原生读回", data["views"][0]["verified_native_reads"], flush=True)
        assert data["canvas_count"] == count // 8
        if dense:
            assert data["surface_count"] == 1
            assert len({slot["surface_owner"] for slot in data["views"]}) == 1
        assert any(slot["viewport"][0] > 0 for slot in data["views"])
        for view in views[1::2]:
            view.setFramesPaused(True)
        qtbot.waitUntil(lambda: sum(slot["paused"] for slot in stats()["views"]) == count // 2)
        for view in views[1::2]:
            view.setFramesPaused(False)
        qtbot.waitUntil(ready, timeout=5000)
        if dense:
            for view in views:
                view.setFramesPaused(True)
            qtbot.waitUntil(lambda: all(slot["paused"] for slot in stats()["views"]))
            for view in reversed(views):
                view.setFramesPaused(False)
            qtbot.waitUntil(ready, timeout=5000)
            return
        views.pop().shutdownRenderer()
        add_page(7)
        qtbot.waitUntil(ready, timeout=5000)
        data = stats()
        assert data["canvas_count"] == 2
        assert sorted(slot["canvas_admission_limit"] for slot in data["views"]) == [4] * 7 + [8]
    finally:
        for view in views:
            view.shutdownRenderer()


class _PeakSampler:
    """独立于 Qt 事件循环采样，覆盖建卡、滚动与输出。仅用于单独的内存组。"""

    def __init__(self):
        self.stop = Event()
        self.thread = None
        self.phase = "load"
        self.samples = {}

    def start(self, pid):
        def sample():
            while not self.stop.is_set():
                phase = self.phase
                try:
                    host = footprint_mb(pid)
                    qt = footprint_mb()
                except psutil.NoSuchProcess:
                    return
                if host > 0 and qt > 0:
                    row = self.samples.setdefault(phase, dict(count=0, host=0, combined=0))
                    row["count"] += 1
                    row["host"] = max(row["host"], round(host, 2))
                    row["combined"] = max(row["combined"], round(host + qt, 2))
                self.stop.wait(0.01)

        self.thread = Thread(target=sample, daemon=True)
        self.thread.start()

    def finish(self):
        if self.thread is not None:
            self.stop.set()
            self.thread.join()


def test_history_scroll_and_stream(qtbot, monkeypatch):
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

    areas = []
    peak = _PeakSampler() if os.getenv("DRIFOX_CANVAS_PEAK") == "1" else None
    readback_bytes = None

    def watch(view):
        dispatch = view._dispatch

        def receive(event):
            if event["event"] == "frame":
                full = event["width"] * event["height"]
                reads.append((event.get("read_pixels", full), full))
                rows = event.get("end_row", event["height"]) - event.get("first_row", 0)
                cols = event.get("end_col", event["width"]) - event.get("first_col", 0)
                assert 0 < rows * cols <= full
                areas.append(rows * cols)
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
            if peak and peak.thread is None and (pid := int(view._process.processId())) > 0:
                peak.start(pid)
            if i % 4 == 3:
                qtbot.wait(30)
        layout.addStretch()
        qtbot.waitUntil(lambda: all(v._is_js_ready for v in views), timeout=45000)
        qtbot.wait(1400)
        # 记录冷启动额外等待。在并发构建的机器上也只比较高度已落定的 32 卡。
        start_settle = time.perf_counter()
        qtbot.waitUntil(lambda: all(c.is_layout_height_settled() for c in cards[:-1]), timeout=12000)
        settle_ms = round((time.perf_counter() - start_settle) * 1000, 2)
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
            readback_bytes = sum(slot["readback_bytes"] for slot in slots)
            if "canvas_scratch_bytes" in stats[0]:
                assert readback_bytes == 0
                readback_bytes = stats[0]["canvas_scratch_bytes"]
                if views[0].__dict__.get("_native_rows"):
                    # 物理表面直读允许完全省掉暂存区。GL 回退仍受单带上限约束。
                    assert 0 <= readback_bytes <= 2 * 1024 * 1024
                else:
                    assert readback_bytes > 0
            assert all(slot["shared_canvas"] for slot in slots)
            assert any(slot["viewport"][1] > 0 for slot in slots)
            capacity = slots[0].get("canvas_capacity", 4)
            if "canvas_count" in stats[0]:
                assert capacity == 8
                assert all(slot["canvas_capacity"] == capacity for slot in slots)
                assert stats[0]["canvas_count"] == (count + capacity - 1) // capacity
                print("画布数量", stats[0]["canvas_count"], "每组上限", capacity, flush=True)
                if views[0].__dict__.get("_scene_replay"):
                    per_surface = 4 if views[0].__dict__.get("_quad_canvas") else 2 if views[0]._dense_canvas else 1
                    print("物理画布", stats[0]["surface_count"], "每张逻辑组上限", per_surface, flush=True)
                    assert stats[0]["surface_count"] == (stats[0]["canvas_count"] + per_surface - 1) // per_surface
            if views[0].__dict__.get("_scene_replay"):
                # 共享画布只有全部组都暂停才收缩。单独暂停第二张画布，核对释放后再恢复。
                owners = {slot["surface_owner"] for slot in slots}
                assert len(owners) == stats[0]["surface_count"]
                for owner in owners:
                    group = [slot for slot in slots if slot["surface_owner"] == owner]
                    if all(slot["paused"] for slot in group):
                        assert all(slot["canvas_size"] == [1, 1] for slot in group)
            elif count > capacity:
                assert any(slot["canvas_size"] == [1, 1] and slot["paused"] for slot in slots)
            assert all(slot["frame_buffer_bytes"] == 0 for slot in slots if slot["paused"])
        # 记录首批停放时缺少可复用像素的页数，区分回收时序与实际滚动丢帧。
        uncovered = sum(
            v._frames_paused and not v._canvas_visibility.has_snapshot()
            for v in views if enabled and v.__dict__.get("_canvas_visibility") is not None
        )
        marker = views[0]
        marker.runJavaScript(
            "let dot=document.createElement('div');dot.style='position:fixed;top:0;left:0;width:24px;"
            "height:24px;z-index:2147483647;background:rgb(20,40,230)';document.body.appendChild(dot)"
        )

        def blue():
            return not marker._image.isNull() and marker._image.pixelColor(5, 5).getRgb()[:3] == (20, 40, 230)

        qtbot.waitUntil(blue, timeout=6000)
        assert views[1]._image.isNull() or views[1]._image.pixelColor(5, 5).getRgb()[:3] != (20, 40, 230)
        if peak:
            peak.phase = "scroll"
        memory = []
        gaps = []
        missing = 0
        # 单独采样时从滚动输入前记到本步最后一次网页绘制返回。保持原等待和滚动序列不变。
        paint_end = []
        exposed = []
        if os.getenv("DRIFOX_CANVAS_PAINT_CLOCK") == "1":
            from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

            paint = CodeWebViewer.paintEvent

            def stamp(viewer, event):
                paint(viewer, event)
                if viewer in observed:
                    paint_end.append(time.perf_counter_ns())

            observed = set(views)
            monkeypatch.setattr(CodeWebViewer, "paintEvent", stamp)
        cpu = [cpu_ms(p) for p in (host, parent)]
        last = start = time.perf_counter()
        for step in [*range(1, 101), *range(99, -1, -1), *range(1, 101)]:
            paint_end.clear()
            before = time.perf_counter_ns()
            bar.setValue(round(bar.maximum() * step / 100))
            qtbot.wait(16)
            if paint_end:
                exposed.append((paint_end[-1] - before) / 1e6)
            now = time.perf_counter()
            gaps.append((now - last) * 1000)
            last = now
            missing += any(v._image.isNull() and not v.visibleRegion().isEmpty() for v in views[:-1])
            if os.getenv("DRIFOX_CANVAS_RESIDENCY") and step % 25 == 0:
                def trace(data, step=step):
                    print("常驻采样", step, data["views"][0]["canvas_size"],
                          [(i, v.height(), v._streaming, c.is_layout_height_settled(), len(v._markdown_text),
                            v._canvas_visibility.has_snapshot(), v._image.isNull(), getattr(c, "_streaming", None))
                           for i, (c, v) in enumerate(zip(cards, views)) if not v._frames_paused],
                          sum(v._image.sizeInBytes() for v in views), round(footprint_mb(host.pid)), flush=True)
                marker.requestDebugStats(trace)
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
            "painted_steps": len(exposed),
            "last_paint_p95_ms": p95(exposed) if exposed else None,
            "last_paint_median_ms": round(statistics.median(exposed), 3) if exposed else None,
            "missing_ticks": missing,
            "reused_frames": getattr(body._servo_scroll_watch, "reused_images", 0) if enabled else 0,
            "prepared_frames": getattr(body._servo_scroll_watch, "prepared_images", 0) if enabled else 0,
            "reused_bytes": getattr(body._servo_scroll_watch, "reused_bytes", 0) if enabled else 0,
            "cpu_ms": [cpu_ms(p) - t for p, t in zip((host, parent), cpu)],
            "host_mib": round(statistics.median(x[0] for x in memory), 2),
            "host_peak_mib": round(max(x[0] for x in memory), 2),
            "memory_samples_mib": [[round(h, 2), round(q, 2)] for h, q in memory],
            "combined_peak_mib": round(max(map(sum, memory)), 2),
            "qt_mib": round(statistics.median(x[1] for x in memory), 2),
        }
        if peak:
            peak.phase = "stream"
        card, view = cards[-1], views[-1]
        js = view._run_js_sync
        card.start_streaming_anim()
        js("""window.sizes=[];window.observer=new MutationObserver(()=>{
            const n=document.querySelector('.v2-live-text')?.textContent.length;
            if(n && n!==sizes.at(-1)?.[1]) sizes.push([performance.now(),n])});
            observer.observe(document.body,{subtree:true,characterData:true,childList:true});""")
        # 默认 80 个短包。长组用 400 个短包跨过多行，保留相同的到达间隔与揭示策略。
        packets = int(os.getenv("DRIFOX_CANVAS_CHUNKS", "80"))
        assert 1 <= packets <= 1024
        chunks = [chr(0x4E00 + i) * 4 for i in range(packets)]
        frames.clear()
        reads.clear()
        areas.clear()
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
        if os.getenv("DRIFOX_CANVAS_TRACE"):
            print("正文时序", json.dumps(sizes), flush=True)
        paints = [t for v, t in frames if v is view]
        assert len(paints) > 1 and sizes[-1][1] == packets * 4
        assert all(0 < b[1] - a[1] for a, b in zip(sizes, sizes[1:]))
        stream = {
            "packets": packets,
            "seconds": round(time.perf_counter() - start, 3),
            "cpu_ms": [cpu_ms(p) - t for p, t in zip((host, parent), cpu)],
            "host_mib": round(footprint_mb(host.pid), 2),
            "qt_mib": round(footprint_mb(), 2),
            "frames": len(paints),
            "text_updates": len(sizes),
            "max_step": max(b[1] - a[1] for a, b in zip(sizes, sizes[1:])),
            "stalls_32ms": sum(b[0] - a[0] > 32 for a, b in zip(sizes, sizes[1:])),
            "other_frames": len(frames) - len(paints),
            "present_gap_p95_ms": p95([(b - a) * 1000 for a, b in zip(paints, paints[1:])]),
            "dom_gap_p95_ms": p95([b[0] - a[0] for a, b in zip(sizes, sizes[1:])]),
            "partial": sum(p < f for p, f in reads),
            "publish_ratio": round(sum(areas) / sum(f for _, f in reads), 4),
            "read_ratio": round(sum(p for p, _ in reads) / sum(f for _, f in reads), 3),
            "last_chunk_to_check_ms": round(1000 * drain, 2),
        }
        if os.getenv("DRIFOX_STREAM_TRACE") == "1":
            output = getattr(view._process, "stderr", "") + view._stderr
            stream["trace_joins"] = output.count("流式尾段拼接")
        if enabled:
            assert stream["partial"] > 0
        assert scroll["missing_ticks"] == 0
        card.finish_streaming()
        assert all(not v._error for v in views)
        if peak:
            peak.finish()
            assert set(peak.samples) == {"load", "scroll", "stream"}
        if os.getenv("DRIFOX_CANVAS_GPU_STATS") == "1":
            replies = []
            marker.requestDebugStats(replies.append)
            qtbot.waitUntil(lambda: bool(replies), timeout=3000)
            print("GPU_RESULT", json.dumps(replies[0]["gpu_stats"]), flush=True)
        print(
            "CANVAS_RESULT",
            json.dumps(
                dict(
                    cards=count,
                    dpr=marker.devicePixelRatioF(),
                    shared=enabled,
                    metric=MEMORY_METRIC,
                    parked=parked,
                    initial_readback_bytes=readback_bytes,
                    uncovered=uncovered,
                    extra_settle_ms=settle_ms,
                    peaks=peak.samples if peak else None,
                    scroll=scroll,
                    stream=stream,
                )
            ),
            flush=True,
        )
    finally:
        if peak:
            peak.finish()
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
    cards, samples, threads = [], [], []
    trace = None
    if os.getenv("DRIFOX_CANVAS_BUDGET_TRACE") == "1":
        trace = []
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
            threads.append(psutil.Process(pid).num_threads())
            if trace is not None:
                # 在本次采样之后查询。额外的事件循环会影响下一次测量，诊断组单独报告。
                replies = []
                view.requestDebugStats(replies.append)
                qtbot.waitUntil(lambda: bool(replies), timeout=3000)
                data = replies[0]
                slots = [slot for slot in data["views"] if slot["shared_canvas"]]
                sizes = {slot["surface_owner"]: slot["canvas_size"] for slot in slots}
                trace.append(dict(
                    page=i + 1,
                    groups=data.get("canvas_count"),
                    surfaces=data.get("surface_count"),
                    sizes=sorted(sizes.values()),
                    paused=sum(slot["paused"] for slot in slots),
                    mapped_bytes=sum(slot["frame_buffer_bytes"] for slot in slots),
                    scratch_bytes=data.get("canvas_scratch_bytes"),
                    allocator_idle=data.get("allocator_idle"),
                ))
        # 进程物理内存是净增量，保留回收产生的负数。预算按十进制 MB。
        delta = [
            [round((b - a) * 1048576 / 1e6, 3) for a, b in zip(old, new)] for old, new in zip(samples, samples[1:])
        ]
        # 预算为两个进程的合计净增量。超限只报告，不牺牲原图或清空页面。
        report = dict(shared=enabled, metric=MEMORY_METRIC, delta_mb=delta, threads=threads)
        report["over_budget"] = [
            [page, total] for page, pair in enumerate(delta, 2) if (total := round(sum(pair), 3)) > 10
        ]
        if trace is not None:
            report["trace"] = trace
        print("BUDGET_RESULT", json.dumps(report), flush=True)
    finally:
        for c in cards:
            c.cleanup()
        area.close()


def test_export_scrolled_compositor_band(qtbot):
    """原生位移在导出时撤销，拼图结束恢复阅读位置。"""
    from plugins.qt_frontend.widgets.message_png_export import CaptureStep

    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(460, 360)
    area.setWidgetResizable(True)
    body = QWidget()
    layout = QVBoxLayout(body)
    area.setWidget(body)
    card = MessageCard("assistant", animate_entry=False)
    layout.addWidget(card)
    layout.addStretch()
    area.show()
    card.ensure_rendered()
    view = card.viewer
    bar = area.verticalScrollBar()
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        if not getattr(view, "_composite_band", False):
            pytest.skip("当前宿主未启用原生绘制带")
        view._run_js_sync("""document.querySelector('#content-placeholder').innerHTML =
            ['#eb1818','#18eb18','#1818eb'].map(c => '<div style="height:920px;background:' + c + '"></div>').join('');
            reportHeight();""")
        qtbot.waitUntil(lambda: bar.maximum() > 2000)
        bar.setValue(1100)
        qtbot.waitUntil(lambda: view._band_pending is None and view._paint_y > 0)
        position = view._paint_y
        reading = bar.value()

        def current_color():
            current = area.viewport().grab().toImage()
            return current.pixelColor(current.width() // 2, current.height() // 2).name()

        qtbot.waitUntil(lambda: current_color() == "#18eb18")
        source = view._capture_full_content()
        reply = None
        try:
            while True:
                request = source.send(reply)
                if request is None:
                    qtbot.wait(16)
                    reply = None
                elif request is CaptureStep.FRAME:
                    frames = []
                    view.captureFrame(frames.append)
                    qtbot.waitUntil(lambda: bool(frames), timeout=5000)
                    reply = frames[0]
                else:
                    reply = view._run_js_sync(request)
        except StopIteration as done:
            image = done.value
        finally:
            source.close()
        assert [image.pixelColor(image.width() // 2, image.height() * i // 6).name() for i in (1, 3, 5)] == [
            "#eb1818", "#18eb18", "#1818eb"
        ]
        qtbot.waitUntil(lambda: view._band_pending is None and view._paint_y == position)
        assert current_color() == "#18eb18"
        assert bar.value() == reading
    finally:
        card.cleanup()
        area.close()


def test_chart_scroll_and_stream(qtbot):
    """检查图后逐帧正文、图表接收提示、快速滚动中和停下后的实际像素。"""
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(820, 660)
    area.setWidgetResizable(True)
    body = QWidget()
    layout = QVBoxLayout(body)
    area.setWidget(body)
    area.show()
    card = MessageCard("assistant", animate_entry=False)
    layout.addWidget(card)
    layout.addStretch()
    card.ensure_rendered()
    view = card.viewer
    bar = area.verticalScrollBar()
    js = view._run_js_sync
    svg = '<svg width="100%" viewBox="0 0 640 420"><rect width="640" height="420" fill="#204060"/>' + "".join(
        f'<text x="20" y="{20 + i * 15}" fill="#ffffff">测试结构图层{i}</text>' for i in range(24)
    )
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        assert view._shared_canvas
        assert Path(psutil.Process(int(view._process.processId())).exe()).samefile(servo_host_path())
        card.start_streaming_anim()
        card.append_text("这是开头。\n\n## 结构蓝图\n\n" + svg)
        qtbot.waitUntil(lambda: "正在绘制" in (js("document.body.innerText") or ""))
        assert "<rect" not in js("document.body.innerText")
        card.append_text("</svg>\n\n")
        qtbot.waitUntil(lambda: bool(js("!!document.querySelector('#content-placeholder svg text')")))
        qtbot.wait(500)
        js("""window.saved=document.querySelector('#content-placeholder svg text');
            window.reveals=[];new MutationObserver(()=>{
                const n=document.querySelector('.v2-live-text')?.textContent.length;
                if(n && n!==reveals.at(-1))reveals.push(n);
            }).observe(document.body,{subtree:true,characterData:true,childList:true})""")
        tail = "图表之后逐字出现的正文。" * 5
        frames = []
        view.framePresented.connect(lambda: frames.append(view._image.cacheKey()))
        card.append_text(tail)
        qtbot.waitUntil(lambda: bool(js("document.body.innerText.includes('" + tail + "')")), timeout=8000)
        qtbot.wait(200)
        sizes = js("window.reveals")
        assert sizes and sizes[0] < sizes[-1] == len(tail) and len(set(frames)) >= 2, (sizes, len(frames))
        assert js("window.saved.isConnected && !document.getElementById('dfx-svg-progress')")
        palette = [f"#{32 + i * 18:02x}4060" for i in range(10)]
        for i in range(9):
            chart = svg.replace("#204060", palette[i + 1])
            card.append_text(f"\n\n## 新图表{i}\n\n" + chart + "</svg>\n\n")
            qtbot.wait(180)
        qtbot.waitUntil(lambda: js("document.querySelectorAll('#content-placeholder svg text').length") == 240,
                        timeout=15000)
        # 已完成图表的节点和序号都不能因收尾重写，否则 Servo 会重新栅格化整段正文。
        js("""window.finishedCharts = Array.from(document.querySelectorAll('#content-placeholder svg'));
            window.chartWrites = 0;
            window.chartObserver = new MutationObserver(rs => { chartWrites += rs.length; });
            for (const chart of finishedCharts) {
                chartObserver.observe(chart.closest('[data-block-wrapper]'), {attributeFilter:['data-block-index']});
            }
            chartObserver.observe(document.body, {attributeFilter:['data-tool-activity']});""")
        card.finish_streaming()
        qtbot.waitUntil(lambda: card.is_layout_height_settled() and bar.maximum() > 4000, timeout=10000)
        qtbot.wait(800)
        # 从 DOM 取各图的文档坐标，按不同底色辨别重复展示上一张图的情况。
        regions = js("""finishedCharts.map(svg=>{
            const r = svg.getBoundingClientRect(), y = document.body.getBoundingClientRect().top;
            return [r.top - y, r.bottom - y];
        })""")
        assert len(regions) == len(palette)

        def chart_at_viewport(image):
            origin = view.mapTo(area.viewport(), QPoint()).y()
            spans = [(max(0, top + origin), min(area.viewport().height(), bottom + origin)) for top, bottom in regions]
            i = max(range(len(spans)), key=lambda j: spans[j][1] - spans[j][0])
            top, bottom = spans[i]
            assert bottom - top > 30
            y = round((top + bottom) * image.devicePixelRatioF() / 2)
            return image.pixelColor(image.width() * 2 // 3, y).name() == palette[i]

        counts = []
        process = psutil.Process(int(view._process.processId()))
        compositor = getattr(view, "_composite_band", False)
        for delta in (75, 180, 360):
            cpu = cpu_ms(process)
            gaps = []
            initial_frames = len(frames)
            missing = held = total = wrong = 0
            limit = bar.maximum()
            for off in [*range(0, limit, delta), *range(limit, 0, -delta)]:
                before = time.perf_counter()
                bar.setValue(off)
                qtbot.wait(16)
                image = area.viewport().grab().toImage()
                # 在图表右半边取样，避开文字。图之间的标题和留白不足一屏。
                colors = [image.pixelColor(image.width() * 2 // 3, y).name() for y in range(0, image.height(), 32)]
                missing += not any(c in palette for c in colors)
                wrong += not chart_at_viewport(image)
                held += view._frame_draw_y() != view._image_y
                gaps.append((time.perf_counter() - before) * 1000)
                total += 1
            counts.append(dict(step=delta, ticks=total, missing=missing, held=held, wrong=wrong,
                               cpu_ms=cpu_ms(process) - cpu, frames=len(frames) - initial_frames, p95=p95(gaps)))
            bar.setValue(0)
            qtbot.waitUntil(lambda: view._band_pending is None and view._paint_y == 0, timeout=6000)
        print("CHART_RESULT", json.dumps(dict(reveals=sizes, dpr=view.devicePixelRatioF(),
                                               compositor=compositor, scroll=counts)), flush=True)
        if compositor:
            assert view._composite_band and view._band_serial > 0
            assert js("!window._dfxBandStyle && !window._dfxBandMarker")
        assert not any(c["missing"] for c in counts)
        assert js("finishedCharts.length === 10 && finishedCharts.every(n => n.isConnected) && chartWrites === 0")
        for offset in (bar.maximum() // 2, bar.maximum(), 0):
            bar.setValue(offset)
            qtbot.wait(50)
            qtbot.waitUntil(lambda: view._band_pending is None and view._image_y <= view.visibleRegion().boundingRect().top()
                            and view._image_y + view._surface_height() > view.visibleRegion().boundingRect().bottom(),
                            timeout=6000)
            assert chart_at_viewport(area.viewport().grab().toImage())
            # 核对网页绘制起点与真实位置，避免把停留在旧带的画面当成成功。
            if getattr(view, "_composite_band", False):
                assert js("[parseFloat(getComputedStyle(document.body).top)]") == [0]
                assert view._received_band == view._band_serial
            else:
                assert abs(js("[parseFloat(getComputedStyle(document.body).top)]")[0] + view._paint_y) < 1
    finally:
        card.cleanup()
        area.close()
