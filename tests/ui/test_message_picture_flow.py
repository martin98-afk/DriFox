"""在聊天主窗口内检查缩略图换行、真实预览弹窗及返回。"""

import pytest
from PyQt5.QtCore import QSize, QTimer, Qt
from PyQt5.QtGui import QColor, QImage, QPainter
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.widgets.attachment_thumbnails import SentThumbnail
from plugins.qt_frontend.widgets.image_lightbox import ImageLightbox
from tests.ui.test_history_first_paint import _reset_to_empty_session


@pytest.mark.ui
def test_gallery_from_sent_thumbnail(ui_app, qtbot, tmp_path, ui_capture):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    paths = []
    size = QSize(800, 400)
    for i, color in enumerate(("#224C66", "#237E76", "#B25938", "#4265AC", "#7853A3")):
        path = str(tmp_path / f"色板 {i + 1}.png")
        image = QImage(size, QImage.Format.Format_RGB32)
        image.fill(QColor(color))
        painter = QPainter(image)
        painter.setPen(Qt.GlobalColor.white)
        font = painter.font()
        font.setPixelSize(62)
        painter.setFont(font)
        painter.drawText(image.rect(), Qt.AlignmentFlag.AlignCenter, color)
        painter.end()
        assert image.save(path)
        paths.append(path)
    card = chat._append_user_message("请对比这五组色板，选出适合用作界面强调色的两组。", image_attachments=paths)
    qtbot.waitUntil(lambda: not card._thumbnail_jobs and card.isVisible())
    qtbot.wait(350)
    strip = card._image_strip
    thumbs = strip.findChildren(SentThumbnail)
    assert len(thumbs) == 5
    assert all(strip.rect().contains(w.geometry()) and not w.visibleRegion().isEmpty() for w in thumbs)
    selected = thumbs[1]
    selected.setFocus()
    ui_capture(chat.window(), "sent-thumbnails", 100)
    initial = [w.geometry() for w in thumbs]
    seen = []
    timer = QTimer()
    timer.setInterval(30)

    def visit():
        box = QApplication.activeModalWidget()
        if not isinstance(box, ImageLightbox):
            return
        timer.stop()
        try:
            seen.append((box.index, len(box.gallery or []), box.image.size(), box.annotations is not None))
            qtbot.keyClick(box, Qt.Key.Key_Plus)
            qtbot.waitUntil(lambda: not box.fitted and not box._zoom_motion.state(), timeout=2000)
            qtbot.keyClick(box, Qt.Key.Key_Right)
            qtbot.waitUntil(lambda: box.index == 2, timeout=2000)
            seen.append(box.image.toImage().pixelColor(0, 0).name())
            qtbot.keyClick(box, Qt.Key.Key_Escape)
        finally:
            if box.isVisible():
                box.reject()

    timer.timeout.connect(visit)
    timer.start()
    try:
        qtbot.keyClick(selected, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: bool(seen), timeout=5000)
        assert seen == [(1, 5, size, True), "#b25938"]
        assert QApplication.activeModalWidget() is None
        assert [w.geometry() for w in thumbs] == initial
    finally:
        timer.stop()
        _reset_to_empty_session(chat)
