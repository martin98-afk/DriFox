"""剪贴板大文本和图片的即时发送回归。"""

from datetime import datetime
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QMimeData, QTimer, Qt

from plugins.qt_frontend.utils import input_context
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets import bottom_input_area
from plugins.qt_frontend.widgets.stop_button import SendStopButton


class _CountingMime(QMimeData):
    reads = 0

    def text(self):
        self.reads += 1
        return super().text()


@pytest.mark.parametrize(
    "text",
    ["看\ufffc看", "文" * 80000, "文" * 90000, "x" * (256 * 1024)],
    ids=("inline", "utf8-context", "utf8-file", "exact-limit"),
)
def test_paste_reads_once_and_uses_utf8_size(qtbot, monkeypatch, tmp_path, text):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    edit = bottom_input_area.SendableTextEdit()
    qtbot.addWidget(edit)
    mime = _CountingMime()
    mime.setText(text)
    paths = []
    edit.files_dropped.connect(paths.extend)
    edit.insertFromMimeData(mime)
    assert mime.reads == 1
    if len(text) < 10000:
        assert edit.toPlainText() == "看看" and not paths
    elif len(text.encode("utf-8")) <= 256 * 1024:
        assert input_context.read_context(paths[0]) == text
    else:
        assert Path(paths[0]).suffix == ".txt"
        assert Path(paths[0]).read_text(encoding="utf-8") == text


def test_paste_never_overwrites_same_second_attachment(qtbot, monkeypatch, tmp_path):
    fixed = Mock()
    fixed.now.return_value = datetime(2026, 12, 29, 12, 34, 56)
    monkeypatch.setattr(bottom_input_area, "datetime", fixed)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    folder = tmp_path / "attachments" / "paste"
    folder.mkdir(parents=True)
    for index in range(100):
        name = f"粘贴文本_1229_123456_{index}.txt" if index else "粘贴文本_1229_123456.txt"
        (folder / name).touch()
    edit = bottom_input_area.SendableTextEdit()
    qtbot.addWidget(edit)
    mime = QMimeData()
    text = "a" * (256 * 1024 + 1)
    mime.setText(text)
    edit.insertFromMimeData(mime)
    assert (folder / "粘贴文本_1229_123456_99.txt").stat().st_size == 0
    assert (folder / "粘贴文本_1229_123456_100.txt").read_text(encoding="utf-8") == text


def test_immediate_send_listens_until_every_save_finishes(qtbot):
    edit = bottom_input_area.SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insertPlainText("请比较")
    first, second = Event(), Event()
    edit._pending_image_saves.extend([first, second])
    receivers = edit.receivers(edit.paste_image_saved)
    waiting, sent = [], []
    edit.sendMessageRequested.connect(lambda: sent.append((first.is_set(), second.is_set())))

    def complete_first():
        waiting.append(edit.receivers(edit.paste_image_saved))
        first.set()
        edit.paste_image_saved.emit("first.png")
        QTimer.singleShot(0, complete_second)

    def complete_second():
        waiting.append(edit.receivers(edit.paste_image_saved))
        second.set()
        edit.paste_image_saved.emit("second.png")

    QTimer.singleShot(0, complete_first)
    qtbot.keyClick(edit, Qt.Key_Return)
    assert sent == [(True, True)]
    assert waiting == [receivers + 1, receivers + 1]
    assert edit.receivers(edit.paste_image_saved) == receivers
    edit._pending_image_saves.append(Event())
    assert not edit._wait_pending_image_saves(timeout=0)
    assert edit.receivers(edit.paste_image_saved) == receivers


@pytest.mark.parametrize("motion", [False, True])
def test_slow_save_keeps_send_surface_and_stop_priority(qtbot, monkeypatch, motion):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: motion)
    button = SendStopButton()
    qtbot.addWidget(button)
    button.setToolTip("发送")
    button.show()
    first = button.grab().toImage()
    surface = button._surface
    button.set_saving_images(True)
    busy = button.grab().toImage()
    assert busy != first and "保存" in button.toolTip()
    assert button._timer.running == motion
    button._timer._handle_timeout()
    assert (button.grab().toImage() != busy) == motion
    assert button._surface is surface
    button.hide()
    assert not button._timer.running
    button.show()
    assert button._timer.running == motion
    button.set_saving_images(False)
    assert not button._timer.running and button.grab().toImage() == first
    assert button.toolTip() == "发送"
    button.set_saving_images(True)
    button.set_stop_mode()
    button.setToolTip("停止")
    button.set_saving_images(False)
    assert button.is_stop_mode() and button._timer.running and button.toolTip() == "停止"


def test_send_feedback_ends_with_the_last_save(qtbot, monkeypatch):
    edit = bottom_input_area.SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insertPlainText("请比较")
    saving = Event()
    edit._pending_image_saves.append(saving)
    hints = []
    initial = edit.send_btn.toolTip()
    monkeypatch.setattr(Animations, "FAST_MS", 0)

    def complete():
        hints.append(edit.send_btn.toolTip())
        saving.set()
        edit.paste_image_saved.emit("done.png")

    QTimer.singleShot(0, complete)
    edit.sendMessageRequested.connect(lambda: hints.append(edit.send_btn.toolTip()))
    qtbot.keyClick(edit, Qt.Key_Return)
    assert len(hints) == 2 and "保存" in hints[0] and hints[1] == initial
    assert not edit.send_btn._timer.running


@pytest.mark.parametrize("change", ["text", "media", "session", "project", "host_close", "close", "destroy"])
def test_wait_aborts_if_draft_or_window_changes(qtbot, change):
    from PyQt5 import sip
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.modules.input_card_module import _bind_image_draft_key

    host = QWidget()
    qtbot.addWidget(host)
    host.input_area = edit = bottom_input_area.SendableTextEdit(host)
    host._current_session_id = "a"
    host._input_draft_key = lambda: "project-one"
    _bind_image_draft_key(host)
    edit.setPlainText("原草稿")
    saving = Event()
    edit._pending_image_saves.append(saving)
    sent = []
    edit.sendMessageRequested.connect(lambda: sent.append("send"))
    edit.sendMessageInverseRequested.connect(lambda: sent.append("inverse"))

    def change_during_save():
        if change == "text":
            edit.setPlainText("新草稿")
        elif change == "media":
            edit.set_media_paths(["replacement.png"])
        elif change == "session":
            host._current_session_id = "b"
        elif change == "project":
            host._input_draft_key = lambda: "project-two"
        elif change == "host_close":
            host._is_destroyed = True
        elif change == "close":
            edit.close()
        else:
            sip.delete(edit)
        saving.set()
        if not sip.isdeleted(edit):
            edit.paste_image_saved.emit("done.png")

    QTimer.singleShot(0, change_during_save)
    edit._on_enter_send(inverse=change == "session")
    assert not sent and not edit._send_pending and not edit._waiting_image_saves
    assert edit._image_wait_cancelled
    if change in {"text", "media", "session", "project"}:
        edit._on_enter_send()
        assert sent == ["send"]


@pytest.mark.parametrize("failure", ["false", "exception"])
def test_failed_image_is_never_sent_and_does_not_block_other_drafts(qtbot, tmp_path, monkeypatch, failure):
    from plugins.qt_frontend.qt.info_bar import InfoBar

    edit = bottom_input_area.SendableTextEdit()
    qtbot.addWidget(edit)
    path = str(tmp_path / "failed.png")
    edit.setPlainText("原草稿")
    edit.set_media_paths([path])
    sent, saved, warnings = [], [], []
    edit.sendMessageRequested.connect(lambda: sent.append(edit.toPlainText()))
    edit.paste_image_saved.connect(saved.append)
    monkeypatch.setattr(InfoBar, "warning", lambda title, *args, **kwargs: warnings.append(title))
    image = Mock()
    image.save.return_value = False
    if failure == "exception":
        image.save.side_effect = OSError("写入失败")
    edit._save_paste_image_async(image, path)
    edit._on_enter_send()
    assert not sent and not saved
    assert warnings == ["图片保存失败"] and edit._image_save_state() == "failed"
    edit.set_media_paths([])
    edit.setPlainText("另一个草稿")
    edit._on_enter_send()
    assert sent == ["另一个草稿"]
    edit.set_media_paths([path])
    assert not edit._wait_pending_image_saves()


def test_save_for_another_draft_does_not_block_current_send(qtbot):
    edit = bottom_input_area.SendableTextEdit()
    qtbot.addWidget(edit)
    edit._pending_image_saves.append(bottom_input_area._ImageSave("other.png"))
    edit.set_media_paths(["here.png"])
    assert edit._wait_pending_image_saves(timeout=0)
    edit.set_media_paths(["other.png"])
    assert not edit._wait_pending_image_saves(timeout=0)


def test_real_png_is_ready_before_send(qtbot, monkeypatch, tmp_path):
    from threading import Semaphore

    from PyQt5.QtGui import QImage

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    edit = bottom_input_area.SendableTextEdit()
    qtbot.addWidget(edit)
    edit._paste_save_semaphore = Semaphore(0)
    mime = QMimeData()
    image = QImage(32, 32, QImage.Format_RGB32)
    image.fill(Qt.red)
    mime.setImageData(image)
    paths, sent = [], []
    edit.files_dropped.connect(paths.extend)
    edit.sendMessageRequested.connect(lambda: sent.append(QImage(paths[0]).pixelColor(0, 0).name()))
    edit.insertFromMimeData(mime)
    assert edit._image_save_state() == "waiting"
    QTimer.singleShot(0, edit._paste_save_semaphore.release)
    with qtbot.waitSignal(edit.paste_image_saved):
        edit._on_enter_send()
    assert sent == ["#ff0000"] and edit._image_save_state() == "ready"
