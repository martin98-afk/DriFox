"""逐键输入和长草稿的同步工作量，按实际扫描次数检查。"""

from PyQt5.QtCore import QSignalBlocker, Qt
from PyQt5.QtGui import QTextCursor

from plugins.qt_frontend.widgets import bottom_input_area as composer


def test_plain_keys_keep_drafts_and_only_update_send_on_change(qtbot, monkeypatch):
    edit = composer.SendableTextEdit()
    qtbot.addWidget(edit)
    drafts, changes = [], []
    edit.draftTextChanged.connect(drafts.append)
    monkeypatch.setattr(edit.send_btn, "set_send_enabled", changes.append)
    qtbot.keyClicks(edit, "abc")
    assert drafts == ["a", "ab", "abc"]
    assert changes == [True]
    edit.setPlainText("\u3000\t")
    edit.set_media_paths(["demo.png"])
    edit.insertPlainText(" ")
    edit.set_media_paths([])
    assert changes == [True, False, True, False]


def test_tail_edits_reuse_checked_references_until_closing_bracket(qtbot, monkeypatch):
    edit = composer.SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insert_file_mention("资料.md")
    edit.insertPlainText("记录🦊\n" * 2500 + "[[草稿")
    edit.moveCursor(QTextCursor.End)
    before = edit.toPlainText()
    doc = edit.document()
    scans, reads, removed = [], [], []
    edit.attachmentsRemoved.connect(removed.append)
    names, raw = composer.placeholder_names, doc.toRawText
    monkeypatch.setattr(composer, "placeholder_names", lambda text: scans.append(len(text)) or names(text))
    monkeypatch.setattr(doc, "toRawText", lambda: reads.append(True) or raw())
    edit.insertPlainText("🦊")
    qtbot.keyClick(edit, Qt.Key_Backspace)
    assert edit.toPlainText() == before and not reads and not scans
    edit.insertPlainText("]]")
    assert edit._last_placeholder_names == ["资料.md", "草稿"] and len(scans) == 1
    qtbot.keyClick(edit, Qt.Key_Backspace)
    assert removed == [["草稿"]] and len(scans) == 2 and not reads
    edit.undo()
    assert edit._last_placeholder_names == ["资料.md", "草稿"]
    edit.redo()
    assert removed == [["草稿"], ["草稿"]]


def test_muted_change_is_checked_before_next_edit(qtbot):
    edit = composer.SendableTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("记录\n" * 3000 + "[[文档]]")
    edit.moveCursor(QTextCursor.End)
    removed = []
    edit.attachmentsRemoved.connect(removed.append)
    with QSignalBlocker(edit):
        edit.textCursor().deletePreviousChar()
    qtbot.keyClick(edit, Qt.Key_X)
    assert removed == [["文档"]]


def test_block_end_mention_keeps_utf16_position_and_mid_block_query(qtbot):
    edit = composer.SendableTextEdit()
    qtbot.addWidget(edit)
    queries = []
    edit.atTriggered.connect(queries.append)
    edit.insertPlainText("上一行\n🦊\xa0@图")
    qtbot.keyClick(edit, Qt.Key_X)
    assert queries[-1] == "图x" and edit._at_trigger_pos == 7
    edit.moveCursor(QTextCursor.Left)
    qtbot.keyClick(edit, Qt.Key_A)
    assert queries[-1] == "图a" and edit._at_trigger_pos == 7


def test_typing_probe_keeps_first_heartbeat_after_reset(qapp, monkeypatch):
    from types import SimpleNamespace

    from benchmarks import bench_typing

    ticks = iter((0.0, 1.0, 1.100, 1.108, 1.116))
    monkeypatch.setattr(bench_typing, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))
    monitor = bench_typing.JankMonitor()
    monitor.reset()
    for _ in range(3):
        monitor._tick()
    result = monitor.result()
    assert result["hb_max_ms"] == 100.0
    assert result["long_tasks"] == 1
