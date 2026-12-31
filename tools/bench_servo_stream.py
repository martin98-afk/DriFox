"""用真实 Servo 记录流式工具与正文交替期间的资源、帧间隔及历史页提交次数。"""

import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
from types import SimpleNamespace

import psutil
from PyQt5.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PyQt5.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget
from PyQt5.QtTest import QTest

from tools.perf.benchmark_core import footprint_mb


def _thread_times(pid):
    """macOS 的 proc_threadinfo 给出每条线程累计的用户和系统 CPU 时间，单位为 ns。"""
    if sys.platform != "darwin":
        return {}
    import ctypes
    import struct

    try:
        query = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    except OSError, AttributeError:
        return {}
    query.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    # sys/proc_info.h 中的 PROC_PIDLISTTHREADS 和 PROC_PIDTHREADINFO。
    ids = (ctypes.c_uint64 * 512)()
    length = query(pid, 6, 0, ids, ctypes.sizeof(ids))
    if length <= 0 or length >= ctypes.sizeof(ids):
        return {}
    record = struct.Struct("=QQ32x64s")
    buffer = ctypes.create_string_buffer(record.size)
    times = {}
    for tid in ids[: length // ctypes.sizeof(ctypes.c_uint64)]:
        if query(pid, 5, tid, buffer, record.size) != record.size:
            continue
        user, system, raw = record.unpack(buffer.raw)
        name = raw.partition(b"\0")[0].partition(b"#")[0].decode("utf-8", "replace")
        if name in {"Script", "StyleThread", "WRSceneBuilder", "WRRenderBackend", "WRWorker"}:
            times[tid] = (name, user + system)
    return times


def _thread_deltas(before, after):
    """只统计两次快照中身份一致的长期线程，短命线程仍计入进程 CPU。"""
    totals = {}
    for tid, (name, end) in after.items():
        if tid in before and before[tid][0] == name and end >= before[tid][1]:
            totals[name] = totals.get(name, 0) + end - before[tid][1]
    return {name: round(ns / 1e6, 3) for name, ns in totals.items()}


def until(predicate, timeout):
    deadline = time.perf_counter() + timeout / 1000
    while not predicate():
        if time.perf_counter() >= deadline:
            raise TimeoutError("未观察到预期消息内容")
        QTest.qWait(2)


def measure(area):
    """按 Servo、Qt 顺序记录 CPU（单核百分比）及内存（MiB），帧间隔以毫秒计。"""
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.modules.chat_area_module import install_chat_scrolling

    area.resize(820, 740)
    area.setWidgetResizable(True)
    body = QWidget()
    layout = QVBoxLayout(body)
    area.setWidget(body)
    install_chat_scrolling(area)
    area.show()
    # 和会话列表一样，通过回收接口选择分组画布。测试只在末尾输出，不执行回收。
    chat = SimpleNamespace(_recycle_out_of_view_batches=lambda: None)
    cards = []
    timer = QTimer(area)
    view = None
    try:
        for i in range(5):
            card = MessageCard("assistant", animate_entry=False, chat_host=chat)
            cards.append(card)
            layout.addWidget(card)
            if i < 4:
                card.set_content(f"第 {i} 条历史回复\n\n" + "对照历史数据，包含 **加粗** 和 `inline`。\n\n" * 5)
            card.ensure_rendered()
        layout.addStretch()
        views = [c.viewer for c in cards]
        until(lambda: all(v._is_js_ready for v in views), timeout=20000)
        bar = area.verticalScrollBar()
        bar.rangeChanged.connect(lambda low, high: bar.setValue(high))
        bar.setValue(bar.maximum())
        QTest.qWait(1100)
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

        view._send = record
        samples = []
        metric = "footprint" if footprint_mb() else "rss"

        def sample():
            samples.append(
                [footprint_mb(p.pid) if metric == "footprint" else p.memory_info().rss / 2**20 for p in processes]
            )

        def cpu():
            return [sum(p.cpu_times()[:2]) for p in processes]

        timer.timeout.connect(sample)
        timer.start(25)
        sample()
        threads = _thread_times(processes[0].pid)
        initial = cpu()
        start = time.perf_counter()
        card.start_streaming_anim()
        phases = {"prose": [], "entry": [], "sweep": [], "result": []}

        def phase(name):
            end = time.perf_counter()
            stamps = [t for t in frames[-1] if since <= t <= end]
            phases[name].extend(1000 * (b - a) for a, b in zip(stamps, stamps[1:]))
            return end

        for i in range(6):
            key = f"read-{i}"
            args = {"path": f"records-{i}.csv"}
            since = time.perf_counter()
            for _ in range(10):
                card.append_text("记录与原始数据相符，", output_phase="process")
                QTest.qWait(40)
            since = phase("prose")
            card.update_tool_streaming(key, "read", args)
            QTest.qWait(340)
            phase("entry")
            if i == 2:
                QTest.qWait(260)
                since = time.perf_counter()
                QTest.qWait(1000)
                phase("sweep")
            since = time.perf_counter()
            card.finish_tool_streaming(key, "read", args)
            card.append_tool_result("read", args, result="已核对，共 24 条记录。", tool_call_id=key)
            QTest.qWait(320)
            phase("result")
        card.append_text("核对完成。", output_phase="final")
        until(
            lambda: js("document.querySelector('#content-placeholder').textContent.includes('核对完成。')"),
            timeout=5000,
        )
        card.finish_streaming()
        QTest.qWait(600)
        used = cpu()
        duration = time.perf_counter() - start
        timer.stop()
        threads_ms = _thread_deltas(threads, _thread_times(processes[0].pid))
        frame_counts = [len(f) for f in frames]
        active = frames[-1]
        gaps = [1000 * (b - a) for a, b in zip(active, active[1:])]
        assert gaps and not view._image.isNull()
        QTest.qWait(2000)
        idle = cpu()
        idle_duration = time.perf_counter() - start - duration
        sample()

        def p95(values):
            return round(statistics.quantiles(values, n=20, method="inclusive")[-1], 2) if len(values) >= 2 else None

        result = dict(
            platform=QApplication.platformName(),
            metric=metric,
            dpr=view.devicePixelRatioF(),
            threads_ms=threads_ms,
            seconds=round(duration, 3),
            cpu=[round((b - a) * 100 / duration, 2) for a, b in zip(initial, used)],
            idle_cpu=[round((b - a) * 100 / idle_duration, 2) for a, b in zip(used, idle)],
            peak=[round(max(series), 1) for series in zip(*samples[:-1])],
            mean=[round(statistics.mean(series), 1) for series in zip(*samples[:-1])],
            settled=[round(x, 1) for x in samples[-1]],
            combined_peak=round(max(map(sum, samples[:-1])), 1),
            frames=frame_counts,
            resizes=len(sizes),
            p95_ms=p95(gaps),
            phases={name: [len(intervals), p95(intervals)] for name, intervals in phases.items()},
        )
        # 测量结束后滚回首条，确保被暂停的历史页能恢复真实画面。
        bar.setValue(0)
        first = views[0]
        until(lambda: not first._frames_paused and not first._image.isNull(), timeout=5000)
        assert not first.visibleRegion().isEmpty()
        return result
    finally:
        timer.stop()
        if view is not None:
            view.__dict__.pop("_send", None)
        for card in cards:
            card.cleanup()
        area.close()


def main():
    """独立原生窗口探针，不抢焦点或操作用户输入。"""
    from drifox_zero import configure

    with tempfile.TemporaryDirectory(prefix="drifox-stream-bench-") as directory:
        os.environ.update(DRIFOX_DATA_DIR=directory, DRIFOX_NO_CODEBUDDY_REFRESH="1", DRIFOX_SERVO_SWEEP="0")
        configure(Path(__file__).resolve().parents[1])
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
        app = QApplication([])
        area = QScrollArea()
        area.setAttribute(Qt.WA_ShowWithoutActivating)
        area.setWindowFlag(Qt.WindowDoesNotAcceptFocus, True)
        area.setWindowTitle("DriFox · Servo 流式性能测量")
        try:
            print("STREAM_RESULT", json.dumps(measure(area)), flush=True)
        finally:
            area.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            app.quit()


if __name__ == "__main__":
    main()
