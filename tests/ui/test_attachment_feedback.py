"""实际聊天窗口内，后台预览不得阻塞输入、改变附件行布局或打乱发送顺序。"""

from pathlib import Path
from threading import Event

import pytest
from PyQt5.QtCore import QMimeData, QUrl
from PyQt5.QtGui import QImage


@pytest.mark.ui
def test_bulk_paste_while_previews_pending(ui_app, qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.widgets import attachment_preview
    from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=15000)
    _reset_to_empty_session(window)
    window._clear_attachments()
    edit = window.input_area
    edit.clear()
    edit.insertPlainText("查看 ")
    image = QImage(512, 96, QImage.Format_RGB32)
    image.fill(0xFF1E77AD)
    paths = [str(tmp_path / f"测试图{i}.png") for i in range(14)]
    for path in paths:
        assert image.save(path)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(path) for path in paths])

    started, release = Event(), Event()
    read = attachment_preview.load_preview_image

    def decode(path):
        started.set()
        release.wait(5)
        return read(path)

    monkeypatch.setattr(attachment_preview, "load_preview_image", decode)

    def geometry():
        return [(chip.filepath, chip.geometry()) for chip in chips], edit.geometry()

    try:
        edit.insertFromMimeData(mime)
        qtbot.waitUntil(started.is_set, timeout=3000)
        edit.insertPlainText("尾注")
        assert edit.toPlainText().endswith("尾注")
        assert window._attachments == paths
        edit.undo()
        edit.undo()
        assert edit.toPlainText() == "查看 " and window._attachments == []
        edit.redo()
        assert window._attachments == paths
        assert edit.toPlainText() == "查看 "
        assert window._prepare_attachments(edit.toPlainText().strip(), paths, True) == ("查看", paths)
        window._next_attachment_page()
        qtbot.wait(80)
        chips = window._attach_container.findChildren(AttachmentChip)
        assert [chip.filepath for chip in chips] == paths[window._MAX_VISIBLE_CHIPS:2 * window._MAX_VISIBLE_CHIPS]
        assert all(chip._preview.pixmap() is None for chip in chips)
        before = geometry()
        release.set()
        qtbot.waitUntil(lambda: all(chip._preview.pixmap() and chip._preview._opacity == 1 for chip in chips))
        assert geometry() == before
        assert window._attachments == paths
    finally:
        release.set()
        window._clear_input_area()
        window._clear_attachments()


@pytest.mark.ui
def test_choose_files_preserves_draft_and_undo(ui_app, qtbot, tmp_path, monkeypatch, ui_capture):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QFileDialog

    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=15000)
    edit = window.input_area
    window._clear_attachments()
    edit.setPlainText("请比较")
    edit.selectAll()
    paths = [str(tmp_path / name) for name in ("第一份.txt", "第二份.txt")]
    for path in paths:
        Path(path).touch()
    selections = iter([[], paths, paths])
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: (next(selections), ""))
    try:
        button = window.attachment_btn
        assert button.isVisible() and button.accessibleName() == "添加附件"
        qtbot.mouseClick(button, Qt.LeftButton)
        assert not window._attachments and edit.textCursor().selectedText() == "请比较"
        qtbot.mouseClick(button, Qt.LeftButton)
        assert window._attachments == paths
        assert edit.window().focusWidget() is edit
        draft = edit.toPlainText()
        assert window._build_user_text_with_attachments(draft) == "请比较 " + " ".join(paths)
        window._build_plugin_input_buttons()
        qtbot.mouseClick(button, Qt.LeftButton)
        assert window._attachments == paths and edit.toPlainText() == draft
        from PyQt5.QtCore import QPoint
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        opened = []
        monkeypatch.setattr(UIPluginRegistry.get_instance(), "try_open_local_file",
                            lambda target, meta: opened.append(target) or True)
        last = edit.document().find(chr(65532), edit.document().find(chr(65532)))
        rect = edit.cursorRect(last)
        qtbot.mouseClick(edit.viewport(), Qt.LeftButton, pos=QPoint(rect.x() - 4, rect.center().y()))
        assert opened == paths[1:] and edit.toPlainText() == draft and window._attachments == paths
        ui_capture(ui_app["tm"], "choose-attachments")
        edit.undo()
        assert edit.toPlainText() == "请比较" and not window._attachments
        edit.redo()
        assert window._attachments == paths and edit.toPlainText() == draft
    finally:
        window._clear_input_area()
        window._clear_attachments()
