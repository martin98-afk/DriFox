"""输入历史的只读进度，与项目和工作树共用一行。"""

from PyQt5.QtCore import QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QFontMetrics, QPainter
from PyQt5.QtWidgets import QSizePolicy, QWidget

from ..utils.design_tokens import Animations, Colors, qcolor_from_token, scale_font_size
from ..utils.motion import retarget
from .choice_list import draw_search_track


class HistoryProgress(QWidget):
    """位置文字随按键立即更新，只有下方的短线从当前帧续接。"""

    def __init__(self, editor, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.hide()
        self.setFixedHeight(28)
        self._position = self._total = 0
        self._level = 0.0
        self._motion = None
        editor.historyPositionChanged.connect(self._sync)

    def caption_font(self):
        font = self.font()
        font.setPixelSize(min(15, scale_font_size(11)))
        return font

    def _sync(self, position, total):
        if total != self._total:
            self._total = total
            self.updateGeometry()
        self._position = position
        if not position:
            self.hide()
            self._level = 0.0
            self.setAccessibleName("")
            return
        if self._motion is None:
            self._motion = QVariantAnimation(self)
            self._motion.valueChanged.connect(self._set_level)
        self.setAccessibleName(f"输入历史，第 {position} 条，共 {total} 条")
        self.show()
        target = position / total
        duration = Animations.HOVER_MS if self.isVisible() else 0
        if not retarget(self._motion, self._level, target, epsilon=0.001, duration=duration):
            self._level = target
        self.update()

    def _set_level(self, value):
        self._level = value
        self.update(0, 23, self.width(), 2)

    def sizeHint(self):
        # 按总条数预留位数，跨过第十条时不会挤动左侧的插件入口。
        digits = "8" * len(str(self._total))
        width = QFontMetrics(self.caption_font()).horizontalAdvance(f"历史  {digits} / {digits}")
        return QSize(width + 12, 28)

    def hideEvent(self, event):
        if self._motion:
            self._motion.stop()
            self._level = self._position / self._total if self._position else 0.0
        super().hideEvent(event)

    def paintEvent(self, event):
        if not self._position:
            return
        painter = QPainter(self)
        if event.rect().top() < 23:
            painter.setFont(self.caption_font())
            painter.setPen(qcolor_from_token(Colors.TEXT_SECONDARY))
            count = f"{self._position} / {self._total}"
            label = f"历史  {count}" if self.width() >= self.sizeHint().width() else count
            if painter.fontMetrics().horizontalAdvance(label) <= self.width():
                painter.drawText(self.rect(), Qt.AlignCenter, label)
        draw_search_track(painter, QRectF(6, 23, self.width() - 12, 2), self._level)
