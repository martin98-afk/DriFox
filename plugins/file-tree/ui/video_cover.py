"""文件树视频封面：后台读图，前台按视口尺寸绘制，不改变视频输出的大小。"""

import os
from functools import lru_cache

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QImage, QPainter, QPen
from PyQt5.QtWidgets import QWidget


def _version(path):
    info = os.stat(path)
    return info.st_mtime_ns, info.st_size, info.st_ino


@lru_cache(maxsize=3)
def _cached_image(path, version, extract):
    image = QImage.fromData(extract(path, max_side=1920))
    if image.isNull() or _version(path) != version:
        # 不缓存暂时失败的结果，也不把正在改写的文件收进旧版本。
        raise ValueError("无可用视频封面")
    return image


def read_cover(path, extract):
    try:
        return _cached_image(path, _version(path), extract)
    except (OSError, ValueError):
        return QImage()


class VideoCover(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.image = QImage()
        self._playing = False
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("播放视频")
        self.hide()

    def set_image(self, image):
        self.image = image
        self.update()

    def set_playing(self, playing):
        self._playing = playing
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.black if not self.image.isNull() else QColor("#181b22"))
        if not self.image.isNull():
            target = QRectF(self.image.rect())
            target.setSize(target.size().scaled(QRectF(self.rect()).size(), Qt.KeepAspectRatio))
            target.moveCenter(QRectF(self.rect()).center())
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawImage(target, self.image)
        if self._playing:
            return
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        radius = min(34.0, min(self.width(), self.height()) * 0.18)
        painter.setBrush(QColor(10, 14, 22, 158))
        painter.setPen(QPen(QColor(255, 255, 255, 155), 1.3))
        painter.drawEllipse(QPointF(), radius, radius)
        painter.setPen(Qt.NoPen)
        painter.setBrush(Qt.white)
        painter.scale(radius, radius)
        painter.drawPolygon(QPointF(-0.22, -0.41), QPointF(-0.22, 0.41), QPointF(0.46, 0))
