"""工具插件的会话生命周期。仅传普通数据，窗口、线程与派发权保留在宿主。"""

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .dependencies import capability_delivery
    from .dependencies import delivery_evidence

log = logging.getLogger(__name__)


def listeners():
    from .dependencies import tools_registry
    from .dependencies import extensions_capabilities

    seen = set()
    for entry in tools_registry().list():
        callback = (entry.metadata or {}).get("session_event")
        if not callable(callback) or not entry.source.startswith("plugin:"):
            continue
        name = entry.source[7:]
        if name in seen:
            continue
        declared = extensions_capabilities.session_listener_grants(name)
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


from .dependencies import dispatch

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
        self.review: capability_delivery.DeliveryReview | None = None
        self.evidence: delivery_evidence.TurnEvidence | None = None
        self.sequence = 0
        self.closed = False
        self.allowed_tools = None
        self.rejected = bool(ticket)
        if sid:
            for name, cb, _ in listeners():
                local = {}
                own = ticket and ticket[0] == name and ticket[1] is cb and ticket[2] == sid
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
        if event in ("finish", "abort"):
            self.closed = True
            self.review = self.evidence = None
        if not self.state:
            return ""
        if event == "usage":
            self.sequence += 1
            data.setdefault("sequence", self.sequence)
        stop = ""
        for name, cb, caps in listeners():
            slot = self.state.get(name)
            if not slot or slot[0] is not cb:
                continue
            out = invoke(cb, event, session_id=self.sid, child=self.child, local=slot[1], turn_id=self.turn_id, **data)
            if "session.interrupt" in caps and out.get("stop"):
                stop = str(out["stop"])
            # 授权只控制宿主侧的可用工具，不向模型追加临时用户消息。
            if {"session.send", "session.interrupt"} <= caps and "allowed_tools" in out:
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
                from .dependencies import capability_delivery

                capability_delivery.bind_review(self, worker)
            except Exception as exc:
                log.debug("跳过本轮回执核对 %s", type(exc).__name__)
        return ""


def command_listener(command):
    from .dependencies import command_manager_api
    CommandManager = command_manager_api.CommandManager
    CommandType = command_manager_api.CommandType
    from .dependencies import tools_registry

    definition = CommandManager.get_instance().get_command(command)
    if not definition or definition.type != CommandType.FUNCTION or not definition.source.startswith("plugin:"):
        return None
    for name, cb, _ in listeners():
        if definition.source == "plugin:" + name and any(
            entry.source == definition.source and command in (entry.metadata or {}).get("session_commands", ())
            for entry in tools_registry().list()
        ):
            return cb
    return None


def valid(ticket, sid):
    name, callback, original, key = ticket
    return original == sid and any(
        n == name
        and cb is callback
        and "session.send" in caps
        and invoke(cb, "validate", session_id=sid, key=key).get("valid")
        for n, cb, caps in listeners()
    )
