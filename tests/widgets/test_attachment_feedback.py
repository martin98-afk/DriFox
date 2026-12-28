"""输入栏真实编辑与后台缩略图，覆盖重做、切换和失效回调。"""

from threading import Event, get_ident

import pytest
from PyQt5.QtCore import QMimeData, Qt, QUrl
from PyQt5.QtGui import QImage, QTextCursor

from plugins.qt_frontend.widgets import attachment_preview
from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip, SendableTextEdit
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
from plugins.qt_frontend.widgets.simple_hover_tooltip import get_hover_filter


class _Attachments(AttachmentInputMixin):
    def __init__(self, edit):
        self._attachments = []
        self.saved = []
        self.rendered = []
        edit.files_dropped.connect(self._on_files_dropped)
        edit.attachmentsRemoved.connect(self._on_attachments_removed_from_text)

    def _sync_input_draft_attachments(self):
        self.saved.append(self._attachments.copy())

    def _rebuild_attachment_chips(self):
        self.rendered.append(self._attachments.copy())


def test_one_paste_one_draft_and_undo_step(qtbot, tmp_path):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    host = _Attachments(edit)
    edit.insertPlainText("请看🦊 ")
    paths = [tmp_path / directory / "表格.txt" for directory in ("一", "二")] + [tmp_path / "备注.md"]
    for path in paths:
        path.parent.mkdir(exist_ok=True)
        path.touch()
    files = [str(p) for p in paths]
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(p) for p in files])
    drafts = []
    edit.draftTextChanged.connect(drafts.append)
    edit.insertFromMimeData(mime)
    assert drafts == ["请看🦊 [[表格.txt]] [[表格.txt]] [[备注.md]] "]
    assert host.saved == host.rendered == [files]
    edit.insertPlainText("另外输入")
    edit.undo()
    assert edit.toPlainText() == drafts[0] and host._attachments == files
    edit.undo()
    assert edit.toPlainText() == "请看🦊 "
    assert host.saved == host.rendered == [files, []]
    edit.redo()
    assert host.saved == host.rendered == [files, [], files]
    assert host._build_user_text_with_attachments(edit.toPlainText()) == "请看🦊 " + " ".join(files)
    host._on_files_dropped(files + files)
    assert len(host.saved) == len(host.rendered) == 3
    edit.undo()
    edit.insertPlainText("[[备注.md]]")
    edit.undo()
    edit.redo()
    assert host._attachments == []


@pytest.mark.parametrize("with_objects", [True, False])
def test_long_draft_tail_matches_full_read(qtbot, monkeypatch, with_objects):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    if with_objects:
        edit.insert_file_mention("项目.md")
        edit.insert_assistant_mention("狐狸")
    edit.insertPlainText("测试🦊\n" * 2500)
    edit.moveCursor(QTextCursor.End)
    prefix = edit.toPlainText()
    doc = edit.document()
    raw = doc.toRawText
    calls = []

    def track():
        calls.append(True)
        return raw()

    monkeypatch.setattr(doc, "toRawText", track)
    for extra in ("汉", "🦊", "\n", "\u00a0", "\u2028", "尾"):
        calls.clear()
        edit.insertPlainText(extra)
        cached = edit.toPlainText()
        assert not calls
        edit._plain_snapshot = None
        assert edit.toPlainText() == cached
    assert cached.startswith(prefix)
    edit.moveCursor(QTextCursor.Start)
    edit.insertPlainText("前")
    assert edit.toPlainText() == "前" + cached
    edit.undo()
    assert edit.toPlainText() == cached
    edit.redo()
    assert edit.toPlainText() == "前" + cached


def _image(color):
    image = QImage(512, 96, QImage.Format_RGB32)
    image.fill(color)
    return image


def test_preview_does_not_block_reflow_or_load_twice(qtbot, tmp_path, monkeypatch):
    path = str(tmp_path / "照片.png")
    assert _image(Qt.red).save(path)
    threads = []
    started = Event()
    release = Event()
    read = attachment_preview.load_preview_image

    def decode(file):
        threads.append(get_ident())
        started.set()
        release.wait(3)
        return read(file)

    monkeypatch.setattr(attachment_preview, "load_preview_image", decode)
    chip = AttachmentChip(path)
    qtbot.addWidget(chip)
    preview = chip._preview
    try:
        chip.show()
        qtbot.waitUntil(started.is_set)
        assert preview.pixmap() is None
        size = chip.sizeHint()
        bounds = preview.geometry()
        assert not chip.grab().isNull()
        assert threads[0] != get_ident()
    finally:
        release.set()
    qtbot.waitUntil(lambda: preview.pixmap() is not None and preview._opacity == 1)
    assert chip.sizeHint() == size and preview.geometry() == bounds
    assert not chip.toolTip() and not chip._close_btn.toolTip()
    assert get_hover_filter(chip) is None
    for _ in range(3):
        preview.refresh()
    assert len(threads) == 1
    assert preview.pixmap().width() == 220
    assert preview.grab().toImage().pixelColor(bounds.width() // 2, bounds.height() // 2).red() > 200


def test_preview_missing_saved_and_hidden_mid_read(qtbot, tmp_path, monkeypatch):
    path = str(tmp_path / "待保存.png")
    chip = AttachmentChip(path)
    qtbot.addWidget(chip)
    chip.show()
    preview = chip._preview
    assert chip._missing and preview._job is None
    started, release = Event(), Event()
    images = [_image(Qt.red), _image(Qt.green)]

    def decode(_):
        image = images.pop(0)
        started.set()
        release.wait(3)
        return image

    monkeypatch.setattr(attachment_preview, "load_preview_image", decode)
    assert images[0].save(path)
    try:
        chip.refresh_thumbnail()
        assert not chip._missing and not chip.toolTip()
        qtbot.waitUntil(started.is_set)
        old = preview._job
        chip.hide()
        assert old.cancelled
        chip.show()
        assert preview._job is not old
        # 模拟已经排进主线程、取消时无法撤回的回调。
        preview._received(old, _image(Qt.red))
        assert preview.pixmap() is None
    finally:
        release.set()
    qtbot.waitUntil(lambda: preview.pixmap() is not None)
    assert preview.pixmap().toImage().pixelColor(0, 0).green() == 255
    chip.hide()
    assert preview._opacity == 1
