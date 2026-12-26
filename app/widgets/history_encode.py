"""只在首帧验收与移交之间预压缩只读行带，工作线程不访问任何控件。"""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from PyQt5.QtGui import QImage

from app.widgets.history_scene import RowEncoder, strip_rows


# 全进程最多排队两张原图，含正在编码的那一张。超额时沿用原同步路径。
_LIMIT = 6 * 1024 * 1024
_MAX_RESULT = 256 * 1024
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="history-rows")
_lock = Lock()
_pending = _bytes = 0


def _reserve(size):
    global _pending, _bytes
    with _lock:
        if _pending >= 2 or _bytes + size > _LIMIT:
            return False
        _pending += 1
        _bytes += size
        return True


def _release(size):
    global _pending, _bytes
    with _lock:
        _pending -= 1
        _bytes -= size


def _encode(image, height):
    # QImage 在界面线程创建独立的只读引用。后续编辑由 Qt 的写时复制隔离。
    stride = image.bytesPerLine()
    raw = image.constBits()
    raw.setsize(height * stride)
    pixels = memoryview(raw)
    encoder = RowEncoder()
    entries = {}
    total = 0
    rows = strip_rows(image.width(), height, True)
    for y in range(0, height, rows):
        end = min(y + rows, height)
        data = encoder.compress(pixels[y * stride : end * stride])
        total += len(data)
        if total > _MAX_RESULT:
            return {}
        entries[y, end] = data
    return entries


def _identity(image):
    return image.cacheKey(), image.width(), image.height(), image.bytesPerLine(), image.format()


class PendingRows:
    """每个滚动区至多八份压缩成品。停滚丢弃，队列忙时界面线程不等待。"""

    def __init__(self):
        self.items = OrderedDict()

    def prepare(self, image, height):
        size = image.sizeInBytes()
        if (
            image.isNull()
            or image.width() <= 64
            or not 0 < height <= image.height()
            or image.bytesPerLine() != image.width() * 4
            or image.format() not in (QImage.Format_RGBA8888_Premultiplied, QImage.Format_ARGB32_Premultiplied)
        ):
            return False
        key = _identity(image)
        if key in self.items or not _reserve(size):
            return False
        try:
            job = _pool.submit(_encode, QImage(image), height)
        except RuntimeError:
            _release(size)
            return False
        job.add_done_callback(lambda _: _release(size))
        self.items[key] = job
        if len(self.items) > 8:
            self.items.popitem(last=False)
        return True

    def take(self, image):
        job = self.items.pop(_identity(image), None)
        if job is None or not job.done() or job.cancelled() or job.exception() is not None:
            return None
        return job.result()


def prepare_history_rows(view, watch):
    from app.widgets.history_scene import scroll_encoder

    if view._streaming or view._has_charts or view._image_y or view._band_pending is not None:
        return
    encoder = scroll_encoder(view)
    if encoder is None:
        return
    if encoder.pending is None:
        encoder.pending = PendingRows()
    image = view._image
    height = min(image.height(), round(view.height() * image.devicePixelRatioF()))
    if encoder.pending.prepare(image, height):
        watch.row_jobs += 1
