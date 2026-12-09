# -*- coding: utf-8 -*-
"""在 UI 主线程执行宿主 MCP 网关转交的浏览器操作。"""

import threading
from typing import Any


# 复用 external_open 的主线程派发器（install_redirect 时已在主线程创建）
from .external_open import _get_dispatcher

def _run_js_sync(view, js: str, timeout: float = 8.0) -> Any:
    """在主线程内同步执行 JS 并返回结果（QEventLoop 等待回调）"""
    from PyQt5.QtCore import QEventLoop, QTimer

    result = {"value": None, "done": False}
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)

    def _cb(value):
        result["value"] = value
        result["done"] = True
        loop.quit()

    view.page().runJavaScript(js, _cb)
    timer.start(int(timeout * 1000))
    if not result["done"]:
        loop.exec_()
    timer.stop()
    return result.get("value")


def _to_html_sync(view, timeout: float = 8.0) -> str:
    """主线程内同步获取页面 HTML"""
    from PyQt5.QtCore import QEventLoop, QTimer

    result = {"value": "", "done": False}
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)

    def _cb(value):
        result["value"] = value or ""
        result["done"] = True
        loop.quit()

    view.page().toHtml(_cb)
    timer.start(int(timeout * 1000))
    if not result["done"]:
        loop.exec_()
    timer.stop()
    return result.get("value") or ""


def _wait_load(view, navigate, timeout: float = 15.0) -> bool:
    """等待页面加载完成（loadFinished 同步化）"""
    from PyQt5.QtCore import QEventLoop, QTimer

    result = {"ok": False}
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    def finished(ok):
        result["ok"] = bool(ok)
        result["done"] = True
        loop.quit()

    view.loadFinished.connect(finished)
    try:
        timer.start(int(timeout * 1000))
        navigate()
        if not result.get("done"):
            loop.exec_()
    finally:
        timer.stop()
        view.loadFinished.disconnect(finished)
    return result["ok"]


# ── 浏览器操作（均在主线程执行）──

def _ensure_browser():
    from .browser_window import reveal_browser

    card = reveal_browser()
    return (card, card._current_view()) if card is not None else (None, None)


def _current_view():
    """获取当前活动视图（浏览器未开时尝试自动打开）"""
    return _ensure_browser()[1]


def _op_navigate(url: str, wait: bool = True) -> dict:
    card, view = _ensure_browser()
    if card is None or view is None:
        return {"ok": False, "error": "浏览器未打开且无法自动打开"}
    from .url_bar import normalize_url

    target = normalize_url(url) or url
    if wait:
        if not _wait_load(view, lambda: view.setUrl(_to_qurl(target))):
            return {"ok": False, "error": "网页加载失败或超时"}
    else:
        view.setUrl(_to_qurl(target))
    return {"ok": True, "url": view.url().toString(), "title": view.title()}


def _op_read(mode: str = "text") -> dict:
    view = _current_view()
    if view is None:
        return {"ok": False, "error": "浏览器未打开"}
    url = view.url().toString()
    title = view.title()
    if mode == "html":
        content = _to_html_sync(view)
    else:
        js = (
            "(function(){"
            "var b=document.body;if(!b)return '';"
            "var t=b.innerText||b.textContent||'';"
            "return t.replace(/\\n{3,}/g,'\\n\\n').slice(0,200000);"
            "})();"
        )
        content = _run_js_sync(view, js) or ""
    return {"ok": True, "url": url, "title": title, "content": content}


def _op_execute_js(js: str) -> dict:
    view = _current_view()
    if view is None:
        return {"ok": False, "error": "浏览器未打开"}
    value = _run_js_sync(view, js)
    return {"ok": True, "result": value}


def _op_screenshot() -> dict:
    view = _current_view()
    if view is None:
        return {"ok": False, "error": "浏览器未打开"}
    pixmap = view.grab()
    if pixmap.isNull():
        return {"ok": False, "error": "截图失败"}
    from PyQt5.QtCore import QDateTime

    from .paths import screenshots_dir

    out_dir = screenshots_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"screenshot_{QDateTime.currentMSecsSinceEpoch()}.png"
    if not pixmap.save(str(path), "PNG"):
        return {"ok": False, "error": "截图保存失败"}
    return {"ok": True, "path": str(path)}


def _op_back() -> dict:
    view = _current_view()
    if view is None:
        return {"ok": False, "error": "浏览器未打开"}
    if view.history().canGoBack():
        _wait_load(view, view.back)
    return {"ok": True, "url": view.url().toString()}


def _op_forward() -> dict:
    view = _current_view()
    if view is None:
        return {"ok": False, "error": "浏览器未打开"}
    if view.history().canGoForward():
        _wait_load(view, view.forward)
    return {"ok": True, "url": view.url().toString()}


def _op_reload() -> dict:
    view = _current_view()
    if view is None:
        return {"ok": False, "error": "浏览器未打开"}
    if not _wait_load(view, view.reload):
        return {"ok": False, "error": "刷新失败或超时"}
    return {"ok": True}


def _op_tabs() -> dict:
    from .browser_window import _get_current_card

    card = _get_current_card()
    if card is None:
        return {"ok": False, "error": "浏览器未打开"}
    tabs = []
    for i, entry in enumerate(card._views):
        tabs.append({
            "index": i,
            "title": entry.get("title", ""),
            "url": entry.get("url", ""),
            "active": i == card._tab_bar.currentIndex(),
        })
    return {"ok": True, "tabs": tabs, "active": card._tab_bar.currentIndex()}


def _op_switch_tab(index: int) -> dict:
    from .browser_window import _get_current_card

    card = _get_current_card()
    if card is None:
        return {"ok": False, "error": "浏览器未打开"}
    if not (0 <= index < len(card._views)):
        return {"ok": False, "error": f"标签索引越界: {index}"}
    card._tab_bar.setCurrentIndex(index)
    return {"ok": True, "index": index}


def _op_new_tab(url: str = "") -> dict:
    from .browser_window import _get_current_card

    card = _get_current_card()
    if card is None:
        return {"ok": False, "error": "浏览器未打开"}
    idx = card._new_tab(url)
    return {"ok": True, "index": idx}


def _op_close_tab(index: int) -> dict:
    from .browser_window import _get_current_card

    card = _get_current_card()
    if card is None:
        return {"ok": False, "error": "浏览器未打开"}
    if not (0 <= index < len(card._views)):
        return {"ok": False, "error": f"标签索引越界: {index}"}
    card._close_tab(index)
    return {"ok": True}


def _to_qurl(url: str):
    from PyQt5.QtCore import QUrl

    return QUrl(url)


# ── HTTP 请求处理 ──

_OP_HANDLERS = {
    "navigate": lambda args: _dispatch_qt(lambda: _op_navigate(args.get("url", ""), args.get("wait", True))),
    "read": lambda args: _dispatch_qt(lambda: _op_read(args.get("mode", "text"))),
    "execute_js": lambda args: _dispatch_qt(lambda: _op_execute_js(args.get("js", ""))),
    "screenshot": lambda args: _dispatch_qt(_op_screenshot),
    "back": lambda args: _dispatch_qt(_op_back),
    "forward": lambda args: _dispatch_qt(_op_forward),
    "reload": lambda args: _dispatch_qt(_op_reload),
    "tabs": lambda args: _dispatch_qt(_op_tabs),
    "switch_tab": lambda args: _dispatch_qt(lambda: _op_switch_tab(int(args.get("index", 0)))),
    "new_tab": lambda args: _dispatch_qt(lambda: _op_new_tab(args.get("url", ""))),
    "close_tab": lambda args: _dispatch_qt(lambda: _op_close_tab(int(args.get("index", 0)))),
}


def _dispatch_qt(fn, timeout: float = 20.0):
    """派发 Qt 操作到主线程执行并同步等待结果（当前即主线程则直接执行）"""
    dispatcher = _get_dispatcher()
    if dispatcher is None:
        # 派发器未就绪时，仅主线程可直接执行；非主线程禁止跨线程 UI 操作
        try:
            from PyQt5.QtCore import QThread
            from PyQt5.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None and QThread.currentThread() != app.thread():
                return {"ok": False, "error": "主线程派发器未就绪"}
        except Exception:
            pass
        return fn()
    event = threading.Event()
    result = {"value": None, "done": False}

    def _do():
        try:
            result["value"] = fn()
        except Exception as e:
            result["value"] = {"ok": False, "error": f"操作异常: {e}"}
        finally:
            result["done"] = True
            event.set()

    dispatcher.call(_do)
    event.wait(timeout)
    if not result["done"]:
        return {"ok": False, "error": "主线程响应超时"}
    return result["value"]
