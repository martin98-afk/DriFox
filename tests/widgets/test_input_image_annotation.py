from pathlib import Path

import pytest
from PyQt5.QtCore import QMimeData, QPointF, Qt, QUrl
from PyQt5.QtGui import QColor, QImage, QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip, SendableTextEdit
from plugins.qt_frontend.widgets.image_lightbox import ImageLightbox


class _DraftHost(QWidget):
    _input_preview_loaded = OpenAIChatToolWindow._input_preview_loaded
    _preview_input_image = OpenAIChatToolWindow._preview_input_image


def test_double_click_image_and_keep_normal_text_selection(qapp, tmp_path):
    path = str(tmp_path / "截图.png")
    edit = SendableTextEdit()
    edit.resize(480, 120)
    edit.insertPlainText("before ")
    edit.insert_file_mention(path)
    edit.show()
    qapp.processEvents()
    requests = []
    edit.imagePreviewRequested.connect(requests.append)
    assert edit.toPlainText() == "before "
    assert edit.document().find("\ufffc").isNull()
    QTest.mouseDClick(edit.viewport(), Qt.LeftButton, pos=edit.cursorRect(QTextCursor(edit.document())).center())
    assert edit.textCursor().selectedText() == "before"
    assert not requests
    chip = AttachmentChip(path)
    chip.imagePreviewRequested.connect(requests.append)
    QTest.mouseClick(chip, Qt.LeftButton)
    assert requests == [path]
    QTest.mouseDClick(chip, Qt.LeftButton)
    assert requests == [path]  # 单击已打开预览，双击不再重复触发
    edit.close()


@pytest.mark.parametrize("apply", [True, False])
def test_apply_or_cancel_annotation_in_draft(qapp, qtbot, monkeypatch, tmp_path, apply):
    source = tmp_path / "截图.png"
    image = QImage(1600, 900, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    assert image.save(str(source))
    original = source.read_bytes()
    other = tmp_path / "另一个" / source.name
    other.parent.mkdir()
    assert image.save(str(other))
    paths = [QUrl.fromLocalFile(str(p)).toLocalFile() for p in (other, source)]
    host = _DraftHost()
    host.resize(640, 480)
    host._attachments = paths.copy()
    host.input_area = SendableTextEdit(host)
    host._rebuild_attachment_chips = lambda: None
    host._input_draft_key = lambda session=None: "draft"
    host._sync_input_draft_attachments = lambda: OpenAIChatToolWindow._sync_input_draft_attachments(host)
    host.input_area.imageReferenceReplaced.connect(
        lambda old, new: OpenAIChatToolWindow._replace_image_attachment(host, old, new)
    )
    host.input_area.attachmentsRemoved.connect(lambda names: pytest.fail(f"误删附件 {names}"))
    host.input_area.insertPlainText("看这两张 ")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
    host.input_area.insertFromMimeData(mime)
    host.input_area.insertPlainText(" 标出这里")
    before = host.input_area.toPlainText()
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)

    opened = []

    def interact(dialog):
        opened.append(True)
        dialog.show()
        qapp.processEvents()
        assert dialog.owner is host and dialog.geometry().size() == host.size()
        assert dialog.windowFlags() & Qt.FramelessWindowHint
        editor = dialog.annotations
        assert not editor.tool and editor.toggle.isVisible()
        dialog.zoom(dialog.scale * 1.2, QPointF(dialog.rect().center()))
        start = (dialog.origin + QPointF(400, 300) * dialog.scale).toPoint()
        end = (dialog.origin + QPointF(800, 500) * dialog.scale).toPoint()
        editor.toggle.click()
        for tool in ("arrow", "rect", "pen"):
            editor.select_tool(tool)
            QTest.mousePress(dialog, Qt.LeftButton, pos=start)
            QTest.mouseRelease(dialog, Qt.LeftButton, pos=end)
        editor.select_tool("text")
        QTest.mouseClick(dialog, Qt.LeftButton, pos=start)
        assert editor.entry.isVisible()
        editor.entry.setText("中文注释")
        QTest.keyClick(editor.entry, Qt.Key_Return)
        assert len(editor.marks) == 4
        assert not editor.marks[-1].path.isEmpty()
        editor.undo()
        assert len(editor.marks) == 3
        if apply:
            with qtbot.waitSignal(dialog.accepted, timeout=5000):
                editor.apply_button.click()
        else:
            QTest.keyClick(dialog, Qt.Key_Escape)
        return dialog.result()

    monkeypatch.setattr(ImageLightbox, "exec_", interact)
    host.show()
    host._preview_input_image(paths[1])
    qtbot.waitUntil(lambda: bool(opened))
    assert source.read_bytes() == original
    if apply:
        first, edited = host._attachments
        assert host._input_draft_attachments["draft"] == [first, edited]
        assert first == paths[0]
        annotated = QImage(edited)
        assert annotated.size() == image.size()
        assert annotated.pixelColor(600, 400) == QColor("#ff453a")
        assert annotated.pixelColor(40, 40).alpha() == 0
        text = host.input_area.toPlainText()
        assert text == before == "看这两张  标出这里"
        sent = OpenAIChatToolWindow._build_user_text_with_attachments(host, text)
        assert edited in sent and first in sent and paths[1] not in sent
        host.input_area.undo()
        assert host._attachments == paths
        assert host._input_draft_attachments["draft"] == paths
        assert host.input_area.toPlainText() == before
        host.input_area.redo()
        assert host._input_draft_attachments["draft"] == [first, edited]
        assert host._attachments == [first, edited]
        assert host.input_area.toPlainText() == text
    else:
        assert host._attachments == paths
        assert host.input_area.toPlainText() == before
        assert not (tmp_path / "screenshots").exists()
    host.close()


def test_preview_does_not_open_in_other_draft(qtbot, monkeypatch, tmp_path):
    from threading import Event

    from plugins.qt_frontend.widgets import image_gallery

    host = _DraftHost()
    qtbot.addWidget(host)
    path = str(tmp_path / "photo.png")
    host._attachments = [path]
    host.input_area = SendableTextEdit(host)
    host._input_draft_key = lambda: "first"
    host.show()
    opened = []
    waiting, resume = Event(), Event()

    def delayed(path, data):
        waiting.set()
        resume.wait(2)
        return QImage(40, 30, QImage.Format_RGB32)

    monkeypatch.setattr(image_gallery, "read_preview_image", delayed)
    monkeypatch.setattr(ImageLightbox, "exec_", lambda dialog: opened.append(dialog))
    try:
        OpenAIChatToolWindow._preview_input_image(host, path)
        qtbot.waitUntil(waiting.is_set, timeout=1000)
        host._input_draft_key = lambda: "second"
    finally:
        resume.set()
    qtbot.waitUntil(lambda: host._input_preview_job is None)
    assert not opened


def test_fast_attachment_clicks_only_open_latest(qtbot, monkeypatch, tmp_path):
    host = _DraftHost()
    qtbot.addWidget(host)
    host.input_area = SendableTextEdit(host)
    host._input_draft_key = lambda: "draft"
    host.show()
    host._attachments = []
    for width in (50, 90, 130):
        path = str(tmp_path / f"{width}.png")
        image = QImage(width, 50, QImage.Format_RGB32)
        image.fill(Qt.blue)
        assert image.save(path)
        host._attachments.append(path)

    shown = []
    monkeypatch.setattr(ImageLightbox, "exec_", lambda dialog: shown.append(dialog.image.width()))
    for path in host._attachments:
        host._preview_input_image(path)
    qtbot.waitUntil(lambda: bool(shown))
    assert shown == [130]


def test_preview_gallery_switches_between_input_attachments(qapp, qtbot, monkeypatch, tmp_path):
    image = QImage(1600, 900, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    paths = []
    for name in ("一.png", "二.png"):
        path = str(tmp_path / name)
        assert image.save(path)
        paths.append(path)
    host = _DraftHost()
    qtbot.addWidget(host)
    host.resize(640, 480)
    host._attachments = paths.copy()
    host.input_area = SendableTextEdit(host)
    host._rebuild_attachment_chips = lambda: None
    host._input_draft_key = lambda session=None: "draft"
    host._sync_input_draft_attachments = lambda: OpenAIChatToolWindow._sync_input_draft_attachments(host)
    host.input_area.imageReferenceReplaced.connect(
        lambda old, new: OpenAIChatToolWindow._replace_image_attachment(host, old, new)
    )
    host.input_area.attachmentsRemoved.connect(lambda names: None)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
    host.input_area.insertFromMimeData(mime)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)

    opened = []

    def interact(dialog):
        opened.append(True)
        dialog.show()
        qapp.processEvents()
        assert [item.path for item in dialog.gallery] == paths
        assert dialog.index == 0
        assert dialog._nav_prev is not None and dialog._nav_next is not None
        QTest.keyClick(dialog, Qt.Key_Right)
        qtbot.waitUntil(lambda: dialog.index == 1, timeout=2000)
        editor = dialog.annotations
        editor.toggle.click()
        editor.select_tool("rect")
        start = (dialog.origin + QPointF(300, 200) * dialog.scale).toPoint()
        end = (dialog.origin + QPointF(700, 500) * dialog.scale).toPoint()
        QTest.mousePress(dialog, Qt.LeftButton, pos=start)
        QTest.mouseRelease(dialog, Qt.LeftButton, pos=end)
        assert len(editor.marks) == 1
        with qtbot.waitSignal(dialog.accepted, timeout=5000):
            editor.apply_button.click()
        return dialog.result()

    monkeypatch.setattr(ImageLightbox, "exec_", interact)
    host.show()
    host._preview_input_image(paths[0])
    qtbot.waitUntil(lambda: bool(opened))
    qtbot.waitUntil(lambda: host._input_preview_job is None)
    first, edited = host._attachments
    assert first == paths[0]
    assert edited != paths[1]
    annotated = QImage(edited)
    assert any(annotated.pixelColor(x, 350) == QColor("#ff453a") for x in range(290, 315))
    host.close()
