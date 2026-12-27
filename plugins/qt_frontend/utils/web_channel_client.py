"""从 QtWebChannel 自身取得 JS 客户端，供内部页面独立于浏览器资源协议加载。"""

from functools import lru_cache

from PyQt5.QtCore import QFile, QIODevice
from PyQt5.QtWebChannel import QWebChannel  # 注册客户端所在的 Qt 资源


@lru_cache(maxsize=1)
def web_channel_script() -> str:
    client = QFile(":/qtwebchannel/qwebchannel.js")
    if not client.open(QIODevice.ReadOnly):
        raise OSError(client.errorString())
    try:
        return bytes(client.readAll()).decode("utf-8")
    finally:
        client.close()
