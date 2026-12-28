"""工具插件的会话生命周期。仅传普通数据，窗口、线程与派发权保留在宿主。"""

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .dependencies import capability_delivery
    from .dependencies import delivery_evidence
    from .dependencies import tool_selection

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


def fixed_feedback(source, text):
    """仅供无用户数据、无授权语义的宿主固定模板使用，作用域从首次发送起就明确。"""
    notes = context_messages(source, "仅适用于本轮工具结果，后续用户提问不再适用。\n" + text)
    notes[0]["_fixed_feedback"] = True
    return notes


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
        self.selection: tool_selection.SelectionAgent | None = None
        self.sequence = 0
        self.closed = False
        self.steering = []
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
        if event in ("finish", "abort") and hasattr(self, "_hint_key"):
            from .dependencies import capability_hint

            capability_hint.discard(self)
        if self.closed:
            return ""
        if event in ("finish", "abort"):
            self.closed = True
            self.review = self.evidence = None
            self.selection = None
            self._direct_task = self._direct_run = self._capability_discovery = None
            self._quality_latest = self._quality_pending = self._task_path = None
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
            if "session.send" in caps and out.get("steer"):
                self.steering.extend(context_messages(name, out["steer"], out.get("untrusted")))
                if "session.interrupt" in caps and "allowed_tools" in out:
                    allowed = set(out["allowed_tools"])
                    self.allowed_tools = allowed if self.allowed_tools is None else self.allowed_tools & allowed
        return stop

    def before_request(self, worker, messages):
        if not self.steering and (reason := self.emit("before_request")):
            return reason
        prior = ""
        if getattr(worker, "tools", None):
            try:
                from .dependencies import tool_selection

                tool_selection.bind(self, worker)
            except Exception as exc:
                self.selection = None
                log.debug("跳过当轮工具选择子代理 %s", type(exc).__name__)
            try:
                from .dependencies import capability_delivery
                from .dependencies import capability_learning

                capability_delivery.bind_review(self, worker)
                prior = capability_learning.bind_task(self, worker)
            except Exception as exc:
                log.debug("跳过当轮直调学习 %s", type(exc).__name__)
        if prior and not self.steering and (getattr(self, "_prior_choice", None) or getattr(self, "_task_path", None)):
            self._hint_sent = True
        if not self.steering and not getattr(self, "_hint_sent", False) and getattr(worker, "tools", None):
            try:
                from .dependencies import capability_hint

                if hint := capability_hint.suggest(worker, self):
                    self._hint_sent = True
                    self.steering.extend(context_messages("capability-discovery", hint))
            except Exception as exc:
                self._hint_sent = True
                log.debug("跳过当轮工具提示 %s", type(exc).__name__)
        if prior and not self.steering and not getattr(self, "_quality_pending", None):
            self.steering.extend(context_messages("capability-quality", prior))
        elif prior:
            self._prior_choice = None
            if task := getattr(self, "_task_path", None):
                task.offered = ()
        if getattr(self, "_quality_pending", None):
            from .dependencies import capability_quality

            if note := capability_quality.take_correction(self):
                self.steering.extend(fixed_feedback("capability-quality", note))
        if self.evidence and self.evidence.note:
            build = fixed_feedback if getattr(self.evidence, "test_feedback", False) is True else context_messages
            self.steering.extend(build("delivery-evidence", self.evidence.note))
            self.evidence.note = ""
        if self.steering:
            # 仅本轮发送的提示不能成为新用户轮次，也不能写入长期压缩检查点。
            notes = [{**item, "_turn_steering": True} for item in self.steering]
            messages.extend(notes)
            worker._append_to_api_cache(notes)
            self.steering = []
            if self.allowed_tools is not None:
                worker.tools = [t for t in worker.tools if t.get("function", {}).get("name") in self.allowed_tools]
        return ""


def command_listener(command):
    from .core.commands.command_manager import CommandManager, CommandType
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
