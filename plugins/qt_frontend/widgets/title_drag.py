"""原生卡片标题行的拖窗与双击最大化手势。"""

import sys
import weakref

from PyQt5.QtCore import QChildEvent, QEvent, QObject, QPoint, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QComboBox, QLayout, QLineEdit, QPlainTextEdit, QSpinBox, QTextEdit, QWidget


def install_title_drag(
    header: QWidget,
    *,
    excluded: tuple[QWidget, ...] = (),
    region: QWidget | QLayout | None = None,
) -> None:
    if sys.platform != "win32" or getattr(header, "_drifox_drag_filter", None) is not None:
        return
    if QApplication.instance() is None:
        return
    gesture = _TitleDragFilter(header, excluded, region)
    watch = _HeaderWatch(header, gesture)
    setattr(header, "_drifox_drag_filter", gesture)
    setattr(header, "_drifox_drag_watch", watch)
    _watch_tree(header, watch, gesture)


class _HeaderWatch(QObject):
    def __init__(self, header: QWidget, gesture: _TitleDragFilter) -> None:
        super().__init__(header)
        self._gesture = gesture

    def eventFilter(self, a0: QObject | None, a1: QEvent | None) -> bool:
        if isinstance(a1, QChildEvent):
            child = a1.child()
            if child is not None:
                _watch_tree(child, self, self._gesture)
        return False


def _watch_tree(widget: QObject, watch: _HeaderWatch, gesture: _TitleDragFilter) -> None:
    widget.installEventFilter(watch)
    widget.installEventFilter(gesture)
    for child in widget.children():
        _watch_tree(child, watch, gesture)


class _TitleDragFilter(QObject):
    def __init__(
        self,
        header: QWidget,
        excluded: tuple[QWidget, ...],
        region: QWidget | QLayout | None,
    ) -> None:
        super().__init__(header)
        self._header = weakref.ref(header)
        self._excluded = tuple(weakref.ref(widget) for widget in excluded)
        self._region = weakref.ref(region) if region is not None else None
        self._press: QPoint | None = None
        self._dragging = False

    def _allowed(self, obj: QObject | None, header: QWidget) -> bool:
        excluded = tuple(widget() for widget in self._excluded)
        widget = obj
        while widget is not None and widget is not header:
            if not isinstance(widget, QWidget) or widget in excluded:
                return False
            if isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox)):
                return False
            widget = widget.parentWidget()
        return widget is header and header.isEnabled()

    def eventFilter(self, a0: QObject | None, a1: QEvent | None) -> bool:
        header = self._header()
        if header is None or a0 is None or a1 is None:
            return False
        obj, event = a0, a1
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick) and isinstance(event, QMouseEvent):
            self._press = None
            self._dragging = False
            if (
                event.button() == Qt.MouseButton.LeftButton
                and self._is_header_point(header, event.globalPos())
                and self._allowed(obj, header)
            ):
                if kind == QEvent.Type.MouseButtonDblClick:
                    bar = self._host_bar(header)
                    if bar is not None:
                        event.accept()
                        bar._toggle_max_state()
                        return True
                self._press = event.globalPos()
        elif kind == QEvent.Type.MouseMove and self._press is not None and isinstance(event, QMouseEvent):
            if int(event.buttons() & Qt.MouseButton.LeftButton) == 0:
                self._press = None
            elif (event.globalPos() - self._press).manhattanLength() >= QApplication.startDragDistance():
                bar = self._host_bar(header)
                if bar is not None:
                    self._press = None
                    self._dragging = True
                    event.accept()
                    bar._start_system_move(event.globalPos())
                    return True
        elif kind == QEvent.Type.MouseButtonRelease:
            self._press = None
            if self._dragging and isinstance(event, QMouseEvent):
                self._dragging = False
                event.accept()
                return True
        elif kind in (QEvent.Type.Hide, QEvent.Type.UngrabMouse, QEvent.Type.WindowDeactivate):
            self._press = None
        return False

    def _is_header_point(self, header: QWidget, global_pos: QPoint) -> bool:
        region = self._region() if self._region is not None else header
        if region is None:
            return False
        rect = region.geometry() if isinstance(region, QLayout) else region.rect()
        return rect.contains(header.mapFromGlobal(global_pos))

    @staticmethod
    def _host_bar(header: QWidget):
        return getattr(header.window(), "titleBar", None)
