"""前端使用的会话视图。保持对象身份，仅提交本地修改并跟踪已接受的字段。"""

from copy import deepcopy
from functools import partial
from os import getpid
from types import SimpleNamespace
from drifox_zero.application import link, notification, submit

actions = link("service.session_service:action_queue")
agent_policy = link("service.session_service:agent_policy")
chat_session = link("service.session_service:chat_session")
open_client = link("service.session_service:open_client")
observe_members = link("service.session_service:observe_members")
set_preference = link("service.session_service:set_preference")
settings = link("service.foundation:settings")
event_bus = link("service.foundation:event_bus")
_workspace = link("service.tool_service:workspace")
_activity = link("service.session_service:activity")

_client = None
_listeners = {}


def connect():
    global _client
    if _client is None:
        _client = SessionViews()
    return _client


def _row(row):
    return SimpleNamespace(**row) if isinstance(row, dict) else row


def activity(name):
    def invoke(*args, **kwargs):
        if name == "add_activity_listener":
            callback = args[0]
            if callback not in _listeners:
                _listeners[callback] = _activity(name)(notification(lambda sid, row: callback(sid, _row(row))))
            return
        if name == "remove_activity_listener":
            if close := _listeners.pop(args[0], None):
                close()
            return
        if name == "list_active" and _client is not None and _client.clients:
            return sorted(_client.active.values(), key=lambda row: (row.updated_at, row.seq), reverse=True)
        result = _activity(name)(*args, **kwargs)
        if name == "list_active":
            return [_row(row) for row in result]
        return _row(result) if name == "activity" else result

    return invoke


class SessionViews:
    def __init__(self):
        self.views = {}
        self.clients = {}
        self.current = {}
        self.versions = {}
        self.stats = {}
        self.watches = []
        self.active = {}

    def _activity_changed(self, sid, row):
        if row is None:
            self.active.pop(sid, None)
        else:
            self.active[sid] = _row(row)

    def _watch(self):
        self.watches.append(_activity("add_activity_listener")(notification(self._activity_changed)))
        self.active = {row.session_id: row for row in map(_row, _activity("list_active")())}
        config = settings()
        names, stop = observe_members(
            notification(lambda payload: event_bus().publish("team.membership_changed", **payload)),
            notification(lambda payload: event_bus().publish("session:turn_ended", **payload)),
            origin=getpid(),
        )
        self.watches.append(stop)
        for key in names:
            item = getattr(config, key)
            sub = item.valueChanged.connect(partial(set_preference, key))
            self.watches.append(partial(item.valueChanged.disconnect, sub))
            set_preference(key, item.value)

    def _action(self, scope, action, payload, immediate=False):
        if not immediate or not actions.submit_immediate(scope, action, payload):
            actions.get_action_queue().enqueue(scope, action, payload)

    def workspace(self, scope, name, *args, **kwargs):
        return _workspace(scope, name, *args, **kwargs)

    def subscribe(self, token, name, callback):
        def wrap(handler):
            @notification
            def deliver(values, options, sessions):
                if token not in self.clients:
                    return
                for index in sessions:
                    if index == "events":
                        for event in values[1]:
                            if token not in self.clients:
                                break
                            handler(values[0], event)
                        return
                    if index == "messages":
                        view = self.views[token].get(values[0])
                        if view is None or self.current.get(token) != values[0]:
                            return
                        values[0] = deepcopy(view[1]["messages"])
                    elif isinstance(values[index], str):
                        view = self.views[token].get(values[index])
                        if view is None:
                            return
                        values[index] = view[0]
                    else:
                        values[index] = self._mirror(token, values[index])
                handler(*values, **options)

            return deliver

        if name in ("turn", "notices"):
            callback = {k: wrap(v) for k, v in callback.items()}
        elif name != "prepare_attachments":
            callback = wrap(callback)
        return self.clients[token]["subscribe"](name, callback)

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
            if base[key] != record[key]:
                base[key] = deepcopy(record[key])
        return session

    def _refresh(self, token, delta):
        if not delta or token not in self.clients:
            return
        if "replay" in delta:
            # 重放逐条经过原冲突守卫；迟到的同版通知自然被忽略。
            for packet in delta["replay"]:
                self._refresh(token, packet)
            return
        version = delta["version"]
        last = self.versions.get(token, 0)
        if version <= last:
            return
        sid = delta["sid"]
        if "record" in delta:
            self._mirror(token, delta["record"])
            self.current[token] = sid
        elif version != last + 1 or self.current.get(token) != sid or sid not in self.views[token]:
            self._refresh(token, self.clients[token]["snapshot"]())
            return
        else:
            session, base = self.views[token][sid]
            for key, value in delta["changes"].items():
                if getattr(session, key) == base[key]:
                    setattr(session, key, value)
                base[key] = deepcopy(value)
            if "tail" in delta:
                offset, tail = delta["tail"]
                if not 0 <= offset <= len(base["messages"]):
                    self._refresh(token, self.clients[token]["snapshot"]())
                    return
                base["messages"][offset:] = deepcopy(tail)
                local = session.messages
                if local != base["messages"]:
                    # 保留会话自己持有且未变化的前缀，只复制新尾部。基线仍独立，
                    # 若本地曾修改前缀则沿用全量权威回填，原来的冲突规则不变。
                    prefix = local[:offset]
                    if prefix == base["messages"][:offset]:
                        session.messages = prefix + deepcopy(base["messages"][offset:])
                    else:
                        session.messages = deepcopy(base["messages"])
        if "cache" in delta:
            self.stats[token] = delta["cache"]
        self.versions[token] = version

    def _request(self, op, token, name, args, kwargs, *, settled=None):
        positions = []
        args = list(args)
        for group in (args, kwargs):
            for index in range(len(group)) if group is args else group:
                if isinstance(group[index], chat_session.ChatSession):
                    session = group[index]
                    positions.append(index)
                    group[index] = session.to_dict(consolidated=False)
                    if session.session_id not in self.views[token]:
                        self.views[token][session.session_id] = session, deepcopy(group[index])
        edits = {}
        if op == "command":
            targets = {self.current.get(token), kwargs.get("_target_session_id")}
            targets.update((args if isinstance(i, int) else kwargs)[i]["session_id"] for i in positions)
            if args and isinstance(args[0], str):
                targets.add(args[0])
            for sid in targets:
                if sid not in self.views[token]:
                    continue
                session, base = self.views[token][sid]
                current = session.to_dict(consolidated=False)
                changed = {k: v for k, v in current.items() if k != "message_count" and base[k] != v}
                if changed:
                    edits[sid] = changed
        client = self.clients[token]
        request = client["request"]
        # 新旧进程可分别热更。旧 worker 不接受新增的可选参数。
        options = {"replay": True} if op == "command" and client.get("delta_replay") else {}
        policy = kwargs.pop("_permission_snapshot", None) if name == "send_message_to_engine" else None
        payload = name, args, kwargs, positions, edits if op == "command" else None, self.versions.get(token, 0), policy
        if settled is not None:

            def complete(reply):
                if token not in self.clients:
                    return
                try:
                    result = self._accept(token, name, args, edits, reply.result())
                    if not isinstance(result, tuple | list) or len(result) != 2:
                        raise ValueError("无效的会话提交回执")
                    sent, queued = result
                except Exception as error:
                    settled(False, error)
                else:
                    settled(sent, None, queued)

            submit(request, complete, *payload, **options)
            return
        return self._accept(token, name, args, edits, request(*payload, **options))

    def _accept(self, token, name, args, edits, reply):
        result, skipped, delta = reply
        self._refresh(token, delta)
        for sid, changes in edits.items():
            accepted = {k: v for k, v in changes.items() if k not in skipped.get(sid, ())}
            if sid in self.views[token]:
                session, base = self.views[token][sid]
                base.update(deepcopy({k: v for k, v in accepted.items() if getattr(session, k) == v}))
        if name == "trigger_hook" and result:
            return [SimpleNamespace(**entry) for entry in result]
        if name == "get_primary_agents":
            return [agent_policy.Agent.from_dict(item) for item in result]
        if name == "get_agent" and result:
            return agent_policy.Agent.from_dict(result)
        if name == "sessions":
            # 列表没有版本信息，不能覆盖当前会话的增量或未提交编辑。
            current = self.current.get(token)
            return [
                self.views[token][current][0] if item["session_id"] == current else self._mirror(token, item)
                for item in result
            ]
        if name in (
            "create_session",
            "create_team_member",
            "create_detached_session",
            "get_current_session",
            "resolve_session_for_runner",
            "session_by_id",
        ):
            return self._mirror(token, result)
        if name == "forget_session" and args:
            self.views[token].pop(args[0], None)
            if self.current.get(token) == args[0]:
                self.current.pop(token, None)
        if name == "owned":
            return frozenset(result)
        return result

    def command(self, token, name, *args, **kwargs):
        if name == "attach":
            scope = kwargs["scope_id"]
            try:
                if not self.clients:
                    self._watch()

                def refresh(delta):
                    self._refresh(token, delta)

                client = open_client(scope, notification(partial(self._action, scope)), notification(refresh))
            except BaseException:
                if not self.clients:
                    self._unwatch()
                raise
            token = client["token"]
            self.clients[token] = client
            self.views[token] = {}
            return token
        if name == "detach":
            self.current.pop(token, None)
            self.versions.pop(token, None)
            self.stats.pop(token, None)
            self.views.pop(token, None)
            try:
                if client := self.clients.pop(token, None):
                    client["close"]()
            finally:
                if not self.clients:
                    self._unwatch()
            return
        if name == "submit_message":
            settled, text = args
            kwargs["_receipt"] = True
            return self._request("command", token, "send_message_to_engine", (text,), kwargs, settled=settled)
        if name == "permissions":
            return self.clients[token]["permissions"](args[0])
        if name == "finalize_stop":
            args = (notification(args[0]),)
        return self._request("command", token, name, args, kwargs)

    def _unwatch(self):
        while self.watches:
            self.watches.pop()()

    def state(self, token, name, *args, **kwargs):
        if args and args[0] == self.current.get(token) and token in self.stats:
            if name == "worker" and kwargs.get("details") == "cache":
                return self.stats[token][0]
            if name == "get_last_cache_stats":
                return self.stats[token][1]
        if name in ("session_by_id", "get_current_session") and args and args[0] and args[0] == self.current.get(token):
            return self.views[token][args[0]][0]
        if name == "get_current_session" and not args and not kwargs:
            if token not in self.current:
                self._refresh(token, self.clients[token]["snapshot"]())
            sid = self.current.get(token)
            return self.views[token][sid][0] if sid else None
        if (
            name == "get_context_usage_snapshot"
            and args
            and isinstance(args[0], chat_session.ChatSession)
            and self.clients[token].get("context_usage_by_id")
        ):
            session = args[0]
            view = self.views[token].get(session.session_id)
            if view is not None and view[0] is session:
                found, result = self._request(
                    "state", token, "context_usage_by_id", (session.session_id, *args[1:]), kwargs
                )
                if found:
                    return result
                # 后端可能刚淘汰了会话，保持原来从完整记录构造临时视图的语义。
        return self._request("state", token, name, args, kwargs)
