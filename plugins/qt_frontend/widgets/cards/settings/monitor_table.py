"""监控表格：按实际视口分配列宽，避免系统表头和选中调色板覆盖主题。"""

from functools import lru_cache

from PyQt5.QtCore import QEvent, QRectF, Qt, QVariantAnimation
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QHeaderView, QStyle, QStyledItemDelegate

from ....utils.design_tokens import Colors, opaque_surface_color, qcolor_from_token, readable_text_on
from ....utils.motion import Animations, retarget


@lru_cache(maxsize=8)
def _palette(primary, accent, surface, hover):
    """缓存当前主题的只读颜色，表格与详情使用同一组前景和选中底色。"""
    light = qcolor_from_token(primary).lightness() < 128
    selection = opaque_surface_color(accent, 25 if light else 42, surface)
    return {
        "alert": QColor("#b54708" if light else "#ffc077"),
        "ok": QColor("#147459" if light else "#64d8af"),
        "muted": opaque_surface_color(primary, 175, surface),
        "accent": QColor(readable_text_on(selection.name(), accent, 3.0)),
        "header": opaque_surface_color(primary, 10, surface),
        "selection": selection,
        "hover": qcolor_from_token(hover),
        "primary": qcolor_from_token(primary),
    }


def _tone(role):
    return _palette(Colors.TEXT_PRIMARY, Colors.TEXT_ACCENT, Colors.CARD_BG.format(alpha=255), Colors.HOVER_BG)[role]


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
    def __init__(self, table):
        super().__init__(table)
        self._level = 1.0
        self._motion = QVariantAnimation(self)
        self._motion.valueChanged.connect(self._repaint_row)

    def _repaint_row(self, level):
        self._level = level
        table = self.parent()
        row = table.currentRow()
        if row >= 0:
            table.viewport().update(0, table.rowViewportPosition(row), table.viewport().width(), table.rowHeight(row))

    def select_row(self):
        # 选中逻辑即时生效，短竖线与补全列表使用相同节奏。连按方向键只更新最新行。
        table = self.parent()
        if table.isVisible() and table.currentRow() >= 0 and retarget(
            self._motion, 0.0, 1.0, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER
        ):
            self._repaint_row(0.0)
        else:
            self.finish_motion()

    def finish_motion(self):
        self._motion.stop()
        self._level = 1.0

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        selected = option.state & QStyle.State_Selected
        col = index.column()
        if selected:
            painter.setOpacity(0.55 + 0.45 * self._level)
            painter.fillRect(rect, _tone("selection"))
            painter.setOpacity(1.0)
            if col == 0:
                height = (rect.height() - 14) * (0.5 + 0.5 * self._level)
                rail = QRectF(rect.left() + 3, rect.top() + (rect.height() - height) / 2, 3, height)
                painter.setRenderHint(painter.Antialiasing)
                painter.setBrush(_tone("accent"))
                painter.setPen(Qt.NoPen)
                painter.drawRoundedRect(rail, 1.5, 1.5)
        elif option.state & QStyle.State_MouseOver:
            painter.fillRect(rect, _tone("hover"))
        text = index.data() or ""
        role = index.data(Qt.UserRole + 1)
        ink = _tone(role or "primary")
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
