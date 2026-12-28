"""检查器标签：文字测量与绘制使用同一字体，兼容宿主字体缩放。"""

from PyQt5.QtCore import QRectF, QSize, Qt
from PyQt5.QtGui import QFont, QFontMetrics, QPainter
from PyQt5.QtWidgets import QTabBar

from .trace_models import ThemePalette


class InspectorTabs(QTabBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setExpanding(False)
        self.setDrawBase(False)
        self.setElideMode(Qt.ElideNone)
        self.setUsesScrollButtons(True)
        self.setCursor(Qt.PointingHandCursor)
        # 首次测量就用本机字体，避免先解析不存在的默认字体再换回系统字体。
        self.set_palette(ThemePalette(font_family=self.font().family()))

    def set_palette(self, pal):
        self._pal = pal
        self._font = QFont(pal.font_family)
        self._font.setPixelSize(max(11, pal.font_px - 1))
        self.setFont(self._font)
        self.setFixedHeight(QFontMetrics(self._font).height() + 16)
        self.updateGeometry()
        self.update()

    def tabSizeHint(self, index):
        fm = QFontMetrics(self._font)
        return QSize(fm.horizontalAdvance(self.tabText(index)) + 26, fm.height() + 16)

    def minimumTabSizeHint(self, index):
        return self.tabSizeHint(index)

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setFont(self._font)
            for i in range(self.count()):
                rect = self.tabRect(i)
                if not event.rect().intersects(rect):
                    continue
                selected = i == self.currentIndex()
                if selected:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(self._pal.accent)
                    painter.drawRoundedRect(QRectF(rect.x() + 10, rect.bottom() - 2, rect.width() - 20, 2), 1, 1)
                painter.setPen(self._pal.text if selected else self._pal.text_muted)
                painter.drawText(rect.adjusted(0, 0, 0, -2), Qt.AlignCenter, self.tabText(i))
        finally:
            painter.end()
