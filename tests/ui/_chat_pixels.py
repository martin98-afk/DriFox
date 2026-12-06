"""在 Qt 进程内对已绘制的卡片正文取样。"""

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage


def count_body_pixels(card):
    viewer = card.viewer
    rect = QRect(viewer.mapTo(card, QPoint()), viewer.size())
    rect.setWidth(min(rect.width(), 290))
    rect.setHeight(min(rect.height(), 380))
    if rect.isEmpty():
        return 0
    image = card.grab(rect).toImage().convertToFormat(QImage.Format_RGB32)
    if image.isNull():
        return 0
    pixels = image.constBits().asstring(image.byteCount())
    return sum(
        pixels[i + 2] > 180 and pixels[i + 1] < 70 and 75 < pixels[i] < 180
        for i in range(0, len(pixels) - 3, 32)
    )
