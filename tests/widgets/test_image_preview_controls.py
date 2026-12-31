"""图片预览的连续缩放、延时翻页和局部笔迹重绘。"""

import pytest
from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QBrush, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.image_annotations import Mark
from plugins.qt_frontend.widgets.image_gallery import PreviewImage, PreviewRead
from plugins.qt_frontend.widgets.image_lightbox import ImageLightbox


@pytest.fixture
def preview(qapp, qtbot, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(900, 640)
    owner.show()
    image = QPixmap(1600, 900)
    image.fill(Qt.white)
    gallery = [PreviewImage(pixmap=image), PreviewImage(path="next.png")]
    view = ImageLightbox(image, owner, annotation_dir=tmp_path, gallery=gallery)
    view.show()
    qapp.processEvents()
    yield view
    view.close()


def test_zoom_retargets_and_pointer_takes_over(preview, monkeypatch, qtbot):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    view = preview
    tools, motion = view._zoom_tools, view._zoom_motion
    initial = view.scale
    point = QPointF(view.rect().center())
    anchor = (point - view.origin) / initial
    qtbot.mouseClick(tools.plus, Qt.LeftButton)
    motion.setCurrentTime(40)
    first = view.scale
    assert initial < first < initial * 1.25
    tools.plus.click()
    assert view.scale == first
    assert motion.endValue() == pytest.approx(initial * 1.25**2)
    tools.minus.click()
    motion.setCurrentTime(motion.duration())
    assert view.scale == pytest.approx(initial * 1.25)
    assert ((point - view.origin) / view.scale - anchor).manhattanLength() < 1e-6
    tools.plus.click()
    motion.setCurrentTime(30)
    qtbot.mousePress(view, Qt.LeftButton, pos=view.rect().center())
    assert not motion.state()
    qtbot.mouseRelease(view, Qt.LeftButton, pos=view.rect().center())
    tools.percent.click()
    assert view.scale == 1 and tools.percent.text() == "100%"
    tools.fit_button.click()
    assert view.scale == initial and view.fitted
    tools.plus.click()
    tools.dismiss.click()
    assert view.isHidden() and not motion.state()


def test_zoom_without_motion_survives_resize(preview, monkeypatch, qapp):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    tools = preview._zoom_tools
    start = preview.scale
    tools.minus.click()
    assert preview.scale == pytest.approx(start / 1.25) and not preview._zoom_motion.state()
    for width in (320, 256, 530):
        preview.owner.resize(width, 600)
        qapp.processEvents()
        assert preview.rect().contains(tools.dismiss.geometry())
        assert tools.dismiss.isVisible()
        assert tools.isHidden() or not tools.geometry().intersects(tools.dismiss.geometry())
        metrics = QFontMetrics(preview._status_font)
        available = (tools.dismiss.x() if tools.isHidden() else tools.x()) - 44
        assert preview._status_text(metrics, available).startswith("1/2")
    assert tools.isVisible()


def test_pending_page_stops_zoom_and_discards_late_frame(preview, monkeypatch, qapp):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    ready = []
    monkeypatch.setattr(PreviewRead, "start", lambda self, slot: ready.append(slot))
    tools = preview._zoom_tools
    tools.plus.click()
    assert preview._zoom_motion.state()
    preview.step(1)
    assert not tools.isEnabled() and tools.dismiss.isEnabled() and not preview._zoom_motion.state()
    preview.owner.resize(320, 600)
    qapp.processEvents()
    preview._load_hint.stop()
    preview._update_status()
    assert tools.isHidden() and "第 2 张" in preview._required_status()
    preview.step(-1)
    assert tools.isEnabled() and tools.isVisible()
    ready.pop()(QImage(160, 90, QImage.Format_RGB32))
    assert preview.index == 0 and preview.image.width() == 1600
    preview.step(1)
    ready.pop()(QImage(180, 90, QImage.Format_RGB32))
    assert preview.index == 1 and tools.isEnabled() and preview.fitted


def test_partial_repaint_keeps_thick_stroke_tips(preview):
    editor = preview.annotations
    for i in range(10):
        path = QPainterPath(QPointF(30, 20 + i * 30))
        path.lineTo(120, 20 + i * 30)
        pen = QPen(Qt.red, 12, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        editor.marks.append(Mark(path, pen, QBrush()))
    dirty = QRectF(123, 12, 12, 24)

    def paint(cull):
        image = QImage(180, 340, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.white)
        painter = QPainter(image)
        painter.setClipRect(dirty)
        editor.draw(painter, dirty if cull else None)
        painter.end()
        return image

    expected = paint(False)
    assert expected.pixelColor(124, 20).name() == "#ff0000"
    assert paint(True) == expected
