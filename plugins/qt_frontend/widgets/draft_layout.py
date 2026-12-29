"""长草稿先显示文末。全文始终保存在原 QTextDocument，随后分批排版上方段落。"""

from collections.abc import Callable
from time import perf_counter
from typing import cast

from PyQt5.QtCore import QPoint, Qt, QTimer
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QTextEdit

# 只在完整段落的边界分批。Qt 的字符位置使用 UTF-16 单位。
_CHUNK = 10240
# 输入区最高 300px，首帧给文末留足一屏及数行滚动余量。
_FIRST_ROWS = 24
_INITIAL_ROWS = 128


class DraftLayout(QTimer):
    """仅在恢复长草稿时创建。前缀排版不产生编辑、撤销或草稿保存事件。"""

    def __init__(self, edit: QTextEdit) -> None:
        super().__init__(edit)
        self.setTimerType(Qt.TimerType.PreciseTimer)
        self.setInterval(1)
        self.timeout.connect(self._step)
        self.tail_row = 0
        self._hidden_start = self._tail_start = 0
        self.loading_text: str | None = None
        self._rows = _INITIAL_ROWS
        self._mention_rows = 0
        doc = edit.document()
        assert doc is not None
        doc.contentsChange.connect(self._changed)
        edit.cursorPositionChanged.connect(self._check_cursor)
        bar = edit.verticalScrollBar()
        assert bar is not None
        bar.sliderMoved.connect(self._slider_moved)

    @property
    def _edit(self) -> QTextEdit:
        return cast(QTextEdit, self.parent())

    def replace(self, insert: Callable[[str], None], text: str) -> None:
        self.stop()
        self._hidden_start = self.tail_row = 0
        self.loading_text = text
        self._rows = _INITIAL_ROWS
        try:
            insert(text)
        finally:
            self.loading_text = None
        if self.tail_row and self._edit.isVisible():
            self.start()

    def commit_mentions(self, cursor: QTextCursor, rows: int) -> None:
        """回填时整批还原行内引用。Qt 在 endEditBlock 时才合并通知坐标变化。"""
        self._mention_rows = rows
        try:
            cursor.endEditBlock()
        finally:
            self._mention_rows = 0

    def _changed(self, position: int, removed: int, added: int) -> None:
        if self.loading_text is not None and added:
            # 在 Qt 的首次布局之前折起离屏段落。首批同时限制段数和字符量。
            doc = self._edit.document()
            assert doc is not None
            first = doc.findBlock(max(0, doc.characterCount() - _CHUNK))
            self.tail_row = max(first.blockNumber(), doc.blockCount() - _FIRST_ROWS)
            block = doc.begin()
            for _ in range(self.tail_row):
                block.setVisible(False)
                block = block.next()
            self._tail_start = block.position()
        elif self.tail_row and position < self._tail_start:
            doc = self._edit.document()
            assert doc is not None
            if not self._hidden_start and self._mention_rows == doc.blockCount():
                # 同一轮回填只改变行内长度，即使首尾都有引用，隐藏段落的块号仍然有效。
                self._tail_start = doc.findBlockByNumber(self.tail_row).position()
            elif position + removed < self._hidden_start:
                # 跳至开头后继续输入，两个边界按 Qt 的 UTF-16 长度一起移动。
                self._hidden_start += added - removed
                self._tail_start += added - removed
                self.tail_row = doc.findBlock(self._tail_start).blockNumber()
            else:
                # 全选覆盖、清空或跨边界编辑后，旧块号已失效。
                self.stop()
                self.tail_row = 0
                start = min(self._hidden_start, position)
                end = min(doc.characterCount(), self._tail_start + added - removed)
                block = doc.findBlock(start)
                while block.isValid() and block.position() < end:
                    block.setVisible(True)
                    block = block.next()
                doc.markContentsDirty(start, max(0, end - start))

    def _slider_moved(self, value: int) -> None:
        # 用户主动拖到顶端时优先给出文首，不移动编辑光标。布局自身的范围变化不触发此信号。
        if value == 0 and self.tail_row and not self._hidden_start and self.loading_text is None:
            self._reveal(0, forward=True)
            bar = self._edit.verticalScrollBar()
            assert bar is not None
            bar.setValue(0)

    def _check_cursor(self) -> None:
        if not self.tail_row or self.loading_text is not None or self._mention_rows:
            return
        edit = self._edit
        cursor = edit.textCursor()
        if self._hidden_start <= cursor.position() < self._tail_start:
            # Home 后先排前几屏，继续留出处理按键的时间。
            self._reveal(cursor.blockNumber(), forward=True)
            edit.ensureCursorVisible()

    def _reveal(self, row: int, *, forward: bool) -> None:
        doc = self._edit.document()
        assert doc is not None
        if forward:
            start = self._hidden_start
            block = doc.findBlock(start)
            limit = min(self._tail_start, doc.findBlockByNumber(row).position() + _CHUNK)
            last = min(self.tail_row, row + 64, max(row + 1, doc.findBlock(limit).blockNumber()))
            end = self._hidden_start = doc.findBlockByNumber(last).position()
        else:
            block = doc.findBlockByNumber(row)
            end = self._tail_start
            start = self._tail_start = block.position()
            self.tail_row = row
        if self._hidden_start == self._tail_start:
            self.tail_row = 0
            self.stop()
        while block.isValid() and block.position() < end:
            block.setVisible(True)
            block = block.next()
        doc.markContentsDirty(start, end - start)

    def _step(self) -> None:
        edit = self._edit
        if not self.tail_row or not edit.isVisible():
            self.stop()
            return
        doc = edit.document()
        bar = edit.verticalScrollBar()
        assert doc is not None and bar is not None
        started = perf_counter()
        top = bar.value()
        gap = bar.maximum() - top
        # 同时限制段数和字符量，避免日志里偶尔出现的长行拖慢一拍。
        at_head = self._hidden_start and (
            not top or edit.cursorForPosition(QPoint(4, 8)).position() < self._hidden_start
        )
        if at_head:
            self._reveal(doc.findBlock(self._hidden_start).blockNumber(), forward=True)
        else:
            first = doc.findBlock(max(self._hidden_start, self._tail_start - _CHUNK))
            self._reveal(max(self.tail_row - self._rows, first.blockNumber()), forward=False)
        layout = doc.documentLayout()
        assert layout is not None
        layout.blockBoundingRect(doc.lastBlock())
        # 增量可能发生在当前视口的任一侧，保持用户最近一次手动滚动后的阅读位置。
        bar.setValue(top if at_head else bar.maximum() - gap)
        # 文末向上补排时，慢批减量，轻载逐步恢复。每次重排有固定开销，避免切得过碎。
        if not at_head:
            elapsed = perf_counter() - started
            if elapsed > 0.008:
                self._rows = max(64, self._rows // 2)
            elif elapsed < 0.005:
                self._rows = min(192, self._rows + 32)
