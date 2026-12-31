"""离屏测量长草稿中段的打字、退格和附件同步。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("line", [5000, 9990])
def test_middle_edit(qapp, qtbot, monkeypatch, line):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 60)
    edit.show()
    row = "中文日志 0123456789\n"
    text = row * 10000
    edit.setPlainText(text)
    cursor = edit.textCursor()
    cursor.setPosition(len(row) * line)
    edit.setTextCursor(cursor)
    qapp.processEvents()
    doc = edit.document()
    raw = doc.toRawText
    calls = []

    def read():
        calls.append(True)
        return raw()

    monkeypatch.setattr(doc, "toRawText", read)
    _sample("正文打字", lambda: edit.insertPlainText("改"), qapp)
    _sample("正文退格", lambda: QTest.keyClick(edit, Qt.Key_Backspace), qapp)
    assert edit.toPlainText() == text
    print("Qt 全量读取次数", len(calls))
