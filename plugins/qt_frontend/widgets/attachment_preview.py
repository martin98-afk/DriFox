"""输入栏图片预览。单路后台解码，悬停和胶囊复用一份缩小图。"""

import os
from typing import cast

from PyQt5.QtCore import QObject, QPointF, QRectF, Qt, QThreadPool, QVariantAnimation, pyqtBoundSignal, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap
from PyQt5.QtWidgets import QLabel

from ..utils.app_icon import AppIcon
from ..utils.motion import Animations, retarget
from .simple_hover_tooltip import load_preview_image

_pool: QThreadPool | None = None


class _PreviewRead(QObject):
    ready = pyqtSignal(object, object)

    def __init__(self, path):
        super().__init__()
        self.path = path
        self.cancelled = False

    def start(self):
        global _pool
        if _pool is None:
            # PNG 等格式可能先完整解码，避免一次拖入多张 4K 截图时并发占用整图内存。
            _pool = QThreadPool()
            _pool.setMaxThreadCount(1)
        _pool.start(self._run)

    def _run(self):
        from .attachment_media import is_video, video_frames
        if not self.cancelled:
            if is_video(self.path):
                image = QImage.fromData(next(video_frames(self.path, poster_only=True), b""))
            else:
                image = load_preview_image(self.path)
            if not self.cancelled:
                self.ready.emit(self, image)


class AttachmentPreview(QLabel):
    """固定图标槽位，加载、失败和淡入过程中均不改变标签宽度。"""

    loaded = pyqtSignal()

    def __init__(self, path, size, radius, parent):
        super().__init__(parent)
        self.setFixedSize(*(size if isinstance(size, tuple) else (size, size)))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._path = path
        self._radius = radius
        self._stamp = None
        self._job = None
        self._opacity = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._set_opacity)

    def refresh(self, *, force=False):
        try:
            stat = os.stat(self._path)
            stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        if stamp == self._stamp and not force:
            return
        self._cancel()
        self._stamp = stamp
        self.clear()
        if stamp is None or not self.isVisible():
            self._stamp = None
            return
        self._job = _PreviewRead(self._path)
        self._job.ready.connect(self._received)
        self._job.start()

    # 工作线程发信号，Qt 将绑定到控件的槽投递到 GUI 线程。
    @pyqtSlot(object, object)
    def _received(self, job, image):
        if job is not self._job:
            return
        self._job = None
        if image is None or image.isNull():
            return
        self.setPixmap(QPixmap.fromImage(image))
        self._opacity = 0.0
        if not retarget(self._fade, 0, 1, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER):
            self._set_opacity(1.0)
        cast(pyqtBoundSignal, self.loaded).emit()

    def _set_opacity(self, value):
        self._opacity = value
        self.update()

    def _cancel(self):
        if self._job is not None:
            self._job.cancelled = True
            self._job = None
            self._stamp = None
        self._fade.stop()
        self._opacity = 1.0

    def showEvent(self, a0):
        super().showEvent(a0)
        self.refresh()

    def hideEvent(self, a0):
        self._cancel()
        super().hideEvent(a0)

    def paintEvent(self, a0):
        from .attachment_media import is_video
        painter = QPainter(self)
        pixmap = self.pixmap()
        video = is_video(self._path)
        if not video and (pixmap is None or self._opacity < 1):
            painter.setOpacity(1 if pixmap is None else 1 - self._opacity)
            icon = self.rect()
            icon.setSize(icon.size().boundedTo(self.size() / 3))
            icon.moveCenter(self.rect().center())
            AppIcon.IMAGE_EXPORT.icon().paint(painter, icon)
        if pixmap is not None:
            painter.setOpacity(self._opacity)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(self.rect()), self._radius, self._radius)
            painter.setClipPath(clip)
            w, h = pixmap.width(), pixmap.height()
            scale = min(w / self.width(), h / self.height())
            sw, sh = self.width() * scale, self.height() * scale
            painter.drawPixmap(QRectF(self.rect()), pixmap, QRectF((w - sw) / 2, (h - sh) / 2, sw, sh))
        if video:
            painter.setOpacity(1)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            center = QRectF(self.rect()).center()
            painter.setBrush(QColor(0, 0, 0, 145))
            painter.drawEllipse(center, 13, 13)
            painter.setBrush(Qt.white)
            painter.drawPolygon(center + QPointF(-3, -6), center + QPointF(-3, 6), center + QPointF(6, 0))
