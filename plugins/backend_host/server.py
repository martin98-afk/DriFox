"""桌面后端入口。仅此进程持有会话连接、运行时、工具和订阅释放函数。"""

import os
import threading
from functools import partial

from drifox_zero.sdk import pool_for

from .channel import Channel
from .dependencies import activity, chat_session, command, dispatch, permissions, plugin_host, state, subscribe, workspace


class Server:
    def __init__(self, sock):
        self.stopped = threading.Event()
        self.channel = Channel(sock, self.receive, self.stopped.set)
        self.windows = {}
        self.controllers = {}
        self.listeners = {}

    def _notify(self, token, event, member, *args, **kwargs):
        self.channel.send(op="notice", data=dict(token=token, event=event, member=member, args=args, kwargs=kwargs))

    def _subscribe(self, token, name, members):
        key = token, name
        if release := self.listeners.pop(key, None):
            release()
        if members is not None:
            emit = partial(self._notify, token, name)
            callback = {key: partial(emit, key) for key in members} if name == "turn" else partial(emit, "")
            self.listeners[key] = subscribe(token, name, callback)

    def _detach(self, token):
        self.windows.pop(token, None)
        for key in tuple(self.listeners):
            if key[0] == token:
                self.listeners.pop(key)()
        command(token, "detach")
        if controller := self.controllers.pop(token, None):
            controller.close()

    def _session(self, token, record):
        current = state(token, "session_by_id", record["session_id"])
        if current is None:
            return chat_session.ChatSession.from_dict(record)
        return current

    def _apply(self, token, edits):
        for sid, changes in edits.items():
            current = state(token, "session_by_id", sid)
            if current is None:
                continue
            fields = current.to_dict(consolidated=False)
            for key, value in changes.items():
                if key not in fields or key in ("session_id", "message_count"):
                    raise ValueError("未知会话字段")
                if key == "messages" and (state(token, "runner", sid) or {}).get("busy"):
                    continue
                setattr(current, key, value)

    def receive(self, op, *, token="", name="", args=(), kwargs=None, sessions=(), edits=None, **data):
        kwargs = kwargs or {}
        if op == "hello":
            return {"version": 1, "pid": os.getpid()}
        if op == "activity":
            if name not in ("list_active", "activity", "dismiss_error", "stop", "pending_count", "snapshot", "sweep"):
                raise ValueError("未知活动请求")
            return getattr(activity, name)(*args, **kwargs)
        if op == "attach":
            scope = data["scope"]
            key = command("", "attach", scope_id=scope)
            self.windows[key] = scope
            return key
        if token not in self.windows:
            raise LookupError("窗口已断开")
        if op == "detach":
            return self._detach(token)
        if op == "subscribe":
            return self._subscribe(token, name, data["members"])
        if op == "workspace":
            return workspace(self.windows[token], name, *args, **kwargs)
        if op == "permissions":
            if token not in self.controllers:
                controller = self.controllers[token] = permissions.ToolPermissionController()
                command(token, "set_tool_permission_controller", controller)
            return self.controllers[token].restore_snapshot(data["settings"])
        if edits:
            self._apply(token, edits)
        for index in sessions:
            values = args if isinstance(index, int) else kwargs
            values[index] = self._session(token, values[index])
        if op == "state":
            result = state(token, name, *args, **kwargs)
        elif op == "command":
            if name in ("replace_sessions", "set_tool_permission_controller", "attach", "detach"):
                raise ValueError("未知桌面命令")
            if name == "finalize_stop":
                args = [partial(self._notify, token, data["once"], "")]
            result = command(token, name, *args, **kwargs)
        else:
            raise ValueError("未知后端操作")
        if name == "sessions":
            return [session.to_dict(consolidated=False) for session in result]
        if isinstance(result, chat_session.ChatSession):
            return result.to_dict(consolidated=False)
        return result

    def changed(self, sid, row):
        self.channel.send(op="activity", data=dict(sid=sid, row=row))

    def reverse(self, route, target, **_):
        if self.channel.closed.is_set():
            return False
        return self.channel.call(route, target=target, timeout=5)

    def serve(self):
        pool = pool_for(plugin="backend_host", surface="ui")
        if pool is None:
            raise RuntimeError("未建立交互能力池")
        for route, register in (("browser.open", "browser.register"), ("document.preview", "document.preview.register")):
            pool[register](partial(self.reverse, route))
        activity.add_activity_listener(self.changed)
        try:
            self.channel.start()
            dispatch.wait_for(self.stopped.is_set)
        finally:
            activity.remove_activity_listener(self.changed)
            self.channel.close()
            for token in tuple(self.windows):
                self._detach(token)


def run(sock):
    host = plugin_host()
    try:
        host.start_runtime()
        Server(sock).serve()
    finally:
        host.stop()
