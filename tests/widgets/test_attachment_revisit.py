"""输入附件在翻页、回填和焦点切换后的可操作性。"""

import os

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QHBoxLayout, QPushButton, QWidget

from plugins.qt_frontend.utils.design_tokens import Animations, Colors
from plugins.qt_frontend.widgets import attachment_preview
from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin


def test_references_consume_duplicates_keep_paths_and_handle_folders():
    host = AttachmentInputMixin()
    paths = ["一/同名.txt", r"D:\二\同名.txt", "项目/资料/", "三/图[1].py", r"旧版\备注.txt", "未引用.md"]
    raw = "@小狐[[同名.txt]]和[[资料]]、[[图[1].py]]以及[[同名.txt]] [[备注.txt]] [[同名.txt]][[丢失]]"
    message = host._build_user_text_with_attachments(raw, paths)
    expected = f"@小狐 {paths[0]} 和 {paths[2]} 、 {paths[3]} 以及 {paths[1]} {paths[4]} [[同名.txt]][[丢失]]\n{paths[5]}"
    assert message == expected
    # 替换后的路径属于附件原文，不能当作草稿中的占位符再次展开。
    path = "记录/[[引用]]/正文.md"
    assert host._build_user_text_with_attachments("[[正文.md]]", [path]) == path


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  请看这里 ", "请看这里"),
        ("    a = 1\n    b = 2\n", "    a = 1\n    b = 2\n"),
        (" \n ", ""),
        ("  请看 [[A  B.txt]] ", "请看 资料/A  B.txt"),
    ],
)
def test_attachment_prompt_normalizes_editor_text_before_appending_paths(raw, expected):
    host = AttachmentInputMixin()
    host._attachments = (["资料/A  B.txt"] if "[[" in raw else []) + ["目录/标注 图.png"]
    assert host._build_user_text_with_attachments(raw) == (expected + "\n" if expected else "") + "目录/标注 图.png"


def test_revisit_uses_current_thumbnail_and_can_force_a_refresh(qtbot, tmp_path, monkeypatch):
    photo = tmp_path / "照片.png"
    source = QImage(512, 96, QImage.Format_RGB32)
    source.fill(Qt.red)
    assert source.save(str(photo))
    reads = []
    read = attachment_preview.load_preview_image

    def counted(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(attachment_preview, "load_preview_image", counted)

    def visit():
        chip = AttachmentChip(str(photo))
        qtbot.addWidget(chip)
        chip.show()
        return chip

    first = visit()
    qtbot.waitUntil(lambda: first._preview.pixmap() is not None)
    first.hide()
    second = visit()
    preview = second._preview
    assert preview.pixmap().toImage().pixelColor(0, 0).red() == 255
    assert preview._job is None and preview._opacity == 1 and len(reads) == 1
    second.hide()
    # 原路径被标注文件替换，不能继续用旧图。
    updated = tmp_path / "新图.png"
    source.fill(Qt.blue)
    assert source.save(str(updated))
    os.replace(updated, photo)
    third = visit()
    preview = third._preview
    qtbot.waitUntil(lambda: preview.pixmap() is not None)
    assert preview.pixmap().toImage().pixelColor(0, 0).blue() == 255
    assert len(reads) == 2
    third.refresh_thumbnail()
    qtbot.waitUntil(lambda: preview.pixmap() is not None)
    assert len(reads) == 3
    photo.unlink()
    preview.refresh()
    assert preview.pixmap() is None


@pytest.mark.parametrize("accent", ["#202020", "#FFFFFF"])
def test_thumbnail_focus_hover_reversal_and_reduced_motion(qapp, qtbot, tmp_path, monkeypatch, accent):
    host = QWidget()
    qtbot.addWidget(host)
    row = QHBoxLayout(host)
    other = QPushButton("正文", host)
    chip = AttachmentChip(str(tmp_path / "待保存.png"), host)
    row.addWidget(other)
    row.addWidget(chip)
    host.show()
    other.setFocus()
    qapp.processEvents()
    monkeypatch.setattr(Colors, "INPUT_FOCUS_BORDER", accent)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    preview = chip._preview
    geometry = preview.geometry()
    hover = preview._hover
    hover.set_hovered(False, animate=False)
    initial = preview.grab().toImage()
    qapp.sendEvent(chip, QEvent(QEvent.Enter))
    assert chip._close_btn.isVisible()
    hover.setCurrentTime(hover.duration() // 2)
    mid = hover.progress
    assert 0 < mid < 1 and initial != preview.grab().toImage()
    qapp.sendEvent(chip, QEvent(QEvent.Leave))
    assert hover.progress == pytest.approx(mid) and hover.endValue() == 0
    assert not chip._close_btn.isVisible()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    qapp.sendEvent(chip, QEvent(QEvent.Enter))
    assert hover.progress == 1 and not hover.state()
    qapp.sendEvent(chip, QEvent(QEvent.Leave))
    assert hover.progress == 0 and not hover.state()
    assert initial == preview.grab().toImage()
    chip.setFocus(Qt.TabFocusReason)
    assert chip.hasFocus() and initial != preview.grab().toImage()
    with qtbot.waitSignal(chip.imagePreviewRequested):
        qtbot.keyClick(chip, Qt.Key_Space)
    assert preview.geometry() == geometry
    chip.hide()
    assert not hover.state()


def test_live_preview_adds_one_hover_filter_only_on_commit(qtbot, tmp_path):
    from drifox_zero.loaders.live_source import ReloadTransaction

    chip = AttachmentChip(str(tmp_path / "未保存.png"))
    qtbot.addWidget(chip)
    preview = chip._preview
    chip.removeEventFilter(preview._hover)
    preview._hover.deleteLater()
    del preview._hover
    with ReloadTransaction() as undo:
        preview.refresh_live(undo=undo)
    assert not hasattr(preview, "_hover")
    with ReloadTransaction() as undo:
        preview.refresh_live(undo=undo)
        motion = preview._hover
        preview.refresh_live(undo=undo)
        assert preview._hover is motion
        undo.commit()
    assert preview._hover is motion and chip._preview is preview


def test_video_poster_is_downscaled_before_reuse(qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.widgets import attachment_media

    path = tmp_path / "本地视频.mp4"
    path.touch()
    poster = tmp_path / "首帧.png"
    source = QImage(640, 480, QImage.Format_RGB32)
    source.fill(Qt.green)
    assert source.save(str(poster))
    reads = []

    def frames(file, *, poster_only):
        reads.append((file, poster_only))
        yield poster.read_bytes()

    monkeypatch.setattr(attachment_media, "video_frames", frames)
    for _ in range(2):
        chip = AttachmentChip(str(path))
        qtbot.addWidget(chip)
        chip.show()
        qtbot.waitUntil(lambda: chip._preview.pixmap() is not None)
        assert chip._preview.pixmap().width() == 220
        assert not chip.grab().isNull()
        chip.hide()
    assert reads == [(str(path), True)]


def test_click_preview_does_not_leave_a_focus_ring(qapp, qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = QWidget()
    qtbot.addWidget(host)
    row = QHBoxLayout(host)
    editor = QPushButton("正文", host)
    first, second = (AttachmentChip(str(tmp_path / name), host) for name in ("1.png", "2.png"))
    for widget in (editor, first, second):
        row.addWidget(widget)
    host.show()
    editor.setFocus()
    qapp.processEvents()
    initial = first.grab().toImage()
    qapp.sendEvent(first, QEvent(QEvent.Type.Enter))
    with qtbot.waitSignal(first.imagePreviewRequested):
        qtbot.mouseClick(first, Qt.MouseButton.LeftButton)
    qapp.sendEvent(first, QEvent(QEvent.Type.Leave))
    qapp.sendEvent(second, QEvent(QEvent.Type.Enter))
    assert editor.hasFocus()
    assert first.grab().toImage() == initial
    assert not first._close_btn.isVisible() and second._close_btn.isVisible()
