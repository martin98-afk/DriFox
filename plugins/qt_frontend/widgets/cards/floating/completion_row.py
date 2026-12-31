"""输入补全行的选中反馈。只绘制行内底色，文字、图标和命中区域保持原位。"""

from PyQt5.QtCore import QPointF, QRectF, Qt, QVariantAnimation
from PyQt5.QtGui import QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import QLabel, QWidget

from ....utils.design_tokens import Colors, ControlMetrics, qcolor_from_token, scale_font_size
from ....utils.motion import Animations, retarget


class CompletionRow(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._hovered = False
        self._selected = False
        self._selection_level = 0.0
        self._selection_anim = None

    @staticmethod
    def _all_highlight_queries(text: str, query: str) -> list[str]:
        """从多关键字 query 中提取所有能匹配到 text 的关键字"""
        if not query or not text:
            return []
        text_lower = text.lower()
        if query.lower() in text_lower:
            return [query]
        found = []
        for or_term in query.split("|"):
            or_term = or_term.strip()
            if not or_term:
                continue
            for and_part in or_term.split("&"):
                and_part = and_part.strip()
                if and_part and and_part.lower() in text_lower and and_part not in found:
                    found.append(and_part)
        return found

    def set_selected(self, selected: bool, *, animate=True):
        if self._selected == selected:
            return
        self._selected = selected
        self._sync_selection(animate=animate)

    def _set_level(self, value):
        self._selection_level = float(value)
        self.update()

    def _sync_selection(self, *, animate=False):
        target = float(self._selected)
        if animate and self.isVisible() and Animations.motion_enabled():
            if self._selection_anim is None:
                self._selection_anim = QVariantAnimation(self)
                self._selection_anim.valueChanged.connect(self._set_level)
            if retarget(
                self._selection_anim,
                self._selection_level,
                target,
                duration=Animations.HOVER_MS if self._selected else Animations.PRESS_MS,
                curve=Animations.EASE_HOVER,
                epsilon=1 / 255,
            ):
                return
        elif self._selection_anim is not None:
            self._selection_anim.stop()
        self._set_level(target)

    def hideEvent(self, a0):
        self._sync_selection()
        super().hideEvent(a0)

    def paintEvent(self, a0):
        # 选中标记即时跟随键盘；只过渡底色和短竖线，避免样式表重算整行。
        level = self._selection_level
        if not level and not self._selected:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        accent.setAlpha(round(28 * level))
        painter.setBrush(accent)
        rect = QRectF(self.rect()).adjusted(4, 1, -4, -1)
        painter.drawRoundedRect(rect, ControlMetrics.RADIUS, ControlMetrics.RADIUS)
        if self._selected:
            accent.setAlpha(220)
            painter.setBrush(accent)
            height = 8 + 8 * level
            painter.drawRoundedRect(QRectF(5, (self.height() - height) / 2, 2.5, height), 1.25, 1.25)
        painter.end()


class CompletionKey(QLabel):
    """复用选中行的动效进度，键帽在固定的点击区内渐显。"""

    def __init__(self, row: CompletionRow, width: int):
        super().__init__(row)
        self._row = row
        self.setFixedWidth(width)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def set_action(self, *, directory=False, tab=False):
        if not self._row._selected:
            text, name = "", ""
        elif directory:
            text, name = "Tab  ›", "Tab 进入目录"
        elif tab:
            text, name = "Tab", "Tab 选择"
        else:
            text, name = "↵", "回车选择"
        if self.text() != text:
            self.setText(text)
            self.setAccessibleName(name)

    def paintEvent(self, a0):
        text = self.text()
        if not text:
            return
        directory = text == "Tab  ›"
        width = 48 if directory else 35 if text == "Tab" else 24
        progress = self._row._selection_level
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setOpacity(0.65 + 0.35 * progress)
        painter.translate(self.width() - width, (self.height() - 20) / 2 + 2 * (1 - progress))
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        accent.setAlpha(17)
        painter.setBrush(accent)
        accent.setAlpha(85)
        painter.setPen(QPen(accent, 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, width - 1, 19), 5, 5)
        pen = QPen(qcolor_from_token(Colors.TEXT_PRIMARY), 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        if text.startswith("Tab"):
            font = self.font()
            font.setPixelSize(min(14, scale_font_size(11)))
            painter.setFont(font)
            painter.drawText(QRectF(2, 0, 31, 20), Qt.AlignmentFlag.AlignCenter, "Tab")
            if not directory:
                painter.end()
                return
            points = [(36, 7), (39, 10), (36, 13)]
        else:
            points = [(17, 6), (17, 11), (7, 11), (10, 8), (7, 11), (10, 14)]
        painter.drawPolyline(QPolygonF([QPointF(*point) for point in points]))
        painter.end()
