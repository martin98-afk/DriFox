"""隐身窗口复用 Web 外框，标签使用独立临时宿主。"""

from PyQt5.QtCore import Qt

from .browser_window import BrowserWindowCard

_open_windows = []


def open_incognito_window(owner=None):
    window = BrowserWindowCard(private=True)
    window.set_context_provider(getattr(owner, "_context_provider", None))
    window.setWindowTitle("隐身窗口 — DriFox 浏览器")
    window.setAttribute(Qt.WA_DeleteOnClose)
    window.resize(1100, 720)
    _open_windows.append(window)
    window.destroyed.connect(lambda: _open_windows.remove(window) if window in _open_windows else None)
    window.show()
    return window


def close_all_incognito_windows():
    for window in list(_open_windows):
        window.close()
