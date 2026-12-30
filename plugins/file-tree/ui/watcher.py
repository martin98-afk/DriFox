# -*- coding: utf-8 -*-
"""目录变更监听器，合并注册请求并防抖通知

设计约束（闭包）：
- 不导入 plugins.conversation_engine.core 或 plugins.qt_frontend.widgets 内部的任何模块
"""

import atexit
import os
import select
import sys
from typing import Dict

from PyQt5.QtCore import (
    QCoreApplication,
    QFileSystemWatcher,
    QObject,
    QSocketNotifier,
    QThread,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)


_MAX_WATCH_PATHS = 50
_WATCH_DEBOUNCE_MS = 500


# 监听系统目录的调用可能等待磁盘或 macOS FSEvents，整个对象留在工作线程。
_THREADS: dict[QThread, QObject] = {}


def _stop_threads():
    # 无 QApplication.exec 的嵌入场景也要在解释器退出前回收。
    for thread in tuple(_THREADS):
        thread.quit()
        thread.wait()


def _retire_thread(thread):
    _THREADS.pop(thread, None)
    if not _THREADS:
        atexit.unregister(_stop_threads)


class _DirectoryEvents(QObject):
    """macOS 上直接监听目录 vnode，避开 Qt 5 重建 FSEvents 流时持有 GIL 的等待。"""

    directoryChanged = pyqtSignal(str)

    def __init__(self, parent):
        super().__init__(parent)
        queue = self._queue = select.kqueue()
        paths = self._paths = {}
        self._notifier = QSocketNotifier(queue.fileno(), QSocketNotifier.Read, self)
        self._notifier.activated.connect(self._receive)

        def release():
            queue.close()
            for fd in paths.values():
                os.close(fd)
            paths.clear()

        self.destroyed.connect(release)

    def directories(self):
        return list(self._paths)

    def addPaths(self, paths):
        events = select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE | select.KQ_NOTE_ATTRIB
        for path in paths:
            try:
                fd = os.open(path, os.O_EVTONLY | os.O_DIRECTORY)
            except OSError:
                continue
            try:
                event = select.kevent(
                    fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=events
                )
                self._queue.control([event], 0, 0)
            except OSError:
                os.close(fd)
                continue
            self._paths[path] = fd

    def removePaths(self, paths):
        for path in paths:
            os.close(self._paths.pop(path))

    def _receive(self):
        paths = {fd: path for path, fd in self._paths.items()}
        for event in self._queue.control(None, _MAX_WATCH_PATHS, 0):
            if path := paths.get(event.ident):
                if event.fflags & (select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE):
                    self.removePaths([path])
                self.directoryChanged.emit(path)


class _WatchWorker(QObject):
    changed = pyqtSignal(object, str)
    applied = pyqtSignal(object, object)

    def __init__(self):
        super().__init__()
        # 清空后，排队中的通知可能晚于线程销毁。传独立标记，主线程不用再解引用发送者。
        self.token = object()
        self.watcher = None

    @pyqtSlot(str)
    def _notify(self, path):
        self.changed.emit(self.token, path)

    @pyqtSlot(object)
    def apply(self, paths):
        if self.watcher is None:
            try:
                self.watcher = _DirectoryEvents(self) if sys.platform == "darwin" else QFileSystemWatcher(self)
            except OSError:
                self.watcher = QFileSystemWatcher(self)
            self.watcher.directoryChanged.connect(self._notify)
        current = set(self.watcher.directories())
        removed = current.difference(paths)
        if removed:
            self.watcher.removePaths(list(removed))
        added = [path for path in paths if path not in current and os.path.isdir(path)]
        if added:
            self.watcher.addPaths(added)
        self.applied.emit(self.token, tuple(self.watcher.directories()))


class _DirWatcher(QObject):
    """合并展开与折叠请求，主线程仅保存期望集合与最近一次已生效的快照。"""

    dir_changed = pyqtSignal(str)
    _sync = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        self._paths: dict[str, None] = {}
        self.active_paths = ()
        self._busy = False
        self._batch = QTimer(self)
        self._batch.setSingleShot(True)
        self._batch.timeout.connect(self._flush_pending)
        self._debounce_timers: Dict[str, QTimer] = {}
        self._root_path = ""

    def set_root(self, path: str):
        self._root_path = os.path.normcase(os.path.normpath(path)) if path else ""

    def schedule_path(self, path: str):
        if path in self._paths:
            return
        self._paths[path] = None
        if len(self._paths) > _MAX_WATCH_PATHS:
            oldest = next(p for p in self._paths if os.path.normcase(os.path.normpath(p)) != self._root_path)
            self.remove_path(oldest)
        if not self._batch.isActive():
            self._batch.start(80)

    def add_path(self, path: str):
        self.schedule_path(path)
        self._flush_pending()

    def _flush_pending(self):
        self._batch.stop()
        if not self._paths:
            self.clear()
            return
        if self._busy:
            return
        if self._worker is None:
            thread = QThread()
            worker = self._worker = _WatchWorker()
            worker.moveToThread(thread)
            if not _THREADS:
                atexit.register(_stop_threads)
            _THREADS[thread] = worker
            self.destroyed.connect(thread.quit)
            QCoreApplication.instance().aboutToQuit.connect(thread.quit)
            thread.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.destroyed.connect(lambda: _retire_thread(thread))
            self._sync.connect(worker.apply)
            worker.applied.connect(self._on_applied)
            worker.changed.connect(self._on_watched_change)
            thread.start()
        self._busy = True
        self._sent = tuple(self._paths)
        self._sync.emit(self._sent)

    @pyqtSlot(object, object)
    def _on_applied(self, token, paths):
        if self._worker is None or token is not self._worker.token:
            return
        self.active_paths = paths
        self._busy = False
        if self._sent != tuple(self._paths) and not self._batch.isActive():
            self._flush_pending()

    @pyqtSlot(object, str)
    def _on_watched_change(self, token, path):
        if self._worker is not None and token is self._worker.token and path in self._paths:
            self._on_dir_changed(path)

    def remove_path(self, path: str):
        if path in self._paths:
            del self._paths[path]
            if not self._batch.isActive():
                self._batch.start(80)
        timer = self._debounce_timers.pop(path, None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    def clear(self):
        self._batch.stop()
        self._paths.clear()
        if self._worker is not None:
            self._sync.disconnect(self._worker.apply)
            self._worker.thread().quit()
            self._worker = None
        self._busy = False
        self.active_paths = ()
        for timer in self._debounce_timers.values():
            timer.stop()
            timer.deleteLater()
        self._debounce_timers.clear()

    def _on_dir_changed(self, path: str):
        if path in self._debounce_timers:
            self._debounce_timers[path].stop()
        else:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setProperty("watchedPath", path)
            timer.timeout.connect(self._emit_change)
            self._debounce_timers[path] = timer

        self._debounce_timers[path].start(_WATCH_DEBOUNCE_MS)

    def _emit_change(self):
        # 绑定实例槽，随监听器销毁而断开。旧定时器不能消耗同一路径的新通知。
        timer = self.sender()
        if not isinstance(timer, QTimer):
            return
        path = timer.property("watchedPath")
        if self._debounce_timers.get(path) is not timer:
            return
        del self._debounce_timers[path]
        timer.deleteLater()
        self.dir_changed.emit(path)
