# -*- coding: utf-8 -*-
"""消息列表搜索条与高亮所需的轻量文本工具。"""

from __future__ import annotations

import json
import re
import time
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import islice
from typing import Any, cast

from PyQt5.QtCore import QEvent, QRectF, Qt, QTimer, QVariantAnimation, pyqtBoundSignal, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QKeyEvent, QKeySequence, QPainter, QTextCharFormat, QTextCursor, QTextDocument
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QStyle,
    QStyleOption,
    QTextEdit,
)

from ..qt.controls import LineEdit
from ..utils.design_tokens import Animations, Colors, font_size_css, qcolor_from_token
from ..utils.motion import retarget
from ..utils.appearance import get_icon
from .choice_list import draw_search_track
from .composer_buttons import ComposerButton
from .long_message import LongMessageEdit, utf16_units


def _block_text(block) -> str | None:
    if isinstance(block, str):
        return block
    if isinstance(block, dict) and isinstance(text := block.get("text"), str):
        return text
    return None


def searchable_message_text(message: dict[str, Any]) -> str:
    """提取消息中可搜索的文本，图片和其他非文本块不参与匹配。"""
    content = message.get("content", "") if isinstance(message, dict) else ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(text for block in content if (text := _block_text(block)) is not None)


# 这些字符没有大小写，也不会由其他字符的 casefold 展开得到。
# 不能用 query == query.lower() 判断，英文小写和德文 ß 等仍需折叠正文。
_LITERAL_QUERY = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\U0001f300-\U0001faff0-9\x20-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e，。！？、：；（）【】]+"
)


_FOLD_CHARS = 8 * 1024
_SEARCH_BLOCK_CHARS = 128 * 1024


def count_query_matches(text: str, query: str) -> int:
    """统计不重叠的大小写不敏感命中数。"""
    if not query:
        return 0
    source = str(text or "")
    if _LITERAL_QUERY.fullmatch(query):
        return source.count(query)
    needle = query.casefold()
    if len(source) <= _FOLD_CHARS:
        return source.casefold().count(needle)
    return sum(count for _, count in _search_blocks(source, needle, False))


def _unmatched_start(source: str, needle: str, left: int, end: int, count: int) -> int:
    """保留可能跨界的尾巴，但不能从上一处命中内部重新匹配。"""
    start = max(left, end - len(needle) + 1)
    if not count or needle[0] not in needle[1:]:
        return start
    # 只有切口附近存在完整命中时才需要确认它的终点。例如 aa 在 aaaa 里只命中两次。
    if source.find(needle, max(left, start - len(needle) + 1), end) < 0:
        return start
    # 找到仍然包含全部已计命中的最短前缀，不使用可能与上一处重叠的 rfind。
    return start + bisect_left(range(start, end + 1), count, key=lambda stop: source.count(needle, left, stop))


def _fold_block(text: str, left: int, size: int) -> str:
    return text[left : left + size].casefold()


def _match_blocks(text: str, needle: str, literal: bool, size: int):
    """计数和定位共用分段边界，跨界命中记在后一段，保留其在前段占用的折叠码位数。"""
    size = max(size, len(needle))
    start = 0
    tail = ""
    for limit in range(size, len(text) + size, size):
        end = min(limit, len(text))
        if literal:
            # 中文等字面量直接读原文范围，不复制整块。
            count = text.count(needle, start, end)
            yield start, end, count, None, 0
            start = _unmatched_start(text, needle, start, end, count)
            continue

        # 折叠后码位数可能变化。接缝两侧各取不足一个词，至多有一处跨界命中。
        block = _fold_block(text, start, size)
        cross = (tail + block[: len(needle) - 1]).find(needle) if tail else -1
        head = len(tail) - cross if cross >= 0 else 0
        left = len(needle) - head if head else 0
        count = block.count(needle, left)
        yield start, end, count + bool(head), block, head
        tail = block[_unmatched_start(block, needle, left, len(block), count) :]
        start = end


def _search_blocks(text: str, needle: str, literal: bool):
    # 混排正文 casefold 的临时分配较大。纯字面匹配不复制正文，ASCII 也无需多字节展开。
    size = _SEARCH_BLOCK_CHARS if literal or text.isascii() else min(_FOLD_CHARS, _SEARCH_BLOCK_CHARS)
    for _, end, count, _, _ in _match_blocks(text, needle, literal, size):
        yield end / len(text), count


def _search_parts(content: list, needle: str, literal: bool):
    """多模态正文按块检索，进度按块数和块内位置累计。非文本块不产生换行。"""
    size = max(_SEARCH_BLOCK_CHARS, len(needle))
    total = len(content)
    multiline = "\n" in needle
    tail = ""
    seen = False
    count = scanned = 0
    for i, block in enumerate(islice(content, total)):
        if i and (i % 256 == 0 or scanned >= size):
            yield i / total, count
            count = scanned = 0
        text = _block_text(block)
        if text is None:
            continue
        if multiline and seen:
            tail += "\n"
        seen = True
        # 普通查询不能跨过块间的换行，直接复用长字符串的分段路径。
        if not multiline:
            if len(text) <= size:
                count += (text if literal else text.casefold()).count(needle)
            else:
                for progress, matches in _search_blocks(text, needle, literal):
                    count += matches
                    if progress < 1:
                        yield (i + progress) / total, count
                        count = 0
        else:
            # 换行本身也可能完成匹配。空文本块保留，连续多次换行仍按整篇计数。
            for start in range(0, max(1, len(text)), size):
                if start:
                    yield (i + start / len(text)) / total, count
                    count = 0
                part = tail + text[start : start + size].casefold()
                matches = part.count(needle)
                count += matches
                tail = part[_unmatched_start(part, needle, 0, len(part), matches) :]
        scanned += len(text)
    yield 1.0, count


class MessageSearchIndex:
    """每条命中消息只存一个区间。按累计命中数二分定位，工具输出单独计数。"""

    def __init__(self, query: str):
        self._literal = bool(_LITERAL_QUERY.fullmatch(query))
        self._query = query.casefold()
        self._ends: list[int] = []
        self._ranges: list[tuple[int, int, int]] = []

    def scan(self, batches: list, *, start: int = 0):
        """按批次和消息内进度让出事件循环。首条超长日志也能立即响应取消。"""
        previous = len(self._ranges)
        while True:
            for row, batch, idx, message, part in self._scan(batches, start):
                yield (row + (idx + part) / len(batch)) / len(batches)
                # 让出事件循环期间可能删掉或替换了当前消息。只重建本次扫描的结果。
                if row >= len(batches) or batches[row] is not batch or idx >= len(batch) or batch[idx] is not message:
                    del self._ranges[previous:]
                    del self._ends[previous:]
                    break
            else:
                return

    def _scan(self, batches: list, start: int):
        deadline = time.perf_counter() + 0.004
        first_slice = True
        for row, batch in enumerate(batches):
            offset = 0
            for message_index, message in enumerate(batch or ()):
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, str) and len(content) <= _SEARCH_BLOCK_CHARS:
                    count = (content if self._literal else content.casefold()).count(self._query)
                elif isinstance(content, (str, list)) and self._query:
                    if isinstance(content, list):
                        steps = _search_parts(content, self._query, self._literal)
                    else:
                        steps = _search_blocks(content, self._query, self._literal)
                    count = 0
                    for progress, matches in steps:
                        count += matches
                        if progress < 1 and (first_slice or time.perf_counter() >= deadline):
                            yield row, batch, message_index, message, progress
                            first_slice = False
                            deadline = time.perf_counter() + 0.004
                else:
                    # 同步入口会过滤空查询，直接调用索引时保留原来的字符串计数规则。
                    count = 0 if self._query else searchable_message_text(message).casefold().count("")
                if count:
                    is_tool = message.get("role") == "tool"
                    self._ranges.append((start + row, message_index, 0 if is_tool else offset))
                    self._ends.append(len(self) + count)
                    if not is_tool:
                        offset += count
                if time.perf_counter() >= deadline:
                    yield row, batch, message_index, message, 1
                    first_slice = False
                    deadline = time.perf_counter() + 0.004

    def add_batch(self, batch_index: int, batch: list) -> None:
        for _ in self.scan([batch], start=batch_index):
            pass

    def __len__(self) -> int:
        return self._ends[-1] if self._ends else 0

    def __getitem__(self, index: int) -> tuple[int, int, int]:
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        row = bisect_right(self._ends, index)
        batch, message, offset = self._ranges[row]
        return batch, message, offset + index - (self._ends[row - 1] if row else 0)

    def __iter__(self):
        for index in range(len(self)):
            yield self[index]

    def results(self):
        # 常规短查询保留原列表接口，密集命中避免逐个创建三元组。
        return list(self) if len(self) <= 256 else self


def collect_message_search_hits(batches: list, query: str):
    """同步入口，返回按显示顺序可索引的全部命中。"""
    if not query:
        return []
    hits = MessageSearchIndex(query)
    for _ in hits.scan(batches or []):
        pass
    return hits.results()


def _can_fold_ascii(text: str, query: str) -> bool:
    """只采用和 re.IGNORECASE 等价、且原文下标不会变化的字面量。"""
    # 中英混合词（如「错误码 ERR」）只需折叠 ASCII 字母，保留原文下标。
    if not query or (not query.isascii() and not _LITERAL_QUERY.fullmatch(re.sub(r"[A-Za-z]+", "", query))):
        return False
    # İ 小写会扩成两个码位。ı、ſ 和 K 也参与正则的 ASCII 忽略大小写匹配。
    return text.isascii() or not any(ch in text for ch in "İıſK")


def _literal_find_source(text: str, query: str) -> tuple[str, str] | None:
    if _LITERAL_QUERY.fullmatch(query):
        return text, query
    return (text.lower(), query.lower()) if _can_fold_ascii(text, query) else None


def _match_start(source: str, needle: str, first: int) -> tuple[int, int]:
    """按不重叠命中数二分缩小查找范围，最后一小段仍由原正则确定下标。"""
    if first <= 512:
        return 0, 0
    left, right, skipped = 0, len(source), 0
    # 每次丢掉的前缀只含完整命中。保留可能跨过切分点的尾部，避免漏掉多字词。
    while first - skipped > 128 and right - left > max(512, 4 * len(needle)):
        middle = (left + right) // 2
        count = source.count(needle, left, middle)
        if skipped + count > first:
            right = middle
        else:
            left = _unmatched_start(source, needle, left, middle, count)
            skipped += count
    return left, skipped


_FIND_CHARS = 32768


def _use_folded_index(text: str, query: str) -> bool:
    return len(text) > _FIND_CHARS and not _LITERAL_QUERY.fullmatch(query) and _can_fold_ascii(text, query)


def _fold_ascii_block(text: str, left: int, size: int) -> str:
    if text.isascii():
        return text[left : left + size].lower()
    # UTF-8 的非 ASCII 字节均 >= 128。bytes.lower 不会改变它们，也不会展开码位。
    return text[left : left + size].encode("utf-8", "surrogatepass").lower().decode("utf-8", "surrogatepass")


@dataclass(slots=True)
class _FoldedIndex:
    """每个有命中的分段只记录首个命中序号与原文起点，不留存整篇小写副本。"""

    starts: list[tuple[int, int]]
    total: int
    size: int

    @classmethod
    def scan(cls, text: str, needle: str):
        size = max(_FIND_CHARS, len(needle) * 2)
        starts = []
        left = total = 0
        while left < len(text):
            block = _fold_ascii_block(text, left, size)
            count = block.count(needle)
            if count:
                starts.append((total, left))
                total += count
            if left + size >= len(text):
                break
            left += _unmatched_start(block, needle, 0, len(block), count)
        return cls(starts, total, size)

    def locate(self, text: str, needle: str, first: int) -> tuple[int, int]:
        base, left = self.starts[bisect_right(self.starts, (first, len(text))) - 1]
        if first - base <= 512:
            return left, base
        pos, skipped = _match_start(_fold_ascii_block(text, left, self.size), needle, first - base)
        return left + pos, base + skipped


@dataclass(slots=True)
class _UserMatchWindow:
    document: QTextDocument
    revision: int
    query: str
    first: int
    selections: list[QTextEdit.ExtraSelection]
    normal: QTextCharFormat
    total: int = 0
    active: int = -1
    folded: _FoldedIndex | None = None

    @classmethod
    def build(cls, document, query, index, reader: LongMessageEdit | None = None, *, previous=None):
        # 只保留当前位置附近的 256 个选区。Qt 下标以 UTF-16 编码单元计数。
        text = reader.source if reader is not None else document.toPlainText()
        units = document.characterCount() - 1 - (len(reader.breaks) if reader is not None else 0)
        fmt = QTextCharFormat()
        fmt.setBackground(QColor("#ffe08a"))
        fmt.setForeground(QColor("#1f2937"))
        window = cls(document, document.revision(), query, max(0, index - 128), [], fmt)
        offset = last = 0
        wide = units != len(text)
        literal = total = None
        if previous is not None and previous.contains(document, query, -1):
            window.folded = getattr(previous, "folded", None)
        if window.folded is None and _use_folded_index(text, query):
            window.folded = _FoldedIndex.scan(text, query.lower())
        if window.folded is not None:
            total = window.folded.total
            if total <= window.first:
                window.total = total
                return window
            start, base = window.folded.locate(text, query.lower(), window.first)
        else:
            literal = _literal_find_source(text, query) if window.first > 512 else None
            start, base = _match_start(*literal, window.first) if literal else (0, 0)
        if wide and start > len(text) // 2:
            # 从文档尾反推 UTF-16 偏移，避免把前面几十万字符再次编码。
            offset = units - utf16_units(text, start, len(text))
            last = start
        matches = re.compile(re.escape(query), re.IGNORECASE).finditer(text, start)
        for i, match in enumerate(matches, base):
            window.total = i + 1
            if i < window.first:
                continue
            if wide:
                offset += utf16_units(text, last, match.start())
                length = len(match.group().encode("utf-16-le")) // 2
                last = match.start()
            else:
                offset, length = match.start(), len(query)
            cursor = QTextCursor(document)
            left, right = offset, offset + length
            if reader is not None:
                left, right = reader.display_range(left, right)
            cursor.setPosition(left)
            cursor.setPosition(right, QTextCursor.KeepAnchor)
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            selection.format = fmt
            window.selections.append(selection)
            if len(window.selections) == 256:
                if total is not None:
                    window.total = total
                    break
                # 窗口之外只要总数。从本次匹配的末尾继续，保证相邻命中不重叠。
                if literal is None:
                    literal = _literal_find_source(text, query)
                if literal is not None:
                    source, needle = literal
                    window.total += source.count(needle, match.end())
                else:
                    # 混合文字保留正则的忽略大小写规则和原文索引。
                    window.total += sum(1 for _ in matches)
                break
        return window

    def contains(self, document, query, index):
        return (
            self.document is document
            and self.revision == document.revision()
            and self.query == query
            and (index < 0 or self.first <= index < self.first + len(self.selections))
        )

    def show(self, edit, index):
        if self.active >= 0:
            self.selections[self.active].format = self.normal
            self.active = -1
        if self.first <= index < self.first + len(self.selections):
            self.active = index - self.first
            active = self.selections[self.active]
            fmt = QTextCharFormat(self.normal)
            fmt.setBackground(QColor("#ffad42"))
            active.format = fmt
            cursor = QTextCursor(active.cursor)
            cursor.clearSelection()
            edit.setTextCursor(cursor)
            edit.ensureCursorVisible()
        edit.setExtraSelections(self.selections)


def highlight_user_text(edit, query: str, index: int) -> int:
    """只保留当前查询的一段选区。切出气泡只取消强调，清空、编辑或更换查询时失效。"""
    window = getattr(edit, "_dfx_find_matches", None)
    if not query:
        edit._dfx_find_matches = None
        edit.setExtraSelections([])
        return 0
    document = edit.document()
    if window is None or not window.contains(document, query, index):
        reader = edit if isinstance(edit, LongMessageEdit) else None
        window = _UserMatchWindow.build(document, query, index, reader, previous=window)
    window.show(edit, index)
    edit._dfx_find_matches = window if window.total else None
    return window.total


class _MatchCount(QLabel):
    """数字立即更新，底部细线显示当前匹配在全部结果中的位置。"""

    def __init__(self, parent):
        super().__init__(parent)
        self._progress = 0.0
        self._slide = QVariantAnimation(self)
        self._slide.valueChanged.connect(self._set_progress)
        self.setMinimumWidth(66)
        self.setFixedHeight(28)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def _set_progress(self, value):
        was_empty = not self._progress
        self._progress = value
        if was_empty:
            self.update()
        else:
            self.update(0, self.height() - 5, self.width(), 5)

    def clear(self, *, keep_width=False):
        self._slide.stop()
        self._progress = 0.0
        # 改词时沿用上一轮宽度，避免每个按键都让清除按钮和光标来回跳。
        if not keep_width:
            self.setMinimumWidth(66)
        super().clear()

    def hideEvent(self, a0):
        if self._slide.state() == QVariantAnimation.State.Running:
            self._slide.stop()
            self._progress = self._slide.endValue()
        super().hideEvent(a0)

    def show_match(self, current, total):
        # 同一轮查找跨过 9、99 等位数时，输入区和按钮保持原位。
        width = self.fontMetrics().horizontalAdvance(f"{total}/{total}") + 16
        self.setMinimumWidth(max(66, width))
        self.setText(f"{current}/{total}")
        target = current / total
        if not retarget(
            self._slide,
            self._progress,
            target,
            epsilon=0.005,
            duration=Animations.HOVER_MS if self.isVisible() else 0,
            curve=Animations.EASE_HOVER,
        ):
            self._set_progress(target)

    def paintEvent(self, a0):
        if self.text():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            color = qcolor_from_token(Colors.TEXT_ACCENT if self._progress else Colors.TEXT_SECONDARY)
            color.setAlpha(18)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(self.rect()), 8, 8)
            painter.end()
        super().paintEvent(a0)
        self.paint_track(self, QRectF(9, self.height() - 4, self.width() - 18, 2))

    def paint_track(self, surface, track: QRectF):
        if not self._progress:
            return
        painter = QPainter(surface)
        draw_search_track(painter, track, self._progress)
        painter.end()


class _SearchInput(LineEdit):
    """沿用表单焦点动画，紧凑搜索栏只调整字号和内边距。"""

    def _style(self, c):
        return super()._style(c) + f"QLineEdit {{ padding: 4px 6px 3px; {font_size_css(13)} }}"


class _SearchStepButton(ComposerButton):
    """键盘和鼠标定位使用同一对方向按钮，反馈只在按钮内部绘制。"""

    # Qt 可能在父控件销毁、Python 实例属性已清理时补发 hideEvent。
    _flash: QVariantAnimation | None = None
    _level = 0.0

    def __init__(self, parent, direction):
        super().__init__(parent)
        self._direction = direction

    def _set_level(self, value):
        self._level = value
        self.update()

    def confirm_step(self):
        if not self.isVisible() or not self.isEnabled() or not Animations.motion_enabled():
            return
        if self._flash is None:
            self._flash = QVariantAnimation(self)
            self._flash.valueChanged.connect(self._set_level)
        self._set_level(1.0)
        if not retarget(self._flash, 1.0, 0.0, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER, epsilon=0.01):
            self._set_level(0.0)

    def hideEvent(self, a0):
        if self._flash is not None:
            self._flash.stop()
        self._level = 0.0
        super().hideEvent(a0)

    def _draw_content(self, painter, hover):
        if self._level and self.isEnabled():
            ink = qcolor_from_token(Colors.TEXT_ACCENT)
            ink.setAlpha(round(42 * self._level))
            painter.setBrush(ink)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)
            painter.translate(0, 2 * self._level * self._direction)
        # 上下箭头分别往对应方向移动。
        if self._direction > 0 and not self.isDown() and Animations.motion_enabled():
            painter.translate(0, 2 * hover)
        super()._draw_content(painter, hover)


class MessageSearchBar(QFrame):
    """聊天消息列表上方的浮动搜索条。"""

    queryChanged = pyqtSignal(str)
    nextRequested = pyqtSignal()
    previousRequested = pyqtSignal()
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("messageSearchBar")
        # QOpenGLWidget/Servo 共享纹理可能盖住普通 QWidget 子项。作为宿主拥有的
        # Tool 窗口显示，确保搜索栏始终浮在消息卡片渲染表面之上。
        # 圆角之外透出消息列表，避免系统给无边框 Tool 再描一圈矩形阴影。
        self.setWindowFlags(
            Qt.WindowFlags(Qt.WindowType.Tool)
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(42)
        self.setMinimumWidth(180)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(5)

        self.input = _SearchInput(self)
        self.input.setPlaceholderText("搜索当前会话消息")
        self.input.setAccessibleName("搜索当前会话消息")
        self.input.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._lens = self.input.addAction(QIcon(), QLineEdit.LeadingPosition)
        self.input.setClearButtonEnabled(True)
        self.input.setObjectName("messageSearchInput")
        # 逐页检索可随时打断，只合并快速连键。回车仍立即提交。
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(120)
        self._search_debounce.timeout.connect(self._emit_debounced_query)
        self.input.textChanged.connect(self._on_input_text_changed)
        self._work_timer = QTimer(self)
        self._work_timer.setSingleShot(True)
        self._work_timer.timeout.connect(self._step)
        self._work = None
        self._search_generation = 0
        self.initial_match: int | None = None
        self.input.returnPressed.connect(lambda: self._navigate(1))
        layout.addWidget(self.input, 1)

        self.result_label = _MatchCount(self)
        layout.addWidget(self.result_label)

        self._steps = pair = QFrame(self)
        pair.setObjectName("searchSteps")
        steps = QHBoxLayout(pair)
        steps.setContentsMargins(0, 0, 0, 0)
        steps.setSpacing(0)
        pair.setFixedSize(56, 28)
        layout.addWidget(pair)

        def step_button(name, keys, direction):
            control = _SearchStepButton(pair, direction)
            control.setToolTip(f"{name}（{keys}）")
            control.setAccessibleName(name)
            cast(pyqtBoundSignal, control.clicked).connect(lambda: self._navigate(direction))
            steps.addWidget(control)
            return control

        self.previous_button = step_button("上一个匹配", "↑ / Shift+Enter", -1)
        self.next_button = step_button("下一个匹配", "↓ / Enter", 1)
        # 计数收起时，利用已禁用的前后按钮位置显示空结果，不挤压搜索词。
        self._empty_notice = QLabel("未找到", pair)
        self._empty_notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_notice.hide()
        steps.addWidget(self._empty_notice)
        self.close_button = ComposerButton(self)
        self.close_button.setAccessibleName("关闭搜索")
        self.close_button.setToolTip("关闭搜索（Esc）")
        self.close_button.clicked.connect(self._on_closed)
        layout.addWidget(self.close_button)
        for control in (self.input, self.previous_button, self.next_button, self.close_button):
            control.installEventFilter(self)
        self._set_navigation(False)
        self.refresh_theme()
        self.hide()

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        self._describe_results()

    def _fit_controls(self):
        # 计数位数增长或字号变化时，仍为查询词和清除按钮留出空间。
        # 普通布局需 117px 按钮和间距，紧凑布局需 100px，后者省去放大镜。
        width = self.width()
        available = width - self.result_label.minimumWidth()
        # 普通字号下保留至少 136px 输入空间，足够显示搜索词和清除按钮。
        show_count = available >= 236
        compact = width < 235 or (show_count and available < 253)
        empty = not show_count and self.result_label.text() == self._empty_notice.text()
        mode = (show_count, compact, empty)
        if mode == getattr(self, "_layout_mode", None):
            return
        self._layout_mode = mode
        self.result_label.setVisible(show_count)
        self.previous_button.setVisible(not empty)
        self.next_button.setVisible(not empty)
        self._empty_notice.setVisible(empty)
        if self._lens is not None:
            self._lens.setVisible(not compact)
        margin = 4 if compact else 8
        layout = self.layout()
        if layout is not None:
            layout.setContentsMargins(margin, 4, margin, 4)
            layout.setSpacing(2 if compact else 5)
            layout.activate()
        self.update()

    def _compact_track(self):
        return QRectF(self._steps.x() + 4, self.height() - 5, self._steps.width() - 8, 2)

    def paintEvent(self, a0):
        # 透明顶层窗口不会自动填充样式表背景，显式绘制同一份圆角底和边框。
        option = QStyleOption()
        option.initFrom(self)
        painter = QPainter(self)
        style = self.style()
        if style is not None:
            style.drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option, painter, self)
        painter.end()
        # 计数放不下时，方向键下方仍保留当前位置。与常规布局共用一条进度。
        if self.result_label.isHidden():
            self.result_label.paint_track(self, self._compact_track())

    def _set_navigation(self, enabled):
        self.previous_button.setEnabled(enabled)
        self.next_button.setEnabled(enabled)

    def _describe_results(self):
        self._fit_controls()
        if self.result_label.isHidden():
            self.update(self._compact_track().toAlignedRect())
        description = self.result_label.text()
        self.input.setAccessibleDescription(description)
        self.input.setToolTip(description if self.result_label.isHidden() else "")

    def _cancel_work(self):
        self._work_timer.stop()
        self._work = None

    def run_search(self, steps):
        self._search_generation += 1
        self._cancel_work()
        self._work = steps
        self._step()

    def _step(self):
        work = self._work
        if work is None:
            return
        more = next(work, False)
        if self._work is not work:
            return
        if more:
            if self.result_label.text() != "查找中…":
                self.result_label.setText("查找中…")
                self._describe_results()
            # 读取更早历史页时只返回 True，尚不知道总量。扫描正文才有实际进度。
            if isinstance(more, float):
                self.result_label._set_progress(more)
                if self.result_label.isHidden():
                    self.update(self._compact_track().toAlignedRect())
            # 已分时的纯文本扫描排到下轮，避免每一段都额外等一个系统定时器节拍。
            self._work_timer.start(0 if isinstance(more, float) else 1)
        else:
            self._work = None

    def _navigate(self, direction):
        button = self.next_button if direction > 0 else self.previous_button
        if not button.isEnabled():
            return
        button.confirm_step()
        if self._search_debounce.isActive() or self._work is not None:
            # 首次正向从头、反向从尾开始，之后只累计净位移。结果就绪时只滚动一次。
            if self.initial_match is None:
                self.initial_match = 0 if direction > 0 else -1
            else:
                self.initial_match += direction
        if self._search_debounce.isActive():
            # 同步查找可能在 queryChanged 返回前已经完成。与分批查找一样，由查找任务
            # 先定位首个目标，再刷新其余卡片。只有未接管查找的宿主需要下方的导航信号。
            self._search_debounce.stop()
            generation = self._search_generation
            self._emit_debounced_query()
            if generation != self._search_generation:
                return
        if self._work is None:
            (self.nextRequested if direction > 0 else self.previousRequested).emit()

    def _on_input_text_changed(self, text: str):
        self._cancel_work()
        self.initial_match = None
        self.result_label.clear(keep_width=bool(text.strip()))
        self._describe_results()
        self._set_navigation(bool(text.strip()))
        if not text.strip():
            # 清空立即同步，避免高亮残留。
            self._search_debounce.stop()
            self.queryChanged.emit("")
        else:
            self._search_debounce.start()

    def _emit_debounced_query(self):
        self.queryChanged.emit(self.input.text())

    def hideEvent(self, a0):
        self._search_debounce.stop()
        self._cancel_work()
        super().hideEvent(a0)

    def eventFilter(self, a0, a1):
        if a1 is not None and a1.type() == QEvent.Type.KeyPress:
            event = cast(QKeyEvent, a1)
            # 独立搜索窗拿到焦点后，主窗的查找快捷键不一定能收到事件。
            if event.matches(QKeySequence.StandardKey.Find):
                self.input.setFocus()
                self.input.selectAll()
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._on_closed()
                return True
            mods = event.modifiers()
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and mods == Qt.KeyboardModifier.NoModifier:
                self._navigate(1 if event.key() == Qt.Key.Key_Down else -1)
                return True
            if event.key() == Qt.Key.Key_F3 and mods in (
                Qt.KeyboardModifier.NoModifier,
                Qt.KeyboardModifier.ShiftModifier,
            ):
                self._navigate(-1 if mods == Qt.KeyboardModifier.ShiftModifier else 1)
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if (mods & Qt.KeyboardModifier.ShiftModifier) != Qt.KeyboardModifier.NoModifier:
                    self._navigate(-1)
                    return True
                if isinstance(a0, ComposerButton) and mods in (
                    Qt.KeyboardModifier.NoModifier,
                    Qt.KeyboardModifier.KeypadModifier,
                ):
                    a0.click()
                    return True
        return super().eventFilter(a0, a1)

    def _on_closed(self):
        self._search_debounce.stop()
        self._cancel_work()
        self.closed.emit()

    def _restore_owner_focus(self):
        # Tool 窗口已隐藏，其他浮层关闭后 Qt 仍可能把焦点交给它。
        # 只处理这个已隐藏的活动窗口，用户切到别处时不抢焦点。
        if self.isVisible() or QApplication.activeWindow() is not self:
            return
        owner = self.parentWidget()
        if owner is not None and owner.isVisible():
            QApplication.setActiveWindow(owner.window())

    def changeEvent(self, a0):
        super().changeEvent(a0)
        if a0 is not None and a0.type() == QEvent.Type.ActivationChange and not self.isVisible():
            QTimer.singleShot(0, self._restore_owner_focus)

    def reset_search(self):
        self.hide()
        self._restore_owner_focus()
        self._search_debounce.stop()
        self._cancel_work()
        self.result_label.clear()
        blocked = self.input.blockSignals(True)
        try:
            self.input.clear()
        finally:
            self.input.blockSignals(blocked)

    def show_search(self, query: str = "") -> None:
        self.show()
        self._search_debounce.stop()
        self.result_label.clear()
        self.input.setText(query)
        self._set_navigation(bool(query.strip()))
        self._describe_results()
        self.input.setFocus()
        self.input.selectAll()

    def set_result_count(self, count: int, current: int | None = None) -> None:
        if count and current is not None:
            self.result_label.show_match(current, count)
        else:
            self.result_label.clear(keep_width=True)
            self.result_label.setText(f"{count} 处命中" if count else self._empty_notice.text())
        self._set_navigation(count > 0)
        self._describe_results()

    def refresh_theme(self) -> None:
        self.input._sync_style()
        if self._lens is not None:
            # 原生输入框绘制图标时不再回调 Python 图标引擎。换肤时更新一次，给高分屏留 2 倍尺寸。
            self._lens.setIcon(QIcon(get_icon("Search").pixmap(32, 32)))
        self.close_button.setIcon(get_icon("关闭"))
        self.next_button.setIcon(get_icon("展开"))
        self.previous_button.setIcon(get_icon("折叠"))
        self.setStyleSheet(
            f"QFrame#messageSearchBar {{ background: {Colors.CARD_BG.format(alpha=245)}; "
            f"border: 1px solid {Colors.BORDER}; border-radius: 9px; }}"
            f"QFrame#searchSteps {{ background: {Colors.HOVER_BG}; border-radius: 9px; }}"
            f"QLabel {{ color: {Colors.TEXT_SECONDARY}; background: transparent; {font_size_css(12)} }}"
        )


class _ToolMatchWindow:
    """向前按需扫描，只记录有命中的分段。回看时只折叠目标段，连续跳转共用同一段。"""

    def __init__(self, text: str, needle: str):
        self.text = text
        self.needle = needle
        self.literal = bool(_LITERAL_QUERY.fullmatch(needle))
        self.expanded_from: int | None = None
        self._scan = _match_blocks(text, needle, self.literal, _FOLD_CHARS)
        self._starts: list[tuple[int, int, int, int]] = []
        self._total = 0
        self._current = -1
        self._block = ""
        self._skip = 0

    def span(self, index: int) -> tuple[int, int] | None:
        block = None
        if index >= self._total:
            for start, end, count, block, head in self._scan:
                if self.expanded_from is None and block is not None and len(block) != end - start:
                    # 仅在折叠展开时复核序号，避免正文有 Straße 时连无关的 log 都只能看摘录。
                    raw = self.text[max(0, start - head) : end]
                    lower = raw.lower()
                    if len(lower) != len(raw) or lower.count(self.needle) != count:
                        self.expanded_from = self._total
                if count:
                    self._starts.append((self._total, start, end, head))
                    self._total += count
                    if index < self._total:
                        break
            else:
                return None

        row = bisect_right(self._starts, index, key=lambda entry: entry[0]) - 1
        first, start, end, head = self._starts[row]
        origin = max(0, start - head)
        if row != self._current:
            if block is None:
                block = self.text[start:end] if self.literal else _fold_block(self.text, start, end - start)
            # 接缝可能落在 ß → ss 的两个 s 之间。保留相应原文，跳过已匹配的前缀。
            self._skip = len(self.text[origin:start].casefold()) - head
            self._block = self.needle[:head] + block
            self._current = row

        pos, skipped = _match_start(self._block, self.needle, index - first)
        matches = re.compile(re.escape(self.needle)).finditer(self._block, pos)
        hit = next(islice(matches, index - first - skipped, None))
        if end - origin == len(self._block) + self._skip:
            return origin + hit.start(), origin + hit.end()

        # 仅当折叠改变了长度才需反查原文。一个字符展开出的多个命中都选中该字符。
        def folded_length(stop):
            return len(self.text[origin:stop].casefold()) - self._skip

        cuts = range(origin, end + 1)
        left = bisect_right(cuts, hit.start(), key=folded_length) - 1
        right = bisect_left(cuts, hit.end(), key=folded_length)
        return origin + left, origin + right


def _tool_match_excerpt(text: str, query: str, index: int, *, state=None) -> tuple[str, str, str] | None:
    """只传当前命中附近的原文，供单行工具或截短的结果预览补显。"""
    window = state.pop("_search_tool_window", None) if state else None
    if not text or not query or index < 0:
        return None
    needle = query.casefold()
    if not isinstance(window, _ToolMatchWindow) or window.text is not text or window.needle != needle:
        window = _ToolMatchWindow(text, needle)
    span = window.span(index)
    if span is None:
        return None
    if state is not None:
        state["_search_tool_window"] = window
    left, right = span
    # 多行日志只留相邻行，切换命中时不会额外撑开几屏。
    before = "\n".join(text[max(0, left - 80) : left].rsplit("\n", 2)[-2:])
    after = "\n".join(text[right : right + 80].split("\n", 2)[:2])
    if len(before) < left:
        before = "…" + before
    if right + len(after) < len(text):
        after += "…"
    return before, text[left:right], after


def search_highlight_script(
    query: str, index: int, tool_call_id: str | int | None = None, tool_text: str = "", *, owner=None
) -> str:
    state = getattr(owner, "__dict__", {})
    excerpt = _tool_match_excerpt(tool_text if tool_call_id is not None else "", query, index, state=state)
    if excerpt:
        # JS 正则无法表示 ß → ss 等多码位折叠。此后即便命中文字相同，序号也可能已错位。
        window = state["_search_tool_window"]
        if len(query) != len(window.needle) or (window.expanded_from is not None and index >= window.expanded_from):
            excerpt = (*excerpt, True)
    return f"{_SEARCH_JS}({json.dumps(query)}, {index}, {json.dumps(tool_call_id)}, {json.dumps(excerpt)})"


# 正式卡片随骨架加载，避免首次查找时插入样式表使整篇重新计算样式。
# 旧卡片和独立 WebView 仍由查找脚本按需补上同一份规则。
FIND_COLORS_CSS = (
    "[data-dfx-find-whole]{background:#ffe08a!important;color:#1f2937!important}"
    "[data-dfx-find-whole][data-dfx-find-active]{background:#ffad42!important}"
)


_SEARCH_JS = r"""((q, index, toolId, excerpt) => {
    const root = document.body;
    if (!root) return null;
    const cache = root._dfxFindWindow;
    const intact = cache && !cache.observer.takeRecords().length;
    let first = Math.max(0, index - 128), headCount = 0;
    if (root._dfxFindExcerpt) {
        const line = root._dfxFindExcerpt;
        const saved = intact && cache.excerpt;
        // 连续定位尚未呈现的日志时，只换摘录。真实正文到达或被动高亮范围变化后重新查找。
        if (saved && excerpt && cache.query === q && cache.tool === toolId && index >= saved.count
                && Math.min(first, saved.count + 1) === saved.first) {
            saved.mark.textContent = excerpt[1];
            line.replaceChildren(excerpt[0], saved.mark, excerpt[2]);
            cache.observer.takeRecords();
            return position(saved.mark);
        }
        line.remove();
        delete root._dfxFindExcerpt;
        if (typeof reportGroupHeightAfterLayout === 'function') reportGroupHeightAfterLayout();
    }
    function position(mark) {
        reveal(mark);
        mark.scrollIntoView?.({block: 'center'});
        // 整卡模式下，Servo 可能用负的 body.top 只绘制当前一段。
        // Qt 需要相对整张 viewer 的距离，内层代码块自己的滚动仍计入落点。
        const top = mark.getBoundingClientRect().top;
        return document.documentElement.classList.contains('dfx-full-card')
            ? top - root.getBoundingClientRect().top : top;
    }
    function highlight(mark, selected) {
        if (!mark.hasAttribute('data-dfx-find-whole')) {
            mark.style.background = selected ? '#ffad42' : '#ffe08a';
        }
        if (selected) mark.dataset.dfxFindActive = 'true';
        else mark.removeAttribute('data-dfx-find-active');
    }
    // 同一条回复内反复查找时只移动当前高亮。新文本、工具正文或整卡替换后作废。
    let previous = null;
    if (cache) {
        // 切出回复只撤掉当前强调。首轮批量标记和切回时的首次定位也可共用这一组节点。
        let next = index < 0 ? null : cache.hits.get(index);
        // 网页正则与正文 casefold 的命中顺序可能不同，不能把下一项当成当前项。
        if (next && excerpt && (excerpt[3] || next.map(mark => mark.textContent).join('') !== excerpt[1])) {
            next = undefined;
        }
        if (intact && !cache.excerpt && cache.query === q && cache.tool === toolId && next !== undefined) {
            if (next !== cache.current) {
                if (cache.current) for (const mark of cache.current) highlight(mark, false);
                if (next) for (const mark of next) highlight(mark, true);
                cache.current = next;
            }
            return next ? position(next[0]) : null;
        }
        cache.observer.disconnect();
        delete root._dfxFindWindow;
        // 高密度纯文本的父节点原来只有一个文本子节点。内容没变时一次还原，
        // 避免逐一拆掉数百处标记再 normalize。含链接或发生过流式更新仍按节点清理。
        if (intact && cache.plain) {
            // 现读合并后的文本，避免缓存另一份完整长日志。
            const text = cache.plain.textContent;
            cache.plain.textContent = text;
            root._dfxFindDirty = false;
        } else if (intact) {
            // 仅清理本次实际改动的节点，包括被上限截断的片段和其他工具的被动高亮。
            previous = cache.marks;
        }
    }
    // 大部分卡片没有命中，不为首次查询或反复清空遍历整个 DOM。
    // 标记随正文变化仍可能保留，因此清理标志与会失效的定位窗口分开。
    if (root._dfxFindDirty) {
        const parents = new Set();
        for (const mark of previous || root.querySelectorAll('mark.dfx-find-hit,[data-dfx-find-whole]')) {
            if (mark.hasAttribute('data-dfx-find-whole')) {
                mark.removeAttribute('data-dfx-find-whole');
                mark.removeAttribute('data-dfx-find-active');
            } else {
                parents.add(mark.parentNode);
                mark.replaceWith(...mark.childNodes);
            }
        }
        parents.forEach(parent => parent.normalize());
        root._dfxFindDirty = false;
    }
    if (!q) return null;

    function reveal(element) {
        const panel = element.closest('.dfx-group-body');
        if (panel && panel.hasAttribute('data-group-hidden')) {
            const button = panel.previousElementSibling;
            const root = document.getElementById('content-placeholder');
            button?.setAttribute('aria-expanded', 'true');
            root?._groupOverrides?.set(button?.dataset.groupStart, true);
            panel.removeAttribute('data-group-hidden');
            if (panel.hasAttribute('data-live')) window._requestLazyToolBodiesIn?.(panel);
        }
        const section = element.closest('#tool-section');
        if (section) {
            section.dataset.collapsed = 'false';
            document.getElementById('tool-separator')?.setAttribute('aria-expanded', 'true');
        }
        for (let el = element; el; el = el.parentElement) {
            if (el.tagName === 'DETAILS') el.open = true;
            if (!el.matches('.cm-collapsible')) continue;
            if (typeof syncExpandedAttrs === 'function') syncExpandedAttrs(el, true);
            else el.dataset.expanded = 'true';
            const body = el.querySelector('.cm-collapsible__body');
            if (body) Object.assign(body.style, {height: 'auto', opacity: '1', overflow: ''});
        }
        if (typeof reportGroupHeightAfterLayout === 'function') reportGroupHeightAfterLayout();
    }

    let target = null;
    if (index >= 0 && toolId !== null) {
        const tools = Array.from(root.querySelectorAll('.tool-block'));
        target = typeof toolId === 'number' ? tools[toolId] : tools.find(el => el.dataset.toolCallId === toolId);
        if (!target) return null;
        reveal(target);
        if (target.dataset.lazyBody === '1') {
            window._requestToolBodyFor?.(target, true);
            return null;
        }
    }

    // 工具结果可能只渲染了标题或开头。已加载的正文优先，只有当前项缺失时才补一段纯文本。
    function showExcerpt() {
        if (!target || !excerpt) return null;
        const line = document.createElement('div');
        line.className = 'dfx-find-excerpt';
        line.style.cssText = 'margin:4px 10px 8px;padding:6px 10px;background:var(--panel-soft);'
            + 'border-radius:6px;line-height:1.5;white-space:pre-wrap;overflow-wrap:anywhere';
        const mark = document.createElement('mark');
        mark.style.color = '#1f2937';
        mark.textContent = excerpt[1];
        highlight(mark, true);
        line.append(excerpt[0], mark, excerpt[2]);
        const body = target.querySelector('.cm-collapsible__body,.tool-block__body');
        if (body) body.append(line);
        else target.after(line);
        root._dfxFindExcerpt = line;
        if (index >= count) remember({mark, count, first: Math.min(first, count + 1)});
        return position(mark);
    }

    // 同一个段落内允许跨链接、强调和代码着色节点，块之间不能拼出命中。
    const re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'giu');
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node, lastBlock, text = '';
    const parts = [];
    // 索引只统计消息正文和工具结果，思考和操作标题不能占用正文的命中序号。
    const skipSelector = 'script,style,button,textarea,input,summary,.tool-block__header,.args-key,[aria-hidden="true"],'
        + '[data-block-kind="reasoning"],.think-block,.think-compact,.tool-body-heading,.tool-result-title,.tool-result-preview';
    const blocks = new Set(['P','DIV','LI','TD','TH','PRE','H1','H2','H3','H4','H5','H6','BLOCKQUOTE']);
    const skip = new Set(), tools = new Map(), results = new Set(), args = new Set();
    const seen = new Set();
    // 靠前的命中只检查走到的祖先。远端或稀疏命中改用批量查询，避免逐个解析着色节点。
    function classify(el) {
        if (el.matches(skipSelector)) skip.add(el);
        const cls = el.classList;
        if (cls.contains('tool-block')) tools.set(el, !!el.querySelector('.result-row'));
        if (cls.contains('result-row')) results.add(el);
        if (cls.contains('args-value') && el.matches('.result-row .args-value')) args.add(el);
    }
    function scanStructure() {
        for (const el of root.querySelectorAll(skipSelector + ',.tool-block,.result-row,.args-value')) classify(el);
        bulk = true;
    }
    let bulk = false;
    if (target || index >= 512) scanStructure();
    const required = Math.max(0, index - 128) + 256;
    let checkpoint = target ? Infinity : 512;
    walk: while ((node = walker.nextNode())) {
        const parent = node.parentElement;
        if (!parent) continue;
        let tool = null, block = null, result = false;
        for (let el = parent; el; el = el.parentElement) {
            if (!bulk && !seen.has(el)) {
                seen.add(el);
                classify(el);
            }
            if (skip.has(el)) continue walk;
            if (!block && blocks.has(el.tagName) && el !== root) block = el;
            if (!tool && tools.has(el)) tool = el;
            if (results.has(el)) result = true;
        }
        if (args.has(parent) && parent.querySelector('details')) continue;
        if (tools.get(tool) && !result) continue;
        // 工具和正文的匹配编号相互独立，不能用混合前缀的命中总数提前结束。
        if (tool) checkpoint = Infinity;
        if (!bulk && seen.size >= 512) scanStructure();
        if (block !== lastBlock) text += '\n';
        lastBlock = block;
        // Servo 的 Text.length 需按 UTF-16 计算。长日志不可在每次命中时重新跨 DOM 读取。
        const source = node.data;
        parts.push({node, source, start: text.length, eligible: tool === target});
        text += source;
        if (parts.length === checkpoint) {
            checkpoint *= 2;
            let found = 0;
            while (found < required && re.test(text)) found++;
            re.lastIndex = 0;
            if (found === required) break;
        }
    }

    // 每个文本节点独立替换，避免 Range.extractContents 拆开链接、丢失事件监听器。
    // 常见单字在长日志里可能出现数万次。仅构造一小段标记，仍逐项计数，
    // 当前项跨越多个内联元素时，保留其所有片段。
    let count = 0, painted = 0, active = null, match = re.exec(text);
    const hits = new Map(), marks = [];
    let pieces = [], plain = null;
    if (!match) return showExcerpt();
    // 单段日志首尾回绕时复用同一批标记。总数仍限 256，工具及跨节点命中按连续片段处理。
    if (parts.length === 1 && !target && parts[0].eligible) {
        if (index >= 256) {
            headCount = 32;
        } else if (index < 32 && text.length <= 131072) {
            // 首次高亮也可能马上按 Shift+Enter。只对有界短文本预数，超出预算照常只画开头。
            const resume = re.lastIndex;
            let total = 1;
            while (total <= 16384 && re.test(text)) total++;
            re.lastIndex = resume;
            if (total > 256 && total <= 16384) {
                headCount = 224;
                first = total - 32;
            }
        }
    }
    // 同一批命中复用样式，避免每个标记在 Servo 中重复解析颜色。
    const passive = document.createElement('mark');
    passive.className = 'dfx-find-hit';
    passive.style.color = '#1f2937';
    highlight(passive, false);
    // 长段落内插入 mark 会让 Servo 对整段重新断行。独占内联元素的完整命中
    // 可直接给原元素着色，保留其样式、事件和文本节点。部分匹配仍按片段标记。
    const dense = parts.length >= 512;
    let colorsReady = document.getElementById('dfx-find-colors');
    const inline = new Set(['B', 'STRONG', 'I', 'EM', 'SPAN', 'CODE']);
    for (const {node, source, start, eligible} of parts) {
        const end = start + source.length;
        if (!match || (painted >= 256 && count > index)) break;
        if (match.index >= end) continue;
        let replacement = null;
        let pos = 0;
        while (match && match.index < end) {
            if (painted >= 256 && count > index) break;
            // 仅跳过完整落在本节点的命中，跨节点匹配仍逐片处理。
            if (eligible && count >= headCount && count < first && match.index >= start) {
                while (count < first && match && re.lastIndex <= end) {
                    count++;
                    match = re.exec(text);
                }
                if (!match || match.index >= end) break;
            }
            const from = Math.max(0, match.index - start);
            const to = Math.min(source.length, re.lastIndex - start);
            const selected = eligible && count === index && (!excerpt || (!excerpt[3] && match[0] === excerpt[1]));
            if (!selected && (painted >= 256 || (count >= headCount && count < first))) {
                pieces = []; // 上限可能刚好落在一个跨节点匹配的中间。
                if (re.lastIndex > end) break;
                if (eligible) count++;
                match = re.exec(text);
                continue;
            }
            if (!painted) root._dfxFindDirty = true;
            painted++;
            const parent = node.parentElement;
            const whole = dense && match.index === start && re.lastIndex === end && inline.has(parent.tagName)
                && parent.childNodes.length === 1;
            let mark;
            if (whole) {
                if (!colorsReady) {
                    const style = document.createElement('style');
                    style.id = 'dfx-find-colors';
                    style.textContent = __DFX_FIND_COLORS__;
                    document.head.append(style);
                    colorsReady = true;
                }
                mark = parent;
                mark.setAttribute('data-dfx-find-whole', '');
            } else {
                mark = passive.cloneNode(false);
                mark.textContent = source.slice(from, to);
            }
            marks.push(mark);
            if (selected) {
                highlight(mark, true);
                if (!active) active = mark;
            }
            if (eligible) {
                pieces.push(mark);
                if (re.lastIndex <= end) {
                    hits.set(count, pieces);
                    pieces = [];
                }
            }
            // 着色代码和强调文字常整段命中，可直接替换这一个文本节点。
            if (whole) {
                if (eligible) count++;
                match = re.exec(text);
                break;
            }
            if (!from && to === source.length) replacement = mark;
            else {
                if (!replacement) replacement = document.createDocumentFragment();
                if (from > pos) replacement.append(source.slice(pos, from));
                replacement.append(mark);
            }
            pos = to;
            if (re.lastIndex > end) break;
            if (eligible) count++;
            match = re.exec(text);
        }
        if (!replacement) continue;
        if (pos < source.length) replacement.append(source.slice(pos));
        if (parts.length === 1 && painted >= 16 && node.parentNode.childNodes.length === 1) {
            plain = node.parentNode;
        }
        node.replaceWith(replacement);
    }
    function remember(excerpt = null) {
        if (typeof MutationObserver !== 'function') return;
        // 一旦内容发生变化就释放节点引用，不能把流式更新前的旧 DOM 留到下一次查找。
        const observer = new MutationObserver(() => {
            observer.disconnect();
            if (root._dfxFindWindow?.observer === observer) delete root._dfxFindWindow;
        });
        observer.observe(root, {
            subtree:true, childList:true, characterData:true, attributes:true,
            attributeFilter:['class', 'aria-hidden', 'data-block-kind', 'data-tool-call-id', 'data-lazy-body']
        });
        root._dfxFindWindow = {query:q, tool:toolId, hits, marks, current:hits.get(index) || null, observer, plain, excerpt};
    }
    if (hits.size && (index < 0 || (active && hits.has(index)))) remember();
    return active ? position(active) : showExcerpt();
})""".replace("__DFX_FIND_COLORS__", json.dumps(FIND_COLORS_CSS))
