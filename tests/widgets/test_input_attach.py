"""插件向草稿添加附件，复用真实输入框的编辑及撤销链。"""

import pytest
from PyQt5.QtGui import QImage, QTextCursor

from plugins.qt_frontend.capabilities.ui_core import _input_attach
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin


class _Draft(AttachmentInputMixin):
    def __init__(self, editor):
        self.input_area = editor
        self._attachments = []
        self._current_session_id = "original"
        self.saved = []
        editor._media_restored = self._on_media_restored
        editor.files_dropped.connect(self._on_files_dropped)

    def _sync_input_draft_attachments(self):
        self.saved.append(self._attachments.copy())

    def _rebuild_attachment_chips(self):
        pass


@pytest.fixture
def draft(qtbot):
    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    editor.setPlainText("已有草稿")
    return _Draft(editor)


def test_attach_image_keeps_text_and_uses_native_undo(draft, tmp_path):
    editor = draft.input_area
    cursor = editor.textCursor()
    cursor.select(QTextCursor.Document)
    editor.setTextCursor(cursor)
    path = str(tmp_path / "reference.png")
    image = QImage(2, 2, QImage.Format_RGB32)
    image.fill(0)
    assert image.save(path)

    attach = _input_attach(draft)
    assert attach([path, path], expected_session_id="original") == [path]
    assert attach([path]) == []
    assert editor.toPlainText() == "已有草稿"
    assert draft.saved == [[path]]
    editor.undo()
    assert draft._attachments == []
    editor.redo()
    assert draft._attachments == [path]
    assert editor.toPlainText() == "已有草稿"


def test_reject_stale_read_only_and_invalid_files_without_partial_write(draft, tmp_path):
    path = tmp_path / "valid.txt"
    path.write_text("example")
    attach = _input_attach(draft)
    with pytest.raises(RuntimeError, match="会话已切换"):
        attach([str(path)], expected_session_id="")
    with pytest.raises(ValueError, match="本地文件"):
        attach([str(path), "https://example.test/remote.png"])
    draft.input_area.setReadOnly(True)
    with pytest.raises(RuntimeError, match="不可编辑"):
        attach([str(path)])
    assert draft.saved == []
    assert draft.input_area.toPlainText() == "已有草稿"


def test_generic_file_does_not_replace_selected_draft(draft, tmp_path):
    editor = draft.input_area
    cursor = editor.textCursor()
    cursor.select(QTextCursor.Document)
    editor.setTextCursor(cursor)
    path = tmp_path / "notes.txt"
    path.touch()
    assert _input_attach(draft)([str(path)]) == [str(path)]
    assert editor.toPlainText().startswith("已有草稿")
    assert editor.inline_file_paths() == [str(path)]
    assert draft.saved == [[str(path)]]


def test_external_batch_saves_once_after_the_same_name_mentions_are_in_place(draft, tmp_path):
    editor = draft.input_area
    files = [tmp_path / directory / "记录.txt" for directory in ("一", "二", "三")]
    for path in files:
        path.parent.mkdir()
        path.touch()
    first, second, third = map(str, files)
    editor.moveCursor(QTextCursor.End)
    attach = _input_attach(draft)
    assert attach([first]) == [first]
    editor.moveCursor(QTextCursor.Start)
    draft.saved.clear()

    def save():
        draft.saved.append(editor.inline_file_paths())

    draft._sync_input_draft_attachments = save
    assert attach([second, third, second, first]) == [second, third]
    assert draft.saved == [[second, third, first]]
    assert attach([third, second]) == []
    assert len(draft.saved) == 1
