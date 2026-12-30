"""页面与插件共用的网格菜单。按钮只覆盖视口和缓冲区，键盘使用完整条目序号。"""

from collections.abc import Callable
from dataclasses import dataclass

from PyQt5.QtCore import QRect, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QCursor, QFont, QIcon, QPainter, QPen
from PyQt5.QtWidgets import QFrame, QGridLayout, QPushButton, QScrollArea, QToolButton, QWidget

from ..utils.design_tokens import (
    Colors,
    ControlMetrics,
    get_unified_scrollbar_style,
    qcolor_from_token,
    scale_font_size,
)
from ..utils.motion import Animations, retarget
from ..utils.scroll_tuning import install_fast_wheel
from ..utils.appearance import get_icon, get_unified_font
from .rounded_menu import RoundedMenu
from .simple_hover_tooltip import install_hover_tooltip, set_initial_hover_text


@dataclass
class GridEntry:
    icon: QIcon | Callable[[], QIcon | None] | None
    title: str
    key: object
    closable: bool = False


class _GridCell(QToolButton):
    """保留按钮原生点击和辅助功能，动效仅改变底色，不移动图标或文本。"""

    def __init__(self, menu):
        super().__init__(menu._content)
        self._menu = menu
        self._stacked = menu._stacked
        self._motion = None
        self._level = 0.0
        self._close_button = None
        self.entry = None
        self.keyboard = False
        self._key_tint = False
        self.setFont(menu._cell_font)
        self.setObjectName("pluginGridCell" if self._stacked else "pageGridCell")
        self.setToolButtonStyle(Qt.ToolButtonTextUnderIcon if self._stacked else Qt.ToolButtonTextBesideIcon)
        side = 22 if self._stacked else 18
        self.setIconSize(QSize(side, side))
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(self._activate)
        if self._stacked:
            self.setContextMenuPolicy(Qt.NoContextMenu)
            self.installEventFilter(menu)

    def bind(self, entry, width, current):
        if self.entry is entry and self.width() == width and self.property("current") == current:
            return
        if self.entry is not entry:
            # 关掉中间页时下一页留在同一格，不会再收到 Enter，底色应接续。
            if self._menu._hover_cell is self and self.visibleRegion().contains(self.mapFromGlobal(QCursor.pos())):
                self.keyboard = self._key_tint = False
            else:
                self._reset_feedback()
            # 按住后滚动复用格子，松手不能触发新条目。
            self.setDown(False)
            if self._close_button:
                self._close_button.setDown(False)
            self.entry = entry
            self.setText(entry.title)
            self.setAccessibleName(entry.title)
            set_initial_hover_text(self, entry.title)
            self.setProperty("pluginPayload" if self._stacked else "tabId", entry.key)
            if callable(entry.icon):
                # 图标可能来自插件目录，只读取进入可见区的条目。缓存跟随本次弹窗。
                entry.icon = entry.icon()
            self.setIcon(entry.icon if entry.icon and not entry.icon.isNull() else self._menu._fallback_icon)
        self.setProperty("current", current)
        self.setFixedSize(width, self._menu.CELL_H)
        if entry.closable and self._close_button is None:
            close = self._close_button = QPushButton(self._menu._close_icon, "", self)
            close.setObjectName("pageGridClose")
            close.setFocusPolicy(Qt.NoFocus)
            close.setIconSize(QSize(12, 12))
            close.setFixedSize(16, 16)
            close.setCursor(Qt.PointingHandCursor)
            close.clicked.connect(self._close_page)
        if self._close_button:
            if self._close_button.isHidden() == entry.closable:
                self._close_button.setVisible(entry.closable)
            self._close_button.setAccessibleName("关闭" + entry.title)
            self._close_button.move(width - 20, 4)
        self.update()

    def _activate(self):
        if self.entry is not None:
            self._menu._pick(self.entry.key)

    def _close_page(self):
        if self.entry is not None and self.entry.closable:
            self._menu._close(self.entry.key)

    def _frame(self, value):
        self._level = value
        self.update()

    def _reset_feedback(self):
        if self._motion is not None:
            self._motion.stop()
        self._level = 0.0
        self.keyboard = False
        self._key_tint = False

    def set_keyboard(self, active):
        if self.keyboard == active:
            return
        # 焦点框随方向键立即移动，底色与鼠标共用一次可折返的过渡。
        self.keyboard = active
        highlighted = active or self._menu._hover_cell is self
        if highlighted:
            self._key_tint = active
        self._hover(float(highlighted))
        self.update()

    def _hover(self, target):
        if self._motion is None and target and Animations.motion_enabled():
            self._motion = QVariantAnimation(self)
            self._motion.valueChanged.connect(self._frame)
        if self._motion is None or not retarget(
            self._motion,
            self._level,
            target,
            duration=round(Animations.HOVER_MS * abs(target - self._level)),
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
        ):
            self._frame(target)

    def enterEvent(self, event):
        if handler := install_hover_tooltip(self):
            handler.eventFilter(self, event)
        super().enterEvent(event)
        self._menu._set_hover_cell(self)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self._menu._hover_cell is self:
            self._menu._set_hover_cell(None)

    def hideEvent(self, event):
        if self._menu._hover_cell is self:
            self._menu._hover_cell = None
        self._reset_feedback()
        super().hideEvent(event)

    def paintEvent(self, event):
        if self.entry is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = ControlMetrics.RADIUS
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        current = self.property("current")
        if current:
            painter.setBrush(qcolor_from_token(Colors.TAB_ACTIVE_BG))
            painter.drawRoundedRect(rect, radius, radius)
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(3, rect.center().y() - 8, 2.5, 16), 1.25, 1.25)
            font = painter.font()
            font.setWeight(QFont.DemiBold)
            painter.setFont(font)
        if self._level or self.isDown() or self.keyboard:
            tint = qcolor_from_token(Colors.HOVER_BG)
            if self._key_tint or self.isDown():
                tint = qcolor_from_token(Colors.TEXT_ACCENT)
                tint.setAlpha(40 if self.isDown() else round(22 * self._level))
            else:
                tint.setAlphaF(tint.alphaF() * self._level)
            if self.keyboard:
                painter.setPen(QPen(accent, 1.5))
            painter.setBrush(tint)
            painter.drawRoundedRect(rect, radius, radius)
        size = self.iconSize().width()
        if self._stacked:
            top = (self.height() - size - 5 - painter.fontMetrics().height()) // 2
            icon = QRect((self.width() - size) // 2, top, size, size)
            label = self.rect().adjusted(6, top + size + 5, -6, -top)
            alignment = Qt.AlignCenter
        else:
            icon = QRect(7, (self.height() - size) // 2, size, size)
            label = self.rect().adjusted(icon.right() + 4, 0, -21 if self.entry.closable else -7, 0)
            alignment = Qt.AlignVCenter | Qt.AlignLeft
        self.icon().paint(painter, icon)
        painter.setPen(qcolor_from_token(Colors.TEXT_PRIMARY))
        text = painter.fontMetrics().elidedText(self.text(), Qt.ElideRight, label.width())
        painter.drawText(label, alignment | Qt.TextSingleLine, text)


class GridMenu(RoundedMenu):
    """小网格保持整组按钮，大网格只在跨行时换绑可见区。"""

    def _setup_grid(self, panel, entries, *, columns, stacked, limit, current=None):
        self._entries = entries
        self._current = current
        self._stacked = stacked
        self._limit = max(self.CELL_H, limit)
        self._index = next((i for i, entry in enumerate(entries) if entry.key == current), -1)
        self._keyboard = False
        self._hover_cell = None
        self._cells = []
        self._start = 0
        self._fallback_icon = get_icon("工具")
        self._close_icon = get_icon("关闭") if not stacked else None
        self._cell_font = get_unified_font()
        self._cell_font.setPixelSize(scale_font_size(12 if stacked else 11))
        self._content = QWidget()
        self._grid = None
        self._step = self.CELL_H + self.GAP
        self._visible_rows = (self._limit + self.GAP) // self._step
        self._area = None
        # 本次弹窗内只会减少条目。能完整显示时跳过滚动条、滚轮过滤器及其样式。
        if len(entries) <= self._visible_rows * columns:
            return self._content
        area = self._area = QScrollArea(panel)
        area.setFrameShape(QFrame.NoFrame)
        area.setWidgetResizable(True)
        area.setFocusPolicy(Qt.NoFocus)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        install_fast_wheel(area, native_scrollbar=False)
        area.verticalScrollBar().setAutoFillBackground(False)
        area.verticalScrollBar().setStyleSheet(get_unified_scrollbar_style(6))
        area.setWidget(self._content)
        # 透出外层圆角面板，避免系统的默认列表底色覆盖深色主题。
        area.viewport().setAutoFillBackground(False)
        self._content.setAutoFillBackground(False)
        area.verticalScrollBar().valueChanged.connect(self._sync_grid)
        return area

    def _size_grid(self, columns, width):
        if self._grid is not None and self._cols != columns:
            for slot, cell in enumerate(self._cells):
                self._grid.addWidget(cell, slot // columns, slot % columns)
        self._cols = columns
        self._cell_width = width
        rows = (len(self._entries) + columns - 1) // columns
        height = max(0, rows * self._step - self.GAP)
        # 弹窗首帧只显示完整行，滚轮仍按像素平移。
        visible = self._visible_rows
        count = len(self._entries)
        # 常用的小型插件菜单保留每个按钮的身份，滚动时无需换绑提示和右键目标。
        self._capacity = count if self._stacked and count <= 24 else min(count, (visible + 3) * columns)
        if self._grid is None and not self._cells and self._capacity == count:
            grid = self._grid = QGridLayout(self._content)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(self.GAP)
            grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self._content.setFixedHeight(height)
        offset = 0
        if self._area is not None:
            self._area.setFixedHeight(min(height, visible * self._step - self.GAP))
            offset = self._area.verticalScrollBar().value()
        self._sync_grid(offset, force=True)
        return height > self._limit

    def _sync_grid(self, offset, *, force=False):
        first = max(0, offset // self._step - 1) * self._cols
        last = max(0, len(self._entries) - self._capacity)
        start = min(first, (last + self._cols - 1) // self._cols * self._cols)
        if not force and start == self._start:
            self._sync_hover()
            return
        # 固定行高的大网格按条目绝对位置摆放。跨行时只把离开缓冲区的格子
        # 转到另一端，重叠行连同图标、提示和位置保持不动。
        delta = start - self._start
        self._start = start
        if not force and abs(delta) < self._capacity:
            self._cells = self._cells[delta:] + self._cells[:delta]
        while len(self._cells) > self._capacity:
            cell = self._cells.pop()
            if self._grid is not None:
                self._grid.removeWidget(cell)
            cell.hide()
            cell.deleteLater()
        for slot in range(self._capacity):
            if slot == len(self._cells):
                self._cells.append(_GridCell(self))
                if self._grid is not None:
                    self._grid.addWidget(self._cells[slot], slot // self._cols, slot % self._cols)
            cell = self._cells[slot]
            if start + slot >= len(self._entries):
                cell.hide()
                cell.entry = None
                cell.setProperty("pluginPayload" if self._stacked else "tabId", None)
                continue
            entry = self._entries[start + slot]
            if not force and cell.entry is entry:
                continue
            if self._grid is None:
                row, col = divmod(start + slot, self._cols)
                if self.isRightToLeft():
                    col = self._cols - 1 - col
                cell.move(col * (self._cell_width + self.GAP), row * self._step)
            cell.bind(entry, self._cell_width, entry.key == self._current)
            cell.set_keyboard(self._keyboard and self._index == start + slot)
            if cell.isHidden():
                cell.show()
        if self._grid is not None and self.isVisible():
            self._grid.activate()
        self._sync_hover()

    def _set_hover_cell(self, cell):
        old = self._hover_cell
        if old is cell:
            return
        self._hover_cell = cell
        if old is not None and not old.keyboard:
            old._hover(0.0)
        if cell is not None and not cell.keyboard:
            cell._key_tint = False
            cell._hover(1.0)

    def _sync_hover(self):
        # 滚动时光标可以静止，Qt 不一定发出 Enter/Leave。仅命中测试一次，
        # 包括按钮右上的关闭子控件，不遍历整屏格子。
        if not self.isVisible() or (self._hover_cell is None and not self.underMouse()):
            return
        hit = self.childAt(self.mapFromGlobal(QCursor.pos()))
        if isinstance(hit, QPushButton):
            hit = hit.parentWidget()
        self._set_hover_cell(hit if isinstance(hit, _GridCell) else None)

    def leaveEvent(self, event):
        self._set_hover_cell(None)
        super().leaveEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self._index >= 0:
            self._reveal_index()

    def _reveal_index(self):
        if self._area is not None:
            bar = self._area.verticalScrollBar()
            top = self._index // self._cols * self._step
            bar.setValue(min(top, max(bar.value(), top + self.CELL_H - self._area.viewport().height())))
        for slot, cell in enumerate(self._cells):
            selected = self._keyboard and self._start + slot == self._index
            cell.set_keyboard(selected)

    def _index_visible(self):
        # 视口外仍可能有一行缓冲按钮，仅凭索引或 isVisible 会误触。
        slot = self._index - self._start
        if not 0 <= slot < len(self._cells):
            return False
        cell = self._cells[slot]
        return cell.entry is not None and cell.visibleRegion().contains(cell.rect().center())

    def _navigation_start(self, forward):
        if self._area is None:
            return 0 if forward else len(self._entries) - 1
        # 滚走原焦点后，正向从当前屏首个完整行开始，反向从末行开始。
        top = self._area.verticalScrollBar().value()
        if forward:
            row = (top + self._step - 1) // self._step
            return min(len(self._entries) - 1, row * self._cols)
        bottom = top + self._area.viewport().height()
        rows = (bottom + self.GAP) // self._step
        return min(len(self._entries), rows * self._cols) - 1

    def keyPressEvent(self, event):
        key = event.key()
        count = len(self._entries)
        page = self._visible_rows * self._cols
        moves = {
            Qt.Key_Right: 1,
            Qt.Key_Left: -1,
            Qt.Key_Down: self._cols,
            Qt.Key_Up: -self._cols,
            Qt.Key_PageDown: page,
            Qt.Key_PageUp: -page,
        }
        if count and key in (*moves, Qt.Key_Home, Qt.Key_End):
            if key == Qt.Key_Home:
                self._index = 0
            elif key == Qt.Key_End:
                self._index = count - 1
            elif not self._index_visible():
                self._index = self._navigation_start(moves[key] > 0)
            else:
                self._index = min(count - 1, max(0, self._index + moves[key]))
            self._keyboard = True
            self._reveal_index()
            event.accept()
        elif key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and self._keyboard and 0 <= self._index < count:
            event.accept()
            if self._index_visible():
                self._pick(self._entries[self._index].key)
        else:
            super().keyPressEvent(event)
