"""后台读取聊天附件，向主线程逐张交付缩略图。"""

from typing import cast

from loguru import logger
from PyQt5.QtCore import (
    QObject,
    QRectF,
    QSize,
    Qt,
    QThreadPool,
    pyqtBoundSignal,
    pyqtSignal,
)
from PyQt5.QtGui import QImage, QPainter, QPainterPath, QPixmap
from PyQt5.QtWidgets import QLabel

from ..utils.design_tokens import ControlMetrics
from ..utils.motion import HoverMotion
from .attachment_preview import paint_preview_focus
from .card_viewers import iter_image_attachment_sources

_pool: QThreadPool | None = None
_HEIGHT = 80
_MAX_WIDTH = 180


def _visible_strip(image: QImage) -> QImage:
    # 缩略图始终居中。对称裁掉不可见区域，保留双线性插值所需的边缘采样点。
    trim = (image.width() - image.height() * _MAX_WIDTH // _HEIGHT - 4) // 2
    return image.copy(trim, 0, image.width() - 2 * trim, image.height()) if trim > 0 else image


def _read_thumbnail(source, data_uri, dpr: float) -> QImage:
    from .image_gallery import read_preview_image

    height = max(1, int(_HEIGHT * dpr))
    image = read_preview_image(source, data_uri, thumbnail_height=height)
    if not image.isNull() and image.height() != height:
        # 一像素高的分隔线直接放大会生成数十万像素宽的中间图，超过 Qt 光栅坐标范围。
        if image.width() * height > 32767 * image.height():
            image = _visible_strip(image)
        image = image.scaledToHeight(height, Qt.TransformationMode.SmoothTransformation)
    image = _visible_strip(image)
    image.setDevicePixelRatio(dpr)
    return image


class SentThumbnail(QLabel):
    """固定图高，窄卡片内只裁剪预览，键盘和鼠标均可打开原图。"""

    opened = pyqtSignal(object, object)

    def __init__(self, parent, image, source, data_uri, label):
        super().__init__(parent)
        self._source = source
        self._data_uri = data_uri
        self.setPixmap(QPixmap.fromImage(image))
        self.setFixedHeight(_HEIGHT)
        self.setToolTip(label)
        self.setAccessibleName(f"预览图片 {label}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._hover = HoverMotion(self)
        self._pressed = False

    def sizeHint(self):
        return QSize(max(40, min(_MAX_WIDTH, super().sizeHint().width())), _HEIGHT)

    def minimumSizeHint(self):
        return QSize(1, _HEIGHT)

    def set_width_limit(self, width):
        if self.maximumWidth() != width:
            self.setMaximumWidth(width)

    def mousePressEvent(self, ev):
        if ev is not None and ev.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._pressed and ev is not None and ev.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            ev.accept()
            if self.rect().contains(ev.pos()):
                cast(pyqtBoundSignal, self.opened).emit(self._source, self._data_uri)
            return
        super().mouseReleaseEvent(ev)

    def keyPressEvent(self, ev):
        if ev is not None and ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            ev.accept()
            if not ev.isAutoRepeat():
                cast(pyqtBoundSignal, self.opened).emit(self._source, self._data_uri)
            return
        super().keyPressEvent(ev)

    def paintEvent(self, a0):
        pix = self.pixmap()
        if pix is None or pix.isNull() or self.width() <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        radius = ControlMetrics.RADIUS
        path = QPainterPath()
        path.addRoundedRect(bounds, radius, radius)
        painter.setClipPath(path)
        # 保持比例，只有超宽截图在缩略图内取中间一段。
        w = min(pix.width(), self.width() * pix.height() / self.height())
        target = QRectF(0, 0, w * self.height() / pix.height(), self.height())
        target.moveCenter(bounds.center())
        painter.drawPixmap(target, pix, QRectF((pix.width() - w) / 2, 0, w, pix.height()))
        paint_preview_focus(painter, self.rect(), radius, 1.0 if self.hasFocus() else self._hover.progress)
        painter.end()


class AttachmentThumbnails(QObject):
    loaded = pyqtSignal(QImage, object, object, str)
    finished = pyqtSignal(object)

    def __init__(self, paths, content, dpr):
        super().__init__()
        self._request = (list(paths), content)
        self._dpr = dpr
        self.cancelled = False

    def start(self):
        global _pool
        if _pool is None:
            # 部分格式即使请求小图仍需完整解码。所有窗口共享一个解码线程以限制峰值。
            _pool = QThreadPool()
            _pool.setMaxThreadCount(1)
        _pool.start(self._run)

    def cancel(self):
        self.cancelled = True
        self._request = None  # 排队期间即可释放会话内嵌的图片

    def _run(self):
        request = self._request
        self._request = None
        try:
            if request is None or self.cancelled:
                return
            for source, uri, path in iter_image_attachment_sources(*request):
                if self.cancelled:
                    break
                try:
                    image = _read_thumbnail(source, uri, self._dpr)
                except ValueError, OSError:
                    continue
                if not self.cancelled and not image.isNull():
                    self.loaded.emit(image, source, uri, path)
        except Exception:
            logger.exception("读取附件缩略图失败")
        finally:
            self.finished.emit(self)
