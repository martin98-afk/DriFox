"""跨前端的会话协议。参数与结果是数据，回调只存在于事件订阅端点。"""

from __future__ import annotations

import base64
import json
import math
from copy import deepcopy
from collections import OrderedDict
from uuid import uuid4

from drifox_zero.capabilities.providers._subscriptions import listen

from ..dependencies import event_types as ev
from ..core.conversation.owned_session import open_owned
from ..services import session_actions
from ..dependencies import selection_api
ModelSelection = selection_api.ModelSelection
from ..dependencies import dispatch
from ..dependencies import model_meta_api as model_meta

VERSION = 1
COMMANDS = (
    "open",
    "start",
    "send",
    "stop",
    "answer",
    "permission",
    "configure",
    "clear",
    "close",
    "rename",
    "move",
    "pin",
    "branch",
    "truncate",
    "undo",
    "message_action",
    "interject",
    "withdraw",
)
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


def _content(text, attachments):
    """其它前端仅传内联内容，不让工作进程打开客户端指定的路径。"""
    if not isinstance(attachments, (tuple, list)) or len(attachments) > 8:
        raise ValueError("附件数量无效")
    parts = [{"type": "text", "text": text}] if text else []
    size = 0
    for item in attachments:
        if not isinstance(item, dict) or set(item) != {"type", "data"} or not isinstance(item["data"], str):
            raise ValueError("无效附件")
        value = item["data"]
        size += len(value.encode())
        if not value or size > 8 * 1024 * 1024:
            raise ValueError("附件为空或过大")
        if item["type"] == "text":
            parts.append({"type": "text", "text": value})
        elif item["type"] in ("image/png", "image/jpeg", "image/webp"):
            base64.b64decode(value, validate=True)
            parts.append({"type": "image_url", "image_url": {"url": f"data:{item['type']};base64,{value}"}})
        else:
            raise ValueError("不支持的附件类型")

    def build(vision):
        if not vision and any(p["type"] == "image_url" for p in parts):
            raise ValueError("模型不支持图片")
        return parts

    return build


def _visible(msg):
    from ..core.conversation.message_content import _is_hook_message

    return isinstance(msg, dict) and msg.get("role") != "system" and not _is_hook_message(msg)


def _prefix(messages, count):
    if type(count) is not int or count < 0:
        raise ValueError("无效的消息边界")
    if not count:
        return []
    for index, message in enumerate(messages):
        if _visible(message):
            count -= 1
            if count == 0:
                return messages[: index + 1]
    raise ValueError("超出消息范围")


def frontend_view(backend, session, info):
    """桌面当前会话和独立会话共享输出投影。借阅不创建运行时、不转移所有权。"""
    from ..core.conversation.subagent_quote import public_delivery

    messages, mail = [], []
    for msg in session.messages:
        if not isinstance(msg, dict) or msg.get("role") == "system":
            continue
        if not _visible(msg):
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
        self.starts = OrderedDict()
        self.undos = OrderedDict()

    def session(self, sid):
        if _identifier(sid) not in self.sessions:
            raise PermissionError("需要先打开该会话")
        return self.sessions[sid]

    def _accessible(self, record):
        from ..core.conversation.owned_session import may_open

        if not record or record.get("team_run_id") or record.get("is_temp") or record.get("archived"):
            return False
        return may_open(record.get("metadata") or {}, self.owner, personal=self.personal)

    def _open(self, sid, title="", project="默认项目", agent="build", model=None, *, initial_messages=None, persist_empty=True):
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
                    self.backend,
                    self.owner,
                    sid,
                    title=title or "新对话",
                    project=project,
                    agent=agent,
                    model=_choice(model),
                    personal=self.personal,
                    initial_messages=initial_messages,
                    persist_empty=persist_empty,
                )
            except (KeyError, PermissionError):
                raise PermissionError("会话不可用") from None
            sid = owned.session.session_id
            self.sessions[sid] = owned
        return {"session_id": sid, "seq": self.service.snapshot(sid)["seq"]}

    def _send(self, sid, text, request_id="", features=(), attachments=()):
        import hashlib

        if not isinstance(text, str) or not (text.strip() or attachments):
            raise ValueError("消息不能为空")
        if not isinstance(features, (list, tuple)) or any(f not in FEATURES for f in features):
            raise ValueError("未知的前端能力")
        request_id = _identifier(request_id, optional=True) or uuid4().hex
        key = sid, request_id
        result = {"session_id": sid, "request_id": request_id}
        builder = _content(text, attachments)
        fingerprint = (
            hashlib.sha256(json.dumps([text, attachments], sort_keys=True).encode()).digest(),
            frozenset(features),
        )
        if key in self.receipts:
            if self.receipts[key] != fingerprint:
                raise ValueError("同一请求 ID 不能用于不同的消息")
            return result
        owned = self.session(sid)
        # 预处理等待期间主队列可以重入。先占用请求 ID，避免重连重发。
        self.receipts[key] = fingerprint
        try:
            owned.submit(
                text,
                request_id,
                interactive="permission" in features,
                excluded_tools=() if "question" in features else ("question",),
                **({"content_builder": builder} if attachments else {}),
            )
        except BaseException:
            self.receipts.pop(key, None)
            raise
        if len(self.receipts) > 1024:
            self.receipts.popitem(last=False)
        return result

    def _start(self, text, request_id="", features=(), attachments=(), **options):
        """One first-turn command, idempotent for a frontend request ID."""
        import hashlib
        from ..core.conversation.message_content import _is_hook_message

        if not isinstance(text, str) or not (text.strip() or attachments):
            raise ValueError("消息不能为空")
        if not isinstance(features, (list, tuple)) or any(f not in FEATURES for f in features):
            raise ValueError("未知的前端能力")
        _content(text, attachments)
        rid = _identifier(request_id, optional=True) or uuid4().hex
        fingerprint = hashlib.sha256(json.dumps([text, attachments, features, options], sort_keys=True).encode()).digest()
        if rid in self.starts:
            old_fingerprint, result = self.starts[rid]
            if old_fingerprint != fingerprint:
                raise ValueError("同一请求 ID 不能用于不同的消息")
            if result is None:
                raise BlockingIOError("首条消息正在提交")
            return dict(result)
        self.starts[rid] = fingerprint, None
        opened = None
        try:
            opened = self._open("", persist_empty=False, **options)
            sid = opened["session_id"]
            self._send(sid, text, rid, features, attachments)
        except Exception:
            if opened is None:
                self.starts.pop(rid, None)
                raise
            sid = opened["session_id"]
            state = self.service.snapshot(sid)
            session = self.session(sid).session
            accepted = state.get("running") or state.get("queued") or any(
                isinstance(m, dict) and m.get("role") == "user" and not _is_hook_message(m)
                for m in session.messages
            )
            if not accepted:
                self.detach(sid)
                self.starts.pop(rid, None)
                raise
        result = {**opened, "request_id": rid}
        self.starts[rid] = fingerprint, result
        if len(self.starts) > 1024:
            self.starts.popitem(last=False)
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
        return self.backend.decide_tool_permission(call_id, decision, reason=reason, session_id=sid)

    def command(self, action, session_id="", **params):
        if action == "start":
            if session_id or params.keys() - {"text", "request_id", "features", "attachments", "title", "project", "agent", "model"}:
                raise ValueError("无效的新会话参数")
            return self._start(**params)
        if action == "open":
            if params.keys() - {"title", "project", "agent", "model"}:
                raise ValueError("无效的会话参数")
            return self._open(session_id, **params)
        owned = self.session(session_id)
        if action == "send":
            return self._send(session_id, **params)
        supported = {
            "stop": {"request_id"},
            "configure": {"model", "agent"},
            "clear": {"expected_seq"},
            "close": set(),
            "rename": {"title"},
            "move": {"project"},
            "pin": {"pinned"},
            "branch": {"count", "title", "expected_seq"},
            "truncate": {"count", "expected_seq"},
            "undo": {"expected_seq"},
            "message_action": {"operation", "index", "message_version"},
            "interject": {"request_id", "text", "turn_id"},
            "withdraw": {"request_id", "text", "turn_id"},
            "answer": {"request_id", "call_id", "answer"},
            "permission": {"request_id", "call_id", "decision", "reason"},
        }
        if action not in supported or params.keys() - supported[action]:
            raise ValueError("未知会话命令或参数")
        if action == "message_action":
            from ..services.message_actions import edit_round

            if params.get("operation") not in {"delete_round", "rewind_round"}:
                raise ValueError("未知用户轮次操作")
            result = edit_round(
                self.backend, session_id, params["operation"], params["index"], params["message_version"],
                owned_session=owned.session, owner=self.owner, personal=self.personal,
            )
            if result.get("ok"):
                self.undos.pop(session_id, None)
            return result
        if action == "stop":
            rid = _identifier(params.get("request_id", ""), optional=True)
            ok = self.service.cancel_request(session_id, _identifier(rid)) if rid else self.service.stop(session_id)
            return {"accepted": ok}
        if action in ("answer", "permission"):
            return {"accepted": self._respond(session_id, action, **params)}
        if action in ("interject", "withdraw"):
            text = params["text"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("插话内容不能为空")
            turn = _identifier(params["turn_id"])
            ok = session_actions.interject(
                self.backend, session_id, _identifier(params["request_id"]), text, turn, withdraw=action == "withdraw"
            )
            if ok:
                self.service.publish(session_id, "session_changed", {"action": action})
            return {"accepted": ok}
        # 回复终态先于最后一次异步保存。保留写保护，并允许客户端区分忙碌和参数错误。
        if self.backend.session_removal_busy(session_id):
            raise BlockingIOError("会话正在生成或保存")
        if action in ("branch", "truncate", "undo") or "expected_seq" in params:
            expected = params.get("expected_seq")
            if type(expected) is not int or expected != self.service.snapshot(session_id)["seq"]:
                raise ValueError("会话版本已变化，请刷新")
        if action == "branch":
            session = owned.session
            info = owned.info()
            return self._open(
                "",
                title=params.get("title", session.name),
                project=info["project"],
                model=info["model"],
                agent=info["agent"] or "build",
                initial_messages=_prefix(session.messages, params["count"]),
            )
        if action == "configure":
            agent = params.get("agent")
            owned.configure(agent=_identifier(agent) if agent is not None else None, model=_choice(params.get("model")))
        elif action == "clear":
            owned.configure(clear=True)
        elif action == "close":
            self.detach(session_id)
            return {"accepted": True}
        else:
            self._edit(owned.session, action, params)
        if action != "truncate":
            self.undos.pop(session_id, None)
        if publish := getattr(self.service, "publish", None):
            event = publish(session_id, "session_changed", {"action": action})
            return {"accepted": True, "seq": event["seq"]}
        return {"accepted": True}

    def _edit(self, session, action, params):
        history = self.backend.history_manager
        sid = session.session_id
        if action == "rename":
            title = params["title"]
            if not isinstance(title, str) or not title.strip() or len(title) > 512:
                raise ValueError("无效的标题")
            if not history.rename_session(sid, title.strip()):
                raise RuntimeError("未保存标题")
            session_actions.rename(session, title, manual=True)
        elif action == "pin":
            if type(params["pinned"]) is not bool:
                raise ValueError("无效的置顶状态")
            if not history.set_session_pinned(sid, params["pinned"]):
                raise RuntimeError("未保存置顶状态")
        elif action == "move":
            project = _identifier(params["project"])
            if project != "默认项目" and project not in history.get_project_list():
                raise ValueError("项目不存在")
            if not history.move_to_project_by_id(sid, project):
                raise RuntimeError("未保存项目")
            session_actions.locate(session, project)
        elif action in ("truncate", "undo"):
            previous = None
            if action == "truncate":
                messages = _prefix(session.messages, params["count"])
                previous = deepcopy(session.messages)
            else:
                revision, messages = self.undos.get(sid, (None, None))
                if revision != params["expected_seq"]:
                    raise ValueError("没有可撤销的截断")
            if not history.update_session_by_id(
                sid,
                messages,
                compaction_state={},
                compaction_cache={},
                last_api_prompt_tokens=0,
                last_api_message_count=0,
            ):
                raise RuntimeError("未保存会话消息")
            session_actions.replace_messages(session, messages)
            if previous is not None:
                self.undos[sid] = params["expected_seq"] + 1, previous
                if len(self.undos) > 8:
                    self.undos.popitem(last=False)
        else:
            raise ValueError("未知会话命令")

    def detach(self, sid):
        for close in tuple(self.subscriptions.pop(sid, ())):
            close()
        self.undos.pop(sid, None)
        self.sessions.pop(sid, None)
        self.service.release_runtime(sid)
        self.backend._owned_session_ids.discard(sid)

    def state(self, session_id="", *, query="snapshot", provider="", chat_tail=60, chat_before=None, chat_version=""):
        if query == "options":
            return public_data({
                **model_meta.directory(None)(provider),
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
        if query == "chat":
            from .chat_projection import chat_page

            return public_data(chat_page(self.session(session_id).session, chat_tail, chat_before, chat_version))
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
    def read(session_id="", *, query="snapshot", provider="", chat_tail=60, chat_before=None, chat_version=""):
        if query == "protocol":
            return {"version": VERSION, "commands": list(COMMANDS), "features": list(FEATURES)}
        return _frontend(ctx, "session.state").state(session_id, query=query, provider=provider, chat_tail=chat_tail, chat_before=chat_before, chat_version=chat_version)

    return read


def session_events(host, ctx):
    def subscribe(session_id, callback):
        return _frontend(ctx, "session.events").subscribe(ctx, session_id, callback)

    return subscribe
