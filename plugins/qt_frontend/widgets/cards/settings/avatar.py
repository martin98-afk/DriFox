"""账户同步服务提供原始字节，桌面在主线程解码。"""

from PyQt5.QtGui import QPixmap


def avatar_pixmap(data):
    if not data or isinstance(data, QPixmap):
        return data
    pixmap = QPixmap()
    return pixmap if pixmap.loadFromData(data) else None
