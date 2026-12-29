"""长提问的只读排版。段落拆分仅作用于显示，查找和复制始终使用原文。"""

from bisect import bisect_left, bisect_right

from PyQt5.QtCore import QMimeData, QRectF, Qt, QTextBoundaryFinder
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QPlainTextEdit, QScrollBar, QStyle, QStyleOptionSlider

from ..utils.design_tokens import Colors, qcolor_from_token
from ..utils.motion import HoverMotion

# Qt 按段落排版。超长单行即使在 QPlainTextEdit 里也会在每次调宽时重排整段。
LONG_MESSAGE_CHARS = 16384
_BLOCK_UNITS = 2048


class ReadingScrollBar(QScrollBar):
    """滑块在原有热区内加宽，拖动时使用主题强调色，不挤压正文。"""

    def __init__(self, parent):
        super().__init__(Qt.Orientation.Vertical, parent)
        self.motion = HoverMotion(self)

    def paintEvent(self, a0):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        rect = QRectF(self.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarSlider, self))
        level = 1.0 if self.isSliderDown() else self.motion.progress
        inset = (1 - level) * 1.5
        rect.adjust(inset, 0, -inset, 0)
        ink = qcolor_from_token(Colors.SCROLLBAR_HANDLE_BG)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        accent.setAlpha(220 if self.isSliderDown() else 166)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        radius = rect.width() / 2
        for color, opacity in ((ink, 1 - level), (accent, level)):
            if opacity:
                painter.setOpacity(opacity)
                painter.setBrush(color)
                painter.drawRoundedRect(rect, radius, radius)
        painter.end()


def _wrap_paragraph(line: str, offset: int, breaks: list[int]) -> str:
    """优先在可换行处拆段，连续长串退到字素边界。Qt 的位置单位是 UTF-16。"""
    if len(line) <= _BLOCK_UNITS:
        return line
    raw = line.encode("utf-16-le")
    words = QTextBoundaryFinder(QTextBoundaryFinder.Line, line)
    clusters = QTextBoundaryFinder(QTextBoundaryFinder.Grapheme, line)
    parts = []
    pos = 0
    size = len(raw) // 2
    while size - pos > _BLOCK_UNITS:
        limit = pos + _BLOCK_UNITS
        words.setPosition(limit)
        end = words.toPreviousBoundary()
        if end < limit - 128:
            clusters.setPosition(limit)
            end = limit if clusters.isAtBoundary() else clusters.toPreviousBoundary()
            if end <= pos:
                clusters.setPosition(limit)
                end = clusters.toNextBoundary()
        if not pos < end < size:
            break
        parts.append(raw[2 * pos : 2 * end])
        breaks.append(offset + end)
        pos = end
    parts.append(raw[2 * pos :])
    return b"\n\x00".join(parts).decode("utf-16-le")


class LongMessageEdit(QPlainTextEdit):
    """只为长纯文本使用按视口排版的文档，原生行内附件仍交给 QTextEdit。"""

    def set_source(self, text: str):
        self.source = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2029", "\n")
        self.breaks: list[int] = []
        lines = self.source.split("\n")
        if any(len(line) > _BLOCK_UNITS for line in lines):
            offset = 0
            for i, line in enumerate(lines):
                lines[i] = _wrap_paragraph(line, offset, self.breaks)
                offset += len(line.encode("utf-16-le")) // 2 + 1
        self.display_breaks = [start + i for i, start in enumerate(self.breaks)]
        self._dfx_find_matches = None
        self.setExtraSelections([])
        super().setPlainText("\n".join(lines) if self.breaks else self.source)

    def toPlainText(self) -> str:
        return self.source

    def display_range(self, start: int, end: int) -> tuple[int, int]:
        # 起点恰逢拆分时跳过分隔符，终点恰逢拆分时不选入下一行。
        return start + bisect_right(self.breaks, start), end + bisect_left(self.breaks, end)

    def selected_source(self) -> str:
        cursor = self.textCursor()
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        start -= bisect_left(self.display_breaks, start)
        end -= bisect_left(self.display_breaks, end)
        return self.source.encode("utf-16-le")[2 * start : 2 * end].decode("utf-16-le", "replace")

    def createMimeDataFromSelection(self):
        data = QMimeData()
        data.setText(self.selected_source())
        return data
