"""已打开插件卡片的换位把手。只在实际拖动时创建落点提示层。"""

from PyQt5.QtCore import QEvent, QPoint, QRect, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QHoverEvent, QKeyEvent, QPainter, QPen
from PyQt5.QtWidgets import QApplication, QWidget

from app.utils.design_tokens import Colors


class _DockPreview(QWidget):
    """落点绘制和命中共用同一组矩形，不接管底下控件的鼠标事件。"""

    _labels = {"left": "左侧", "right": "右侧", "full": "聊天区", "bottom": "下方"}

    def __init__(self, window):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(window.rect())
        self.target = ""
        self.show()
        self.raise_()

    def _zones(self):
        w, h = self.width(), self.height()
        side, split = w // 4, h * 2 // 3
        return {
            "left": QRect(0, 0, side, h),
            "right": QRect(w - side, 0, side, h),
            "full": QRect(side, 0, w - 2 * side, split),
            "bottom": QRect(side, split, w - 2 * side, h - split),
        }

    def point_at(self, global_pos: QPoint) -> str:
        pos = self.mapFromGlobal(global_pos)
        target = next((name for name, rect in self._zones().items() if rect.contains(pos)), "")
        if self.target != target:
            self.target = target
            self.update()
        return target

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(9, 17, 31, 78))
        font = self.font()
        font.setPixelSize(14)
        font.setBold(True)
        painter.setFont(font)
        accent = QColor(Colors.TEXT_ACCENT)
        for name, zone in self._zones().items():
            active = self.target == name
            tint = QColor(accent if active else Qt.GlobalColor.white)
            tint.setAlpha(48 if active else 12)
            painter.setBrush(tint)
            painter.setPen(QPen(accent if active else QColor(255, 255, 255, 105), 2 if active else 1))
            painter.drawRoundedRect(zone.adjusted(6, 6, -6, -6), 16, 16)

            label = self._labels[name]
            if active and zone.width() > 176:
                label = "松开移到" + label
            width = painter.fontMetrics().horizontalAdvance(label) + 60
            chip = QRect(0, 0, width, 38)
            chip.moveCenter(zone.center())
            painter.setPen(QPen(accent if active else QColor(255, 255, 255, 55), 1))
            painter.setBrush(QColor(21, 29, 44, 244))
            painter.drawRoundedRect(chip, 12, 12)
            # 方位示意图，亮起的区域即将接收卡片。
            icon = QRect(chip.x() + 14, chip.y() + 12, 19, 14)
            painter.setPen(QPen(QColor(215, 226, 242), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(icon, 2, 2)
            cell = icon.adjusted(2, 2, -2, -2)
            if name == "left":
                cell.setWidth(5)
            elif name == "right":
                cell.setLeft(cell.right() - 4)
            elif name == "bottom":
                cell.setTop(cell.bottom() - 3)
            painter.fillRect(cell, accent if active else QColor(215, 226, 242))
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(
                chip.adjusted(42, 0, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label
            )


class CardDockHandle(QWidget):
    """只占卡片顶边的一小段，不劫持 Web 文本拖选、滚动或工作台标签排序。"""

    moveRequested = pyqtSignal(str)

    def __init__(self, card: QWidget):
        # 主窗在 ChildAdded 时决定是否接管顶行拖动，必须在挂到父级前声明。
        super().__init__()
        self._exclude_title_drag = True
        self.setParent(card)
        self._near_top = False
        self._keyboard_focus = False
        self._start: QPoint | None = None
        self._preview: _DockPreview | None = None
        self.setFixedSize(48, 14)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName("移动插件")
        self.setToolTip("拖动切换位置，按 Esc 取消\n方向键可移到左侧、右侧、下方，↑ 移到聊天区")
        # 控件保留 Tab 次序。收起时既不绘制，也不占用下层的鼠标热区。
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        card.setAttribute(Qt.WidgetAttribute.WA_Hover)
        card.installEventFilter(self)
        self.move((card.width() - self.width()) // 2, 0)
        self.show()

    def _sync_grip(self):
        reveal = self._near_top or self._keyboard_focus or self._start is not None
        if reveal:
            # 插件可能在 showEvent 后才创建 Web 视图，或让堆叠布局中的当前页置顶。
            self.raise_()
        transparent = Qt.WidgetAttribute.WA_TransparentForMouseEvents
        if self.testAttribute(transparent) == reveal:
            self.setAttribute(transparent, not reveal)
            self.update()

    def focusInEvent(self, a0):
        self._keyboard_focus = a0 is not None and a0.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason
        )
        self._sync_grip()

    def focusOutEvent(self, a0):
        self._keyboard_focus = False
        self._sync_grip()

    def eventFilter(self, a0, a1):
        if a1 is None:
            return False
        obj, event = a0, a1
        kind = event.type()
        if obj is self.parentWidget() and isinstance(obj, QWidget):
            if kind in (QEvent.Type.Show, QEvent.Type.Resize):
                self.move((obj.width() - self.width()) // 2, 0)
            elif kind in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove) and isinstance(event, QHoverEvent):
                near_top = 0 <= event.pos().y() < 48
                if near_top or self._near_top:
                    self._near_top = near_top
                    self._sync_grip()
            elif kind in (QEvent.Type.Leave, QEvent.Type.HoverLeave, QEvent.Type.Hide):
                self._near_top = False
                self._sync_grip()
        if self._start is not None:
            if kind == QEvent.Type.WindowDeactivate and obj is self.window():
                self._cancel()
            elif (
                kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and isinstance(event, QKeyEvent)
                and event.key() == Qt.Key.Key_Escape
            ):
                if kind == QEvent.Type.KeyPress:
                    self._cancel()
                event.accept()
                return True
        return False

    def paintEvent(self, a0):
        if self.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if self.underMouse() or self.hasFocus() or self._start is not None:
            painter.setBrush(QColor(Colors.TEXT_ACCENT))
            painter.drawRoundedRect(3, 0, 42, 13, 6, 6)
            painter.setBrush(QColor(Colors.BUTTON_TEXT_ON_ACCENT))
            for x in range(13, 36, 5):
                for y in (4, 8):
                    painter.drawEllipse(x, y, 2, 2)
        else:
            ink = QColor(Colors.TEXT_PRIMARY)
            ink.setAlpha(92)
            painter.setBrush(ink)
            painter.drawRoundedRect(8, 4, 32, 4, 2, 2)

    def enterEvent(self, a0):
        self.update()

    def leaveEvent(self, a0):
        self.update()

    def keyPressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        targets: dict[int, str] = {
            Qt.Key.Key_Left: "left",
            Qt.Key.Key_Right: "right",
            Qt.Key.Key_Down: "bottom",
            Qt.Key.Key_Up: "full",
        }
        if event.key() in targets and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            self.moveRequested.emit(targets[event.key()])
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = event.globalPos()
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
            self._sync_grip()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()

    def mouseMoveEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if self._start is None:
            return
        if int(event.buttons() & Qt.MouseButton.LeftButton) == 0:
            self._cancel()
            return
        if self._preview is None:
            if (event.globalPos() - self._start).manhattanLength() < QApplication.startDragDistance():
                return
            self._preview = _DockPreview(self.window())
        self._preview.point_at(event.globalPos())

    def mouseReleaseEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.button() == Qt.MouseButton.LeftButton:
            target = self._preview.point_at(event.globalPos()) if self._preview else ""
            self._cancel()
            if target:
                self.moveRequested.emit(target)

    def hideEvent(self, a0):
        self._cancel()

    def _cancel(self):
        if self._start is None:
            return
        self._start = None
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if self._preview is not None:
            self._preview.hide()
            self._preview.deleteLater()
            self._preview = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._sync_grip()
        self.update()
