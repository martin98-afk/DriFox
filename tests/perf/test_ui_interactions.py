"""Qt 离屏交互耗时。只计同步处理，事件泵与延迟删除放在每次计时之后。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QWidget

from app.widgets.bottom_input_area import SendableTextEdit
from tests.widgets.test_workbench_tab_drag import _make_panel

pytestmark = pytest.mark.perf


def _sample(name, action, qapp, rounds=40):
    samples = []
    for _ in range(rounds + 5):
        start = perf_counter_ns()
        action()
        samples.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    times = sorted(samples[5:])
    print(f"{name}  P50 {median(times):.3f} ms  P95 {times[round(0.95 * (rounds - 1))]:.3f} ms")


@pytest.mark.parametrize("kind", ["command", "file"])
def test_long_draft_edit(qapp, qtbot, kind):
    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    editor.resize(640, 50)
    editor.show()
    if kind == "command":
        editor.setPlainText("/cmd 参数\n" + "正文🚀\n" * 5000)
    else:
        editor.insert_file_mention("img.png")
        editor.insertPlainText("内容 abcdefghijklmnopqrstuv line\n" * 5000)
    editor.moveCursor(QTextCursor.End)
    qapp.processEvents()
    before = editor.toPlainText()
    _sample(kind, lambda: editor.insertPlainText("好"), qapp)
    assert editor.toPlainText() == before + "好" * 45


def test_workbench_tab_changes(qapp, qtbot):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(800, 500)
    panel.setGeometry(0, 0, 750, 400)
    host.show()
    for i in range(37):
        panel.open_card_tab(str(i), str(i), QWidget())
    qapp.processEvents()
    original = panel._tab_buttons[0]

    def reorder():
        panel._reorder_tab("a", 39 if panel._tab_ids[0] == "a" else 0)

    def toggle():
        page = QWidget()
        panel.open_card_tab("extra", "新页签", page)
        panel.close_card_tab("extra")
        page.deleteLater()

    _sample("40 页签排序", reorder, qapp, rounds=30)
    _sample("新增并关闭一页", toggle, qapp, rounds=30)
    assert len(panel._tab_buttons) == 40
    assert panel._tab_buttons[-1] is original
