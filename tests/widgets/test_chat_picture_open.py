"""预览用真实缩略图入口，故意延迟解码以复现连续点击和退出。"""

import pytest
from PyQt5.QtCore import QEvent, Qt, QUrl
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QApplication, QLabel

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets import image_gallery, message_card


@pytest.fixture
def pictures(qtbot, tmp_path, monkeypatch):
    image = QImage(450, 225, QImage.Format.Format_RGB32)
    image.fill(0x3566BA)
    paths = [str(tmp_path / f"测试 图片{i}.png") for i in range(5)]
    for path in paths:
        assert image.save(path)
    card = message_card.MessageCard("user")
    qtbot.addWidget(card)
    card.show()
    card.set_image_attachments(paths)
    card.sync_width(target_width=340)
    qtbot.waitUntil(lambda: not card._thumbnail_jobs)
    qtbot.wait(50)
    assert card._image_strip is not None
    thumbnails = card._image_strip.findChildren(QLabel)
    assert len(thumbnails) == len(paths)
    shown, pending = [], []
    monkeypatch.setattr(image_gallery.PreviewRead, "start", lambda job, slot: pending.append((job, slot)))
    monkeypatch.setattr(
        message_card, "_show_image_preview", lambda pix, parent, gallery_source: shown.append(gallery_source)
    )
    return card, thumbnails, paths, image, shown, pending


def test_thumbnail_layout_and_keyboard_open(pictures, qtbot, monkeypatch):
    card, thumbs, paths, image, shown, pending = pictures
    for width in (340, 900, 260):
        card.sync_width(target_width=width)
        card.adjustSize()
        qtbot.wait(65)
        assert card.width() <= width
        assert all(card._image_strip.rect().contains(w.geometry()) for w in thumbs)
        assert len({w.y() for w in thumbs}) >= (1 if width == 900 else 2)
    thumb = thumbs[0]
    assert thumb.accessibleName() and thumb.focusPolicy() == Qt.FocusPolicy.StrongFocus
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    thumb.clearFocus()
    QApplication.sendEvent(thumb, QEvent(QEvent.Type.Leave))
    before = thumb.grab().toImage()
    QApplication.sendEvent(thumb, QEvent(QEvent.Type.Enter))
    assert before != thumb.grab().toImage()
    qtbot.mouseClick(thumb, Qt.MouseButton.RightButton)
    assert not pending and not shown
    qtbot.keyClick(thumb, Qt.Key.Key_Return)
    qtbot.mouseClick(thumb, Qt.MouseButton.LeftButton)
    qtbot.keyClick(thumbs[-1], Qt.Key.Key_Space)
    assert not shown and len(pending) == 1
    pending.pop()[1](image)
    assert not shown and pending[0][0].path == paths[-1]
    pending.pop()[1](image)
    assert shown == [paths[-1]]


def test_hidden_card_rejects_late_frame_even_after_return(pictures, qtbot):
    card, thumbs, paths, image, shown, pending = pictures
    qtbot.mouseClick(thumbs[0], Qt.MouseButton.LeftButton)
    card.hide()
    card.show()
    assert not shown and len(pending) == 1
    pending.pop()[1](image)
    assert not shown
    url = QUrl.fromLocalFile(paths[1]).toString()
    card._on_preview_image(url)
    assert not shown and pending[0][0].path == paths[1]
    pending.pop()[1](image)
    assert shown == [url]
    card._on_preview_image(url)
    card.cleanup()
    pending.pop()[1](image)
    assert shown == [url]
