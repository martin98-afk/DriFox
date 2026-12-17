"""输入托盘的插件入口。在可用宽度内按优先级展示，溢出时移动原控件。"""

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from loguru import logger

from app.utils.design_tokens import Colors, get_unified_scrollbar_style


class _MorePanel(QFrame):
    """仅在出现溢出时创建，随插件区销毁。Qt.Popup 接管外部点击及 Esc。"""

    def __init__(self, parent):
        super().__init__(
            parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAccessibleName("更多插件")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.surface = QFrame(self)
        self.surface.setObjectName("trayMoreSurface")
        outer.addWidget(self.surface)
        frame = QVBoxLayout(self.surface)
        frame.setContentsMargins(8, 8, 8, 8)
        self.scroll = QScrollArea(self.surface)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        frame.addWidget(self.scroll)
        self.body = QWidget()
        self.rows = QVBoxLayout(self.body)
        self.rows.setSpacing(5)
        self.rows.setContentsMargins(1, 1, 1, 1)
        self.scroll.setWidget(self.body)
        self.body.setAutoFillBackground(False)
        viewport = self.scroll.viewport()
        if viewport is not None:
            viewport.setAutoFillBackground(False)

    def open_above(self, anchor):
        self.surface.setStyleSheet(
            f"QFrame#trayMoreSurface {{background:{Colors.CARD_BG_SOLID}; border:1px solid {Colors.BORDER}; border-radius:10px;}}"
        )
        self.scroll.setStyleSheet("QScrollArea { background:transparent; border:none; }")
        bar = self.scroll.verticalScrollBar()
        if bar is not None:
            bar.setStyleSheet(get_unified_scrollbar_style(4))
        point = anchor.mapToGlobal(QPoint())
        screen = QApplication.screenAt(point) or anchor.screen()
        bounds = screen.availableGeometry()
        natural = self.rows.sizeHint()
        w = min(max(158, natural.width() + 30), bounds.width())
        h = min(natural.height() + 18, 350, bounds.height())
        self.resize(w, h)
        x = min(point.x(), bounds.right() - w + 1)
        y = min(point.y() - h - 4, bounds.bottom() - h + 1)
        self.move(max(bounds.left(), x), max(bounds.top(), y))
        self.show()

    def keyPressEvent(self, a0):
        if a0 is not None and a0.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(a0)


class TrayPluginStrip(QFrame):
    """只占用核心操作分配后的空间，插件本身的隐藏状态与溢出分开。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(30)
        self.line = QHBoxLayout(self)
        self.line.setSpacing(4)
        self.line.setContentsMargins(0, 4, 0, 4)
        self.more = QPushButton("•••", self)
        self.more.setObjectName("trayPluginMore")
        self.more.setFixedSize(30, 26)
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more.clicked.connect(self._open_more)
        self.more.hide()
        self.line.addWidget(self.more)
        self.line.addStretch()
        self._items = {}
        self._popup = None
        self._layout_key = None
        self._reflowing = False

    def sync(self, host, entries):
        """同一注册只装一次。热替换和卸载只销毁受影响的实例。"""
        old = self._items.copy()
        items = {}
        for entry in entries:
            previous = old.get(entry.entry_id)
            if previous and previous[0] is entry and not sip.isdeleted(previous[1]):
                items[entry.entry_id] = old.pop(entry.entry_id)
                continue
            if not callable(entry.payload):
                logger.warning(f"[托盘] {entry.entry_id} 需要 (host) -> QWidget 工厂")
                continue
            try:
                widget = entry.payload(host)
                if widget is None:
                    continue
                if not isinstance(widget, QWidget):
                    raise TypeError("工厂返回值应为 QWidget")
                explicitly_hidden = widget.isHidden() and widget.testAttribute(
                    Qt.WidgetAttribute.WA_WState_ExplicitShowHide
                )
                widget.setParent(self)
                widget.setVisible(not explicitly_hidden)
                items[entry.entry_id] = (entry, widget)
            except Exception as exc:
                logger.warning(f"[托盘] {entry.entry_id} 装配失败: {exc}")
        self._items = items
        for _, widget in old.values():
            if not sip.isdeleted(widget):
                widget.hide()
                widget.deleteLater()
        self._reflow()

    def refresh_entries(self):
        for entry, widget in self._items.values():
            refresh = getattr(widget, "on_tray_refresh", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception as exc:
                    logger.warning(f"[托盘] {entry.entry_id} 刷新失败: {exc}")
        self._reflow()

    def _reflow(self):
        if self._reflowing:
            return
        self._reflowing = True
        try:
            widgets = [w for _, w in self._items.values() if not sip.isdeleted(w) and not w.isHidden()]
            self.setVisible(bool(widgets))
            widths = [max(w.minimumWidth(), w.minimumSizeHint().width(), w.sizeHint().width()) for w in widgets]
            gap = self.line.spacing()
            split = len(widgets)
            if sum(widths) + max(0, split - 1) * gap > self.width():
                free = self.width() - self.more.width()
                for i, width in enumerate(widths):
                    free -= width + gap
                    if free < 0:
                        split = i
                        break
            key = (tuple(widgets), split)
            if key == self._layout_key:
                return
            self._layout_key = key
            hidden = len(widgets) - split
            if self._popup is not None:
                self._popup.close()
            elif hidden:
                self._popup = _MorePanel(self)
            self.more.setVisible(bool(hidden))
            self.more.setToolTip(f"更多插件（{hidden}）")
            self.more.setAccessibleName(self.more.toolTip())
            for i, w in enumerate(widgets):
                target = self.line if i < split else self._popup.rows
                index = i if i < split else i - split
                if target.indexOf(w) != index:
                    target.insertWidget(index, w)
                    w.show()
        finally:
            self._reflowing = False

    def _open_more(self):
        if self._popup is not None:
            self._popup.open_above(self.more)

    def event(self, a0):
        result = super().event(a0)
        if a0 is not None and a0.type() == QEvent.Type.LayoutRequest and hasattr(self, "_items"):
            self._reflow()
        return result

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        self._reflow()

    def hideEvent(self, a0):
        if self._popup is not None:
            self._popup.close()
        super().hideEvent(a0)
