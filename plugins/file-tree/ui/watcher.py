# -*- coding: utf-8 -*-
"""目录变更监听器 — 封装 QFileSystemWatcher 带防抖

设计约束（闭包）：
- 不导入 plugins.conversation_engine.core 或 plugins.qt_frontend.widgets 内部的任何模块
"""

import os
import time
from typing import Dict

from PyQt5.QtCore import QObject, QTimer, pyqtSignal
from loguru import logger


_MAX_WATCH_PATHS = 50
_WATCH_DEBOUNCE_MS = 500


class _DirWatcher(QObject):
    """封装 QFileSystemWatcher，管理已展开目录的监听

    特性：
    - 自动限制最大监听路径数
    - 变更通知防抖（避免短时间内重复刷新）
    - 路径增删接口
    """

    dir_changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        from PyQt5.QtCore import QFileSystemWatcher

        self._watcher = QFileSystemWatcher(self)
        self._debounce_timers: Dict[str, QTimer] = {}
        self._root_path: str = ""  # 根目录 — 淘汰监听时受保护
        self._watcher.directoryChanged.connect(self._on_dir_changed)

    def set_root(self, path: str):
        """设置根目录路径（监听超限淘汰时不会被移除）"""
        self._root_path = os.path.normcase(os.path.normpath(path)) if path else ""

    def add_path(self, path: str):
        if not os.path.isdir(path):
            return
        if path in self._watcher.directories():
            return
        if len(self._watcher.directories()) >= _MAX_WATCH_PATHS:
            # 优先淘汰非根目录（根目录通常最早添加，位于列表首位）
            victim = None
            for p in self._watcher.directories():
                if self._root_path and os.path.normcase(os.path.normpath(p)) == self._root_path:
                    continue
                victim = p
                break
            if victim is None:
                logger.debug(f"[DirWatcher] 监听已达上限({_MAX_WATCH_PATHS})且均为受保护路径，跳过")
                return
            self._watcher.removePath(victim)
            logger.debug(f"[DirWatcher] 超出监听上限，移除: {victim}")

        t0 = time.perf_counter()
        self._watcher.addPath(path)
        dt = (time.perf_counter() - t0) * 1000
        if dt > 100:
            logger.warning(f"[DirWatcher] addPath 阻塞 {dt:.0f}ms（目录可能被占用）: {path}")
        logger.debug(f"[DirWatcher] 开始监听: {path}")

    def remove_path(self, path: str):
        if path in self._watcher.directories():
            self._watcher.removePath(path)
            logger.debug(f"[DirWatcher] 停止监听: {path}")

        if path in self._debounce_timers:
            self._debounce_timers[path].stop()
            self._debounce_timers[path].deleteLater()
            del self._debounce_timers[path]

    def clear(self):
        paths = list(self._watcher.directories())
        for p in paths:
            self._watcher.removePath(p)
        for timer in self._debounce_timers.values():
            timer.stop()
            timer.deleteLater()
        self._debounce_timers.clear()
        logger.debug("[DirWatcher] 清空所有监听")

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
