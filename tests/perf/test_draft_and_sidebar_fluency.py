"""离屏测量长草稿恢复、活动会话进出和状态环绘制，计时不作为机器相关断言。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QHBoxLayout, QWidget

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.tab_panel import TabPanel, _TabProjectIcon

pytestmark = pytest.mark.perf


def _measure(label, action, qapp, rounds):
    times = []
    for i in range(rounds + 1):
        start = perf_counter()
        action(i)
        times.append(1000 * (perf_counter() - start))
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    print(f"{label} 中位 {median(times[1:]):.2f} ms  最慢 {max(times[1:]):.2f} ms")


def test_draft_restore_to_end(qapp, qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(640, 50)
    edit.show()
    drafts = []
    edit.draftTextChanged.connect(drafts.append)
    text = ("中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz" * 2 + "\n") * 5000

    def restore(i):
        edit.setPlainText(text + str(i))
        edit.moveCursor(QTextCursor.End)
        assert edit.textCursor().atEnd()

    _measure("5000 行草稿恢复并定位文末", restore, qapp, 3)
    assert drafts == [text + str(i) for i in range(4)]


def test_activity_row_churn(qapp, qtbot):
    panel = TabPanel()
    qtbot.addWidget(panel)
    panel.set_mode("list", persist=False)
    panel.resize(270, 680)
    panel.show()
    panel.begin_batch_add()
    for i in range(160):
        panel.add_tab(f"会话 {i}", session_id=str(i))
    panel.end_batch_add()
    qapp.processEvents()
    first = panel._items[0]

    def cycle(i):
        index = panel.add_tab(f"临时会话 {i}")
        panel.remove_tab(index)

    _measure("160 行侧栏追加和移除一项", cycle, qapp, 24)
    head = panel._list_layout.itemAt(0)
    assert panel._list_layout.count() == 161 and head is not None and head.widget() is first


def test_streaming_rings(qapp, qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    row = QHBoxLayout(host)
    icons = [_TabProjectIcon(host, 26) for _ in range(16)]
    for i, icon in enumerate(icons):
        icon.set_block_inset(3)
        icon.set_project(str(i), "#326690")
        row.addWidget(icon)
    host.show()

    def frame(i):
        for icon in icons:
            icon.set_status_ring("streaming", (i * 16) % 360)
        assert not host.grab().isNull()

    _measure("16 个流式状态环含抓图", frame, qapp, 60)
