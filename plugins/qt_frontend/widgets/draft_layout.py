"""长草稿先显示文末。全文始终保存在原 QTextDocument，随后分批排版上方段落。"""

from PyQt5.QtCore import QPoint, QTimer, Qt


class DraftLayout(QTimer):
    """仅在恢复长草稿时创建。前缀排版不产生编辑、撤销或草稿保存事件。"""

    def __init__(self, edit):
        super().__init__(edit)
        self.setTimerType(Qt.PreciseTimer)
        self.setInterval(1)
        self.timeout.connect(self._step)
        self.pending = 0
        self._begin = self._position = 0
        self._loading = False
        edit.document().contentsChange.connect(self._changed)
        edit.cursorPositionChanged.connect(self._check_cursor)

    def replace(self, insert, text):
        self.stop()
        self._begin = self.pending = 0
        self._loading = True
        try:
            insert(text)
        finally:
            self._loading = False
        if self.pending and self.parent().isVisible():
            self.start()

    def _changed(self, position, removed, added):
        if self._loading and added:
            # 在 Qt 的首次布局之前折起离屏段落。至少保留三屏，普通上滚无需等待。
            doc = self.parent().document()
            self.pending = max(0, doc.blockCount() - 64)
            block = doc.begin()
            for _ in range(self.pending):
                block.setVisible(False)
                block = block.next()
            self._position = block.position()
        elif self.pending and position < self._position:
            doc = self.parent().document()
            if position + removed < self._begin:
                # 跳至开头后继续输入，两个边界按 Qt 的 UTF-16 长度一起移动。
                self._begin += added - removed
                self._position += added - removed
                self.pending = doc.findBlock(self._position).blockNumber()
            else:
                # 全选覆盖、清空或跨边界编辑后，旧块号已失效。
                self.stop()
                self.pending = 0
                start = min(self._begin, position)
                end = min(doc.characterCount(), self._position + added - removed)
                block = doc.findBlock(start)
                while block.isValid() and block.position() < end:
                    block.setVisible(True)
                    block = block.next()
                doc.markContentsDirty(start, max(0, end - start))

    def _check_cursor(self):
        if not self.pending or self._loading:
            return
        edit = self.parent()
        cursor = edit.textCursor()
        if self._begin <= cursor.position() < self._position:
            # Home 后先排前几屏，继续留出处理按键的时间。
            self._reveal(cursor.blockNumber(), forward=True)
            edit.ensureCursorVisible()

    def _reveal(self, row, *, forward):
        doc = self.parent().document()
        if forward:
            start = self._begin
            block = doc.findBlock(start)
            last = min(self.pending, row + 64)
            end = self._begin = doc.findBlockByNumber(last).position()
        else:
            block = doc.findBlockByNumber(row)
            end = self._position
            start = self._position = block.position()
            self.pending = row
        if self._begin == self._position:
            self.pending = 0
            self.stop()
        while block.isValid() and block.position() < end:
            block.setVisible(True)
            block = block.next()
        doc.markContentsDirty(start, end - start)

    def _step(self):
        edit = self.parent()
        if not self.pending or not edit.isVisible():
            self.stop()
            return
        doc = edit.document()
        bar = edit.verticalScrollBar()
        gap = bar.maximum() - bar.value()
        # 同时限制段数和字符量，避免日志里偶尔出现的长行拖慢一拍。
        at_head = self._begin and (not bar.value() or edit.cursorForPosition(QPoint(4, 8)).position() < self._begin)
        if at_head:
            self._reveal(doc.findBlock(self._begin).blockNumber(), forward=True)
        else:
            first = doc.findBlock(max(self._begin, self._position - 8192))
            self._reveal(max(self.pending - 192, first.blockNumber()), forward=False)
        doc.documentLayout().blockBoundingRect(doc.lastBlock())
        if not at_head:
            # 增量发生在阅读位置之前，保留用户最近一次手动滚动后的距离。
            bar.setValue(bar.maximum() - gap)
