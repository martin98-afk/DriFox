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
_OFFSET_CHARS = 16384


def utf16_units(text: str, start: int, end: int) -> int:
    """按 Qt 坐标计数。只编码局部范围，避免远距离查找时复制大半篇正文。"""
    if text.isascii():
        return end - start
    if end - start <= _OFFSET_CHARS:
        return len(text[start:end].encode("utf-16-le")) // 2
    return sum(
        len(text[i : min(i + _OFFSET_CHARS, end)].encode("utf-16-le")) // 2 for i in range(start, end, _OFFSET_CHARS)
    )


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
    if line.isascii() and line.isalnum():
        # 连续 ASCII 字母和数字没有自然换行点，每个字符恰好一个字素和一个 Qt 单元。
        breaks.extend(range(offset + _BLOCK_UNITS, offset + len(line), _BLOCK_UNITS))
        return "\n".join(line[i : i + _BLOCK_UNITS] for i in range(0, len(line), _BLOCK_UNITS))
    raw = None if line.isascii() else line.encode("utf-16-le")
    words = QTextBoundaryFinder(QTextBoundaryFinder.Line, line)
    clusters = None
    parts = []
    pos = next_word = 0
    size = len(line) if raw is None else len(raw) // 2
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
        # 换行已归一化并拆开，纯 ASCII 段内每个字符都是独立字素。
        if end < limit - 128 and raw is None:
            end = limit
        elif end < limit - 128:
            if clusters is None:
                clusters = QTextBoundaryFinder(QTextBoundaryFinder.Grapheme, line)
            clusters.setPosition(limit)
            end = limit if clusters.isAtBoundary() else clusters.toPreviousBoundary()
            if end <= pos:
                clusters.setPosition(limit)
                end = clusters.toNextBoundary()
        if not pos < end < size:
            break
        parts.append(line[pos:end] if raw is None else raw[2 * pos : 2 * end].decode("utf-16-le"))
        breaks.append(offset + end)
        pos = end
    parts.append(line[pos:] if raw is None else raw[2 * pos :].decode("utf-16-le"))
    return "\n".join(parts)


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
        # 一次跳过整个窗口内的完整短行，只为确实需要拆段的行计算 Qt 坐标。
        first = len(self.breaks)
        parts = []
        start = copied = 0
        while len(text) - start > _BLOCK_UNITS:
            newline = text.rfind("\n", start, start + _BLOCK_UNITS + 1)
            if newline >= 0:
                start = newline + 1
                continue
            end = text.find("\n", start + _BLOCK_UNITS + 1)
            if end < 0:
                end = len(text)
            prefix = text[copied:start]
            parts.append(prefix)
            offset += utf16_units(prefix, 0, len(prefix))
            line = text[start:end]
            parts.append(_wrap_paragraph(line, offset, self.breaks))
            if end == len(text):
                copied = end
                break
            offset += utf16_units(line, 0, len(line))
            copied = end
            start = end + 1
        if not parts:
            return text
        self.display_breaks.extend(start + i for i, start in enumerate(self.breaks[first:], first))
        parts.append(text[copied:])
        return "".join(parts)

    def set_source(self, text: str):
        self.source = self._normalize(text)
        self._unit_offsets = [0]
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

    def _slice_boundary(self, units: int) -> tuple[int, bool]:
        """按 Qt 单元定位原文切口。切到代理对中间时，返回该字符之后的位置并标记。"""
        block = bisect_right(self._unit_offsets, units) - 1
        base = block * _OFFSET_CHARS
        count = units - self._unit_offsets[block]
        if not count:
            return base, False
        raw = self.source[base : base + min(count, _OFFSET_CHARS)].encode("utf-16-le")
        prefix = raw[: 2 * count].decode("utf-16-le", "surrogatepass")
        return base + len(prefix), "\ud800" <= prefix[-1] <= "\udbff"

    def selected_source(self) -> str:
        cursor = self.textCursor()
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        start -= bisect_left(self.display_breaks, start)
        end -= bisect_left(self.display_breaks, end)
        if start == end:
            return ""
        text = self.source
        document = self.document()
        assert document is not None
        units = document.characterCount() - 1 - len(self.breaks)
        if start == 0 and end == units:
            return text
        if units == len(text):
            return text[start:end]
        # 含非 BMP 字符时按需记录完整分段的 Qt 偏移。追加不改变前缀，替换正文会清空索引。
        if not hasattr(self, "_unit_offsets"):  # 热更新前已经打开的消息
            self._unit_offsets = [0]
        offsets = self._unit_offsets
        while offsets[-1] < end and len(offsets) * _OFFSET_CHARS <= len(text):
            stop = len(offsets) * _OFFSET_CHARS
            offsets.append(offsets[-1] + utf16_units(text, stop - _OFFSET_CHARS, stop))
        if end - start > 2 * _OFFSET_CHARS:
            # 长选区只转换两端。未配对的半个字符沿用 Qt 选区原有的替换字符语义。
            left, split_left = self._slice_boundary(start)
            right, split_right = self._slice_boundary(end)
            if not split_left and not split_right:
                return text[left:right]
            return "".join(
                ("\ufffd" if split_left else "", text[left : right - split_right], "\ufffd" if split_right else "")
            )
        first = bisect_right(offsets, start) - 1
        stop = bisect_left(offsets, end)
        raw = text[first * _OFFSET_CHARS : stop * _OFFSET_CHARS].encode("utf-16-le")
        return raw[2 * (start - offsets[first]) : 2 * (end - offsets[first])].decode("utf-16-le", "replace")

    def createMimeDataFromSelection(self):
        data = QMimeData()
        data.setText(self.selected_source())
        return data
