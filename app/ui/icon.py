"""DriFox SVG 主题图标。缓存有界，动态图标在实际绘制时选择明暗版本。"""

import re
from functools import lru_cache

from PyQt5.QtCore import QFile, QIODevice, QRectF, Qt
from PyQt5.QtGui import QColor, QIcon, QIconEngine, QPainter, QPixmap, QPixmapCache
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import QWidget

from .config import Theme, isDarkTheme


def getIconColor(theme=Theme.AUTO):
    dark = isDarkTheme() if theme in (None, Theme.AUTO) else theme is Theme.DARK
    return "white" if dark else "black"


def writeSvg(path, indexes=None, **attributes):
    file = QFile(path)
    if not file.open(QIODevice.ReadOnly):
        return ""
    data = bytes(file.readAll()).decode()
    for key, value in attributes.items():
        data = re.sub(rf'{key}="(?!none)[^"]+"', f'{key}="{value}"', data)
    return data


def drawSvgIcon(source, painter, rect):
    QSvgRenderer(source).render(painter, QRectF(rect))


class _Engine(QIconEngine):
    def __init__(self, source, color=None):
        super().__init__()
        self.source = source
        self.color = color

    def clone(self):
        return _Engine(self.source, self.color)

    def pixmap(self, size, mode, state):
        image = QPixmap(size)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        self.paint(painter, image.rect(), mode, state)
        painter.end()
        return image

    def paint(self, painter, rect, mode, state):
        if self.color is None:
            self.source.render(painter, rect)
            return
        size = rect.size() * painter.device().devicePixelRatioF()
        # 只缓存内置资源，磁盘上的插件 SVG 允许热替换。复用 Qt 的有界缓存，
        # 不固定占用像素内存。主题路径、颜色（含透明度）和物理尺寸共同决定像素。
        key = None
        if isinstance(self.source, str) and self.source.startswith((":/icons/", ":/icons_light/")):
            key = f"drifox.tint:{size.width()}x{size.height()}:{self.color.rgba()}:{self.source}"
            cached = QPixmapCache.find(key)
            if cached is not None:
                painter.drawPixmap(rect, cached)
                return
        pix = QIcon(self.source).pixmap(size)
        if pix.isNull():
            return
        brush = QPainter(pix)
        brush.setCompositionMode(QPainter.CompositionMode_SourceIn)
        brush.fillRect(pix.rect(), self.color)
        brush.end()
        if key:
            QPixmapCache.insert(key, pix)
        painter.drawPixmap(rect, pix)


@lru_cache(maxsize=384)
def _load(path, rgba):
    return QIcon(path) if rgba is None else QIcon(_Engine(path, QColor.fromRgba(rgba)))


class ThemeIcon:
    def icon(self, theme=Theme.AUTO, color=None):
        return _load(self.path(theme), QColor(color).rgba() if color is not None else None)

    def qicon(self):
        return QIcon(_Engine(self))

    def render(self, painter, rect, theme=Theme.AUTO, indexes=None, **attributes):
        icon = self.icon(theme, attributes.get("fill"))
        icon.paint(painter, rect.toRect() if isinstance(rect, QRectF) else rect)


def as_icon(source):
    if isinstance(source, ThemeIcon):
        return source.qicon()
    return QIcon(source) if source is not None else QIcon()


class IconWidget(QWidget):
    def __init__(self, icon=None, parent=None):
        if isinstance(icon, QWidget):
            parent, icon = icon, None
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self.setIcon(icon)

    def setIcon(self, icon):
        self._icon = icon
        self.update()

    def icon(self):
        return as_icon(self._icon)

    def paintEvent(self, event):
        painter = QPainter(self)
        if isinstance(self._icon, ThemeIcon):
            self._icon.render(painter, self.rect())
        else:
            self.icon().paint(painter, self.rect())
