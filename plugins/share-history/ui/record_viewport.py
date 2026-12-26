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
        self._window = None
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

    def reading_position(self):
        """记住首条可见记录和行内偏移。滚动条显隐会改变换行，不能只存像素。"""
        bar = self._scroll.verticalScrollBar()
        if bar.maximum() > 0 and bar.value() == bar.maximum():
            return (-1, 0)
        first = max(0, bisect_right(self._offsets, bar.value()) - 1)
        return first, bar.value() - self._offsets[first]

    def set_records(self, records, empty_text="", *, position=None):
        self._records = list(records)
        self._empty.setText(empty_text)
        self._empty.setVisible(not records)
        self._index_rows()
        self._layout_rows(anchor=position or (0, -6))

    def refresh_style(self, theme):
        for row in self._rows.values():
            row.refresh_theme(theme)
        self._empty.setStyleSheet(
            f"color: {theme['tcs']}; background: transparent; padding: 20px;"
            f"font-family: '{theme['ff']}'; font-size: {theme['fs']}px;"
        )
        anchor = self.reading_position()
        self._estimate = max(96, 68 + 2 * theme["fs"])
        self._sizes.clear()
        self._index_rows()
        self._layout_rows(anchor=anchor)

    def _index_rows(self):
        heights = (self._sizes.get(id(record), self._estimate) + self._GAP for record in self._records)
        self._offsets = list(accumulate(heights, initial=6))
        self._window = None

    def _layout_rows(self, *_args, anchor=None):
        if self._busy:
            return
        self._busy = True
        try:
            self._place(anchor)
        finally:
            self._busy = False

    def _place(self, anchor):
        viewport = self._scroll.viewport()
        bar = self._scroll.verticalScrollBar()
        width, height = viewport.width(), viewport.height()
        if width <= 0 or height <= 0:
            return
        first, offset = anchor if anchor is not None else self.reading_position()
        if width != self.width():
            self._sizes.clear()
            self._index_rows()
        end = max(0, self._offsets[-1] + 4 - height)
        at_end = first == -1 or first >= len(self._records)
        top = end if at_end else max(0, min(self._offsets[first] + offset, end))
        first = max(0, bisect_right(self._offsets, top) - 1)
        # 保留首条可见记录在视口里的偏移，补测上一行时正文不会跟着移动。
        offset = top - self._offsets[first]
        start = max(0, first - 2)
        stop = min(len(self._records), bisect_right(self._offsets, top + height) + 2)
        window = (start, stop, width, height)
        if anchor is None and self._window == window:
            return  # 同一组可见行内，QScrollArea 自行滚动即可。
        row_width = max(1, width - 2 * self._INSET)
        records = self._records[start:stop]
        # 先保留仍在显示范围内的控件。搜索、清空搜索时保留之前的页，便于返回。
        active = {id(rec): self._rows.pop(id(rec), None) for rec in records}
        reusable = list(self._rows) if anchor is None else []
        measured = False
        for rec in records:
            key = id(rec)
            row = active[key]
            if row is None:
                for old_key in reusable:
                    if self._rows[old_key].try_reuse(rec):
                        row = self._rows.pop(old_key)
                        reusable.remove(old_key)
                        break
                else:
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
        self._window = window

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
