"""试用页使用同一套线形图标，按当前主题着色。"""

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QIcon, QPainter, QPixmap
from PyQt5.QtSvg import QSvgRenderer

_PATHS = {
    "back": "M15 5l-7 7 7 7",
    "reload": "M20 5v6h-6 M20 11a8 8 0 1 0-1.6 6",
    "star": "M12 3l2.9 5.9 6.5 1-4.7 4.5 1.1 6.4-5.8-3-5.8 3 1.1-6.4-4.7-4.5 6.5-1Z",
    "adjust": "M3 7h3m6 0h9M3 17h9m6 0h3 M12 7a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M18 17a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
    "mark": "M3 8V5q0-2 2-2h3m8 0h3q2 0 2 2v3M3 16v3q0 2 2 2h3 M9 9l6 13 1.6-5.4L22 15Z",
    "send": "M12 20V4m-7 7 7-7 7 7",
    "check": "M4 12l5 5L20 6",
    "close": "M6 6l12 12M6 18 18 6",
    "delete": "M4 6h16M9 6V3h6v3m-9 0 1 15h10l1-15M10 10v7m4-7v7",
}


def icon(button, name, label, color, size=17, *, filled=False):
    fill = color if filled else "none"
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{_PATHS[name]}" '
        f'stroke="{color}" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" fill="{fill}"/></svg>'
    )
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    image = QIcon(pixmap)
    if filled:
        image.addPixmap(pixmap, QIcon.Mode.Disabled)
    button.setIcon(image)
    button.setIconSize(QSize(size, size))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setToolTip(label)
    button.setAccessibleName(label)
