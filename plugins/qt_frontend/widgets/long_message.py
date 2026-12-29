"""长提问的只读排版。段落拆分仅作用于显示，查找和复制始终使用原文。"""

from bisect import bisect_left, bisect_right

from PyQt5.QtCore import QMimeData, QRectF, Qt, QTextBoundaryFinder
from PyQt5.QtGui import QPainter, QTextCursor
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
        style = self.style()
        if style is None:
            return
        rect = QRectF(
            style.subControlRect(QStyle.ComplexControl.CC_ScrollBar, option, QStyle.SubControl.SC_ScrollBarSlider, self)
        )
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
    pos = next_word = 0
    size = len(raw) // 2
    while size - pos > _BLOCK_UNITS:
        limit = pos + _BLOCK_UNITS
        end = -1
        if limit >= next_word:
            words.setPosition(limit)
            end = limit if words.isAtBoundary() else words.toPreviousBoundary()
            if end < limit - 128:
                # 超长连续标识符中避免每个分块都从限位一路倒查到开头。
                words.setPosition(limit)
                next_word = words.toNextBoundary()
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

    _dfx_find_matches: object | None = None

    def fit_rows(self, height: int):
        # 文档边距只出现在首尾。把它移到视口外，正文滚动后仍保持相同留白。
        doc = self.document()
        if doc is None or height <= 0:
            return
        if doc.documentMargin():
            doc.setDocumentMargin(0)
        self.ensurePolished()
        line = max(1, self.cursorRect().height())
        # 气泡外层上、下边距相差 4px，余量分在两边，尽量只显示整行。
        space = (height - 4) % line + 4
        top = (space - 4) // 2
        self.setViewportMargins(4, top, 4, space - top)

    @staticmethod
    def _normalize(text: str) -> str:
        return text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2029", "\n")

    def _display(self, text: str, offset: int) -> str:
        lines = text.split("\n")
        if not any(len(line) > _BLOCK_UNITS for line in lines):
            return text
        first = len(self.breaks)
        for i, line in enumerate(lines):
            lines[i] = _wrap_paragraph(line, offset, self.breaks)
            offset += len(line.encode("utf-16-le")) // 2 + 1
        self.display_breaks.extend(start + i for i, start in enumerate(self.breaks[first:], first))
        return "\n".join(lines)

    def set_source(self, text: str):
        self.source = self._normalize(text)
        self.breaks: list[int] = []
        self.display_breaks: list[int] = []
        self._dfx_find_matches = None
        self.setExtraSelections([])
        super().setPlainText(self._display(self.source, 0))

    def append_source(self, text: str):
        # 只重新拆最后一段，前面已经排版的段落、滚动位置均保留。
        if not text:
            return
        text = self._normalize(text)
        self.source += text
        self._dfx_find_matches = None
        self.setExtraSelections([])
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        last = cursor.block()
        if last.length() - 1 + len(text) > _BLOCK_UNITS:
            cursor.movePosition(QTextCursor.StartOfBlock, QTextCursor.KeepAnchor)
            text = self._display(last.text() + text, last.position() - len(self.breaks))
        cursor.insertText(text)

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
