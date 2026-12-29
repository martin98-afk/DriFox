"""回看输入时用工具栏的空白区显示位置，不挤动模型、附件和发送键。"""

from PyQt5.QtCore import QPointF, QRectF, Qt, QVariantAnimation
from PyQt5.QtGui import QFontMetrics, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import QSizePolicy, QWidget

from ..utils.design_tokens import Animations, Colors, qcolor_from_token, scale_font_size
from ..utils.motion import retarget
from .choice_list import draw_search_track
from .composer_buttons import ComposerButton


class _HistoryButton(ComposerButton):
    def __init__(self, parent, step, title):
        super().__init__(parent)
        self.step = step
        self.setAccessibleName(title)
        self.setToolTip(title)
        # 方向键和 Esc 始终由编辑器处理，点击后可以直接继续输入。
        self.setFocusPolicy(Qt.NoFocus)
        self.clicked.connect(self._activate)

    def _activate(self):
        editor = self.parent().editor
        if self.step:
            editor._navigate_history(self.step)
        else:
            editor.return_from_history()
        editor.setFocus()

    def _draw_content(self, painter, hover):
        color = qcolor_from_token(Colors.TEXT_ACCENT if hover > 0.5 else Colors.TEXT_SECONDARY)
        painter.setPen(QPen(color, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        if self.step:
            painter.translate(14, 14)
            painter.scale(1, self.step)
            painter.drawPolyline(QPolygonF([QPointF(-5, 2), QPointF(0, -3), QPointF(5, 2)]))
        else:
            painter.setFont(self.parent().caption_font())
            key_width = self.parent()._key_width
            key = QRectF(self.width() - key_width + 2.5, 4.5, key_width - 5, 19)
            painter.setOpacity(0.35 + hover * 0.35)
            painter.setPen(QPen(color, 1))
            painter.drawRoundedRect(key, 5, 5)
            painter.setOpacity(1)
            painter.drawText(key, Qt.AlignCenter, "Esc")
            if self.width() > key_width:
                painter.drawText(QRectF(0, 0, self.width() - key_width, 28), Qt.AlignCenter, "返回")


class HistoryControls(QWidget):
    """位置文字随按键立即更新，只有下方的短线从当前帧续接。"""

    def __init__(self, editor, parent):
        super().__init__(parent)
        self.editor = editor
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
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
        self._position, self._total = position, total
        if position and self._motion is None:
            self.older = _HistoryButton(self, 1, "更早一条（↑）")
            self.newer = _HistoryButton(self, -1, "更新一条（↓）")
            self.back = _HistoryButton(self, 0, "返回原草稿（Esc）")
            self._motion = QVariantAnimation(self)
            self._motion.valueChanged.connect(self._set_level)
        if self._motion is None:
            return
        self.older.setEnabled(position < total)
        title = "返回原草稿（↓）" if position == 1 else "更新一条（↓）"
        self.newer.setToolTip(title)
        self.newer.setAccessibleName(title)
        self.setAccessibleName(f"输入历史，第 {position} 条，共 {total} 条" if position else "")
        self._place()
        target = position / total if position else 0.0
        duration = Animations.HOVER_MS if position and self.isVisible() else 0
        if not retarget(self._motion, self._level, target, epsilon=0.001, duration=duration):
            self._set_level(target)
        self.update()

    def _set_level(self, value):
        self._level = value
        self.update(self._caption.toAlignedRect())

    def _place(self):
        # 先保留 Esc 和计数，最窄只留下返回键。总数决定宽度，翻过第十条不移动按钮。
        metrics = QFontMetrics(self.caption_font())
        digits = "8" * len(str(self._total))
        count = metrics.horizontalAdvance(f"{digits} / {digits}") + 12
        full = count + metrics.horizontalAdvance("历史  ")
        right = self.width() - 3
        back = self._key_width = max(34, metrics.horizontalAdvance("Esc") + 14)
        label = metrics.horizontalAdvance("返回") + 8
        if right >= full + 56 + back + label + 3:
            back += label
        self.back.setFixedWidth(back)
        self.back.move(right - back, 0)
        self.back.setVisible(bool(self._position and right >= back))
        right -= back + 3
        arrows = self._position and self._total > 1 and right >= count + 56
        for button in (self.newer, self.older):
            button.setVisible(bool(arrows))
            if arrows:
                right -= 28
                button.move(right, 0)
        width = full if right >= full else count if right >= count else 0
        self._caption = QRectF(right - width, 0, width, 28)
        self._label = ("历史  " if width == full else "") + f"{self._position} / {self._total}"

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._position:
            self._place()

    def showEvent(self, event):
        super().showEvent(event)
        if self.editor._history_index >= 0:
            self._sync(self.editor._history_index + 1, len(self.editor._history_list))

    def hideEvent(self, event):
        if self._motion:
            self._motion.stop()
            self._level = self._position / self._total if self._position else 0.0
        super().hideEvent(event)

    def paintEvent(self, event):
        if not self._position or self._caption.isEmpty():
            return
        painter = QPainter(self)
        painter.setFont(self.caption_font())
        painter.setPen(qcolor_from_token(Colors.TEXT_SECONDARY))
        painter.drawText(self._caption.adjusted(0, 0, 0, -3), Qt.AlignCenter, self._label)
        draw_search_track(painter, self._caption.adjusted(6, 23, -6, -3), self._level)
