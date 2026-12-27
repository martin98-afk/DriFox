"""不同尺寸、色值和资源的图标不得串色，缓存回收后仍可重绘。"""

from PyQt5.QtCore import QSize
from PyQt5.QtGui import QColor, QPixmapCache

from plugins.qt_frontend.qt import icon
from plugins.qt_frontend.utils.app_icon import AppIcon


def test_tinted_icon_cache_keys_and_eviction(qapp, monkeypatch):
    counts = []
    original = icon.QIcon

    def counted(path):
        if isinstance(path, str):
            counts.append(path)
        return original(path)

    red = AppIcon.FOLDER.icon(color="#cb2132")
    blue = AppIcon.FOLDER.icon(color="#1234ab")
    other = AppIcon.SYNC.icon(color="#cb2132")
    monkeypatch.setattr(icon, "QIcon", counted)
    QPixmapCache.clear()
    first = red.pixmap(QSize(20, 20)).toImage()
    assert first == red.pixmap(QSize(20, 20)).toImage()
    assert len(counts) == 1
    assert first != blue.pixmap(QSize(20, 20)).toImage()
    assert first != other.pixmap(QSize(20, 20)).toImage()
    assert red.pixmap(QSize(40, 40)).width() == 40
    assert any(first.pixelColor(i, j) == QColor("#cb2132") for i in range(20) for j in range(20))
    QPixmapCache.clear()
    assert first == red.pixmap(QSize(20, 20)).toImage()
