"""工具插件的会话生命周期。仅传普通数据，窗口、线程与派发权保留在宿主。"""

import logging

log = logging.getLogger(__name__)


def listeners():
    from app.tools.registry import ToolRegistry
    from app.plugins.capabilities.resolve import declared_for

    seen = set()
    for entry in ToolRegistry.get_instance().list():
        callback = (entry.metadata or {}).get("session_event")
        if not callable(callback) or not entry.source.startswith("plugin:"):
            continue
        name = entry.source[7:]
        if name in seen:
            continue
        declared = declared_for(name) or ()
        if "session.read" in declared:
            seen.add(name)
            yield name, callback, declared


def invoke(callback, event, **ctx):
    try:
        response = callback(event, ctx)
        return response if isinstance(response, dict) else {}
    except Exception:
        log.exception("会话扩展处理 %s 失败", event)
        return {}


class TurnEvents:
    def __init__(self, sid, child=False):
        self.sid = sid
        self.child = child
        self.state = {}
        self.had_tools = False
        if sid:
            for name, cb, _ in listeners():
                local = {}
                self.state[name] = (cb, local)
                invoke(cb, "start", session_id=sid, child=child, local=local)

    def emit(self, event, **data):
        stop = ""
        if self.state:
            for name, cb, caps in listeners():
                slot = self.state.get(name)
                if slot and slot[0] is cb:
                    out = invoke(cb, event, session_id=self.sid, child=self.child, local=slot[1], **data)
                    if "session.interrupt" in caps and out.get("stop"):
                        stop = str(out["stop"])
        return stop


def sid_of(window):
    manager = getattr(window, "session_manager", None)
    return getattr(manager.get_current_session(), "session_id", "") if manager else ""


def notice(window, text):
    from qfluentwidgets import InfoBar, InfoBarPosition

    if text:
        InfoBar.info("会话", str(text), parent=window.window(), duration=6500, position=InfoBarPosition.BOTTOM)


def dispatch_command(window, command, args):
    for name, cb, _ in listeners():
        if command != name:
            continue
        out = invoke(cb, "command", session_id=sid_of(window), args=args)
        if out.get("handled"):
            notice(window, out.get("notice"))
            if out.get("wake"):
                schedule(window)
            return True
    return False


def valid(ticket, sid):
    name, callback, original, key = ticket
    return original == sid and any(
        n == name
        and cb is callback
        and "session.send" in caps
        and invoke(cb, "validate", session_id=sid, key=key).get("valid")
        for n, cb, caps in listeners()
    )


def schedule(window):
    from PyQt5.QtCore import QTimer
    from app.core.conversation.action_queue import get_action_queue

    available = list(listeners())
    if not available:
        return
    sid = sid_of(window)
    if not sid:
        return
    token = getattr(window, "_reply_token", None)
    candidates = []
    for name, cb, caps in available:
        if "session.send" not in caps:
            continue
        out = invoke(cb, "pending", session_id=sid)
        notice(window, out.get("notice"))
        if out.get("key") is not None:
            candidates.append((name, cb, sid, out["key"]))
    if not candidates:
        return

    def attempt():
        if getattr(window, "_is_destroyed", False) or token is not window._reply_token or sid != sid_of(window):
            return
        if window._is_streaming or window._deferred_send_pending or window._pending_message_queue:
            return
        if getattr(window, "_pending_history_load", None) or getattr(window, "_pending_close_after_leave", False):
            return
        for ticket in candidates:
            if not valid(ticket, sid):
                continue
            if window._worker_actually_busy() or get_action_queue().peek(window._window_id):
                QTimer.singleShot(100, attempt)
                return
            name, cb, _, key = ticket
            out = invoke(cb, "idle", session_id=sid, key=key)
            if not out.get("text"):
                continue
            try:
                window._on_send_clicked(
                    out["text"], hook_event="SessionIdle", preserve_input=True, ephemeral=True, session_ticket=ticket
                )
            except Exception:
                log.exception("空闲会话动作启动失败: %s", name)
            if not window._is_streaming:
                invoke(cb, "rejected", session_id=sid, key=key)
            break

    QTimer.singleShot(0, attempt)
