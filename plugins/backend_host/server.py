"""桌面后端入口。仅此进程持有会话连接、运行时、工具和订阅释放函数。"""

import os
import threading
from functools import partial

from drifox_zero.sdk import pool_for

from . import ports
from .routes import Routes
from .channel import Channel, TEAM_OPERATIONS, MODEL_SETTINGS, tool_result
from .dependencies import settings
from .dependencies import actions, event_bus, teams
from .dependencies import activity, chat_session, command, dispatch, permissions, plugin_host, state, subscribe, workspace


class Server:
    def __init__(self, sock):
        self.stopped = threading.Event()
        self.channel = Channel(sock, self.receive, self.stopped.set)
        self.routes = Routes(self.channel)
        self.windows = {}
        self.controllers = {}
        self.listeners = {}

    def _notify(self, token, event, member, *args, **kwargs):
        values = list(args)
        if (member or event) in ("tool_result_received", "background_tool_result") and len(values) >= 4:
            values[3] = tool_result(values[3])
        sessions = []
        for index, value in enumerate(values):
            if isinstance(value, chat_session.ChatSession):
                sessions.append(index)
                values[index] = value.to_dict(consolidated=False)
        self.channel.send(op="notice", data=dict(token=token, event=event, member=member,
                                                 args=values, kwargs=kwargs, sessions=sessions))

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
        if op == "setting":
            if name not in MODEL_SETTINGS:
                raise PermissionError("未知模型设置")
            getattr(settings(), name).value = data["value"]
            return
        if op == "route":
            return self.routes.invoke(name, args=args, kwargs=kwargs, **data)
        if op == "unsubscribe":
            return self.routes.close(data["key"])
        if op == "port":
            return ports.deliver(args=args, kwargs=kwargs, **data)
        if op == "hello":
            return {"version": 1, "pid": os.getpid()}
        if op == "team":
            if name not in TEAM_OPERATIONS:
                raise ValueError("未知团队操作")
            if name == "set_active_window_ids" and args:
                args[0] = set(args[0])
            return getattr(teams(), name)(*args, **kwargs)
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
        if name == "trigger_hook" and result:
            return [dict(success=entry.success, output=entry.output, status_message=entry.status_message) for entry in result]
        if name == "get_primary_agents":
            return [agent.to_dict() for agent in result]
        if name == "get_agent" and result is not None:
            return result.to_dict()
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

    def membership(self, payload):
        self.channel.send(op="membership", data=payload)

    def transfer(self, scope):
        if scope in self.windows.values():
            for item in actions.get_action_queue().take_pending(scope):
                self.channel.send(op="action", data=dict(scope=scope, **item))

    def immediate(self, action, scope, payload):
        if scope not in self.windows.values():
            return False
        self.channel.send(op="action", data=dict(scope=scope, action=action, payload=payload, immediate=True))
        return True

    def serve(self):
        pool = pool_for(plugin="backend_host", surface="ui")
        if pool is None:
            raise RuntimeError("未建立交互能力池")
        for route, register in (("browser.open", "browser.register"), ("document.preview", "document.preview.register")):
            pool[register](partial(self.reverse, route))
        handlers = {name: partial(self.immediate, name) for name in ("team_spawn", "team_leave")}
        for name, handler in handlers.items():
            actions.register_immediate_handler(name, handler)
        actions.add_enqueue_observer(self.transfer)
        event_bus().subscribe("team.membership_changed", self.membership)
        activity.add_activity_listener(self.changed)
        try:
            self.channel.start()
            dispatch.wait_for(self.stopped.is_set)
        finally:
            for name, handler in handlers.items():
                actions.unregister_immediate_handler(name, handler)
            actions.remove_enqueue_observer(self.transfer)
            event_bus().unsubscribe("team.membership_changed", self.membership)
            activity.remove_activity_listener(self.changed)
            for key in tuple(self.routes.subscriptions):
                self.routes.close(key)
            self.channel.close()
            for token in tuple(self.windows):
                self._detach(token)


def run(sock):
    ports.role = "backend"
    server = Server(sock)
    ports.channel = server.channel
    host = plugin_host()
    try:
        host.start_runtime()
        server.serve()
    finally:
        host.stop()
