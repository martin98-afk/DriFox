# -*- coding: utf-8 -*-
"""在 UI 主线程执行宿主 MCP 网关转交的浏览器操作。"""

import threading
from datetime import datetime
from typing import Any

from PyQt5 import sip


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
    if not result["done"]:
        raise TimeoutError("等待网页脚本超时")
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
        if not sip.isdeleted(view):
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

    target = normalize_url(url)
    if not target or not _to_qurl(target).isValid() or _to_qurl(target).scheme() not in {"file", "http", "https"}:
        return {"ok": False, "error": "请提供有效的网页地址"}
    if wait:
        if not _wait_load(view, lambda: card._navigate_to_url(target)):
            return {"ok": False, "error": "网页加载失败或超时"}
    else:
        card._navigate_to_url(target)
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
    return capture(view)


def capture(view):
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
    from .browser_window import _get_current_card, browser_cards

    cards = browser_cards()
    if not cards:
        return {"ok": False, "error": "浏览器未打开"}
    current = _get_current_card()
    active = next((i for i, card in enumerate(cards) if card.isVisible()), -1)
    if active < 0 and current in cards:
        active = cards.index(current)
    tabs = [
        {
            "index": i,
            "title": card.tab_title(),
            "url": card.current_url(),
            "active": i == active,
        }
        for i, card in enumerate(cards)
    ]
    return {"ok": True, "tabs": tabs, "active": active}


def _op_switch_tab(index: int) -> dict:
    from .browser_window import browser_cards

    cards = browser_cards()
    if not cards:
        return {"ok": False, "error": "浏览器未打开"}
    if not (0 <= index < len(cards)):
        return {"ok": False, "error": f"标签索引越界: {index}"}
    cards[index].activate()
    return {"ok": True, "index": index}


def _op_new_tab(url: str = "") -> dict:
    from .browser_window import reveal_browser

    card = reveal_browser()
    if card is None:
        return {"ok": False, "error": "浏览器未打开"}
    card._new_tab(url)
    return {"ok": True}


def _op_close_tab(index: int) -> dict:
    from .browser_window import browser_cards

    cards = browser_cards()
    if not cards:
        return {"ok": False, "error": "浏览器未打开"}
    if not (0 <= index < len(cards)):
        return {"ok": False, "error": f"标签索引越界: {index}"}
    cards[index]._close_card()
    return {"ok": True}


def _to_qurl(url: str):
    from PyQt5.QtCore import QUrl

    return QUrl(url)


# 所有 MCP 访问都必须经过同一个主线程入口，手动接管期间仅暴露状态。
_LABELS = {
    "navigate": "打开网页",
    "read": "读取网页",
    "execute_js": "执行脚本",
    "screenshot": "截取视口",
    "back": "后退",
    "forward": "前进",
    "reload": "刷新",
    "tabs": "查看标签",
    "switch_tab": "切换标签",
    "new_tab": "新建标签",
    "close_tab": "关闭标签",
    "snapshot": "获取页面快照",
    "click": "点击",
    "type": "输入",
    "scroll": "滚动",
    "select": "选择选项",
    "wait": "等待元素",
    "hover": "悬停",
    "press": "按键",
    "pointer": "指针操作",
    "takeover": "请求手动接管",
}


def perform(op, args):
    return _dispatch_qt(lambda: _perform_on_ui(op, args))


def _perform_on_ui(op, args):
    from .automation import interact
    from .browser_window import _get_current_card, reveal_browser

    card = _get_current_card()
    if op == "status":
        return {"ok": True, "opened": bool(card), "manual": bool(card and card.manual)}
    if card is not None and card.manual:
        return {"ok": False, "error": "用户已手动接管，请等待用户恢复 AI 访问"}
    if op not in _LABELS:
        return {"ok": False, "error": "未知操作"}
    if card is None or not card.isVisible():
        if op == "new_tab":
            from .browser_window import open_browser_tab

            new_card = open_browser_tab(str(args.get("url") or ""))
            if new_card is None:
                return {"ok": False, "error": "浏览器无法打开"}
            new_card.activity.insert(0, datetime.now().strftime("%H:%M:%S") + "   " + _LABELS[op])
            del new_card.activity[10:]
            return {"ok": True}
        card = reveal_browser()
    if card is None:
        return {"ok": False, "error": "浏览器无法打开"}
    epoch = card.control_epoch
    card.activity.insert(0, datetime.now().strftime("%H:%M:%S") + "   " + _LABELS[op])
    del card.activity[10:]
    if op == "takeover":
        card.takeover(str(args.get("reason") or "请在浏览器中完成操作。"))
        return {"ok": True}
    handlers = {
        "navigate": lambda: _op_navigate(args.get("url", ""), args.get("wait", True)),
        "read": lambda: _op_read(args.get("mode", "text")),
        "execute_js": lambda: _op_execute_js(args.get("js", "")),
        "screenshot": _op_screenshot,
        "back": _op_back,
        "forward": _op_forward,
        "reload": _op_reload,
        "tabs": _op_tabs,
        "switch_tab": lambda: _op_switch_tab(int(args["index"])),
        "new_tab": lambda: _op_new_tab(args.get("url", "")),
        "close_tab": lambda: _op_close_tab(int(args["index"])),
    }
    card.running += 1
    card._changed()
    try:
        if op in handlers:
            result = handlers[op]()
        else:
            result = interact(card, op, args, _run_js_sync)
    finally:
        card.running -= 1
        if not sip.isdeleted(card) and not card.manual:
            card.busy.start(1800)
            card._changed()
    # 加载、等待或 JS 回调期间嵌套事件循环可能已经处理了用户接管。
    if sip.isdeleted(card) or card.control_epoch != epoch:
        return {"ok": False, "error": "浏览器已关闭或用户已接管，本次结果已丢弃"}
    return result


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
    result = {"value": None}

    def _do():
        if event.is_set():
            return
        try:
            result["value"] = fn()
        except Exception as e:
            result["value"] = {"ok": False, "error": f"操作异常: {e}"}
        finally:
            event.set()

    dispatcher.call(_do)
    if not event.wait(timeout):
        event.set()
        return {"ok": False, "error": "主线程响应超时"}
    return result["value"]
