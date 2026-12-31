# -*- coding: utf-8 -*-
"""供任务看板等插件通过 SDK 的 RotatingIcon 使用的 SVG 旋转图标。"""

from PyQt5.QtCore import QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPixmap, QPixmapCache
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import QWidget


class _RotatingIcon(QWidget):
    """用 QPainter 原地旋转 SVG，消除 QPixmap.transform 的 bounding-box 抖动"""

    def __init__(self, svg_path: str, size: int = 16, parent=None):
        super().__init__(parent)
        self._svg_path = svg_path
        self._renderer = QSvgRenderer(svg_path)
        # 仅共享内置静态 SVG。磁盘文件可能热替换，动画 SVG 也不能按角度复用。
        self._cacheable = svg_path.startswith(":/icons/") and self._renderer.isValid() and not self._renderer.animated()
        self._size = size
        self._angle = 0
        self._tint = None  # 浅色主题叠加色 (None=不叠加)
        self.setFixedSize(size, size)
        self._last_pixmap = QPixmap(size, size)
        self._last_pixmap.fill(Qt.transparent)

    def set_angle(self, degrees: float):
        self._angle = degrees
        self.update()
        self._redraw()

    def set_tint(self, color: str | None = None):
        """设置主题叠加色（用于浅色主题下加深图标）"""
        self._tint = color
        self._redraw()
        self.update()

    def _redraw(self):
        # 32° 步进每 45 帧循环一次。同一帧的所有任务行共用 Qt 有界缓存中的原尺寸像素。
        key = None
        if self._cacheable:
            key = f"drifox.task:{self._size}:{self._angle}:{self._tint}:{self._svg_path}"
            cached = QPixmapCache.find(key)
            if cached is not None:
                self._last_pixmap = cached
                return
        self._last_pixmap.fill(Qt.transparent)
        p = QPainter(self._last_pixmap)
        try:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            cx, cy = self._size / 2, self._size / 2
            p.translate(cx, cy)
            p.rotate(self._angle)
            p.translate(-cx, -cy)
            self._renderer.render(p, QRectF(0, 0, self._size, self._size))
        finally:
            p.end()
        # 浅色主题叠加：在 SVG 形状上叠加半透明黑色，使浅色图标在亮背景下可见
        if self._tint is not None:
            tp = QPainter(self._last_pixmap)
            try:
                tp.setCompositionMode(QPainter.CompositionMode_SourceAtop)
                tp.fillRect(self._last_pixmap.rect(), QColor(self._tint))
            finally:
                tp.end()
        if key is not None:
            QPixmapCache.insert(key, self._last_pixmap)

    def paintEvent(self, event):
        p = QPainter(self)
        p.drawPixmap(0, 0, self._last_pixmap)
        p.end()
