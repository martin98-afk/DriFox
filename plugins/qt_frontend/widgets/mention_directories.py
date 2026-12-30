"""文件引用在绘制时先按扩展名取图标，同一帧的目录检查交给后台批量处理。"""

import os
from time import monotonic

from PyQt5 import sip
from PyQt5.QtCore import QObject, QThreadPool, QTimer, pyqtSignal, pyqtSlot

from ._bounded_caches import _BoundedLRUCache


class _DirectoryRead(QObject):
    ready = pyqtSignal(object)

    def __init__(self, paths):
        super().__init__()
        self.paths = tuple(paths)

    def run(self):
        self.ready.emit({path: os.path.isdir(path) for path in self.paths})


class MentionDirectories(QObject):
    """每个绘制器只允许一批在途。后台不引用文档，路径和图标结果均限制数量。"""

    def __init__(self, parent):
        super().__init__(parent)
        self._known = _BoundedLRUCache(512)
        self._pending = _BoundedLRUCache(512)
        self._active = {}

    def is_directory(self, path, doc):
        if not path or doc is None:
            return False
        entry = self._known.get(path)
        # 只在下次显示时复查，空闲时不轮询。复查期间保留当前图标。
        if entry is None or monotonic() >= entry[1]:
            if path in self._active:
                self._active[path] = doc
            else:
                if not self._pending and not self._active:
                    QTimer.singleShot(0, self._start)
                self._pending[path] = doc
        return entry[0] if entry else False

    @pyqtSlot()
    def _start(self):
        pool = QThreadPool.globalInstance()
        if pool is None:
            self._pending.clear()
            return
        self._active = dict(self._pending)
        self._pending.clear()
        self._read = _DirectoryRead(self._active)
        self._read.ready.connect(self._receive)
        pool.start(self._read.run)

    @pyqtSlot(object)
    def _receive(self, result):
        changed = set()
        expires = monotonic() + 10
        for path, is_dir in result.items():
            previous = self._known.get(path)
            if is_dir != (previous[0] if previous else False):
                changed.add(self._active[path])
            self._known[path] = (is_dir, expires)
        self._active.clear()
        self._read = None
        if self._pending:
            self._start()
        for doc in changed:
            if not sip.isdeleted(doc):
                # 图标槽位尺寸恒定，通知重画即可，避免触发测量、光标移动和撤销。
                doc.documentLayout().update.emit()
