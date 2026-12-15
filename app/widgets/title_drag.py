"""原生卡片标题行的拖窗与双击最大化手势。"""

import sys
import weakref

from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtWidgets import QApplication, QAbstractButton, QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox


def install_title_drag(header, *, excluded=()):
    if sys.platform != "win32" or getattr(header, "_drifox_drag_filter", None) is not None:
        return
    app = QApplication.instance()
    if app is None:
        return
    gesture = _TitleDragFilter(header, excluded)
    header._drifox_drag_filter = gesture
    header._drifox_drag_watch = _HeaderWatch(header, gesture)
    app.installEventFilter(header._drifox_drag_watch)


class _HeaderWatch(QObject):
    def __init__(self, header, gesture):
        super().__init__(header)
        self._header = weakref.ref(header)
        self._gesture = gesture

    def eventFilter(self, obj, event):
        header = self._header()
        if header is None:
            return False
        if event.type() in (QEvent.ChildAdded, QEvent.Show):
            if obj is header or header.isAncestorOf(obj):
                obj.installEventFilter(self._gesture)
        return False


class _TitleDragFilter(QObject):
    def __init__(self, header, excluded):
        super().__init__(header)
        self._header = weakref.ref(header)
        self._excluded = tuple(weakref.ref(widget) for widget in excluded)
        self._press = None
        self._dragging = False

    def _allowed(self, obj, header):
        excluded = tuple(item() for item in self._excluded)
        widget = obj
        while widget is not None and widget is not header:
            if widget in excluded:
                return False
            if isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox)):
                return False
            widget = widget.parentWidget()
        return widget is header and header.isEnabled()

    def eventFilter(self, obj, event):
        header = self._header()
        if header is None:
            return False
        kind = event.type()
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            self._press = None
            self._dragging = False
            if event.button() == Qt.LeftButton and self._allowed(obj, header):
                if kind == QEvent.MouseButtonDblClick:
                    event.accept()
                    self._host_bar(header)._toggle_max_state()
                    return True
                self._press = event.globalPos()
        elif kind == QEvent.MouseMove and self._press is not None:
            if not event.buttons() & Qt.LeftButton:
                self._press = None
            elif (event.globalPos() - self._press).manhattanLength() >= QApplication.startDragDistance():
                bar = self._host_bar(header)
                if bar is not None:
                    self._press = None
                    self._dragging = True
                    event.accept()
                    bar._start_system_move(event.globalPos())
                    return True
        elif kind == QEvent.MouseButtonRelease:
            self._press = None
            if self._dragging:
                self._dragging = False
                event.accept()
                return True
        elif kind in (QEvent.Hide, QEvent.UngrabMouse, QEvent.WindowDeactivate):
            self._press = None
        return False

    @staticmethod
    def _host_bar(header):
        window = header.window()
        return getattr(window, "titleBar", None)
