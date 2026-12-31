"""长草稿先排视口，再分批排版离屏段落。始终在原 QTextDocument 上保留全文。"""

from collections.abc import Callable
from itertools import pairwise
from time import perf_counter
from typing import cast

from PyQt5.QtCore import QPoint, Qt, QTimer
from PyQt5.QtGui import QTextCursor, QTextDocument
from PyQt5.QtWidgets import QTextEdit

# 只在完整段落的边界分批。Qt 的字符位置使用 UTF-16 单位。
_CHUNK = 10240
# 输入区最高 300px，首帧给视口留足一屏及数行滚动余量。
_FIRST_ROWS = 24
_INITIAL_ROWS = 128


class DraftLayout(QTimer):
    """待排版区间用左闭右开的段号表示。视口与编辑光标可以处于不同位置。"""

    def __init__(self, edit: QTextEdit) -> None:
        super().__init__(edit)
        self.setTimerType(Qt.TimerType.PreciseTimer)
        self.setInterval(1)
        self.timeout.connect(self._step)
        self._hidden: list[tuple[int, int]] = []
        self.loading_text: str | None = None
        self._show_tail = True
        self._rows = _INITIAL_ROWS
        self._mention_rows = 0
        doc = edit.document()
        assert doc is not None
        self._count = doc.blockCount()
        edit.cursorPositionChanged.connect(self._check_cursor)
        bar = edit.verticalScrollBar()
        assert bar is not None
        bar.sliderMoved.connect(self._slider_moved)

    @property
    def _edit(self) -> QTextEdit:
        return cast(QTextEdit, self.parent())

    @property
    def tail_row(self) -> int:
        """已连续排版的文末区域起点。全文就绪时为 0，文末仍待排时为总段数。"""
        return self._hidden[-1][1] if self._hidden else 0

    def replace(self, insert: Callable[[str], None], text: str, *, show_tail: bool) -> None:
        self.stop()
        self._hidden.clear()
        self._show_tail = show_tail
        self.loading_text = text
        self._rows = _INITIAL_ROWS
        try:
            insert(text)
        finally:
            self.loading_text = None
        if self._hidden and self._edit.isVisible():
            self.start(1)

    def commit_mentions(self, cursor: QTextCursor, rows: int) -> None:
        """回填时整批还原行内引用。Qt 在 endEditBlock 时才合并通知坐标变化。"""
        self._mention_rows = rows
        try:
            cursor.endEditBlock()
        finally:
            self._mention_rows = 0

    @staticmethod
    def _visible(doc: QTextDocument, start: int, end: int, show: bool) -> None:
        block = doc.findBlockByNumber(start)
        for _ in range(start, end):
            block.setVisible(show)
            block = block.next()

    def _focus(self, doc: QTextDocument, *positions: int) -> None:
        """保留阅读位置和插入光标附近的段落。Qt 随后会按新宽度或新正文布局。"""
        pending = []
        start = 0
        for position in sorted(positions):
            row = doc.findBlock(position).blockNumber()
            first = max(row + 1 - _FIRST_ROWS, doc.findBlock(max(0, position - _CHUNK)).blockNumber())
            if start < first:
                pending.append((start, first))
            limit = min(doc.characterCount() - 1, position + _CHUNK)
            start = min(row + _FIRST_ROWS, doc.findBlock(limit).blockNumber() + 1)
        if start < self._count:
            pending.append((start, self._count))

        # 新旧区间的端点把文档切成若干段。连拖时只更新显隐发生变化的几段。
        edges = sorted({edge for span in self._hidden + pending for edge in span})
        for first, last in pairwise(edges):
            was_hidden = any(a <= first < b for a, b in self._hidden)
            hidden = any(a <= first < b for a, b in pending)
            if was_hidden != hidden:
                self._visible(doc, first, last, not hidden)
        self._hidden = pending

    def before_resize(self) -> tuple[QTextCursor, int] | None:
        edit = self._edit
        doc = edit.document()
        bar = edit.verticalScrollBar()
        viewport = edit.viewport()
        assert doc is not None and bar is not None and viewport is not None
        if self.loading_text is not None or not bar.maximum() or bar.isSliderDown():
            return None
        # 阅读时优先保持屏内光标，否则以顶部文字为锚。另保留离屏光标，
        # 以便用户立即输入或按 Ctrl+End 时，Qt 能找到它的实际位置。
        anchor = edit.textCursor()
        caret = anchor.position()
        if bar.value() == bar.maximum() and doc.lastBlock().isVisible():
            anchor.movePosition(QTextCursor.MoveOperation.End)
        elif not anchor.block().isVisible() or not edit.cursorRect(anchor).intersects(viewport.rect()):
            anchor = edit.cursorForPosition(QPoint(2, 1))
        top = edit.cursorRect(anchor).top()
        self._focus(doc, caret, anchor.position())
        return anchor, top

    def after_resize(self, anchor: QTextCursor, top: int) -> None:
        edit = self._edit
        bar = edit.verticalScrollBar()
        doc = edit.document()
        viewport = edit.viewport()
        assert doc is not None and bar is not None and viewport is not None
        layout = doc.documentLayout()
        assert layout is not None
        # 窄窗换行后，Qt 可能要到下一拍才把估算范围换成实际高度。
        # 此时仅视口和光标区参与排版，先同步范围，避免文末定位被旧上限截断。
        bar.setMaximum(max(0, layout.documentSize().toSize().height() - viewport.height()))
        if anchor.atEnd():
            bar.setValue(bar.maximum())
        else:
            bar.setValue(bar.value() + edit.cursorRect(anchor).top() - top)
        # 连拖期间合并补排，最后一次调宽后再恢复逐拍补排。
        if self._hidden:
            self.start(32)
        else:
            self.stop()

    def on_contents_change(self, doc: QTextDocument, position: int, added: int) -> None:
        previous, self._count = self._count, doc.blockCount()
        if self.loading_text is not None and added:
            # 普通 setPlainText 保留原生文首光标，撤回消息随后还会移至文末。
            end = doc.characterCount() - 1
            if self._show_tail:
                self._focus(doc, end)
            else:
                self._focus(doc, 0, end)
        elif self._hidden and doc.isEmpty():
            self._hidden.clear()
            self.stop()
        elif self._hidden and self._mention_rows != self._count:
            # 编辑区两边的隐藏段落按段号平移。跨边界替换只展开受影响的块，
            # 保持用户在文中换行、撤销或全选覆盖时仍能继续输入。
            first = doc.findBlock(position).blockNumber()
            last = doc.findBlock(min(position + added, doc.characterCount() - 1)).blockNumber()
            delta = self._count - previous
            pending = []
            for start, end in self._hidden:
                if start < first:
                    pending.append((start, min(first, end)))
                if end + delta > last + 1:
                    pending.append((max(last + 1, start + delta), end + delta))
                if first < end and start + delta <= last:
                    self._visible(doc, first, last + 1, True)
            self._hidden = pending
            if not pending:
                self.stop()

    def _slider_moved(self, value: int) -> None:
        # 用户主动拖至边缘时优先给出首尾，不移动编辑光标。
        if not self._hidden or self.loading_text is not None:
            return
        bar = self._edit.verticalScrollBar()
        assert bar is not None
        if value == 0:
            self._reveal_near(0)
            bar.setValue(0)
        elif value == bar.maximum():
            self._reveal_near(self._count - 1)
            bar.setValue(bar.maximum())

    def _check_cursor(self) -> None:
        if not self._hidden or self.loading_text is not None or self._mention_rows:
            return
        edit = self._edit
        if self._reveal_near(edit.textCursor().blockNumber()):
            edit.ensureCursorVisible()

    def _reveal_near(self, row: int) -> bool:
        for index, (start, end) in enumerate(self._hidden):
            if start <= row < end:
                doc = self._edit.document()
                assert doc is not None
                pos = doc.findBlockByNumber(row).position()
                left = doc.findBlock(max(0, pos - _CHUNK)).blockNumber()
                right = doc.findBlock(min(doc.characterCount() - 1, pos + _CHUNK)).blockNumber()
                self._reveal(index, max(start, row - 32, left), min(end, row + 64, right + 1))
                return True
        return False

    def _reveal(self, index: int, first: int, last: int) -> None:
        doc = self._edit.document()
        assert doc is not None
        start, end = self._hidden[index]
        self._hidden[index : index + 1] = [(a, b) for a, b in ((start, first), (last, end)) if a < b]
        if not self._hidden:
            self.stop()
        self._visible(doc, first, last, True)
        pos = doc.findBlockByNumber(first).position()
        limit = doc.findBlockByNumber(last).position() if last < self._count else doc.characterCount()
        doc.markContentsDirty(pos, limit - pos)

    def _step(self) -> None:
        edit = self._edit
        if not self._hidden or not edit.isVisible():
            self.stop()
            return
        if self.interval() != 1:
            self.setInterval(1)
        doc = edit.document()
        bar = edit.verticalScrollBar()
        assert doc is not None and bar is not None
        started = perf_counter()
        # 初始滚动范围有时是估算值。按实际文字位置补偿增量，不能按范围差回推。
        anchor = edit.cursorForPosition(QPoint(4, 8))
        top = edit.cursorRect(anchor).top()
        row = anchor.blockNumber()
        # 优先补排靠近阅读位置的区间。每批同时限制段数和字符量，长行至少推进一段。
        index = min(range(len(self._hidden)), key=lambda i: min(abs(row - edge) for edge in self._hidden[i]))
        start, end = self._hidden[index]
        if row < start:
            pos = doc.findBlockByNumber(start).position()
            limit = doc.findBlock(min(doc.characterCount() - 1, pos + _CHUNK)).blockNumber()
            self._reveal(index, start, min(end, start + self._rows, max(start + 1, limit)))
        else:
            pos = doc.findBlockByNumber(end).position() if end < self._count else doc.characterCount()
            limit = doc.findBlock(max(0, pos - _CHUNK)).blockNumber()
            self._reveal(index, max(start, end - self._rows, limit), end)
        layout = doc.documentLayout()
        assert layout is not None
        layout.blockBoundingRect(doc.lastBlock())
        bar.setValue(bar.value() + edit.cursorRect(anchor).top() - top)
        elapsed = perf_counter() - started
        if elapsed > 0.008:
            self._rows = max(64, self._rows // 2)
        elif elapsed < 0.005:
            self._rows = min(192, self._rows + 32)
