"""共享进程中的真实能力调用、Qt 主线程调度、积压结果和热切换回收。"""

import gc
import os
import subprocess
import sys
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter, sleep

import pytest
from PyQt5.QtCore import QEventLoop, QTimer, Qt

from plugins.foundation.capabilities import ui_core
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.dispatch import install_dispatcher
from tests.perf.plugin_compute_probe import _checksum
from tests.perf.test_memory_budget import footprint_mb

pytestmark = pytest.mark.perf
BG = "task.background"
CPU = "task.compute"
DATA = bytes(range(256)) * 4096


def _memory():
    return round(footprint_mb(os.getpid()), 2)


def _report(label, samples):
    tail = quantiles(samples, n=100, method="inclusive")[94]
    print(f"{label} p50_ms={median(samples):.3f} p95_ms={tail:.3f} max_ms={max(samples):.3f}")


def _view(reg, cid, name="bench"):
    return reg.build_pool(plugin=name, host=None, surface="tool", declared={cid})


class _PipeWorker:
    """对照组使用最小 Python 常驻进程。二进制管道通过一个宿主线程收发。"""

    def __init__(self):
        self.pool = ThreadPoolExecutor(1)
        self.process: subprocess.Popen | None = None

    def request(self):
        if self.process is None:
            script = Path(__file__).with_name("plugin_compute_probe.py")
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-S", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
            )
        reader, writer = self.process.stdout, self.process.stdin
        assert reader and writer
        writer.write(len(DATA).to_bytes(4, "little"))
        writer.write(DATA)
        writer.flush()
        return reader.read(4)

    def shutdown(self):
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=3)
            if self.process.stdin:
                self.process.stdin.close()
            if self.process.stdout:
                self.process.stdout.close()
        self.pool.shutdown()


@pytest.mark.parametrize("kind", [BG, CPU, "spawn"])
def test_compute_heartbeat(qtbot, kind):
    if kind == CPU and not hasattr(ui_core, "_task_compute"):
        pytest.skip("旧宿主未提供独立计算")
    install_dispatcher()
    reg = CapabilityRegistry()
    worker = None
    run = None
    if kind == "spawn":
        worker = _PipeWorker()
    else:
        reg.register(kind, ui_core._task_background if kind == BG else ui_core._task_compute, surface="tool")
        run = _view(reg, kind)[kind]
    expected = (sum(DATA) % 65521).to_bytes(4, "little")
    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    ticks, spans, gaps = [], [], []
    timer.timeout.connect(lambda: ticks.append(perf_counter()))
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    returned = []

    def receive(value):
        returned.append(value)
        loop.quit()

    def delivered(future):
        value = future.result()
        ui_core.post_to_main(lambda: receive(value))

    pid = 0
    child_peak = 0
    gc.collect()
    initial = _memory()
    peak = initial
    try:
        for i in range(27):
            returned.clear()
            timeout.start(5000)
            timer.start(2)
            start = perf_counter()
            ticks[:] = [start]
            job = None
            if worker is not None:
                worker.pool.submit(worker.request).add_done_callback(delivered)
            else:
                assert run is not None
                if kind == BG:
                    job = run(lambda handle: _checksum(DATA), on_done=receive, on_error=receive)
                else:
                    job = run(_checksum, DATA, on_done=receive, on_error=receive)
            loop.exec_()
            ticks.append(perf_counter())
            timer.stop()
            assert timeout.isActive() and returned == [expected], job.snapshot() if job else kind
            timeout.stop()
            if job is not None:
                job._future.result(2)
            if worker is not None and not pid:
                assert worker.process is not None
                pid = worker.process.pid
            child = round(footprint_mb(pid), 2) if pid else 0
            child_peak = max(child_peak, child)
            peak = max(_memory() + child, peak)
            spans.append((ticks[-1] - start) * 1000)
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
    finally:
        timer.stop()
        timeout.stop()
        reg.clear()
        if worker is not None:
            worker.shutdown()
    if kind == CPU:
        from plugins.foundation.capabilities import execution

        qtbot.waitUntil(lambda: not execution.snapshot()[1]["workers"], timeout=5000)
    gc.collect()
    print(
        f"{kind} cold_ms={spans[0]:.3f} cold_gap_ms={gaps[0]:.3f} mem_mb={initial}/{peak:.2f}/{_memory()} worker_mb={child_peak}"
    )
    _report(kind + "-span", spans[2:])
    _report(kind + "-gap", gaps[2:])


def test_callback_burst(qtbot):
    """后台先完成，等下一次 Qt 循环时一次收到 48 个耗时约 1 ms 的回调。"""
    install_dispatcher()
    reg = CapabilityRegistry()
    reg.register(BG, ui_core._task_background, surface="tool")
    run = _view(reg, BG)[BG]
    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    ticks, seen = [], []
    timer.timeout.connect(lambda: ticks.append(perf_counter()))
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)

    def accept(i):
        sleep(0.001)
        seen.append(i)
        if len(seen) == 48:
            loop.quit()

    gaps, spans = [], []
    try:
        for _ in range(7):
            seen.clear()
            for i in range(48):
                run(lambda _, n=i: n, on_done=accept)._future.result(2)
            timer.start(2)
            timeout.start(3000)
            ticks[:] = [perf_counter()]
            loop.exec_()
            ticks.append(perf_counter())
            timer.stop()
            assert timeout.isActive() and seen == list(range(48))
            timeout.stop()
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
            spans.append((ticks[-1] - ticks[0]) * 1000)
    finally:
        timer.stop()
        timeout.stop()
        reg.clear()
    _report("burst-gap", gaps)
    _report("burst-span", spans)


def test_backlog_retirement(qapp, monkeypatch):
    reg = CapabilityRegistry()
    reg.register(BG, ui_core._task_background, surface="tool")
    posts, seen, refs = [], [], []
    # 人为阻塞交付，分别记录卸载前、卸载后未投递、清空消息队列三个时点。
    monkeypatch.setattr(ui_core, "post_to_main", posts.append)

    class Payload:
        def __init__(self):
            self.data = bytearray(b"a" * 1048576)

    def create(_):
        data = Payload()
        refs.append(weakref.ref(data))
        return data

    run = _view(reg, BG)[BG]
    run(lambda _: None)._future.result(2)
    gc.collect()
    before = _memory()
    peaks, remaining = [], []
    for i in range(4):
        run = _view(reg, BG)[BG]
        for _ in range(32):
            run(create, on_done=seen.append)._future.result(3)
        assert len(posts) == 32 * (i + 1) and all(ref() is not None for ref in refs[-32:])
        peaks.append(_memory())
        reg.release_plugin("bench")
        gc.collect()
        remaining.append(_memory())
    held = sum(ref() is not None for ref in refs)
    high = max(peaks)
    retired = remaining[-1]
    for fn in posts:
        fn()
    fn = None
    posts.clear()
    gc.collect()
    assert not seen and not any(ref() is not None for ref in refs)
    print(f"backlog retained={held} mem_mb={before}/{high}/{retired}/{_memory()} cycles={remaining}")
    if hasattr(reg, "runtime_snapshot"):
        assert not held
    reg.clear()


@pytest.mark.stress
def test_plugin_generation_soak(qapp):
    reg = CapabilityRegistry()
    reg.register(BG, ui_core._task_background, surface="tool")
    if not hasattr(_view(reg, BG), "branch"):
        pytest.skip("旧宿主没有子作用域")
    retired, seen, spans = [], [], []
    cycles = int(os.environ.get("DRIFOX_GENERATION_CYCLES", "1000"))
    gc.collect()
    samples = [_memory()]
    try:
        for i in range(cycles):
            start = perf_counter()
            with ExitStack() as cleanup, reg.stage_reload("bench", cleanup, surface="tool") as publish:
                pool = _view(reg, BG)
                branch = pool.branch(BG)
                retired.append(weakref.ref(branch._scope))
                task = branch[BG](lambda _, v=i: seen.append(v))
                if i % 5:
                    with publish():
                        pass
            if i % 5:
                task._future.result(3)
            else:
                assert task.cancelled()
            spans.append((perf_counter() - start) * 1000)
            if i % 100 == 99:
                gc.collect()
                retired[:] = [ref for ref in retired if ref() is not None]
                samples.append(_memory())
        assert seen == [v for v in range(cycles) if v % 5]
        pool = branch = task = cleanup = publish = None
    finally:
        reg.clear()
    gc.collect()
    kept = sum(ref() is not None for ref in retired)
    assert not kept and not reg._effects and not reg.runtime_snapshot("bench")["scopes"]
    print(f"soak cycles={cycles} retained={kept} mem_mb={samples[0]}/{max(samples)}/{_memory()}")
    _report("soak", spans)


def test_file_tree_index_latency(qtbot, monkeypatch, tmp_path):
    """真实文件树控件，测防抖到期至本轮索引结果应用完毕。"""
    from importlib import import_module

    install_dispatcher()
    cards = import_module("plugins.file-tree.ui.cards")
    reg = CapabilityRegistry()
    reg.register(BG, ui_core._task_background, surface="ui")
    pool = reg.build_pool(plugin="file-tree", host=None, surface="ui", declared={BG})
    monkeypatch.setattr(cards, "pool_for", lambda *a, **kw: pool, raising=False)
    for i in range(20):
        sub = tmp_path / f"d{i}"
        sub.mkdir()
        for j in range(50):
            (sub / f"doc-{j}.txt").touch()
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    card._project_root = str(tmp_path)
    card._search_edit.setText("doc-11.")
    card._search_timer.stop()
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    received, spans = [], []
    apply = card._apply_tree_search

    def track(results):
        apply(results)
        received.append(len(results["matches"]))
        loop.quit()

    monkeypatch.setattr(card, "_apply_tree_search", track)
    try:
        for i in range(13):
            card._invalidate_name_index()
            start = perf_counter()
            timeout.start(3000)
            card._run_tree_search()
            loop.exec_()
            spans.append((perf_counter() - start) * 1000)
            assert timeout.isActive() and received == [20] * (i + 1)
            timeout.stop()
    finally:
        timeout.stop()
        reg.clear()
    _report("tree-index", spans[1:])
