"""跨前端的会话协议。参数与结果是数据，回调只存在于事件订阅端点。"""

from __future__ import annotations

import math
from collections import OrderedDict
from uuid import uuid4

from drifox_zero.capabilities.providers._subscriptions import listen

from ..dependencies import event_types as ev
from ..core.conversation.owned_session import open_owned
from ..dependencies import selection_api
ModelSelection = selection_api.ModelSelection
from ..dependencies import dispatch
from ..dependencies import model_meta_api as model_meta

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
    if not isinstance(value, str) or len(value) > 160 or (not value.strip() and not (optional and value == "")):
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
        config = catalog._get_current_model_config()
        if not config or (
            model.get("model_name") and model["model_name"] not in catalog._get_model_list_for_provider(cid)
        ):
            raise ValueError("模型不可用")
        if model.get("provider_name") and model["provider_name"].casefold() not in {
            str(value).casefold() for value in (cid, config.get("provider_name") or cid, config.get("display_name", ""))
        }:
            raise ValueError("模型配置与服务商不匹配")
        # 持久化已解析的配置实例，避免同名服务商的顺序变化把请求发到其它账号。
        return dict(model, config_id=cid)
    return model


def frontend_view(backend, session, info):
    """桌面当前会话和独立会话共享输出投影。借阅不创建运行时、不转移所有权。"""
    from ..core.conversation.message_content import _is_hook_message
    from ..core.conversation.subagent_quote import public_delivery

    messages, mail = [], []
    for msg in session.messages:
        if not isinstance(msg, dict) or msg.get("role") == "system":
            continue
        if _is_hook_message(msg):
            if delivery := public_delivery(msg):
                mail.append({"before_index": len(messages), **delivery})
            continue
        messages.append({k: msg[k] for k in _MESSAGE_KEYS if k in msg})
    return public_data({
        **info, **backend.bind_service().frontend_snapshot(session.session_id),
        "title": session.name,
        "busy": backend.session_removal_busy(session.session_id),
        "messages": messages,
        "subagent_mail": mail,
    })

class Frontend:
    """一个插件作用域的已打开会话与近期请求回执，状态保存在原有会话存储。"""

    def __init__(self, backend, plugin):
        self.backend = backend
        self.service = backend.bind_service()
        self.owner = [plugin, "frontend"]
        self.personal = False
        self.sessions = {}
        self.subscriptions = {}
        self.receipts = OrderedDict()

    def session(self, sid):
        if _identifier(sid) not in self.sessions:
            raise PermissionError("需要先打开该会话")
        return self.sessions[sid]

    def _accessible(self, record):
        from ..core.conversation.owned_session import may_open

        if not record or record.get("team_run_id") or record.get("is_temp") or record.get("archived"):
            return False
        return may_open(record.get("metadata") or {}, self.owner, personal=self.personal)

    def _open(self, sid, title="", project="默认项目", agent="build", model=None):
        _identifier(sid, optional=True)
        if not sid or sid not in self.sessions:
            if not isinstance(title, str) or len(title) > 512:
                raise ValueError("无效的会话标题")
            _identifier(project)
            if not sid and not self.backend.agent_manager.get_agent(_identifier(agent)):
                raise ValueError("Agent 不可用")
            if sid:
                history = self.backend.history_manager
                record = history.peek_session_record(sid) or history.get_session_by_session_id(sid, cache_messages=False)
                if not self._accessible(record):
                    raise PermissionError("会话不可用")
            try:
                owned = open_owned(
                    self.backend, self.owner, sid, title=title or "新对话",
                    project=project, agent=agent, model=_choice(model), personal=self.personal,
                )
            except (KeyError, PermissionError):
                raise PermissionError("会话不可用") from None
            sid = owned.session.session_id
            self.sessions[sid] = owned
        return {"session_id": sid, "seq": self.service.snapshot(sid)["seq"]}

    def _send(self, sid, text, request_id="", features=()):
        import hashlib

        if not isinstance(text, str) or not text.strip():
            raise ValueError("消息不能为空")
        if not isinstance(features, (list, tuple)) or any(f not in FEATURES for f in features):
            raise ValueError("未知的前端能力")
        request_id = _identifier(request_id, optional=True) or uuid4().hex
        key = sid, request_id
        result = {"session_id": sid, "request_id": request_id}
        fingerprint = hashlib.sha256(text.encode("utf-8")).digest(), frozenset(features)
        if key in self.receipts:
            if self.receipts[key] != fingerprint:
                raise ValueError("同一请求 ID 不能用于不同的消息")
            return result
        owned = self.session(sid)
        # 预处理等待期间主队列可以重入。先占用请求 ID，避免重连重发。
        self.receipts[key] = fingerprint
        try:
            owned.submit(text, request_id, interactive="permission" in features,
                         excluded_tools=() if "question" in features else ("question",))
        except BaseException:
            self.receipts.pop(key, None)
            raise
        if len(self.receipts) > 1024:
            self.receipts.popitem(last=False)
        return result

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
        return self.backend.decide_tool_permission(call_id, decision, reason=reason, session_id=sid)

    def command(self, action, session_id="", **params):
        if action == "open":
            return self._open(session_id, **params)
        owned = self.session(session_id)
        if action == "send":
            return self._send(session_id, **params)
        supported = {
            "stop": {"request_id"}, "configure": {"model", "agent"}, "clear": set(), "close": set(),
            "answer": {"request_id", "call_id", "answer"},
            "permission": {"request_id", "call_id", "decision", "reason"},
        }
        if action not in supported or params.keys() - supported[action]:
            raise ValueError("未知会话命令或参数")
        if action == "stop":
            rid = _identifier(params.get("request_id", ""), optional=True)
            ok = self.service.cancel_request(session_id, _identifier(rid)) if rid else self.service.stop(session_id)
            return {"accepted": ok}
        if action in ("answer", "permission"):
            return {"accepted": self._respond(session_id, action, **params)}
        # 回复终态先于最后一次异步保存。保留写保护，并允许客户端区分忙碌和参数错误。
        if self.backend.session_removal_busy(session_id):
            raise BlockingIOError("会话正在生成或保存")
        if action == "configure":
            agent = params.get("agent")
            owned.configure(agent=_identifier(agent) if agent is not None else None, model=_choice(params.get("model")))
        elif action == "clear":
            owned.configure(clear=True)
        elif action == "close":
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
                if self._accessible(record):
                    rows.append({k: item.get(k) for k in ("session_id", "title", "project", "saved_at", "message_count")})
            return public_data(rows)
        if query == "excerpt":
            # 只从已通过归属检查的会话投影，禁止用任意 ID 绕过 open 读库。
            from ..dependencies import session_reference_api

            session = self.session(session_id).session
            content = session_reference_api.condense_history_session({"messages": session.messages})
            return {"session_id": session_id, "title": session.name, "content": content, "content_type": "text/plain"}
        if query == "status":
            self.session(session_id)
            snapshot = self.service.snapshot(session_id)
            return {
                "session_id": session_id,
                "busy": self.backend.session_removal_busy(session_id),
                **{name: snapshot[name] for name in ("seq", "running", "queued", "request_id")},
            }
        if query != "snapshot":
            raise ValueError("未知会话查询")
        owned = self.session(session_id)
        return frontend_view(self.backend, owned.session, owned.info(usage=True))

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


def session_library(host, ctx):
    """当前插件明确请求用户会话库，授权撤销时一并关闭连接和订阅。"""
    def attach():
        frontend = _frontend(ctx, "session.library")
        if frontend.sessions and not frontend.personal:
            raise RuntimeError("请先关闭插件的独立会话，再连接用户会话库")
        frontend.personal = True

    return attach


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
