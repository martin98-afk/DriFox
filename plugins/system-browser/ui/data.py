"""界面只提交浏览器操作。查询线程负责等待结果和通知 Qt。"""

import threading
from functools import partial
from typing import Callable

from drifox_zero.sdk import pool_for
from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal


def library(operation, *args, **kwargs):
    pool = pool_for("system-browser", surface="ui")
    if pool is None or "service.system-browser:library" not in pool:
        raise ConnectionError("浏览器数据服务尚未连接")
    return pool["service.system-browser:library"](operation, *args, **kwargs)


def _call(operation, *args, **kwargs):
    try:
        return library(operation, *args, **kwargs)
    except (OSError, RuntimeError, PermissionError) as exc:
        # Qt 信号中的写操作不能因服务下线抛出未捕获异常，更不能重开本地库。
        logger.warning(f"[browser] 数据服务不可用 {operation}: {exc}")
        if operation in {"query_saved_passwords", "recent_web_pages"}:
            return []
        if operation.startswith(("query_", "search_")):
            raise
        if operation in {"clear_history", "clear_downloads", "upsert_download"}:
            return 0
        return None


save_password_index = partial(_call, "save_password_index")
query_saved_passwords = partial(_call, "query_saved_passwords")
get_saved_password_index = partial(_call, "get_saved_password_index")
remove_saved_password_index = partial(_call, "remove_saved_password_index")
add_bookmark = partial(_call, "add_bookmark")
update_bookmark_icon = partial(_call, "update_bookmark_icon")
remove_bookmark = partial(_call, "remove_bookmark")
record_history = partial(_call, "record_history")
upsert_download = partial(_call, "upsert_download")
update_download_state = partial(_call, "update_download_state")
query_history = partial(_call, "query_history")
recent_web_pages = partial(_call, "recent_web_pages")
query_bookmarks = partial(_call, "query_bookmarks")
query_downloads = partial(_call, "query_downloads")
clear_downloads = partial(_call, "clear_downloads")
query_suggestions = partial(_call, "query_suggestions")
search_history = partial(_call, "search_history")
clear_history = partial(_call, "clear_history")


def load_recent_web_pages(parent: QObject, on_done: Callable) -> None:
    """借用浏览器查询线程池，开始页提前销毁时由 Qt 自动断开回调。"""
    loader = AsyncDataLoader(parent)

    def finish(rows):
        loader.deleteLater()
        on_done(rows)

    loader.load("recent_web_pages", finish, on_error=lambda _error: finish([]))


class _QueryResult(QObject):
    finished = pyqtSignal(int, object, str)


class _ReadQuery(QRunnable):
    def __init__(self, request_id, query, result, retired):
        super().__init__()
        self.request_id = request_id
        self.query = query
        self.result = result
        self.retired = retired

    def run(self):
        if self.retired.is_set():
            return
        try:
            value, error = self.query(), ""
        except Exception as exc:
            value, error = None, str(exc)
        # 旧插件的查询可能晚于卡片卸载或 QApplication 退出。不要等待慢查询结束。
        if self.retired.is_set() or sip.isdeleted(self.result):
            return
        try:
            self.result.finished.emit(self.request_id, value, error)
        except RuntimeError:
            # 退出恰好发生在判断与 emit 之间，QRunnable 内的未捕获异常会导致进程中止。
            if not self.retired.is_set() and not sip.isdeleted(self.result):
                logger.exception("[browser] 查询结果投递失败")


class AsyncDataLoader(QObject):
    """查询在线程池执行。Qt 在卡片销毁时自动断开结果投递。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending = {}
        self._next_id = 0
        self._retired = threading.Event()
        self.destroyed.connect(self._retired.set)
        self._result = _QueryResult()
        # QRunnable 从工作线程发出信号，Qt 自动排队到接收对象所在的界面线程。
        self._result.finished.connect(self._deliver)

    def load(self, query_name: str, on_done: Callable, *args, on_error: Callable | None = None, **kwargs):
        if self._retired.is_set():
            return
        query = {
            "history": query_history,
            "recent_web_pages": recent_web_pages,
            "bookmarks": query_bookmarks,
            "downloads": query_downloads,
            "suggestions": query_suggestions,
            "search_history": search_history,
        }[query_name]
        self._next_id += 1
        request_id = self._next_id
        job = _ReadQuery(request_id, partial(query, *args, **kwargs), self._result, self._retired)
        pool = QThreadPool.globalInstance()
        if pool is None:
            raise RuntimeError("浏览器查询线程池不可用")
        self._pending[request_id] = (on_done, on_error)
        try:
            pool.start(job)
        except Exception:
            # 未入队的任务不会触发结果信号，不应一直保留卡片和回调。
            self._pending.pop(request_id, None)
            raise

    def _deliver(self, request_id, value, error):
        callbacks = self._pending.pop(request_id, None)
        if callbacks is None:
            return
        on_done, on_error = callbacks
        if error:
            if on_error is not None:
                on_error(error)
            else:
                logger.error(f"[browser] 数据查询失败: {error}")
        else:
            on_done(value)

    def cleanup(self):
        self._retired.set()
        self._pending.clear()
