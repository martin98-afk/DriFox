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


def test_repeat_send_while_paste_is_saving(qtbot):
    from PyQt5.QtCore import QTimer

    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insertPlainText("请比较这两张图")
    saving = Event()
    edit._pending_image_saves.append(saving)
    sent = []
    edit.sendMessageRequested.connect(lambda: sent.append(saving.is_set()))
    # 发送等待图片落盘时仍在处理事件。此时再次点击不能抢发未保存的附件。
    QTimer.singleShot(0, lambda: qtbot.mouseClick(edit.send_btn, Qt.LeftButton))
    QTimer.singleShot(10, saving.set)
    qtbot.keyClick(edit, Qt.Key_Return)
    assert sent == [True]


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


def test_compact_file_mention_opens_without_tooltip(qtbot, qapp, tmp_path):
    from PyQt5.QtCore import QEvent, QPoint
    from PyQt5.QtGui import QHelpEvent
    from PyQt5.QtWidgets import QToolTip, QWidget

    host = QWidget()
    qtbot.addWidget(host)
    opened = []
    host._on_open_file_requested = opened.append
    edit = SendableTextEdit(host)
    edit.resize(540, 110)
    name = "2026 项目文档与测试附件详细情况一览表.xlsx"
    target = tmp_path / name
    target.touch()
    path = str(target)
    edit.insert_file_mention(path)
    edit.insertPlainText("正文")
    host.show()
    qapp.processEvents()
    obj = edit.document().find(chr(65532))
    fmt = obj.charFormat()
    assert not fmt.toolTip()
    fmt.setToolTip("旧草稿的悬浮提示")
    obj.setCharFormat(fmt)
    left = edit.cursorRect(QTextCursor(edit.document()))
    right = edit.cursorRect(obj)
    from PyQt5.QtGui import QFontMetrics

    pill = edit._file_mention_object
    assert pill._MAX_TEXT_WIDTH is None
    fm = QFontMetrics(edit.document().defaultFont())
    full = fm.horizontalAdvance(name)
    icon = pill._icon_size_for(pill._pill_height(fm))
    expected = full + pill._PAD_LEFT + icon + pill._GAP + pill._PAD_RIGHT
    assert abs((right.x() - left.x()) - expected) <= 1
    view = edit.viewport()
    for x in (left.x() + 3, right.x() - 3):
        point = QPoint(x, left.center().y())
        qapp.sendEvent(view, QHelpEvent(QEvent.ToolTip, point, view.mapToGlobal(point)))
        assert QToolTip.text() != "旧草稿的悬浮提示"
        qtbot.mouseClick(view, Qt.LeftButton, pos=point)
    assert opened == [path, path]
    qtbot.mouseClick(view, Qt.LeftButton, Qt.ShiftModifier, pos=point)
    qtbot.mouseClick(view, Qt.LeftButton, pos=point + QPoint(40, 0))
    qtbot.mousePress(view, Qt.LeftButton, pos=point)
    qtbot.mouseRelease(view, Qt.LeftButton, pos=point + QPoint(45, 0))
    assert opened == [path, path]
    edit.setTextCursor(obj)
    qtbot.keyClick(edit, Qt.Key_O, Qt.ControlModifier)
    assert opened == [path] * 3
    assert edit.toPlainText() == f"[[{name}]] 正文"


def test_inline_file_mention_shows_full_folder_name(qtbot, qapp, tmp_path):
    import os

    from PyQt5.QtGui import QFontMetrics

    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(540, 110)
    edit.show()
    qapp.processEvents()
    folder = tmp_path / "非常长的项目资料归档文件夹名称"
    folder.mkdir()
    edit.insert_file_mention(str(folder) + os.sep)
    assert edit.toPlainText() == f"[[{folder.name}]] "
    obj = edit.document().find(chr(65532))
    pill = edit._file_mention_object
    fm = QFontMetrics(edit.document().defaultFont())
    icon = pill._icon_size_for(pill._pill_height(fm))
    expected = fm.horizontalAdvance(folder.name) + pill._PAD_LEFT + icon + pill._GAP + pill._PAD_RIGHT
    left = edit.cursorRect(QTextCursor(edit.document()))
    right = edit.cursorRect(obj)
    assert abs((right.x() - left.x()) - expected) <= 1


def test_existing_media_tooltips_retire_only_on_live_commit(qtbot, qapp, tmp_path):
    from drifox_zero.loaders.live_source import ReloadTransaction
    from PyQt5.QtCore import QEvent
    from plugins.qt_frontend.widgets.simple_hover_tooltip import install_hover_tooltip

    chip = AttachmentChip(str(tmp_path / "原图.png"))
    qtbot.addWidget(chip)
    chip.show()
    targets = (chip, chip._close_btn)
    for target in targets:
        install_hover_tooltip(target, "旧版提示")
        target.setToolTip("旧版提示")
    hover = get_hover_filter(chip)
    hover.set_image_loader(chip._preview.pixmap)
    hover._ensure_timer().start()
    with ReloadTransaction() as undo:
        chip.refresh_live(undo=undo)
    assert all(t.toolTip() == "旧版提示" for t in targets)
    assert get_hover_filter(chip) is hover
    with ReloadTransaction() as undo:
        chip.refresh_live(undo=undo)
        undo.commit()
    assert not hover._timer.isActive() and hover._image_loader is None
    qapp.sendEvent(chip, QEvent(QEvent.Enter))
    assert chip._close_btn.isVisible()
    assert all(not t.toolTip() and get_hover_filter(t) is None for t in targets)
    with qtbot.waitSignal(chip.removed) as event:
        qtbot.mouseClick(chip._close_btn, Qt.LeftButton)
    assert event.args == [chip.filepath]
    qapp.sendEvent(chip, QEvent(QEvent.Leave))
    assert chip._close_btn.isHidden()


def test_media_only_send_and_history_no_object_characters(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insert_attachments(["图.PNG", "片段.mp4"])
    assert edit.document().isEmpty() and not edit.toPlainText()
    with qtbot.waitSignal(edit.sendMessageRequested):
        edit._on_enter_send()
    with qtbot.waitSignal(edit.sendMessageRequested):
        edit._on_send_click()
    edit.setPlainText("看看 [[图.PNG]] 和 [[表格.txt]]")
    edit.convert_placeholders_to_mentions(["图.PNG", "表格.txt"])
    assert edit.inline_file_paths() == ["表格.txt"]
    assert "图.PNG" not in edit.toPlainText()


def test_vision_paths_follow_model_switch_and_preserve_file_content(tmp_path, monkeypatch):
    from plugins.qt_frontend.utils.input_context import create_context

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    host = AttachmentInputMixin()
    file = str(tmp_path / "表格.txt")
    media = [str(tmp_path / "图.PNG"), str(tmp_path / "样片.mp4")]
    paths = [file, *media, create_context("引用", "原始内容 [[不替换]]")]
    raw = "参考 [[表格.txt]] [[图.PNG]] [[样片.mp4]] [[引用.md]]"
    vision, blocks = host._prepare_attachments(raw, paths, True)
    plain, empty = host._prepare_attachments(raw, paths, False)
    assert blocks == media and not empty
    assert all(p not in vision and p in plain for p in media)
    assert all(file in t and "原始内容 [[不替换]]" in t for t in (plain, vision))
    entry = {"input_meta": {"_raw_input_text": raw, "_input_attachments": paths}}
    assert host._queued_attachments(dict(entry, text=plain), {"声明_支持图像": True}) == (vision, media)
    assert host._queued_attachments(dict(entry, text=vision, image_paths=media), {"声明_支持图像": False}) == (plain, [])


def test_local_video_uses_sample_frames_without_paths(qapp, tmp_path, monkeypatch):
    import shutil
    from pathlib import Path
    from plugins.qt_frontend.widgets.attachment_media import video_frames

    if not shutil.which("ffmpeg"):
        pytest.skip("未安装 FFmpeg")
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    clip = str(Path(__file__).resolve().parents[1] / "fixtures/webview-h264.mp4")
    assert not QImage.fromData(next(video_frames(clip, poster_only=True))).isNull()
    host = AttachmentInputMixin()
    content = host._encode_image_attachments_to_multimodal("看看", [clip], "vision")
    assert content[0] == {"type": "text", "text": "看看"}
    assert any(block["type"] in ("image_url", "image_ref") for block in content)
    assert all(clip not in block.get("text", "") for block in content)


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
