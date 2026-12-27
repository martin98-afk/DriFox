"""跨前端的会话协议。参数与结果是数据，回调只存在于事件订阅端点。"""

from __future__ import annotations

import math
from collections import OrderedDict
from uuid import uuid4

from drifox_zero.capabilities.providers._subscriptions import listen

from ..core.conversation import events as ev
from ..core.conversation.owned_session import open_owned
from ..core.modelmeta.selection import ModelSelection
from ..dependencies import dispatch
from . import model_meta

VERSION = 1
COMMANDS = ("open", "send", "stop", "answer", "permission", "configure", "clear", "close")
FEATURES = ("question", "permission")
_MESSAGE_KEYS = (
    "role", "content", "reasoning_content", "tool_calls", "tool_call_id", "name",
    "model_name", "config_id", "provider_name", "turn_id", "timestamp",
)
_PRIVATE = {"authorization", "api_key", "api_url", "api密钥", "password", "token", "access_token", "refresh_token"}


def public_data(value, depth=0):
    """隔离可变对象，不将私有字段、执行器或未知对象的 repr 交给传输层。"""
    if depth > 24:
        return None
    if isinstance(value, dict):
        return {
            k: public_data(v, depth + 1)
            for k, v in value.items()
            if isinstance(k, str) and not k.startswith("_") and k.lower() not in _PRIVATE
        }
    if isinstance(value, (list, tuple)):
        return [public_data(v, depth + 1) for v in value]
    if isinstance(value, (str, bool, int)) or isinstance(value, float) and math.isfinite(value):
        return value
    return None


def _identifier(value, *, optional=False):
    if not isinstance(value, str) or len(value) > 160 or not (optional or value.strip()):
        raise ValueError("无效的标识")
    return value


def _choice(model):
    if model is None:
        return None
    if not isinstance(model, dict) or set(model) - {"config_id", "model_name", "provider_name"}:
        raise ValueError("需要模型选择标识")
    for value in model.values():
        _identifier(value)
    if model:
        catalog = ModelSelection(model)
        cid = catalog._current_provider_name
        if not catalog._get_current_model_config() or (
            model.get("model_name") and model["model_name"] not in catalog._get_model_list_for_provider(cid)
        ):
            raise ValueError("模型不可用")
    return model


class Frontend:
    """一个插件作用域的已打开会话与近期请求回执，状态保存在原有会话存储。"""

    def __init__(self, backend, plugin):
        self.backend = backend
        self.service = backend.bind_service()
        self.owner = [plugin, "frontend"]
        self.sessions = {}
        self.subscriptions = {}
        self.receipts = OrderedDict()

    def session(self, sid):
        if _identifier(sid) not in self.sessions:
            raise PermissionError("需要先打开该会话")
        return self.sessions[sid]

    def _open(self, sid, title="", project="默认项目", agent="build", model=None):
        _identifier(sid, optional=True)
        if not sid or sid not in self.sessions:
            if not isinstance(title, str) or len(title) > 512:
                raise ValueError("无效的会话标题")
            _identifier(project)
            if not sid and not self.backend.agent_manager.get_agent(_identifier(agent)):
                raise ValueError("Agent 不可用")
            try:
                owned = open_owned(
                    self.backend, self.owner, sid, title=title or "新对话",
                    project=project, agent=agent, model=_choice(model),
                )
            except (KeyError, PermissionError):
                raise PermissionError("会话不可用") from None
            sid = owned.session.session_id
            self.sessions[sid] = owned
        return {"session_id": sid}

    def _send(self, sid, text, request_id="", features=()):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("消息不能为空")
        if not isinstance(features, (list, tuple)) or any(f not in FEATURES for f in features):
            raise ValueError("未知的前端能力")
        request_id = _identifier(request_id, optional=True) or uuid4().hex
        key = sid, request_id
        if key in self.receipts:
            return dict(self.receipts[key])
        owned = self.session(sid)
        owned.submit(text, request_id, interactive="permission" in features,
                     excluded_tools=() if "question" in features else ("question",))
        result = {"session_id": sid, "request_id": request_id}
        self.receipts[key] = result
        if len(self.receipts) > 1024:
            self.receipts.popitem(last=False)
        return dict(result)

    def _respond(self, sid, action, request_id, call_id, answer="", decision="", reason=""):
        pending = self.service.snapshot(sid)
        kind = ev.QUESTION_REQUESTED if action == "answer" else ev.PERMISSION_REQUESTED
        data = pending.get("pending") or {}
        if (
            data.get("type") != kind or data.get("call_id") != _identifier(call_id)
            or pending.get("request_id") != _identifier(request_id)
        ):
            return False
        if action == "answer":
            if not isinstance(answer, str):
                raise ValueError("答案必须是文本")
            return bool(self.session(sid).answer(call_id, answer))
        if decision not in ("allow", "deny") or not isinstance(reason, str):
            raise ValueError("审批仅接受 allow 或 deny")
        return self.backend.decide_tool_permission(call_id, decision, "tool", reason, session_id=sid)

    def command(self, action, session_id="", **params):
        if action == "open":
            return self._open(session_id, **params)
        owned = self.session(session_id)
        if action == "send":
            return self._send(session_id, **params)
        if action == "stop":
            rid = params.get("request_id")
            ok = self.service.cancel_request(session_id, _identifier(rid)) if rid else self.service.stop(session_id)
            return {"accepted": ok}
        if action in ("answer", "permission"):
            return {"accepted": self._respond(session_id, action, **params)}
        if action == "configure":
            agent = params.get("agent")
            owned.configure(agent=_identifier(agent) if agent is not None else None, model=_choice(params.get("model")))
        elif action == "clear":
            owned.configure(clear=True)
        elif action == "close":
            if self.backend.session_removal_busy(session_id):
                raise RuntimeError("会话正在生成或保存")
            self.detach(session_id)
        else:
            raise ValueError("未知会话命令")
        return {"accepted": True}

    def detach(self, sid):
        for close in tuple(self.subscriptions.pop(sid, ())):
            close()
        self.sessions.pop(sid, None)
        self.service.release_runtime(sid)
        self.backend._owned_session_ids.discard(sid)

    def state(self, session_id="", *, query="snapshot", provider=""):
        if query == "options":
            return public_data({
                "providers": model_meta.provider_list(None)(),
                "models": model_meta.model_enumerate(None)(provider),
                "projects": list(self.backend.history_manager.get_project_list()),
                "agents": [a.name for a in self.backend.agent_manager.list_primary_agents()],
            })
        if query == "sessions":
            history = self.backend.history_manager
            rows = []
            for item in history.get_history_list():
                sid = item["session_id"]
                record = history.peek_session_record(sid) or {}
                if (record.get("metadata") or {}).get("background_owner") == self.owner:
                    rows.append({k: item.get(k) for k in ("session_id", "title", "project", "saved_at", "message_count")})
            return public_data(rows)
        if query != "snapshot":
            raise ValueError("未知会话查询")
        owned = self.session(session_id)
        from ..core.conversation.message_content import _is_hook_message

        session = owned.session
        return public_data({
            **owned.info(), **self.service.frontend_snapshot(session_id),
            "title": session.name,
            "messages": [
                {k: msg[k] for k in _MESSAGE_KEYS if k in msg}
                for msg in session.messages if isinstance(msg, dict) and msg.get("role") != "system" and not _is_hook_message(msg)
            ],
        })

    def subscribe(self, ctx, sid, callback):
        self.session(sid)
        subscriptions = self.subscriptions.setdefault(sid, set())

        def connect(deliver):
            def accept(_, event):
                data = public_data(event)
                if dispatch.is_owner_thread():
                    deliver(data)
                else:
                    dispatch.post(lambda: deliver(data))

            sub = self.service.subscribe(sid, accept)

            def disconnect():
                sub.unsubscribe()
                subscriptions.discard(close)

            return disconnect

        close = None
        close = listen(ctx, "session.events", callback, connect)
        subscriptions.add(close)
        return close


def _frontend(ctx, capability):
    from ..core.conversation.detached import runtime_for

    runtime = runtime_for(ctx, capability, shared="frontend")
    if not hasattr(runtime, "frontend"):
        runtime.frontend = Frontend(runtime.backend, ctx.plugin)
    return runtime.frontend


def session_command(host, ctx):
    def command(action, **params):
        return _frontend(ctx, "session.command").command(action, **params)

    return command


def session_state(host, ctx):
    def read(session_id="", *, query="snapshot", provider=""):
        if query == "protocol":
            return {"version": VERSION, "commands": list(COMMANDS), "features": list(FEATURES)}
        return _frontend(ctx, "session.state").state(session_id, query=query, provider=provider)

    return read


def session_events(host, ctx):
    def subscribe(session_id, callback):
        return _frontend(ctx, "session.events").subscribe(ctx, session_id, callback)

    return subscribe
