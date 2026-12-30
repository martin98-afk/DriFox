"""反复滚动与重新排版的成本，计入布局失效后的首次扫描。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtWidgets import QScrollArea, QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout


@pytest.mark.perf
def test_layout_after_history_reflow(qapp, qtbot):
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(690, 650)
    container = win.chat_container = QWidget()
    layout = win.chat_layout = ChatMessageLayout(container, area)
    area.setWidget(container)
    win._batch_placeholders = {}
    win._message_batch = []
    win._virtual_scroll_buffer = 1
    win._incremental_visible_batch_count = 8
    for i in range(1800):
        if i in (0, 900, 1799):
            card = MessageCard(role="assistant", parent=container)
            card._message_index = i
            card.setFixedHeight(110)
            layout.addWidget(card)
        else:
            assert win._install_batch_placeholder(i, 110, i)
    area.show()
    qapp.processEvents()
    bar = area.verticalScrollBar()
    first = layout.itemAt(0)
    assert bar is not None and first is not None
    first_card = first.widget()
    assert first_card is not None
    for change in ("steady", "resize", "grow", "growth-and-idle"):
        wall = []
        scans = []
        for i in range(45):
            bar.setValue(int(bar.maximum() * (0.25 + 0.5 * (i % 7) / 7)))
            qapp.processEvents()
            start = perf_counter()
            if change == "resize":
                area.resize(690 + 5 * (i % 2), 650)
            elif change in ("grow", "growth-and-idle"):
                first_card.setFixedHeight(90 + 15 * (i % 2))
            qapp.processEvents()
            before = perf_counter()
            for _ in range(6 if change == "growth-and-idle" else 1):
                scan = win._scan_chat_layout_once()
                assert scan is not None and scan["rng"] and scan["ph_in_view"]
            end = perf_counter()
            if i >= 5:
                scans.append((end - before) * 1000)
                wall.append((end - start) * 1000)
        print(f"mixed {change} scan {median(scans):.3f} ms total {median(wall):.3f} ms p95 {sorted(wall)[37]:.3f} ms")
