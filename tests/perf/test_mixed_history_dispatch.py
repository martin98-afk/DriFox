"""混排历史的 Qt 同步调用和最终补丁时间。仅替换网页接收端。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, Qt, QTimer
from PyQt5.QtWidgets import QWidget

from benchmarks.bench_scene_fluency import _long_md
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer


@pytest.mark.perf
def test_history_dispatch(qtbot, monkeypatch):
    monkeypatch.setattr(CodeWebViewer, "_load_skeleton", lambda self: None)
    card = QWidget()
    qtbot.addWidget(card)
    viewer = CodeWebViewer(card)
    viewer._is_js_ready = viewer._is_history = True
    viewer._streaming = False
    loop = QEventLoop()
    timeout = QTimer(loop, singleShot=True, interval=10000)
    timeout.timeout.connect(loop.quit)
    ticks = []
    heartbeat = QTimer(loop, interval=2, timerType=Qt.PreciseTimer)
    heartbeat.timeout.connect(lambda: ticks.append(perf_counter()))

    def accept_script(*args):
        if viewer._v2_last is not None:
            loop.quit()

    monkeypatch.setattr(viewer.page(), "runJavaScript", accept_script)
    card.show()
    qtbot.waitUntil(viewer.isVisible)
    times, totals, gaps = [], [], []
    text = _long_md(48000)
    try:
        for i in range(10):
            card._content_data = [
                {"type": "text", "text": text + f"前段{i}"},
                {"type": "reasoning", "content": "检查两个版本"},
                {"type": "text", "text": text + f"末段{i}"},
            ]
            viewer._markdown_text = text
            viewer._needs_full_render = True
            viewer._v2_last = None
            heartbeat.start()
            timeout.start()
            start = perf_counter()
            ticks[:] = [start]
            assert viewer._perform_update_v2()
            times.append((perf_counter() - start) * 1000)
            if viewer._v2_last is None:
                loop.exec_()
            ticks.append(perf_counter())
            heartbeat.stop()
            timeout.stop()
            assert viewer._v2_last is not None
            totals.append((ticks[-1] - start) * 1000)
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
            html = "".join(row.html for row in viewer._v2_last.content)
            assert html.index(f"前段{i}") < html.index(f"末段{i}")
        print(
            f"混排历史 同步返回 {median(times[2:]):.3f} ms  补丁就绪 {median(totals[2:]):.3f} ms"
            f"  最大心跳间隔中位数 {median(gaps[2:]):.3f} ms"
        )
    finally:
        viewer.cleanup()
