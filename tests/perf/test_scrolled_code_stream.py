"""对照长代码回复的逐帧解析与滚动容器中的 Qt 排版耗时。"""

import statistics
import time

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

from plugins.qt_frontend.widgets import markdown_block_viewer as viewer

pytestmark = pytest.mark.perf


def _reply(count):
    return "".join(f"第 {i} 个示例，**说明**如下。\n\n```python\nprint({i})\n```\n\n" for i in range(count))


def test_stream_parsing(qapp):
    text = _reply(300)
    costs = []
    for _ in range(5):
        old = ""
        state = None
        blocks = []
        start = time.perf_counter()
        for end in range(60, len(text) + 60, 60):
            md = text[:end]
            blocks, state = viewer._parse_viewer_blocks(md, old, state)
            old = md
        costs.append((time.perf_counter() - start) * 1000)
        assert blocks == viewer.parse_blocks(text)
    print(f"300 个代码示例，逐帧解析中位数 {statistics.median(costs[1:]):.2f} ms")


def test_scrolled_stream(qapp, qtbot):
    area = QScrollArea()
    qtbot.addWidget(area)
    body = QWidget()
    layout = QVBoxLayout(body)
    view = viewer.MarkdownBlockViewer()
    layout.addWidget(view)
    layout.addStretch()
    area.setWidgetResizable(True)
    area.setWidget(body)
    area.resize(900, 750)
    area.show()
    qapp.processEvents()
    bar = area.verticalScrollBar()
    assert bar is not None
    text = _reply(150)
    costs = []
    for end in range(80, len(text) + 80, 80):
        start = time.perf_counter()
        view.set_markdown(text[:end])
        qapp.processEvents()
        bar.setValue(bar.maximum())
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        costs.append((time.perf_counter() - start) * 1000)
    view.finish_streaming()
    assert len(view._widgets) == 300
    assert view.get_plain_text() == text
    assert bar.maximum() > 0
    print(
        f"滚动视口 {len(costs)} 帧，中位数 {statistics.median(costs):.2f} ms，"
        f"P95 {sorted(costs)[int(len(costs) * 0.95)]:.2f} ms，最大 {max(costs):.2f} ms"
    )
