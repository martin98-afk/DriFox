"""用 Servo 返回的当前 DOM 显示页面源代码。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QPlainTextEdit


_open_devtools = []


def open_devtools_for(owner):
    view = owner._current_view()
    if view is None:
        return
    window = QPlainTextEdit(owner)
    window.setWindowFlag(Qt.Window)
    window.setAttribute(Qt.WA_DeleteOnClose)
    window.setReadOnly(True)
    window.setWindowTitle("页面源代码 — " + view.title())
    window.resize(900, 650)
    _open_devtools.append(window)
    window.destroyed.connect(lambda: _open_devtools.remove(window) if window in _open_devtools else None)
    window.show()

    def display(html):
        if window in _open_devtools:
            window.setPlainText(html or "")

    view.page().toHtml(display)
