"""监控表格：按实际视口分配列宽，避免系统表头和选中调色板覆盖主题。"""

from PyQt5.QtCore import QEvent, QRectF, Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QHeaderView, QStyle, QStyledItemDelegate

from ....utils.design_tokens import Colors, _rgba_to_qcolor


def _tone(role):
    light = _rgba_to_qcolor(Colors.TEXT_PRIMARY).lightness() < 128
    palette = {
        'alert': ('#b54708', '#ffc077'), 'ok': ('#147459', '#64d8af'),
        'muted': ('#647184', '#afb9c9'), 'accent': ('#2863b2', '#91bffa'),
        'header': ('#f2f5f8', '#30343c'), 'selection': ('#eaf3ff', '#253c55'),
    }
    return QColor(palette[role][0 if light else 1])


class MonitorHeader(QHeaderView):
    def __init__(self, table):
        super().__init__(Qt.Horizontal, table)
        self.setMinimumSectionSize(24)
        self.setSectionResizeMode(QHeaderView.Fixed)
        self.setHighlightSections(False)
        table.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.Resize and obj is self.parentWidget().viewport():
            self.fit(event.size().width())
        return super().eventFilter(obj, event)

    def fit(self, width):
        if not self.count():
            return
        self.setSectionResizeMode(0, QHeaderView.Stretch)
        unit = self.fontMetrics().horizontalAdvance('表')
        sizes = {1: 5 * unit + 26, 2: 2 * unit + 24, 3: 2 * unit + 24,
                 4: 5 * unit + 16, 5: 6 * unit + 16, 6: 4 * unit + 16}
        remaining = width - max(150, unit * 10)
        for col in (1, 4, 3, 2, 5, 6):
            size = sizes[col]
            visible = remaining >= size or col == 1
            self.setSectionHidden(col, not visible)
            if visible:
                self.resizeSection(col, size)
                remaining -= size

    def paintSection(self, painter, rect, index):  # noqa: N802
        painter.save()
        painter.fillRect(rect, _tone('header'))
        painter.setPen(_tone('muted'))
        painter.setFont(self.font())
        align = Qt.AlignLeft if index == 0 else Qt.AlignHCenter
        painter.drawText(rect.adjusted(14 if not index else 0, 0, 0, 0), align | Qt.AlignVCenter,
                         self.model().headerData(index, Qt.Horizontal))
        painter.restore()


class MonitorCell(QStyledItemDelegate):
    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        selected = option.state & QStyle.State_Selected
        col = index.column()
        if selected:
            painter.fillRect(rect, _tone('selection'))
            if col == 0:
                painter.fillRect(rect.left(), rect.top() + 6, 3, rect.height() - 12, _tone('accent'))
        elif option.state & QStyle.State_MouseOver:
            painter.fillRect(rect, _rgba_to_qcolor(Colors.HOVER_BG))
        text = index.data() or ''
        role = index.data(Qt.UserRole + 1)
        ink = _tone(role) if role else _rgba_to_qcolor(Colors.TEXT_PRIMARY)
        font = option.font
        font.setBold(bool(selected and col == 0))
        painter.setFont(font)
        painter.setPen(ink)
        if col == 1:
            painter.setRenderHint(painter.Antialiasing)
            capsule = QRectF(rect)
            capsule.setSize(QRectF(0, 0, painter.fontMetrics().horizontalAdvance(text) + 20,
                                   painter.fontMetrics().height() + 6).size())
            capsule.moveCenter(QRectF(rect).center())
            tint = QColor(ink)
            tint.setAlpha(25)
            painter.setBrush(tint)
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(capsule, 7, 7)
            painter.setPen(ink)
        area = rect.adjusted(14, 0, -6, 0) if not col else rect
        align = Qt.AlignLeft if not col else Qt.AlignHCenter
        painter.drawText(area, align | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(text, Qt.ElideRight, area.width()))
        painter.restore()
