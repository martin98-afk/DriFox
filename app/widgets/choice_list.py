"""短菜单共用的单选列表，焦点标记只在相邻行间平移。"""

from PyQt5.QtCore import QEvent, QRect, QRectF, Qt, QVariantAnimation
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QListWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolTip

from app.utils.design_tokens import Animations, Colors, qcolor_from_token
from app.utils.motion import retarget
from app.utils.utils import get_icon


class _ChoiceRow(QStyledItemDelegate):
    """右侧勾表示已生效的选项，左侧短线表示按回车将选择的行。"""

    def __init__(self, parent: "ChoiceList"):
        super().__init__(parent)
        self._checked_role = parent.checked_role

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, opt, index)
        if index.data(self._checked_role):
            rect = opt.rect
            get_icon("check").paint(painter, QRect(rect.right() - 24, rect.center().y() - 7, 14, 14))

    def helpEvent(self, event, view, option, index):
        # 大列表只在指针停留时测量当前行。禁用原因、路径等业务提示仍优先展示。
        if (
            event is not None
            and view is not None
            and event.type() == QEvent.Type.ToolTip
            and index.isValid()
            and not index.data(Qt.ItemDataRole.ToolTipRole)
        ):
            text = index.data(Qt.ItemDataRole.DisplayRole) or ""
            if option.fontMetrics.horizontalAdvance(text) > option.rect.width() - 60:
                QToolTip.showText(event.globalPos(), text, view.viewport(), option.rect)
                return True
        return super().helpEvent(event, view, option, index)


class ChoiceList(QListWidget):
    """等高行只测量一次。高亮和键盘选择立即生效，动效不参与布局。"""

    def __init__(self, parent=None, *, checked_role=Qt.ItemDataRole.UserRole):
        super().__init__(parent)
        self.checked_role = checked_role
        self.setItemDelegate(_ChoiceRow(self))
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(self.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._search_rows = None
        self._index_connected = False
        self._mark_y = None
        self._slide = QVariantAnimation(self)
        self._slide.valueChanged.connect(self._move_mark)
        self.currentItemChanged.connect(self._on_choice_changed)
        bar = self.verticalScrollBar()
        if bar is not None:
            bar.valueChanged.connect(self._snap_mark)

    def _invalidate_search(self):
        self._search_rows = None

    def filter_rows(self, query: str, *, keep_current=False) -> int:
        """同步筛选，回车总是选择最新匹配。动态成员、异步分支入列后重新取文本。"""
        if not self._index_connected:
            model = self.model()
            assert model is not None
            for signal in (
                model.dataChanged,
                model.rowsInserted,
                model.rowsRemoved,
                model.rowsMoved,
                model.layoutChanged,
                model.modelReset,
            ):
                signal.connect(self._invalidate_search)
            self._index_connected = True
        if self._search_rows is None:
            self._search_rows = []
            for index in range(self.count()):
                item = self.item(index)
                if item is None:
                    continue
                self._search_rows.append((item, item.text().casefold(), bool(item.data(self.checked_role))))
        needle = query.strip().casefold()
        current = self.currentItem() if keep_current else None
        first = checked = None
        count = 0
        for item, text, preferred in self._search_rows:
            hidden = needle not in text
            if hidden != item.isHidden():
                item.setHidden(hidden)
            if not hidden:
                count += 1
                if first is None:
                    first = item
                if preferred:
                    checked = item
        if current is None or current.isHidden():
            self.setCurrentItem(checked or first)
        self._snap_mark()
        return count

    def _on_choice_changed(self, current, previous):
        if not self.isVisible() or current is None or previous is None or previous.isHidden():
            self._snap_mark()
            return
        before = self.visualItemRect(previous)
        after = self.visualItemRect(current)
        # 过滤后、跨页或滚动时不在无关行上扫过。
        viewport = self.viewport()
        if (
            viewport is None
            or before.isEmpty()
            or after.isEmpty()
            or not viewport.rect().contains(after)
            or abs(before.center().y() - after.center().y()) > after.height() + 1
        ):
            self._snap_mark()
            return
        start = self._mark_y if self._mark_y is not None else before.center().y()
        self._mark_y = start
        if not retarget(
            self._slide,
            start,
            after.center().y(),
            duration=Animations.HOVER_MS,
            curve=Animations.EASE_HOVER,
            on_finished=self._snap_mark,
        ):
            self._snap_mark()

    def _move_mark(self, y):
        previous = self._mark_y
        self._mark_y = y
        viewport = self.viewport()
        if previous is not None and viewport is not None:
            # 只失效短线扫过的区域，避免整列触发行委托绘制。
            top = int(min(previous, y)) - 11
            viewport.update(0, top, 6, int(max(previous, y)) + 12 - top)

    def _snap_mark(self):
        if self._mark_y is not None:
            self._slide.stop()
            self._mark_y = None
            viewport = self.viewport()
            if viewport is not None:
                viewport.update(0, 0, 6, viewport.height())

    def hideEvent(self, a0):
        self._snap_mark()
        super().hideEvent(a0)

    def resizeEvent(self, e):
        self._snap_mark()
        super().resizeEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        current = self.currentItem()
        if current is None or current.isHidden() or not current.isSelected():
            return
        row = self.visualItemRect(current)
        if row.isEmpty():
            return
        y = self._mark_y if self._mark_y is not None else row.center().y()
        height = min(18, row.height() * 0.5)
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
        painter.drawRoundedRect(QRectF(3, y - height / 2, 2.5, height), 1.25, 1.25)
        painter.end()
