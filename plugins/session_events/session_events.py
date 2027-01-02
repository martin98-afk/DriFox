"""工具插件的会话生命周期。仅传普通数据，窗口、线程与派发权保留在宿主。"""

import logging
from uuid import uuid4
from weakref import ref

from . import dependencies
from .dependencies import dispatch

log = logging.getLogger(__name__)


def listeners():
    # 旧版工具服务只有 list。索引只缩小候选范围，每次事件仍按当前授权投递。
    registry = dependencies.tools_registry()
    entries = getattr(registry, "session_listener_entries", None) or registry.list
    seen = set()
    for entry in entries():
        callback = (entry.metadata or {}).get("session_event")
        if not callable(callback) or not entry.source.startswith("plugin:"):
            continue
        name = entry.source[7:]
        if name in seen:
            continue
        declared = dependencies.extensions_capabilities.session_listener_grants(name)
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


def context_messages(source, text, untrusted=None):
    from html import escape
    import json

    # 结构化数据独立于控制片段，不提升插件或用户文本的权限。
    messages = [
        {"role": "user", "content": f'<internal_context source="{escape(source)}">\n{text}\n</internal_context>'}
    ]
    if untrusted:
        data = escape(json.dumps(untrusted, ensure_ascii=False), quote=False)
        messages.append(
            {"role": "user", "content": f'<additional_context kind="untrusted">\n{data}\n</additional_context>'}
        )
    return messages


# 每个来源只保留当前处理器的弱引用。更换、卸载或撤权后旧票据不能转交新处理器。
_generations = {}


def _generation(name, cb):
    previous = _generations.get(name)
    if previous and previous[0]() is cb:
        return previous[1]
    token = uuid4().hex
    try:
        owner = ref(cb)
    except TypeError:
        # 无弱引用支持的可调用对象仍可使用旧引擎接口，不发放延迟票据。
        return None
    _generations[name] = owner, token
    return token


def _matches(name, cb, identity):
    if identity is cb:
        return True
    generation = _generations.get(name)
    return bool(generation and generation[0]() is cb and generation[1] == identity)


def handles(command):
    return command_listener(command) is not None


def dispatch_command(command, sid, args):
    callback = command_listener(command)
    if not callback:
        return {}
    out = invoke(callback, "command", command=command, session_id=sid, args=args)
    return {"notice": str(out.get("notice") or ""), "wake": bool(out.get("wake")), "handled": bool(out.get("handled"))}


def pending(sid):
    tickets, notices = [], []
    if sid:
        for name, cb, caps in listeners():
            if "session.send" not in caps:
                continue
            result = invoke(cb, "pending", session_id=sid)
            if result.get("notice"):
                notices.append(str(result["notice"]))
            if result.get("key") is not None and (generation := _generation(name, cb)):
                tickets.append((name, generation, sid, result["key"]))
    return {"tickets": tickets, "notices": notices}


def _recipient(ticket, sid):
    name, identity, original, key = ticket
    if original == sid and sid:
        for source, cb, caps in listeners():
            if name == source and "session.send" in caps and _matches(name, cb, identity):
                return cb
    return None


def idle(sid, tickets, blocked):
    for ticket in tickets:
        if not valid(ticket, sid):
            continue
        if blocked():
            return {"retry": True}
        if (cb := _recipient(ticket, sid)) is None:
            continue
        out = invoke(cb, "idle", session_id=sid, key=ticket[3])
        if out.get("text"):
            return {"ticket": ticket, "input": context_messages(ticket[0], out["text"], out.get("untrusted"))}
    return {}


def reject(ticket, sid):
    if (cb := _recipient(ticket, sid)) is not None:
        invoke(cb, "rejected", session_id=sid, key=ticket[3])


class TurnSignals:
    content_received = dispatch.Event()
    reasoning_content_received = dispatch.Event()  # DeepSeek thinking mode
    output_phase_finished = dispatch.Event()  # 本次模型调用输出已定型
    thinking_started = dispatch.Event()  # 新一轮思考开始（多轮工具迭代时每轮触发）
    error_occurred = dispatch.Event()
    finished_with_content = dispatch.Event()
    finished_with_messages = dispatch.Event()
    queued_user_injected = dispatch.Event()  # 本轮消费到 N 条用户插话（繁忙时插话发送）
    compaction_status_changed = dispatch.Event()
    context_checkpoint = dispatch.Event()
    context_activity = dispatch.Event()
    tool_call_started = dispatch.Event()
    tool_args_updated = dispatch.Event()  # 工具参数流式更新 (tool_call_id, tool_name, partial_args)
    tool_result_received = dispatch.Event()
    question_asked = dispatch.Event()  # id, questions, extra
    permission_approval_requested = dispatch.Event()
    retry_status = dispatch.Event()  # error_type, attempt, max_retries, wait_time
    retry_resolved = dispatch.Event()  # 重试成功，恢复正常状态
    context_updated = dispatch.Event()  # token_count, limit, from_api，每轮 API 调用后实时更新


class TurnEvents:
    def __init__(self, sid, child=False, ticket=None):
        from uuid import uuid4

        self.sid = sid
        self.child = child
        self.turn_id = uuid4().hex
        self.state = {}
        self.had_tools = False
        # 实例由当前工具服务绑定，事件实现只负责回合结束时释放。
        self.readback_only, self.evidence = False, None
        self.sequence = 0
        self.closed = False
        self.allowed_tools = None
        self.rejected = bool(ticket)
        if sid:
            for name, cb, grants in listeners():
                local = {}
                own = ticket and ticket[0] == name and _matches(name, cb, ticket[1]) and "session.send" in grants and ticket[2] == sid
                out = invoke(
                    cb,
                    "start",
                    session_id=sid,
                    child=child,
                    local=local,
                    turn_id=self.turn_id,
                    key=ticket[3] if ticket and own else None,
                )
                if own:
                    self.rejected = bool(out.get("stop")) or not local
                self.state[name] = (cb, local)

    def emit(self, event, **data):
        if self.closed:
            return ""
        state = self.state
        closing = event in ("finish", "abort")
        if closing:
            self.closed = True
            self.readback_only, self.evidence = False, None
            # 终态回调仍能读取本轮数据，已关闭的连接不再持有插件或向新工具注入它。
            if state:
                self.state = {}
        if not state:
            return ""
        if event == "usage":
            self.sequence += 1
            data.setdefault("sequence", self.sequence)
        stop = ""
        for name, cb, caps in listeners():
            if self.closed and not closing:  # 上一个回调重入并结束了本轮。
                break
            slot = state.get(name)
            if not slot or slot[0] is not cb:
                continue
            out = invoke(cb, event, session_id=self.sid, child=self.child, local=slot[1], turn_id=self.turn_id, **data)
            if "session.interrupt" in caps and out.get("stop"):
                stop = str(out["stop"])
            # 授权只控制宿主侧的可用工具，不向模型追加临时用户消息。
            if "allowed_tools" in out and "session.send" in caps and "session.interrupt" in caps:
                allowed = set(out["allowed_tools"])
                self.allowed_tools = allowed if self.allowed_tools is None else self.allowed_tools & allowed
        return stop

    def before_request(self, worker, messages, *, review=True):
        if reason := self.emit("before_request"):
            return reason
        if self.allowed_tools is not None:
            worker.tools = [t for t in worker.tools if t.get("function", {}).get("name") in self.allowed_tools]
        if getattr(worker, "tools", None) and review:
            try:
                dependencies.capability_delivery.bind_receipts(self, worker)
            except Exception as exc:
                log.debug("跳过本轮工具回执绑定 %s", type(exc).__name__)
        return ""


def command_listener(command):
    api = dependencies.command_manager_api
    definition = api.CommandManager.get_instance().get_command(command)
    if not definition or definition.type != api.CommandType.FUNCTION or not definition.source.startswith("plugin:"):
        return None
    for name, cb, _ in listeners():
        if definition.source == "plugin:" + name and any(
            entry.source == definition.source and command in (entry.metadata or {}).get("session_commands", ())
            for entry in dependencies.tools_registry().list()
        ):
            return cb
    return None


def valid(ticket, sid):
    name, callback, original, key = ticket
    return original == sid and any(
        n == name
        and _matches(name, cb, callback)
        and "session.send" in caps
        and invoke(cb, "validate", session_id=sid, key=key).get("valid")
        for n, cb, caps in listeners()
    )
