"""按 ↑ 恢复真实草稿，分开观察按键至可编辑首帧和排版落定。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
from plugins.qt_frontend.widgets.flow_layout import FlowLayout
from tests.ui.test_attachment_feedback import _color_cards

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("header", ["dev@example.org", "[[demo.md]] @助手"])
def test_long_input_restore(qtbot, qapp, monkeypatch, header):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    monkeypatch.setattr(edit, "_collect_assistant_name_colors", lambda: {"助手": "#3388ff"})
    edit.resize(640, 50)
    edit.show()
    qapp.processEvents()
    row = "中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz" * 2 + "\n"
    samples = []
    for i in range(4):
        text = f"{i} {header}\n" + row * 5000 + "分析"
        edit.clear()
        edit.load_history([dict(text=text, attachments=["demo.md"] if "[[" in header else [])])
        qapp.processEvents()
        start = perf_counter_ns()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        frame = edit.viewport().grab()
        first = perf_counter_ns()
        doc = edit.document()
        assert not frame.isNull() and edit.toPlainText() == text
        assert edit.textCursor().atEnd() and edit.cursorRect().intersects(edit.viewport().rect())
        assert doc.toRawText().count("\ufffc") == (2 if "[[" in header else 0)
        qtbot.waitUntil(lambda: doc.begin().isVisible(), timeout=5000)
        samples.append(((first - start) / 1e6, (perf_counter_ns() - start) / 1e6))
    print(header, "首帧与全部排版 ms", [round(median(v), 2) for v in zip(*samples[1:])])


def test_repeated_history_images(qtbot, qapp, tmp_path):
    class Tray(AttachmentInputMixin):
        _MAX_VISIBLE_CHIPS = 6

        def _preview_input_image(self, path):
            pass

    tray = Tray()
    edit = tray.input_area = SendableTextEdit()
    qtbot.addWidget(edit)
    tray._attachments = []
    host = tray._attach_container = QWidget()
    qtbot.addWidget(host)
    host.resize(640, 140)
    tray._attach_layout = FlowLayout(host)
    paths, _ = _color_cards(tmp_path, 6)
    edit.historyAttachmentsRestored.connect(tray._on_history_attachments_restored)
    edit.load_history([dict(text=f"提问 {i}", attachments=paths) for i in range(18)])
    elapsed = []
    for i in range(18):
        start = perf_counter_ns()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        qapp.processEvents()
        assert not host.grab().isNull()
        elapsed.append((perf_counter_ns() - start) / 1e6)
        assert edit.toPlainText() == f"提问 {i}" and tray._rendered_chips()[0] == paths
    print(f"回看相同六张图片含抓图，中位 {median(elapsed[3:]):.3f} ms，最大 {max(elapsed[3:]):.3f} ms")
