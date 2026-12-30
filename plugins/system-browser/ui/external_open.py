"""浏览器只接收交互能力转发的地址，显式外部打开直接交给操作系统。"""

import sys
from typing import Any, Optional

from loguru import logger
from PyQt5.QtCore import QObject, pyqtSignal


class _MainThreadDispatcher(QObject):
    """跨线程派发器：信号 AutoConnection 自动投递到接收者（主线程）事件循环。

    ⚠️ QTimer.singleShot 的定时器依附于调用线程，在无事件循环的工作线程里
    永远不会触发；必须用信号投递到主线程，才能保证 UI 操作真正执行。
    """

    _requested = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self._requested.connect(self._handle)

    def _handle(self, fn):
        try:
            fn()
        except Exception:
            logger.exception("[browser-redirect] 主线程派发任务异常")

    def call(self, fn):
        self._requested.emit(fn)


_dispatcher: Optional[_MainThreadDispatcher] = None


def _get_dispatcher() -> Optional[_MainThreadDispatcher]:
    """获取主线程派发器（须在主线程创建，否则返回 None 走直接调用）"""
    global _dispatcher
    if _dispatcher is None:
        try:
            from PyQt5.QtCore import QThread
            from PyQt5.QtWidgets import QApplication

            app = QApplication.instance()
            if app is None or QThread.currentThread() != app.thread():
                return None  # 不在主线程，不能安全创建
            _dispatcher = _MainThreadDispatcher()
        except Exception:
            return None
    return _dispatcher


def _open_in_browser(url: Any) -> bool:
    """尝试用内置浏览器打开链接：显示浏览器卡片 + 新开标签页导航

    浏览器不可用（插件未注册 / 卡片创建失败）返回 False，由调用方回退系统。
    """
    # 先规范化（Path / QUrl / 含空白 str → 字符串 + file:// URL）
    from .redirect_config import _normalize_to_str

    url = _normalize_to_str(url) if url else url
    try:
        from .browser_window import open_browser_tab
        from .url_bar import normalize_url

        # http/https 走 normalize_url（地址栏 URL 规范化），file:// 直接用
        if url and url.lower().startswith("file://"):
            target = url
        else:
            target = normalize_url(url) or url

        if open_browser_tab(target) is None:
            logger.warning(f"[browser-redirect] 浏览器页签不可用，回退系统浏览器: {url}")
            return False
        logger.info(f"[browser-redirect] 已在内置浏览器新标签打开: {target}")
        return True
    except Exception:
        logger.exception(f"[browser-redirect] 打开内置浏览器异常，回退系统浏览器: {url}")
        return False


def _open_in_browser_threadsafe(url: str, timeout: float = 8.0) -> bool:
    """线程安全入口：非 UI 线程调用时派发到主线程执行并同步等待结果

    返回真实结果：主线程成功打开 → True；失败 → False（调用方回退系统浏览器）。
    避免异步"假成功"（QTimer.singleShot 在工作线程永远不会触发）。
    """
    from concurrent.futures import Future

    try:
        from PyQt5.QtCore import QThread
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return False
        if QThread.currentThread() != app.thread():
            dispatcher = _get_dispatcher()
            if dispatcher is None:
                # ⚠️ 绝不能直接调用：跨线程创建 QWidget 会导致 Qt 崩溃。
                # 派发器不可用（应只在插件安装前出现）→ 回退系统浏览器。
                logger.warning("[browser-redirect] 派发器不可用且当前非主线程，回退系统浏览器（避免跨线程 UI 崩溃）")
                return False
            result = Future()

            def deliver():
                if result.set_running_or_notify_cancel():
                    try:
                        result.set_result(_open_in_browser(url))
                    except Exception as exc:
                        result.set_exception(exc)

            dispatcher.call(deliver)
            try:
                return result.result(timeout)
            except TimeoutError:
                # 尚未开始就撤销，避免系统回退之后又打开第二次。
                if result.cancel():
                    return False
                return result.result()
    except Exception:
        logger.exception("无法派发网页打开请求")
        return False
    return _open_in_browser(url)


def open_url(url: str, *, source: str) -> bool:
    from .redirect_config import should_intercept

    return should_intercept(url, source) and _open_in_browser_threadsafe(url)


def _shell_open(url: str) -> bool:
    """使用系统默认应用打开"""
    try:
        if sys.platform == "win32":
            import ctypes

            rc = ctypes.windll.shell32.ShellExecuteW(None, "open", url, None, None, 1)
            if rc > 32:
                return True
            logger.warning(f"[browser-external] ShellExecuteW 失败 rc={rc}: {url[:80]}")
            return False
        import subprocess

        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, url])
        return True
    except Exception:
        logger.exception(f"[browser-external] 系统级打开失败: {url[:80]}")
        return False


def open_url_external(url: str) -> bool:
    return bool(url) and _shell_open(url)
