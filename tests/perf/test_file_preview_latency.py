"""真实文件预览页的派发、可见语法颜色、全篇上色与查找延迟。同机对照，不设机器耗时门槛。"""

from importlib import import_module
from statistics import median
from time import perf_counter, thread_time

import pytest
from PyQt5.QtCore import QEventLoop, Qt, QTimer

pytestmark = pytest.mark.perf


def test_code_preview_and_find(qapp, qtbot, tmp_path, monkeypatch):
    pytest.importorskip("pygments")
    preview = import_module("plugins.file-tree.ui.preview")
    path = tmp_path / "code.py"
    path.write_bytes(b"def show_row(index):\n    return index * 120 + 3  # rendered column\n" * 1500)
    page = preview.FilePreviewPage()
    qtbot.addWidget(page)
    monkeypatch.setattr(page, "_refresh_opener_icon", lambda path: None)
    page.set_colors({"font_family": qapp.font().family()})
    page.resize(540, 600)
    page.show()
    qapp.processEvents()
    view = page._code_view
    ticks, visible, applied, loads, gaps, cpu = [], [], [], [], [], []
    loop = QEventLoop()
    pulse = QTimer()
    pulse.setTimerType(Qt.PreciseTimer)
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    stop = QTimer()
    stop.setSingleShot(True)
    stop.timeout.connect(loop.quit)

    def done():
        batch = getattr(view._highlighter, "_batch", None)
        if batch is not None and batch.isActive():
            QTimer.singleShot(2, done)
            return
        applied.append(1000 * (perf_counter() - start))
        cpu.append(1000 * (thread_time() - start_cpu))
        QTimer.singleShot(32, loop.quit)

    def ready():
        visible.append(1000 * (perf_counter() - start))
        done()

    view.highlight_ready.connect(ready)
    for _ in range(5):
        stop.start(10000)
        pulse.start(8)
        start_cpu = thread_time()
        start = perf_counter()
        ticks[:] = [start]
        assert page.load(str(path))
        loads.append(1000 * (perf_counter() - start))
        loop.exec_()
        pulse.stop()
        assert stop.isActive()
        stop.stop()
        ticks.append(perf_counter())
        gaps.append(1000 * max(b - a for a, b in zip(ticks, ticks[1:])))
        assert view.document().firstBlock().layout().formats()
        assert view.document().findBlockByNumber(2999).layout().formats()
    for name, durations in (
        ("派发", loads),
        ("首屏颜色就绪", visible),
        ("全篇上色", applied),
        ("最大心跳间隔", gaps),
        ("主线程 CPU", cpu),
    ):
        print(f"3001 行 Python {name} 首次 {durations[0]:.2f} ms 热开中位 {median(durations[1:]):.2f} ms")

    page.open_find()
    bar = page._find_bar
    qapp.processEvents()
    queries, steps, query_cpu, step_cpu = [], [], [], []
    for query in ("index", "return", "index", "show") * 4:
        start_cpu = thread_time()
        start = perf_counter()
        bar._edit.setText(query)
        qapp.processEvents()
        queries.append((perf_counter() - start) * 1000)
        query_cpu.append((thread_time() - start_cpu) * 1000)
        assert len(page._find_ranges) == 1000
    for _ in range(65):
        start_cpu = thread_time()
        start = perf_counter()
        bar._next_btn.click()
        qapp.processEvents()
        steps.append((perf_counter() - start) * 1000)
        step_cpu.append((thread_time() - start_cpu) * 1000)
        assert view.textCursor().selectedText() == "show"
    print(f"1000 命中 查询中位 {median(queries):.2f} ms 下一项中位 {median(steps):.2f} ms")
    print(f"主线程 CPU 查询中位 {median(query_cpu):.2f} ms 下一项中位 {median(step_cpu):.2f} ms")
