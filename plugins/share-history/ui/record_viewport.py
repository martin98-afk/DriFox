"""按真实行高定位分享记录。每行仍使用原生按钮，滚动区保留完整行程。"""

from bisect import bisect_right
from itertools import accumulate

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtWidgets import QAbstractButton, QLabel, QWidget


class RecordViewport(QWidget):
    """缓存当前页和相邻行，下载中的行由原任务继续持有。"""

    _GAP = 4
    _INSET = 8

    def __init__(self, scroll, make_row):
        super().__init__()
        self._scroll = scroll
        self._make_row = make_row
        self._records = []
        self._rows = {}
        self._sizes = {}
        self._offsets = [0]
        self._busy = False
        self._estimate = 96
        self._order = ()
        self._empty = QLabel(self)
        self._empty.setAlignment(Qt.AlignCenter)
        self._empty.setWordWrap(True)
        self._empty.hide()
        self.setStyleSheet("background: transparent;")
        scroll.setWidgetResizable(False)
        scroll.setWidget(self)
        scroll.viewport().installEventFilter(self)
        scroll.verticalScrollBar().valueChanged.connect(self._layout_rows)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Resize, QEvent.Show):
            self._layout_rows()
        return False

    def reset_records(self, records):
        self._sizes.clear()
        # 刷新时把仍在下载的行绑定到同一条记录，避免再发第二个下载。
        downloading = {}
        for key, row in list(self._rows.items()):
            if row._download_worker is not None:
                downloading[row._record.get("id")] = row
            else:
                del self._rows[key]
                row.hide()
                row.deleteLater()
        for index, record in enumerate(records):
            row = downloading.get(record.get("id"))
            if row is not None and row._record == record:
                records[index] = row._record

    def set_records(self, records, empty_text="", *, position=0):
        self._records = list(records)
        self._empty.setText(empty_text)
        self._empty.setVisible(not records)
        self._index_rows()
        self._layout_rows(position)

    def refresh_style(self, theme):
        self._empty.setStyleSheet(
            f"color: {theme['tcs']}; background: transparent; padding: 20px;"
            f"font-family: '{theme['ff']}'; font-size: {theme['fs']}px;"
        )
        self._estimate = max(96, 68 + 2 * theme["fs"])
        self._sizes.clear()
        self._index_rows()
        self._layout_rows()

    def _index_rows(self):
        heights = (self._sizes.get(id(record), self._estimate) + self._GAP for record in self._records)
        self._offsets = list(accumulate(heights, initial=6))

    def _layout_rows(self, position=None):
        if self._busy:
            return
        self._busy = True
        try:
            self._place(position)
        finally:
            self._busy = False

    def _place(self, position):
        viewport = self._scroll.viewport()
        bar = self._scroll.verticalScrollBar()
        width, height = viewport.width(), viewport.height()
        if width <= 0 or height <= 0:
            return
        if width != self.width():
            self._sizes.clear()
            self._index_rows()
        top = bar.value() if position is None else position
        at_end = top > 0 and top == bar.maximum()
        top = max(0, min(top, self._offsets[-1] + 4 - height))
        first = max(0, bisect_right(self._offsets, top) - 1)
        # 保留首条可见记录在视口里的偏移，补测上一行时正文不会跟着移动。
        offset = top - self._offsets[first]
        start = max(0, first - 2)
        stop = min(len(self._records), bisect_right(self._offsets, top + height) + 2)
        row_width = max(1, width - 2 * self._INSET)
        active = {}
        measured = False
        for index in range(start, stop):
            rec = self._records[index]
            key = id(rec)
            row = self._rows.pop(key, None)
            if row is None:
                row = self._make_row(rec, self)
            active[key] = row
            if key not in self._sizes:
                row.ensurePolished()
                layout = row.layout()
                self._sizes[key] = max(layout.totalMinimumSize().height(), layout.totalHeightForWidth(row_width))
                measured = True
        if measured:
            self._index_rows()
        # 清空筛选或向回滚动时可直接复用刚离开的行。隐藏行不参与布局和键盘导航。
        for key, row in list(self._rows.items()):
            row.hide()
            if len(self._rows) > 12 and row._download_worker is None:
                del self._rows[key]
                row.deleteLater()
        self._rows.update(active)

        self.resize(width, max(height, self._offsets[-1] + 4))
        self._empty.setGeometry(self.rect())
        bar.setValue(bar.maximum() if at_end else self._offsets[first] + offset)
        order = tuple(active)
        for index, (key, row) in enumerate(active.items(), start):
            row.setGeometry(self._INSET, self._offsets[index], row_width, self._sizes[key])
            row.show()
        if self._order == order:
            return
        self._order = order
        previous = None
        for row in active.values():
            for button in row.findChildren(QAbstractButton):
                if button.isEnabled() and button.focusPolicy() & Qt.TabFocus:
                    if previous is not None:
                        QWidget.setTabOrder(previous, button)
                    previous = button
