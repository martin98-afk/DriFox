from PyQt5.QtCore import QPoint, Qt, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QPainter, QPen
from PyQt5.QtWidgets import QWidget
from .simple_hover_tooltip import SimpleHoverTooltip


class ConversationNodePreview(QWidget):
    nodeClicked = pyqtSignal(int)
    refreshRequested = pyqtSignal()

    # 主题颜色缓存
    _colors_initialized = False

    @classmethod
    def _ensure_colors(cls):
        if not cls._colors_initialized:
            cls._refresh_colors()
            cls._colors_initialized = True

    @classmethod
    def _refresh_colors(cls):
        from ..utils.design_tokens import Colors

        Colors.refresh()
        cls._COLOR_NODE_DEFAULT = QColor(Colors.TIMELINE_NODE)
        cls._COLOR_NODE_HOVER = QColor(Colors.TIMELINE_NODE_HOVER)
        cls._COLOR_NODE_VISIBLE = QColor(Colors.TIMELINE_NODE_VISIBLE)
        cls._COLOR_NODE_SELECTED = QColor(Colors.TIMELINE_NODE_SELECTED)
        cls._COLOR_LINE = QColor(Colors.TIMELINE_LINE)
        cls._COLOR_LINE_PROGRESS = QColor(Colors.TIMELINE_LINE_PROGRESS)

    def refresh_theme(self):
        """主题切换时调用，刷新颜色缓存并重绘"""
        self._refresh_colors()
        self.update()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ensure_colors()
        self._nodes = []
        self._session_version = None
        self._selected_index = -1
        self._hovered_index = -1
        self._visible_index = -1
        self._progress_position = -1.0
        self._node_radius = 3
        self._spacing = 16
        self.setFixedHeight(8)
        self.setStyleSheet("background-color: transparent;")
        self.setMouseTracking(True)

    def showEvent(self, event):
        super().showEvent(event)
        self.refreshRequested.emit()

    def hideEvent(self, event):
        self._hovered_index = -1
        self._hide_preview_tip()
        super().hideEvent(event)

    def _start_x(self) -> int:
        return self.width() - 8 - (len(self._nodes) - 1) * self._spacing

    def _node_at(self, pos: QPoint) -> int:
        if not self._nodes or abs(pos.y() - self.height() // 2) > 6:
            return -1
        offset = pos.x() - self._start_x()
        index = (offset + self._spacing // 2) // self._spacing
        if 0 <= index < len(self._nodes) and abs(offset - index * self._spacing) <= 6:
            return index
        return -1

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        if not self._nodes:
            return

        center_y = self.height() // 2
        start_x = self._start_x()
        end_x = self.width() - 8
        # 超长会话的起点可能在视口左侧数十万像素以外，先裁剪再交给 Qt。
        left = max(-4, start_x)

        if len(self._nodes) > 1:
            base_pen = QPen(self._COLOR_LINE)
            base_pen.setWidth(1)
            painter.setPen(base_pen)
            painter.drawLine(left, center_y, end_x, center_y)

            if self._progress_position >= 0:
                clamped_progress = min(max(float(self._progress_position), 0.0), len(self._nodes) - 1)
                progress_x = start_x + clamped_progress * self._spacing

                active_pen = QPen(self._COLOR_LINE_PROGRESS)
                active_pen.setWidth(2)
                painter.setPen(active_pen)
                painter.drawLine(left, center_y, max(left, int(progress_x)), center_y)

                glow_pen = QPen(self._COLOR_LINE_PROGRESS)
                glow_pen.setWidth(3)
                painter.setPen(glow_pen)
                segment_start = max(left, int(progress_x) - 6)
                segment_end = min(end_x, int(progress_x) + 6)
                if segment_end >= segment_start:
                    painter.drawLine(segment_start, center_y, segment_end, center_y)

        # 半径之外再留一个像素给抗锯齿边缘。
        dirty = event.rect()
        margin = self._node_radius + 1
        first = max(0, (dirty.left() - margin - start_x + self._spacing - 1) // self._spacing)
        stop = min(len(self._nodes), (dirty.right() + margin - start_x) // self._spacing + 1)
        for i in range(first, stop):
            x = start_x + i * self._spacing

            if i == self._selected_index:
                color = self._COLOR_NODE_SELECTED
            elif i == self._hovered_index:
                color = self._COLOR_NODE_HOVER
            elif i == self._visible_index:
                color = self._COLOR_NODE_VISIBLE
            else:
                color = self._COLOR_NODE_DEFAULT

            painter.setPen(QPen(color))
            painter.setBrush(QBrush(color))
            painter.drawEllipse(QPoint(x, center_y), self._node_radius, self._node_radius)

    def mouseMoveEvent(self, event):
        if not self._nodes:
            return

        new_hovered = self._node_at(event.pos())
        if new_hovered != self._hovered_index:
            self._hovered_index = new_hovered
            if new_hovered >= 0:
                preview = self._nodes[new_hovered] or ""
                if len(preview) > 50:
                    preview = preview[:50] + "..."
                # 自绘 tooltip 跟随鼠标
                if not hasattr(self, "_preview_tip") or self._preview_tip is None:
                    self._preview_tip = SimpleHoverTooltip(transient=True)
                self._preview_tip.set_text(preview)
                self._preview_tip.winId()
                tx = event.globalPos().x() + 12
                ty = event.globalPos().y() - self._preview_tip.height() - 8
                screen = self.screen()
                if screen:
                    sg = screen.geometry()
                    tx = max(sg.left() + 2, min(tx, sg.right() - self._preview_tip.width() - 2))
                    if ty < sg.top():
                        ty = event.globalPos().y() + 20
                self._preview_tip.move(tx, ty)
                self._preview_tip.show()
            else:
                self._hide_preview_tip()
            self.update()

        super().mouseMoveEvent(event)

    def _hide_preview_tip(self):
        tip = getattr(self, "_preview_tip", None)
        if tip is not None:
            tip.hide()
            tip.deleteLater()
            self._preview_tip = None

    def leaveEvent(self, event):
        self._hovered_index = -1
        self._hide_preview_tip()
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            index = self._node_at(event.pos())
            if index >= 0:
                self.nodeClicked.emit(index)
        super().mousePressEvent(event)

    def clear_nodes(self):
        self._hide_preview_tip()
        self._session_version = None
        self._nodes.clear()
        self._selected_index = -1
        self._hovered_index = -1
        self._visible_index = -1
        self._progress_position = -1.0
        self.update()

    def add_node(self, index: int, preview_text: str, timestamp: str = None):
        self._nodes.append(preview_text)
        self.update()

    def update_nodes(self, node_data: list):
        self.clear_nodes()
        self._nodes.extend(preview for preview, _timestamp in node_data)

    def set_visible_node(self, index: int):
        current = index if 0 <= index < len(self._nodes) else -1
        if self._visible_index != current:
            self._visible_index = current
            self.update()

    def set_progress_position(self, position: float):
        current = min(max(float(position), 0.0), len(self._nodes) - 1) if self._nodes else -1.0
        if self._progress_position != current:
            self._progress_position = current
            self.update()
