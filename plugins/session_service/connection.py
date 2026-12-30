"""前端使用的会话视图。保持对象身份，仅提交本地修改并跟踪已接受的字段。"""

from copy import deepcopy
from functools import partial
from types import SimpleNamespace
from drifox_zero.application import link
from drifox_zero.capabilities.references import notification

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

MODEL_SETTINGS = (
    "llm_model_overrides", "llm_saved_providers", "llm_selected_model", "llm_subagent_default_model",
    "llm_enabled_skills", "llm_primary_agent", "llm_agent_runtime", "llm_visual_preference",
    "llm_desktop_automation_enabled",
)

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
                _listeners[callback] = _activity(name)(notification(lambda sid,row: callback(sid, _row(row))))
            return
        if name == "remove_activity_listener":
            if close := _listeners.pop(args[0], None):
                close()
            return
        result = _activity(name)(*args, **kwargs)
        if name == "list_active":
            return [_row(row) for row in result]
        return _row(result) if name == "activity" else result
    return invoke


class SessionViews:
    def __init__(self):
        self.views = {}
        self.clients = {}
        self.watches = []

    def _watch(self):
        config = settings()
        for key in MODEL_SETTINGS:
            item = getattr(config, key)
            sub = item.valueChanged.connect(partial(set_preference, key))
            self.watches.append(partial(item.valueChanged.disconnect, sub))
            set_preference(key, item.value)
        self.watches.append(observe_members(notification(lambda payload:event_bus().publish("team.membership_changed", **payload))))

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
                    values[index] = self._mirror(token, values[index])
                handler(*values, **options)
            return deliver

        if name == "turn":
            callback = {k:wrap(v) for k,v in callback.items()}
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
                base[key] = deepcopy(record[key])
        return session

    def _request(self, op, token, name, args, kwargs):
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
        result, skipped = self.clients[token]["request"](name, args, kwargs, positions, edits if op=="command" else None)
        for sid, changes in edits.items():
            accepted = {k:v for k,v in changes.items() if k not in skipped.get(sid,())}
            self.views[token][sid][1].update(deepcopy(accepted))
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
            try:
                if not self.clients:
                    self._watch()
                client = open_client(scope,notification(partial(self._action, scope)))
            except BaseException:
                if not self.clients:
                    self._unwatch()
                raise
            token = client["token"]
            self.clients[token] = client
            self.views[token] = {}
            return token
        if name == "detach":
            self.views.pop(token,None)
            try:
                if client := self.clients.pop(token,None):
                    client["close"]()
            finally:
                if not self.clients:
                    self._unwatch()
            return
        if name == "permissions":
            return self.clients[token]["permissions"](args[0])
        if name == "finalize_stop":
            args = (notification(args[0]),)
        return self._request("command", token, name, args, kwargs)

    def _unwatch(self):
        while self.watches:
            self.watches.pop()()

    def state(self, token, name, *args, **kwargs):
        return self._request("state", token, name, args, kwargs)
