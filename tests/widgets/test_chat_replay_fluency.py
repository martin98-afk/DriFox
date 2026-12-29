"""回放历史和输入草稿时的主线程工作量与编辑语义。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QSignalBlocker
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets import bottom_input_area as composer
from plugins.qt_frontend.widgets import draft_layout
from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer


def test_replay_does_not_probe_or_overwrite_project(qtbot):
    metadata = {"project": "之前", "worktree_path": "/old", "workdir": "/old/sub"}
    session = SimpleNamespace(session_id="session", originating_project="", metadata=metadata.copy())
    body = QWidget()
    qtbot.addWidget(body)
    host = Mock(
        chat_container=body,
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        _current_project="当前",
        _get_current_worktree_path=Mock(return_value="/new"),
        _get_current_workdir=Mock(return_value="/new/sub"),
        _get_current_user_round_index=lambda: 2,
        _add_chat_widget=Mock(),
        _delete_message=Mock(),
        _undo_from_message=Mock(),
        _on_code_action=Mock(),
        _update_node_preview=Mock(),
    )
    append = OpenAIChatToolWindow._append_user_message
    for i in (0, 1, 0):
        card = append(host, "历史问题", user_round_index=i, scroll=False, update_preview=False)
        assert card._round_index == i
    host._get_current_worktree_path.assert_not_called()
    host._get_current_workdir.assert_not_called()
    assert session.metadata == metadata and not session.originating_project
    append(host, "新问题", scroll=False)
    host._get_current_worktree_path.assert_called_once_with()
    host._get_current_workdir.assert_called_once_with()
    assert session.metadata == {"project": "当前", "worktree_path": "/new", "workdir": "/new/sub"}


@pytest.mark.parametrize("index", [None, 0])
def test_user_bubble_measures_at_viewport_width(qtbot, qapp, monkeypatch, index):
    area = QScrollArea()
    qtbot.addWidget(area)
    body = QWidget()
    layout = QVBoxLayout(body)
    area.setWidgetResizable(True)
    area.setWidget(body)
    area.resize(800, 640)
    area.show()
    qapp.processEvents()
    host = Mock(chat_scroll_area=area, chat_container=body)
    host.session_manager.get_current_session.return_value = None
    host._get_current_user_round_index.return_value = 0

    def sync(card):
        OpenAIChatToolWindow._sync_single_card_width(host, card)

    def add(card, insert_index=None):
        layout.addWidget(card)
        card.show()
        sync(card)

    host._sync_single_card_width = sync
    host._add_chat_widget = add
    widths = []
    measure = PlainTextViewer._measure_document

    def track(viewer):
        widths.append(viewer._width_cap)
        return measure(viewer)

    monkeypatch.setattr(PlainTextViewer, "_measure_document", track)
    text = "这是一段需要自动换行的长提问 🦊 0123456789 " * 120
    card = OpenAIChatToolWindow._append_user_message(host, text, user_round_index=index, scroll=False)
    viewer = card.viewer
    assert isinstance(viewer, PlainTextViewer)
    assert widths == [viewer._width_cap] and 0 < widths[0] < area.width()
    qapp.processEvents()
    edit = viewer.text_edit
    assert edit is not None and edit.toPlainText() == text
    doc, viewport, bar = edit.document(), edit.viewport(), edit.verticalScrollBar()
    assert doc is not None and viewport is not None and doc.textWidth() == viewport.width()
    assert bar is not None and bar.value() == 0 < bar.maximum()
    # 显示后字体和宽度已经落定，延时检查不应再排版一次。
    viewer._do_resize_update()
    assert widths == [viewer._width_cap]


@pytest.fixture
def editor(qtbot, qapp):
    edit = composer.SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 60)
    edit.show()
    qapp.processEvents()
    return edit


def test_large_draft_skips_highlighting_and_document_copy(editor, monkeypatch):
    doc = editor.document()
    editor.setPlainText("先前的 [[附件.md]]")
    assert doc.firstBlock().layout().formats()
    reads = Mock(wraps=doc.toRawText)
    monkeypatch.setattr(doc, "toRawText", reads)
    blocks = []
    monkeypatch.setattr(composer.PlaceholderHighlighter, "highlightBlock", lambda self, text: blocks.append(text))
    text = "🦊 中文日志 0123456789 abcdefghijklmnopqrstuvwxyz\n" * 2500 + "问题"
    drafts = []
    editor.draftTextChanged.connect(drafts.append)
    editor.restore_draft_text(text)
    editor.moveCursor(QTextCursor.End)
    editor.insertPlainText("！")
    editor.undo()
    assert editor.toPlainText() == doc.toPlainText() == text
    assert drafts == [text, text + "！", text]
    assert not blocks
    reads.assert_not_called()


def test_highlight_survives_split_marker_undo_and_replacement(editor, qapp):
    doc = editor.document()
    drafts = []
    editor.draftTextChanged.connect(drafts.append)
    editor.setPlainText("🦊 [x[文件]]")
    cursor = editor.textCursor()
    cursor.setPosition(4)
    cursor.deleteChar()
    qapp.processEvents()
    assert drafts == ["🦊 [x[文件]]", "🦊 [[文件]]"]
    assert [(r.start, r.length) for r in doc.firstBlock().layout().formats()] == [(3, 6)]
    editor.undo()
    assert not doc.firstBlock().layout().formats()
    editor.redo()
    assert doc.firstBlock().layout().formats()
    editor.clear()
    drafts.clear()
    editor.insertPlainText("[")
    editor.insertPlainText("[abc]]")
    editor.undo()
    editor.redo()
    # Qt 可以把相邻输入合成一次撤销。无论如何，高亮变化不能多发草稿。
    assert drafts[:2] == ["[", "[[abc]]"] and len(drafts) == 4
    assert drafts[2] in ("", "[") and drafts[3] == "[[abc]]"
    with QSignalBlocker(editor):
        editor.setPlainText("普通文本")
        editor.setPlainText("[[新的]]")
    assert doc.firstBlock().layout().formats() and not doc.isModified()


def test_layout_reduces_batch_after_slow_step(editor, monkeypatch):
    text = "日志记录 0123456789 abcdefghijklmnop\n" * 3000
    editor.restore_draft_text(text)
    editor.moveCursor(QTextCursor.End)
    layout = editor._draft_layout
    layout.stop()
    times = iter((1.0, 1.012, 2.0, 2.001, 3.0, 3.004))
    monkeypatch.setattr(draft_layout, "perf_counter", lambda: next(times))
    count = []
    for _ in range(3):
        before = layout.tail_row
        layout._step()
        count.append(before - layout.tail_row)
    assert 0 < count[1] < count[0] and count[2] > count[1]
    assert editor.textCursor().atEnd() and editor.toPlainText() == text
    editor.clear()
    assert not layout.isActive() and editor.document().begin().isVisible()
