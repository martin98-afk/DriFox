"""透明聊天区局部绘制必须保留视口坐标下的渐隐和底图。"""

import pytest
from PyQt5.QtCore import QPoint, QRect, Qt
from PyQt5.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainter, QRegion
from PyQt5.QtWidgets import QGraphicsOpacityEffect, QScrollArea, QWidget

from plugins.qt_frontend.widgets.chat_viewport import _ViewportFade


class _Content(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.paints = []

    def paintEvent(self, a0):
        assert a0 is not None
        self.paints.append(a0.rect())
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(221, 78, 45, 193))
        painter.setPen(Qt.GlobalColor.white)
        for y in range(12, self.height(), 18):
            painter.drawText(2, y, "正文 · Hello world 012345" * 4)
        painter.end()


def _scene(qtbot):
    area = QScrollArea()
    qtbot.addWidget(area)
    area.setStyleSheet("background: transparent; border: none;")
    area.setViewportMargins(5, 7, 0, 0)
    area.resize(605, 707)
    viewport = area.viewport()
    text = _Content(viewport)
    text.setGeometry(20, 15, 550, 485)
    footer = _Content(viewport)
    footer.setGeometry(20, 505, 500, 165)
    area.show()
    return area, text, footer


def _mask(height, alpha=255):
    gradient = QLinearGradient(0, 0, 0, height)
    for position, opacity in ((0, 0), (0.2, alpha), (0.8, alpha), (1, 0)):
        gradient.setColorAt(position, QColor(0, 0, 0, opacity))
    return gradient


def _install(area, effect):
    effect.setOpacity(1.0)
    height = area.viewport().height()
    gradient = _mask(height)
    if isinstance(effect, _ViewportFade):
        effect.set_gradient(gradient, round(height * 0.2), round(height * 0.8))
    else:
        effect.setOpacityMask(QBrush(gradient))
    area.viewport().setGraphicsEffect(effect)


def _render(area, rect):
    ratio = area.devicePixelRatioF()
    image = QImage(area.size() * ratio, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    area.render(painter, rect.topLeft(), QRegion(rect))
    painter.end()
    return image


@pytest.mark.parametrize(
    "rect",
    [QRect(35, 75, 55, 18), QRect(105, 207, 45, 20), QRect(27, 553, 130, 45), QRect(0, 0, 605, 707)],
    ids=("top", "center", "bottom", "full"),
)
def test_partial_fade_matches_native_pixels(qapp, qtbot, rect):
    area, text, footer = _scene(qtbot)
    viewport = area.viewport()
    assert viewport is not None
    _install(area, QGraphicsOpacityEffect(viewport))
    qapp.processEvents()
    expected = _render(area, rect)
    original = viewport.grab().toImage()
    effect = _ViewportFade(area)
    _install(area, effect)
    qapp.processEvents()
    text.paints.clear()
    footer.paints.clear()
    assert _render(area, rect) == expected
    if rect == area.rect():
        assert text.paints and footer.paints
    else:
        assert bool(text.paints) != bool(footer.paints)
    # 独立抓图没有父控件的绘制提示，不能套用上次的局部范围。
    assert viewport.grab().toImage() == original
    assert _render(area, rect) == expected
    effect.set_gradient(_mask(viewport.height(), 142), 0, 0)
    changed = _render(area, rect)
    assert changed != expected
    native = QGraphicsOpacityEffect(viewport)
    native.setOpacity(1.0)
    native.setOpacityMask(effect.opacityMask())
    viewport.setGraphicsEffect(native)
    assert changed == _render(area, rect)


def test_footer_updates_leave_body_alone_and_handle_multiple_regions(qapp, qtbot):
    area, text, footer = _scene(qtbot)
    middle = _Content(area.viewport())
    middle.setGeometry(20, 240, 500, 100)
    middle.show()
    _install(area, _ViewportFade(area))
    qapp.processEvents()
    text.paints.clear()
    footer.paints.clear()
    for _ in range(5):
        footer.update(5, 105, 53, 23)
        qapp.processEvents()
    assert not text.paints
    assert len(footer.paints) == 5
    assert all(rect.width() < 65 and rect.height() < 35 for rect in footer.paints)
    middle.paints.clear()
    text.update(10, 10, 50, 20)
    footer.update(5, 105, 53, 23)
    qapp.processEvents()
    assert text.paints and len(footer.paints) == 6
    assert not middle.paints


def test_reused_surface_is_cleared_and_released_on_idle(qapp, qtbot):
    area, text, _ = _scene(qtbot)
    effect = _ViewportFade(area)
    _install(area, effect)
    qapp.processEvents()
    initial = _render(area, area.rect())
    surface = effect._surface
    assert surface is not None
    text.hide()
    qapp.processEvents()
    changed = _render(area, area.rect())
    assert effect._surface is surface
    assert changed != initial
    text.show()
    qapp.processEvents()
    assert _render(area, area.rect()) == initial
    assert effect._surface is surface
    qtbot.waitUntil(lambda: effect._surface is None, timeout=1500)
    assert not effect._release_timer.isActive()
    _render(area, QRect(105, 207, 45, 20))
    assert effect._surface is None


def test_fade_drops_unused_or_oversized_surface(qapp, qtbot, monkeypatch):
    area, _, _ = _scene(qtbot)
    effect = _ViewportFade(area)
    _install(area, effect)
    qapp.processEvents()
    expected = _render(area, area.rect())
    assert effect._surface is not None
    effect.setEnabled(False)
    assert effect._surface is None
    effect.setEnabled(True)
    monkeypatch.setattr(effect, "_MAX_SURFACE_PIXELS", 100)
    assert _render(area, area.rect()) == expected
    assert effect._surface is None
    monkeypatch.delattr(effect, "_MAX_SURFACE_PIXELS")
    assert _render(area, area.rect()) == expected
    assert effect._surface is not None
    area.resize(610, 715)
    assert effect._surface is None
    qapp.processEvents()
    _render(area, area.rect())
    assert effect._surface is not None
    area.hide()
    assert effect._surface is None
    assert not effect._release_timer.isActive()
