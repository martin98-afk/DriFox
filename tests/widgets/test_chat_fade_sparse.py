"""分离更新标题附近与页脚时，透明渐隐应保留原生绘制像素。"""

import pytest
from PyQt5.QtCore import QRect, Qt
from PyQt5.QtGui import QImage, QPainter, QRegion
from PyQt5.QtWidgets import QGraphicsOpacityEffect

from plugins.qt_frontend.widgets import chat_viewport
from tests.widgets.test_chat_viewport_fade import _install, _scene


def _render(area, region, ratio):
    image = QImage(area.size() * ratio, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    area.render(painter, region.boundingRect().topLeft(), region)
    painter.end()
    return image


@pytest.mark.parametrize("top_y", [7, 42, 170])
def test_separated_updates_avoid_full_height_surface(qtbot, qapp, monkeypatch, top_y):
    area, text, footer = _scene(qtbot)
    viewport = area.viewport()
    assert viewport is not None
    ratio = viewport.devicePixelRatioF()
    region = QRegion(QRect(330, top_y, 60, 33)) | QRegion(QRect(405, 630, 91, 24))
    _install(area, QGraphicsOpacityEffect(viewport))
    qapp.processEvents()

    expected = _render(area, region, ratio)
    _install(area, chat_viewport._ViewportFade(area))
    qapp.processEvents()
    text.paints.clear()
    footer.paints.clear()
    sizes = []
    pixmap = chat_viewport.QPixmap

    def track(*args):
        surface = pixmap(*args)
        if surface.width() > 1:
            sizes.append(surface.size() / ratio)
        return surface

    monkeypatch.setattr(chat_viewport, "QPixmap", track)
    assert _render(area, region, ratio) == expected
    assert len(text.paints) == len(footer.paints) == 1
    if ratio.as_integer_ratio()[1] <= 16:
        assert sizes and all(size.height() < 70 and size.width() <= 210 for size in sizes)


def test_fractional_repaint_does_not_shift_glyphs(qtbot, qapp, monkeypatch):
    area, _, _ = _scene(qtbot)
    viewport = area.viewport()
    assert viewport is not None
    ratio = 1.5
    monkeypatch.setattr(viewport, "devicePixelRatioF", lambda: ratio)
    region = QRegion(QRect(169, 81, 62, 70))

    _install(area, QGraphicsOpacityEffect(viewport))
    qapp.processEvents()
    expected = _render(area, region, ratio)
    _install(area, chat_viewport._ViewportFade(area))
    qapp.processEvents()
    assert _render(area, region, ratio) == expected
