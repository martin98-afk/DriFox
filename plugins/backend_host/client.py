"""桌面连接。每个应用实例独占一条私有通道，各窗口独立绑定会话。"""

import atexit
import os
import socket
import subprocess
import sys
import threading
from copy import deepcopy
from functools import partial
from types import SimpleNamespace
from uuid import uuid4

from drifox_zero.distribution import root
from drifox_zero.sdk import pool_for

from . import ports
from .channel import Channel, TEAM_OPERATIONS, MODEL_SETTINGS
from .dependencies import settings
from .dependencies import actions, event_bus, agent_policy
from .dependencies import chat_session

_lock = threading.Lock()
_instance = None


def _spawn(sock):
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args.append(str(root() / "main.py"))
    args.append("--backend-worker")
    options = {}
    if os.name == "nt":
        info = subprocess.STARTUPINFO()
        info.lpAttributeList = {"handle_list": [sock.fileno()]}
        sock.set_inheritable(True)
        options["startupinfo"] = info
    else:
        options["pass_fds"] = (sock.fileno(),)
    env = dict(os.environ, DRIFOX_BACKEND_FD=str(sock.fileno()))
    return subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, **options)


def connect():
    global _instance
    with _lock:
        if _instance is None or _instance.channel.closed.is_set():
            _instance = Desktop()
        return _instance


class Desktop:
    def __init__(self):
        self.listeners = {}
        self.activity_listeners = set()
        self.windows = {}
        self.views = {}
        self.frontend = None
        self.watches = []
        local, remote = socket.socketpair()
        try:
            with remote:
                self.process = _spawn(remote)
        except BaseException:
            local.close()
            raise
        self.channel = Channel(local, self._receive, self._disconnect)
        ports.channel = self.channel
        try:
            self.channel.start()
            ready = self.channel.call("hello", timeout=45)
            if ready["version"] != 1 or ready["pid"] != self.process.pid:
                raise RuntimeError("后端握手失败")
        except BaseException:
            self.close()
            raise
        atexit.register(self.close)
        if ports.role == "frontend":
            config = settings()
            for key in MODEL_SETTINGS:
                item = getattr(config, key)
                sub = item.valueChanged.connect(partial(self._setting, key))
                self.watches.append((item.valueChanged, sub))
                self._setting(key, item.value)

    def _setting(self, name, value):
        if not self.channel.closed.is_set():
            self.channel.send(op="setting", data=dict(name=name, value=value))

    def _unwatch(self):
        while self.watches:
            signal, sub = self.watches.pop()
            signal.disconnect(sub)


    def close(self):
        atexit.unregister(self.close)
        self._unwatch()
        self.channel.close()
        try:
            self.process.wait(4)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def _disconnect(self):
        self._unwatch()
        for (token, event), handler in tuple(self.listeners.items()):
            if event == "error_occurred":
                handler("独立后端已断开，请重新打开会话")
        self.listeners.clear()
        self.views.clear()
        self.windows.clear()
        self.activity_listeners.clear()

    def _receive(self, op, **data):
        if op in ("browser.open", "document.preview"):
            if self.frontend is None:
                self.frontend = pool_for(plugin="backend_host", surface="ui")
            return bool(self.frontend and self.frontend[op](data["target"]))
        if op == "port":
            return ports.deliver(**data)
        if op == "membership":
            return event_bus().publish("team.membership_changed", **data)
        if op == "action":
            scope = data["scope"]
            if scope in self.windows:
                args = scope, data["action"], data["payload"]
                if not data.get("immediate") or not actions.submit_immediate(*args):
                    actions.get_action_queue().enqueue(*args)
            return
        if op == "activity":
            row = data["row"]
            for callback in tuple(self.activity_listeners):
                callback(data["sid"], SimpleNamespace(**row) if row else None)
            return
        if op != "notice":
            raise ValueError("未知前端请求")
        key = data["token"], data["event"]
        handler = self.listeners.get(key)
        if data["event"].startswith("once-"):
            self.listeners.pop(key, None)
        if data["member"] and handler:
            handler = handler.get(data["member"])
        if handler:
            for index in data["sessions"]:
                data["args"][index] = self._mirror(data["token"], data["args"][index])
            handler(*data["args"], **data["kwargs"])

    def activity(self, name, *args, **kwargs):
        if name == "add_activity_listener":
            return self.activity_listeners.add(args[0])
        if name == "remove_activity_listener":
            return self.activity_listeners.discard(args[0])
        result = self.channel.call("activity", name=name, args=args, kwargs=kwargs)
        if name == "list_active":
            return [SimpleNamespace(**row) for row in result]
        if name == "activity" and result:
            return SimpleNamespace(**result)
        return result

    def subscribe(self, token, name, callback):
        key = token, name
        members = list(callback) if isinstance(callback, dict) else []
        self.listeners[key] = callback
        self.channel.call("subscribe", token=token, name=name, members=members)

        def release():
            if self.listeners.get(key) is callback:
                self.listeners.pop(key)
                self.channel.call("subscribe", token=token, name=name, members=None)

        return release

    def workspace(self, scope, name, *args, **kwargs):
        return self.channel.call("workspace", token=self.windows[scope], name=name, args=args, kwargs=kwargs)

    def _mirror(self, token, record):
        if not record:
            return None
        sid = record["session_id"]
        views = self.views[token]
        if sid not in views:
            session = chat_session.ChatSession.from_dict(record)
            views[sid] = session, deepcopy(session.to_dict(consolidated=False))
            return session
        session, base = views[sid]
        # 在界面编辑期间到达的旧快照不能覆盖本地编辑。只合并未改动的字段。
        current = session.to_dict(consolidated=False)
        for key in current.keys() & record.keys():
            if key in ("session_id", "message_count"):
                continue
            if current[key] != base[key] and (key != "messages" or record[key] == base[key]):
                continue
            if current[key] != record[key]:
                setattr(session, key, record[key])
                base[key] = deepcopy(record[key])
        return session

    def _request(self, op, token, name, args, kwargs, **extra):
        positions = []
        args = list(args)
        for group in (args, kwargs):
            for index in range(len(group)) if group is args else group:
                if isinstance(group[index], chat_session.ChatSession):
                    session = group[index]
                    positions.append(index)
                    group[index] = session.to_dict(consolidated=False)
                    self.views[token].setdefault(session.session_id, (session, deepcopy(group[index])))
        edits = {}
        if op == "command":
            for sid, (session, base) in self.views[token].items():
                current = session.to_dict(consolidated=False)
                changed = {k: v for k, v in current.items() if k != "message_count" and base[k] != v}
                if changed:
                    edits[sid] = changed
        result = self.channel.call(op, token=token, name=name, args=args, kwargs=kwargs,
                                   sessions=positions, edits=edits, **extra)
        for sid, changes in edits.items():
            self.views[token][sid][1].update(deepcopy(changes))
        if name == "trigger_hook" and result:
            return [SimpleNamespace(**entry) for entry in result]
        if name == "get_primary_agents":
            return [agent_policy.Agent.from_dict(item) for item in result]
        if name == "get_agent" and result:
            return agent_policy.Agent.from_dict(result)
        if name == "sessions":
            return [self._mirror(token, item) for item in result]
        if name in ("create_session", "create_team_member", "create_detached_session", "get_current_session",
                    "resolve_session_for_runner", "session_by_id"):
            return self._mirror(token, result)
        if name == "forget_session" and args:
            self.views[token].pop(args[0], None)
        if name == "owned":
            return frozenset(result)
        return result

    def command(self, token, name, *args, **kwargs):
        if name == "attach":
            scope = kwargs["scope_id"]
            token = self.channel.call("attach", scope=scope)
            self.windows[scope] = token
            self.views[token] = {}
            return token
        if name == "detach":
            for key in tuple(self.listeners):
                if key[0] == token:
                    self.listeners.pop(key)
            self.windows = {scope: key for scope, key in self.windows.items() if key != token}
            self.views.pop(token, None)
            if not self.channel.closed.is_set():
                self.channel.call("detach", token=token)
            return
        if name == "permissions":
            return self.channel.call("permissions", token=token, settings=args[0])
        if name == "finalize_stop":
            once = "once-" + uuid4().hex
            self.listeners[token, once] = args[0]
            return self._request("command", token, name, (), {}, once=once)
        return self._request("command", token, name, args, kwargs)

    def state(self, token, name, *args, **kwargs):
        return self._request("state", token, name, args, kwargs)


class TeamClient:
    def __getattr__(self, name):
        if name not in TEAM_OPERATIONS:
            raise AttributeError(name)

        def invoke(*args, **kwargs):
            return connect().channel.call("team", name=name, args=args, kwargs=kwargs)

        return invoke


def activity(name):
    return partial(connect().activity, name)
