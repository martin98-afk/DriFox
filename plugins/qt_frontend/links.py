"""桌面普通链接优先请求浏览器，明确的系统操作和认证流程不经过此处。"""

from drifox_zero.sdk import caps_for
from PyQt5.QtCore import QUrl
from PyQt5.QtGui import QDesktopServices


def open_link(target):
    url = target if isinstance(target, QUrl) else QUrl(str(target))
    if url.scheme() in ("http", "https", "file"):
        try:
            handler = caps_for("browser.open", surface="ui")
            if handler and handler(url.toString(QUrl.FullyEncoded)):
                return True
        except (PermissionError, RuntimeError):
            pass
    return QDesktopServices.openUrl(url)
