"""Windows 标题行的拖动和双击最大化手势。"""

from types import SimpleNamespace

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QApplication
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
from plugins.qt_frontend.widgets import title_drag


class _WindowBar:
    def __init__(self):
        self.moves = []
        self.max_toggles = 0

    def _start_system_move(self, point):
        self.moves.append(QPoint(point))

    def _toggle_max_state(self):
        self.max_toggles += 1


def _send_mouse(widget, kind, point, *, buttons=Qt.NoButton):
    event = QMouseEvent(
        kind,
        QPointF(point),
        QPointF(widget.mapToGlobal(point)),
        Qt.LeftButton,
        buttons,
        Qt.NoModifier,
    )
    return event, QApplication.sendEvent(widget, event)


def _make_header(qapp, monkeypatch):
    monkeypatch.setattr(title_drag, "sys", SimpleNamespace(platform="win32"))
    window = QWidget()
    window.titleBar = _WindowBar()
    root = QVBoxLayout(window)
    header = QWidget(window)
    row = QHBoxLayout(header)
    label = QLabel("标题", header)
    button = QPushButton("刷新", header)
    search = QLineEdit(header)
    row.addWidget(label)
    row.addWidget(button)
    row.addWidget(search)
    root.addWidget(header)
    window.resize(360, 120)
    window.show()
    qapp.processEvents()
    title_drag.install_title_drag(header, excluded=(search,))
    return window, header, label, button, search


def test_native_title_drag_and_double_click(qapp, monkeypatch):
    window, _header, label, _button, search = _make_header(qapp, monkeypatch)
    try:
        point = label.rect().center()
        press, _ = _send_mouse(label, QEvent.MouseButtonPress, point, buttons=Qt.LeftButton)
        end = point + QPoint(24, 0)
        move = QMouseEvent(
            QEvent.MouseMove,
            QPointF(end),
            QPointF(label.mapToGlobal(end)),
            Qt.NoButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        QApplication.sendEvent(label, move)
        release, _ = _send_mouse(label, QEvent.MouseButtonRelease, end)
        assert window.titleBar.moves == [QPoint(label.mapToGlobal(end))]

        double, _ = _send_mouse(label, QEvent.MouseButtonDblClick, point, buttons=Qt.LeftButton)
        assert window.titleBar.max_toggles == 1
        assert double.isAccepted()

        _send_mouse(search, QEvent.MouseButtonPress, search.rect().center(), buttons=Qt.LeftButton)
        assert window.titleBar.moves
        assert not press.isAccepted()
        assert release.isAccepted()
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_native_title_button_click_and_drag_cancel(qapp, monkeypatch):
    window, _header, _label, button, _search = _make_header(qapp, monkeypatch)
    clicks = []
    button.clicked.connect(lambda: clicks.append("clicked"))
    try:
        center = button.rect().center()
        _send_mouse(button, QEvent.MouseButtonPress, center, buttons=Qt.LeftButton)
        _send_mouse(button, QEvent.MouseButtonRelease, center)
        assert clicks == ["clicked"]

        _send_mouse(button, QEvent.MouseButtonPress, center, buttons=Qt.LeftButton)
        end = center + QPoint(30, 0)
        move = QMouseEvent(
            QEvent.MouseMove,
            QPointF(end),
            QPointF(button.mapToGlobal(end)),
            Qt.NoButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        QApplication.sendEvent(button, move)
        release, _ = _send_mouse(button, QEvent.MouseButtonRelease, end)
        assert len(window.titleBar.moves) == 1
        assert clicks == ["clicked"]
        assert release.isAccepted()
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_web_title_drag_uses_host_native_move_and_maximize(qapp, monkeypatch):
    from plugins.qt_frontend.widgets import web_title_bar

    monkeypatch.setattr(web_title_bar, "sys", SimpleNamespace(platform="win32"))
    window = QWidget()
    window.titleBar = _WindowBar()

    class _WebSurface(QWidget):
        _page_zoom = 1.0
        loadStarted = pyqtSignal()

        def url(self):
            return "file:///title.html"

        def runJavaScript(self, _script, callback):
            callback(True)

        def _send_pointer(self, *_args, **_kwargs):
            pass

    view = _WebSurface(window)
    view.resize(300, 120)
    window.resize(300, 120)
    window.show()
    qapp.processEvents()
    filter_obj = web_title_bar._WebTitleBarFilter(view)
    view.installEventFilter(filter_obj)
    try:
        point = QPoint(24, 22)
        _send_mouse(view, QEvent.MouseButtonPress, point, buttons=Qt.LeftButton)
        end = point + QPoint(24, 0)
        move = QMouseEvent(
            QEvent.MouseMove,
            QPointF(end),
            QPointF(view.mapToGlobal(end)),
            Qt.NoButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        QApplication.sendEvent(view, move)
        qapp.processEvents()
        assert window.titleBar.moves == [QPoint(view.mapToGlobal(end))]

        _send_mouse(view, QEvent.MouseButtonDblClick, point, buttons=Qt.LeftButton)
        qapp.processEvents()
        assert window.titleBar.max_toggles == 1
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_native_title_drag_is_limited_to_title_row(qapp, monkeypatch):
    monkeypatch.setattr(title_drag, "sys", SimpleNamespace(platform="win32"))
    window = QWidget()
    window.titleBar = _WindowBar()
    root = QVBoxLayout(window)
    row = QHBoxLayout()
    label = QLabel("标题", window)
    body = QPushButton("正文", window)
    root.addLayout(row)
    row.addWidget(label)
    root.addWidget(body)
    window.resize(320, 120)
    window.show()
    qapp.processEvents()
    title_drag.install_title_drag(window, region=row)
    try:
        start = body.rect().center()
        _send_mouse(body, QEvent.MouseButtonPress, start, buttons=Qt.LeftButton)
        end = start + QPoint(30, 0)
        move = QMouseEvent(
            QEvent.MouseMove,
            QPointF(end),
            QPointF(body.mapToGlobal(end)),
            Qt.NoButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        QApplication.sendEvent(body, move)
        _send_mouse(body, QEvent.MouseButtonRelease, end)
        assert window.titleBar.moves == []
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
