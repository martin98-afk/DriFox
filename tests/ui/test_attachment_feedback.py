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
    # 附件点击按当前项目根目录检查。把合成文件放在测试窗口所属项目内。
    monkeypatch.setattr(window, "_display_project_workdir", lambda: str(tmp_path))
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


@pytest.mark.ui
def test_rapid_image_pastes_keep_separate_attachments(ui_app, qtbot, tmp_path, monkeypatch):
    from datetime import datetime
    from unittest.mock import Mock

    from plugins.qt_frontend.widgets import bottom_input_area

    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=15000)
    window._clear_input_area()
    window._clear_attachments()
    edit = window.input_area
    monkeypatch.setattr(bottom_input_area, "base_paths", Mock(get_app_data_dir=lambda: tmp_path))
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 29, 12, 34, 56)
    monkeypatch.setattr(bottom_input_area, "datetime", clock)
    # 模拟两张图都在等编码线程，磁盘上暂时看不到第一张。
    colors = [0xFF0055CC, 0xFFFF6600]
    try:
        with edit._paste_save_semaphore, edit._paste_save_semaphore:
            for color in colors:
                image = QImage(32, 32, QImage.Format_RGB32)
                image.fill(color)
                mime = QMimeData()
                mime.setImageData(image)
                edit.insertFromMimeData(mime)
            paths = window._attachments.copy()
        assert edit._wait_pending_image_saves()
        assert len(paths) == len(set(paths)) == 2
        assert [QImage(path).pixel(0, 0) for path in paths] == colors
        edit.undo()
        assert window._attachments == paths[:1]
        edit.redo()
        assert window._attachments == paths
    finally:
        window._clear_input_area()
        window._clear_attachments()


@pytest.mark.ui
def test_escape_leaves_input_history_and_restores_draft_image(ui_app, qtbot, tmp_path, monkeypatch):
    from PyQt5.QtCore import Qt

    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=15000)
    window._clear_input_area()
    window._clear_attachments()
    edit = window.input_area
    monkeypatch.setattr(edit, "_history_list", [])
    edit.load_history(["最近的提问", "之前的提问"])
    path = str(tmp_path / "未发送的图.png")
    image = QImage(32, 32, QImage.Format_RGB32)
    image.fill(0xFF0055CC)
    assert image.save(path)
    try:
        edit.insert_attachments([path])
        qtbot.keyClick(edit, Qt.Key_Up)
        qtbot.keyClick(edit, Qt.Key_Up)
        assert edit.toPlainText() == "之前的提问" and window._attachments == []
        qtbot.keyClick(edit, Qt.Key_Escape)
        assert edit.toPlainText() == "" and window._attachments == [path]
        qtbot.keyClick(edit, Qt.Key_Up)
        assert edit.toPlainText() == "最近的提问"
        qtbot.keyClicks(edit, "new")
        qtbot.keyClick(edit, Qt.Key_Escape)
        assert edit.toPlainText() == "最近的提问new"
    finally:
        window._clear_input_area()
        window._clear_attachments()


def _color_cards(tmp_path, count):
    colors = (0x367988, 0x4263A5, 0x9284B8, 0xBF7F64, 0xCB9E48, 0x618D82, 0xBD6C82, 0x685F93)
    paths = []
    for i, rgb in enumerate(colors[:count]):
        image = QImage(212, 152, QImage.Format.Format_RGB32)
        image.fill(0xFF000000 | rgb)
        path = str(tmp_path / f"色卡-{i + 1}.png")
        assert image.save(path)
        paths.append(path)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(path) for path in paths])
    return paths, mime


@pytest.mark.ui
def test_attachment_pager_keeps_input_and_focus(ui_app, qtbot, tmp_path, ui_capture):
    from PyQt5.QtCore import QPoint, Qt

    from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=15000)
    _reset_to_empty_session(chat)
    chat._clear_attachments()
    edit = chat.input_area
    edit.clear()
    edit.insertPlainText("核对所有图片")
    paths, mime = _color_cards(tmp_path, 8)
    try:
        edit.insertFromMimeData(mime)
        tray = chat._attach_container
        qtbot.waitUntil(
            lambda: (
                tray.isVisible()
                and all(
                    c._preview.pixmap() is not None and c._preview._opacity == 1
                    for c in tray.findChildren(AttachmentChip)
                )
            )
        )
        _, pager = chat._rendered_chips()
        pager.setFocus()

        def positions():
            return pager.mapToGlobal(QPoint()), edit.mapToGlobal(QPoint()), tray.size()

        before = positions()
        ui_capture(tray, "tray-first", delay=0)
        qtbot.mouseClick(pager, Qt.MouseButton.LeftButton)
        assert chat._rendered_chips() == (paths[6:], pager)
        qtbot.waitUntil(
            lambda: all(
                c._preview.pixmap() is not None and c._preview._opacity == 1 for c in tray.findChildren(AttachmentChip)
            )
        )
        ui_capture(tray, "tray-last", delay=130)
        assert positions() == before and pager.window().focusWidget() is pager
        qtbot.mouseClick(pager, Qt.MouseButton.LeftButton, pos=QPoint(10, 15))
        assert chat._rendered_chips() == (paths[:6], pager)
        assert chat._attachments == paths and edit.toPlainText() == "核对所有图片"
        assert positions() == before
    finally:
        chat._clear_input_area()
        _reset_to_empty_session(chat)


@pytest.mark.ui
def test_remove_images_without_moving_pointer(ui_app, qtbot, qapp, tmp_path, monkeypatch, ui_capture):
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtGui import QCursor

    from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=15000)
    _reset_to_empty_session(chat)
    chat._clear_attachments()
    edit = chat.input_area
    edit.clear()
    edit.insertPlainText("核对图片")
    paths, mime = _color_cards(tmp_path, 4)
    tray = chat._attach_container
    try:
        edit.insertFromMimeData(mime)
        edit.setFocus()
        qtbot.waitUntil(
            lambda: (
                tray.isVisible()
                and all(
                    c._preview.pixmap() is not None and c._preview._opacity == 1
                    for c in tray.findChildren(AttachmentChip)
                )
            )
        )
        qapp.processEvents()
        chip = chat._attach_layout.itemAt(1).widget()
        button = chip._close_btn
        point = button.mapToGlobal(button.rect().center())
        monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: point))
        qapp.sendEvent(chip, QEvent(QEvent.Type.Enter))
        ui_capture(tray, "remove-start", delay=130)
        for i in range(1, len(paths)):
            chip = chat._attach_layout.itemAt(1).widget()
            target = tray.childAt(tray.mapFromGlobal(point))
            assert chip.filepath == paths[i] and target is chip._close_btn
            qtbot.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.mapFromGlobal(point))
            assert chat._attachments == paths[:1] + paths[i + 1 :]
            assert edit.window().focusWidget() is edit
            ui_capture(tray, f"remove-{i}", delay=0)
        assert not any(c._close_btn.isVisible() for c in tray.findChildren(AttachmentChip))
        edit.undo()
        assert chat._attachments == [paths[0], paths[3]]
        assert edit.toPlainText() == "核对图片"
    finally:
        chat._clear_input_area()
        _reset_to_empty_session(chat)


@pytest.mark.ui
def test_inline_attachments_from_editor_to_bubble(ui_app, qtbot, qapp, tmp_path, monkeypatch, ui_capture):
    from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    chat = ui_app["chat_window"]
    # 附件点击按当前项目根目录检查。把合成文件放在测试窗口所属项目内。
    monkeypatch.setattr(chat, "_display_project_workdir", lambda: str(tmp_path))
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=15000)
    _reset_to_empty_session(chat)
    chat._clear_input_area()
    chat._clear_attachments()
    edit = chat.input_area
    source = tmp_path / "welcome_fox.py"
    source.touch()
    folder = tmp_path / "nox_controller"
    folder.mkdir()
    paths = [str(source), str(folder)]
    opened = []
    monkeypatch.setattr(
        UIPluginRegistry.get_instance(), "try_open_local_file", lambda path, meta: opened.append(str(path)) or True
    )
    try:
        edit.insertPlainText("请核对 ")
        edit.insert_attachments(paths)
        edit.insertPlainText("的高度 123")
        raw = edit.toPlainText()
        text = chat._build_user_text_with_attachments(raw)
        assert chat._attachments == paths
        ui_capture(chat._input_card, "inline-editor", delay=180)
        card = chat._append_user_message(
            text, input_meta={"_input_attachments": paths, "_raw_input_text": raw}, update_preview=False
        )
        qtbot.waitUntil(lambda: card._user_bubble.isVisible())
        assert not card._file_chips
        assert card.get_plain_text() == text
        ui_capture(card._user_bubble, "inline-bubble", delay=260)
        for area in (edit, card.viewer.text_edit):
            cursor = area.document().find(chr(65532))
            edge = area.cursorRect(cursor)
            hit = QPoint(edge.left() - 4, edge.center().y())
            view = area.viewport()
            move = QMouseEvent(
                QEvent.Type.MouseMove,
                QPointF(hit),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            qapp.sendEvent(view, move)
            assert view.cursor().shape() == Qt.CursorShape.PointingHandCursor
            qtbot.mouseClick(view, Qt.MouseButton.LeftButton, pos=hit)
        assert opened == [paths[0], paths[0]]
        assert edit.toPlainText() == raw
    finally:
        chat._clear_input_area()
        chat._clear_attachments()
        _reset_to_empty_session(chat)
