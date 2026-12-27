"""窗口、侧栏与聊天区的静态背景共用解码任务，Qt 主线程只接收成图。"""

import os
from weakref import WeakSet

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, QThreadPool, pyqtSignal
from PyQt5.QtGui import QImage, QImageReader, QPixmap
from PyQt5.QtWidgets import QLabel

from ..dependencies import scene_pixmap_cache as _cache_service
from .scene_layer import _premultiply_opacity

_pending = {}
_pool: QThreadPool | None = None


def _version(path: str) -> int | None:
    if path.startswith(":"):
        return None
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


class _Decode(QObject):
    decoded = pyqtSignal(QImage)

    def __init__(self, path, opacity, key):
        super().__init__()
        self.path = path
        self.opacity = opacity
        self.key = key
        self.labels = WeakSet()
        self.decoded.connect(self._publish, Qt.QueuedConnection)

    def run(self):
        try:
            image = _premultiply_opacity(QImage(self.path), self.opacity)
        except Exception:
            logger.exception("主题背景解码失败")
            image = QImage()
        self.decoded.emit(image)

    def _publish(self, image):
        _pending.pop(self.key, None)
        labels = [label for label in self.labels if not sip.isdeleted(label)]
        if not labels:
            return
        path, version, kind, alpha = self.key
        if _version(path) != version:
            # 文件在解码期间被替换，不能把旧图写到新时间戳下。
            for label in labels:
                apply_area_image(label, path, self.opacity)
            return
        if image.isNull():
            return
        pix = _cache_service.scene_pixmap_cache.get_pixmap(
            kind, path, opacity_255=alpha, load=lambda _: QPixmap.fromImage(image)
        )
        for label in labels:
            label.setPixmap(pix)


def _request(path, opacity, kind, alpha):
    global _pool
    key = path, _version(path), kind, alpha
    task = _pending.get(key)
    if task is None:
        task = _pending[key] = _Decode(path, opacity, key)
        if _pool is None:
            # 避免快速切换主题时同时展开多张全尺寸壁纸。
            _pool = QThreadPool()
            _pool.setMaxThreadCount(1)
        _pool.start(task.run)
    return task


def apply_area_image(label: QLabel, path: str, opacity: float) -> None:
    """命中共享缓存或小图时同步显示。换主题时旧标签销毁，弱引用自动失效。"""
    kind = "source" if opacity >= 0.999 else "area_premult"
    alpha = 255 if kind == "source" else round(opacity * 255)
    label.setScaledContents(True)

    def load(source):
        size = QImageReader(source).size()
        if size.width() * size.height() > 256 * 1024:
            _request(source, opacity, kind, alpha).labels.add(label)
            return None
        return QPixmap.fromImage(_premultiply_opacity(QImage(source), opacity))

    pix = _cache_service.scene_pixmap_cache.get_pixmap(kind, path, opacity_255=alpha, load=load)
    if pix is not None and not pix.isNull():
        label.setPixmap(pix)
