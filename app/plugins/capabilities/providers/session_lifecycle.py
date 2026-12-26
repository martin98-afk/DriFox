"""只读会话生命周期能力。宿主负责定位、监听、断连，插件只接收数据。"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from loguru import logger
from PyQt5.QtCore import QObject, pyqtBoundSignal, pyqtSignal

from app.core.conversation.events import SESSION_REMOVED
from app.core.infra.ui_event_bus import UIEventBus


def registered_windows() -> dict:
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry.get_instance()
    return dict(getattr(registry, "_window_main_widgets", {}) or {})


def _status(session_id: str, window_id: str = "") -> dict:
    """窗口只用于缩小查找范围，任务始终归属于指定会话。"""
    if not session_id:
        return {}
    for wid, widget in registered_windows().items():
        if window_id and wid != window_id:
            continue
        try:
            current = getattr(widget.session_manager.get_current_session(), "session_id", "") == session_id
            backend = getattr(widget, "backend", None)
            if not current:
                owns = getattr(widget, "_session_in_window", None) or getattr(backend, "owns_session", None)
                if not callable(owns) or not owns(session_id):
                    continue
            busy = getattr(backend, "_internal_delivery_is_busy", None)
            active = callable(busy) and busy(session_id) is True
            if current:
                engine = getattr(backend, "chat_engine", None)
                active = active or bool(
                    getattr(engine, "is_streaming", False)
                    or getattr(widget, "_is_streaming", False)
                    or getattr(widget, "_deferred_send_pending", 0)
                )
            return {"window_id": str(wid), "busy": active}
        except Exception as exc:
            logger.debug(f"[session.lifecycle] 跳过已不可用的窗口 {wid}: {exc}")
    return {}


class _WindowEventBridge(QObject):
    """单窗口事件桥：把 backend 信号搬回主线程后再转给订阅者。

    backend 的 stream_finished 等在 worker 线程 emit；若直接 connect 到普通
    callable，Qt 会在发射线程就地执行，等于在 worker 线程摸任务表和窗口。
    桥是主线程 QObject，AutoConnection 自动排队回主线程，槽内再 emit 内部
    信号给订阅者（同线程直连）。
    """

    if TYPE_CHECKING:
        forwarded: pyqtBoundSignal
    else:
        forwarded = pyqtSignal(str, str, str, dict)  # event_name, window_id, session_id, payload

    def __init__(self, window_id: str, widget: Any):
        super().__init__()
        self._window_id = str(window_id)
        self._widget = widget

    def _current_session_id(self) -> str:
        try:
            session = self._widget.session_manager.get_current_session()
            return str(getattr(session, "session_id", "") or "")
        except Exception:  # noqa: BLE001 - 窗口销毁中，视为空会话
            return ""

    def on_stream_finished(self, response: Any = "") -> None:
        self.forwarded.emit(
            "stream_finished", self._window_id, self._current_session_id(), {"response": str(response or "")}
        )

    def on_stream_started(self) -> None:
        self.forwarded.emit("stream_started", self._window_id, self._current_session_id(), {})

    def on_messages_updated(self) -> None:
        self.forwarded.emit("messages_updated", self._window_id, self._current_session_id(), {})

    def on_error(self, error: Any = "") -> None:
        self.forwarded.emit("error_occurred", self._window_id, self._current_session_id(), {"error": str(error or "")})

    def on_session_changed(self, session_id: Any = "") -> None:
        sid = str(session_id or "")
        self.forwarded.emit("session_changed", self._window_id, sid, {"session_id": sid})

    def on_session_event(self, session_id: Any = "", event_name: Any = "", payload: Any = None) -> None:
        """新后端 session_event(session_id, event_name, payload)：含后台会话与真实会话 id。"""
        name = str(event_name or "").strip()
        if not name:
            return
        self.forwarded.emit(name, self._window_id, str(session_id or ""), dict(payload or {}))


# backend 信号名 → 桥槽方法名
_SIGNAL_HANDLERS = {
    "stream_finished": "on_stream_finished",
    "stream_started": "on_stream_started",
    "messages_updated": "on_messages_updated",
    "error_occurred": "on_error",
    "session_changed": "on_session_changed",
}


class _Subscription:
    """主线程刷新事件桥，窗口销毁、替换或插件卸载时逐条断开。"""

    def __init__(self, ctx, callback):
        self.ctx = ctx
        self.callback = callback
        self.bridges: dict[str, tuple[Any, _WindowEventBridge, list]] = {}
        self.bus = UIEventBus.get_instance()
        from app.plugins.capabilities.injection import BoundResource
        from app.utils.info_bar_guard import install_guard

        install_guard()
        self.check = getattr(ctx, "check_access", None)
        self.bus.subscribe(SESSION_REMOVED, self.removed, plugin_name=ctx.plugin)
        try:
            self.close = BoundResource(ctx, "session.lifecycle", self.disconnect).close
        except Exception:
            self.disconnect()
            raise

    def active(self):
        if self.callback is None:
            return False
        if self.check:
            try:
                self.check()
            except PermissionError:
                return False
        return True

    def dispatch(self, event, window_id, session_id, payload):
        callback = self.callback
        if callback is None or not self.active():
            return
        try:
            callback(event, window_id, session_id, payload)
        except Exception:
            logger.exception(f"[session.lifecycle] 插件 {self.ctx.plugin} 处理事件 {event} 失败")

    def removed(self, payload):
        if self.callback and payload.get("session_id"):
            self.dispatch(SESSION_REMOVED, payload.get("window_id", ""), payload["session_id"], {})

    def detach(self, wid):
        _, bridge, connections = self.bridges.pop(wid)
        for signal, handler in connections:
            try:
                signal.disconnect(handler)
            except TypeError, RuntimeError:
                pass
        bridge.deleteLater()

    def refresh(self):
        if not self.active():
            return
        widgets = registered_windows()
        for wid, (old, bridge, _) in list(self.bridges.items()):
            widget = widgets.get(wid)
            if widget is not bridge._widget or getattr(widget, "backend", None) is not old:
                self.detach(wid)
        for wid, widget in widgets.items():
            backend = getattr(widget, "backend", None)
            if wid in self.bridges or backend is None:
                continue
            bridge = _WindowEventBridge(wid, widget)
            connections = []
            session_events = False
            for name, method in (("session_event", "on_session_event"), *_SIGNAL_HANDLERS.items()):
                if session_events and name != "session_changed":
                    continue
                signal = getattr(backend, name, None)
                handler = getattr(bridge, method)
                if signal is None:
                    continue
                try:
                    signal.connect(handler)
                    connections.append((signal, handler))
                    if name == "session_event":
                        session_events = True
                except (AttributeError, RuntimeError, TypeError) as exc:
                    logger.debug(f"[session.lifecycle] 无法监听 {name}: {exc}")
            if not connections:
                bridge.deleteLater()
                continue
            bridge.forwarded.connect(self.dispatch)
            connections.append((bridge.forwarded, self.dispatch))
            self.bridges[wid] = (backend, bridge, connections)

    def disconnect(self):
        # 在撤权线程立即封住已排队事件，窗口桥与事件总线仍在主线程回收。
        self.callback = None
        if threading.current_thread() is not threading.main_thread():
            from app.utils.info_bar_guard import post_to_main

            if post_to_main(self._detach_all):
                return
        self._detach_all()

    def _detach_all(self):
        self.bus.unsubscribe(SESSION_REMOVED, self.removed)
        for wid in list(self.bridges):
            self.detach(wid)


def session_lifecycle(host, ctx):
    def subscribe(callback):
        subscription = _Subscription(ctx, callback)
        return {"refresh": subscription.refresh, "close": subscription.close}

    def api():
        return {"status": _status, "subscribe": subscribe}

    return api
