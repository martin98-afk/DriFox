"""输入栏图片预览。单路后台解码，悬停和胶囊复用一份缩小图。"""

import os
from typing import cast

from PyQt5.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    Qt,
    QThreadPool,
    QVariantAnimation,
    pyqtBoundSignal,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QPixmapCache
from PyQt5.QtWidgets import QLabel, QWidget

from ..utils.app_icon import AppIcon
from ..utils.design_tokens import Colors, qcolor_from_token, readable_text_on
from ..utils.motion import Animations, HoverMotion, retarget
from .simple_hover_tooltip import _PREVIEW_MAX_SIDE, load_preview_image

_pool: QThreadPool | None = None


def _file_stamp(path):
    try:
        stat = os.stat(path)
        return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size
    except OSError:
        return None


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
                if max(image.width(), image.height()) > _PREVIEW_MAX_SIDE:
                    image = image.scaled(
                        _PREVIEW_MAX_SIDE,
                        _PREVIEW_MAX_SIDE,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
            else:
                image = load_preview_image(self.path)
            if not self.cancelled:
                # 文件可能在排队或解码期间被替换。后台校验版本，避免缓存旧图。
                self.stamp = _file_stamp(self.path)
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
        self._hover = HoverMotion(parent or self)
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._set_opacity)

    def refresh_live(self, *, undo):
        """旧预览不会重跑构造器，保留图片及解码任务，只补上悬停反馈。"""
        if "_hover" not in self.__dict__:
            parent = self.parentWidget() or self
            self._hover = HoverMotion(parent)
            undo.callback(delattr, self, "_hover")
            undo.callback(self._hover.deleteLater)
            undo.callback(parent.removeEventFilter, self._hover)
        self.update()

    def _cache_key(self):
        return f"drifox.attachment:{self._stamp}:{self._path}"

    def refresh(self, *, force=False):
        stamp = _file_stamp(self._path)
        if stamp == self._stamp and not force:
            return
        self._cancel()
        self._stamp = stamp
        self.clear()
        if stamp is None:
            return
        # 只复用 Qt 有界缓存中的缩略图。翻页、撤销或回填草稿命中时首帧即可用。
        key = self._cache_key()
        if force:
            QPixmapCache.remove(key)
        if not self.isVisible():
            self._stamp = None
            return
        cached = QPixmapCache.find(key)
        if cached is not None:
            self.setPixmap(cached)
            cast(pyqtBoundSignal, self.loaded).emit()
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
        if getattr(job, "stamp", self._stamp) != self._stamp:
            self._stamp = None
            self.refresh()
            return
        if image is None or image.isNull():
            self._stamp = None  # 临时读失败后仍可刷新相同版本
            return
        pixmap = QPixmap.fromImage(image)
        QPixmapCache.insert(self._cache_key(), pixmap)
        self.setPixmap(pixmap)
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
            painter.setPen(Qt.PenStyle.NoPen)
            center = QRectF(self.rect()).center()
            painter.setBrush(QColor(0, 0, 0, 145))
            painter.drawEllipse(center, 13, 13)
            painter.setBrush(Qt.GlobalColor.white)
            painter.drawPolygon(center + QPointF(-3, -6), center + QPointF(-3, 6), center + QPointF(6, 0))
        parent = self.parentWidget()
        progress = 1.0 if parent is not None and parent.hasFocus() else self._hover.progress
        paint_preview_focus(painter, self.rect(), self._radius, progress)


def paint_preview_focus(painter, rect, radius, progress):
    """输入区和已发送图片共用双层轮廓，焦点在同色图片上也可见。"""
    if progress:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setOpacity(progress)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        bounds = QRectF(rect).adjusted(2, 2, -2, -2)
        radius -= 2
        outline = qcolor_from_token(readable_text_on(Colors.INPUT_FOCUS_BORDER))
        outline.setAlpha(190)
        painter.setPen(QPen(outline, 3))
        painter.drawRoundedRect(bounds, radius, radius)
        painter.setPen(QPen(qcolor_from_token(Colors.INPUT_FOCUS_BORDER), 1.5))
        painter.drawRoundedRect(bounds, radius, radius)


class AttachmentPageTurn(QWidget):
    """只保留上一页缩略图的可见像素，点击始终送到已切换的新页。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()
        self._motion = QVariantAnimation(self)
        self._motion.valueChanged.connect(self._step)
        self._tiles = []
        self._level = 1.0
        self._direction = 1
        parent.installEventFilter(self)

    def capture(self, layout):
        # 连点时从当前合成画面接续。末页空位也只截取一格，回翻时各张新图同步出现。
        tray = self.parentWidget()
        if tray is None:
            return []
        tiles = []
        for i in range(layout.count()):
            item = layout.itemAt(i)
            chip = item.widget()
            if chip is None:
                box = item.geometry().adjusted(1, 1, -1, -1)
            elif chip.isVisible() and (preview := getattr(chip, "_preview", None)) is not None:
                box = preview.geometry().translated(chip.pos())
            else:
                continue
            if box.isValid() and tray.rect().contains(box):
                tiles.append((box, tray.grab(box)))
        return tiles

    def play(self, tiles, direction):
        tray = self.parentWidget()
        if not tiles or tray is None or not tray.isVisible():
            return
        self._tiles = tiles
        self._direction = direction
        self._level = 0.0
        self.setGeometry(tray.rect())
        self.show()
        self.raise_()
        if not retarget(
            self._motion, 0, 1, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER, on_finished=self.hide
        ):
            self.hide()

    def _step(self, level):
        self._level = level
        self.update()

    def eventFilter(self, a0, a1):
        if self._tiles and a1 is not None and a1.type() in (QEvent.Type.Resize, QEvent.Type.Hide):
            self.hide()
        return False

    def hideEvent(self, a0):
        self._motion.stop()
        self._tiles.clear()
        super().hideEvent(a0)

    def paintEvent(self, a0):
        painter = QPainter(self)
        # 沿翻页方向揭开新图，不叠加两页文字或图标。
        painter.setRenderHint(QPainter.Antialiasing)
        for rect, frame in self._tiles:
            offset = QPoint(round(-rect.width() * self._direction * self._level), 0)
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(rect), 9, 9)
            painter.setClipPath(clip)
            painter.setClipPath(clip.translated(QPointF(offset)), Qt.ClipOperation.IntersectClip)
            painter.drawPixmap(rect.topLeft() + offset, frame)
        painter.end()
