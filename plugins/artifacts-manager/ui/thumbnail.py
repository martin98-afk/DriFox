"""成果缩略图只在可见时读取。子线程只接触文件和 QImage。"""

import weakref

from PyQt5.QtCore import QObject, QRect, QSize, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QImage, QImageReader
from PyQt5.QtWidgets import QLabel

_pool: QThreadPool | None = None
_video_pool: QThreadPool | None = None


def read_thumbnail(path: str, width: int, height: int) -> QImage:
    """按物理像素读取居中裁切的封面，避免将原尺寸位图交给界面线程。"""
    reader = QImageReader(path)
    size = reader.size()
    target = QSize(max(1, width), max(1, height))
    if not size.isEmpty():
        if path.lower().endswith(".svg"):
            # 在 SVG 解码器内裁剪。极宽的矢量图也只产生一个方格的位图。
            scaled = size.scaled(target, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            reader.setScaledSize(scaled)
            if scaled != target:
                x = (scaled.width() - target.width()) // 2
                y = (scaled.height() - target.height()) // 2
                reader.setScaledClipRect(QRect(x, y, target.width(), target.height()))
        else:
            crop = target.scaled(size, Qt.AspectRatioMode.KeepAspectRatio)
            if not crop.isEmpty() and crop != size:
                x = (size.width() - crop.width()) // 2
                y = (size.height() - crop.height()) // 2
                reader.setClipRect(QRect(x, y, crop.width(), crop.height()))
            reader.setScaledSize(target)
    return reader.read()


class _ThumbnailRead(QObject):
    ready = pyqtSignal(object, QImage)

    def __init__(self, path, width, height, poster):
        super().__init__()
        self.args = path, width, height
        self.poster = poster
        self.cancelled = False

    def start(self):
        global _pool, _video_pool
        # 视频可能需要启动解码进程，独立限流，避免占满全局线程池或阻塞静态图。
        pool = _video_pool if self.poster else _pool
        if pool is None:
            pool = QThreadPool()
            pool.setMaxThreadCount(2)
            if self.poster:
                _video_pool = pool
            else:
                _pool = pool
        pool.start(self._run)

    def _run(self):
        if self.cancelled:
            return
        try:
            image = QImage.fromData(self.poster(self.args[0])) if self.poster else read_thumbnail(*self.args)
        except Exception:
            # 失效的成果由控件显示不可读取提示，不能让异常逃出 Qt 线程。
            image = QImage()
        if not self.cancelled:
            self.ready.emit(self, image)


class ImagePreview(QLabel):
    """列表和画廊共用。隐藏时撤销排队的读取，重新显示后按实时尺寸取图。"""

    _owner = None
    _job = None

    def bind(self, panel, item):
        self._owner = weakref.ref(panel)
        self._path = item["path"]
        # 同路径文件重新生成时，尺寸或大小改变就重新读取。
        self._source = tuple(str(item.get(k)) for k in ("path", "kind", "width", "height", "size"))
        self._refresh()

    def preview_key(self, dpr, radius):
        return self._source, self.width(), self.height(), round(dpr, 2), radius

    def _refresh(self):
        if self._owner is not None and (panel := self._owner()) is not None:
            panel._request_thumb(self)

    def start_read(self, dpr, poster=None):
        if self._job is not None:
            return
        self._job = _ThumbnailRead(self._path, round(self.width() * dpr), round(self.height() * dpr), poster)
        self._job.ready.connect(self._receive)
        self._job.start()

    @pyqtSlot(object, QImage)
    def _receive(self, job, image):
        if self._job is not job:
            return
        self._job = None
        panel = self._owner() if self._owner is not None else None
        if panel is None or not self.isVisible():
            return
        dpr = panel._dpr()
        if job.args[1:] != (round(self.width() * dpr), round(self.height() * dpr)):
            self._refresh()
            return
        panel._apply_thumb(self, self._path, self.width(), self.height(), image=image)

    def showEvent(self, a0):
        super().showEvent(a0)
        self._refresh()

    def hideEvent(self, a0):
        if self._job is not None:
            self._job.cancelled = True
            self._job = None
        super().hideEvent(a0)
