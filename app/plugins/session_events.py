"""工具插件的会话生命周期。仅传普通数据，窗口、线程与派发权保留在宿主。"""

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.core.services.capability_delivery import DeliveryReview
    from app.core.services.delivery_evidence import TurnEvidence
    from app.core.services.tool_selection import SelectionAgent

log = logging.getLogger(__name__)


def listeners():
    from app.tools.registry import ToolRegistry
    from app.plugins.capabilities.resolve import declared_for

    seen = set()
    for entry in ToolRegistry.get_instance().list():
        callback = (entry.metadata or {}).get("session_event")
        if not callable(callback) or not entry.source.startswith("plugin:"):
            continue
        name = entry.source[7:]
        if name in seen:
            continue
        declared = declared_for(name) or ()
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


class TurnEvents:
    def __init__(self, sid, child=False, ticket=None):
        from uuid import uuid4

        self.sid = sid
        self.child = child
        self.turn_id = uuid4().hex
        self.state = {}
        self.had_tools = False
        self.review: DeliveryReview | None = None
        self.evidence: TurnEvidence | None = None
        self.selection: SelectionAgent | None = None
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
            from app.core.services.capability_hint import discard

            discard(self)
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
                from app.core.services.tool_selection import bind

                bind(self, worker)
            except Exception as exc:
                self.selection = None
                log.debug("跳过当轮工具选择子代理 %s", type(exc).__name__)
            try:
                from app.core.services.capability_delivery import bind_review
                from app.core.services.capability_learning import bind_task

                bind_review(self, worker)
                prior = bind_task(self, worker)
            except Exception as exc:
                log.debug("跳过当轮直调学习 %s", type(exc).__name__)
        if prior and not self.steering and (getattr(self, "_prior_choice", None) or getattr(self, "_task_path", None)):
            self._hint_sent = True
        if not self.steering and not getattr(self, "_hint_sent", False) and getattr(worker, "tools", None):
            try:
                from app.core.services.capability_hint import suggest

                if hint := suggest(worker, self):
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
            from app.core.services.capability_quality import take_correction

            if note := take_correction(self):
                self.steering.extend(context_messages("capability-quality", note))
        if self.evidence and self.evidence.note:
            self.steering.extend(context_messages("delivery-evidence", self.evidence.note))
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


def sid_of(window):
    manager = getattr(window, "session_manager", None)
    return getattr(manager.get_current_session(), "session_id", "") if manager else ""


def notice(window, text):
    from app.ui import InfoBar, InfoBarPosition

    if text:
        InfoBar.info("会话", str(text), parent=window.window(), duration=6500, position=InfoBarPosition.BOTTOM)


def command_listener(command):
    from app.core.commands.command_manager import CommandManager, CommandType
    from app.tools.registry import ToolRegistry

    definition = CommandManager.get_instance().get_command(command)
    if not definition or definition.type != CommandType.FUNCTION or not definition.source.startswith("plugin:"):
        return None
    for name, cb, _ in listeners():
        if definition.source == "plugin:" + name and any(
            entry.source == definition.source and command in (entry.metadata or {}).get("session_commands", ())
            for entry in ToolRegistry.get_instance().list()
        ):
            return cb
    return None


def dispatch_command(window, command, args):
    cb = command_listener(command)
    if not cb:
        return False
    out = invoke(cb, "command", command=command, session_id=sid_of(window), args=args)
    notice(window, out.get("notice"))
    if out.get("wake"):
        schedule(window)
    return bool(out.get("handled"))


def valid(ticket, sid):
    name, callback, original, key = ticket
    return original == sid and any(
        n == name
        and cb is callback
        and "session.send" in caps
        and invoke(cb, "validate", session_id=sid, key=key).get("valid")
        for n, cb, caps in listeners()
    )


def schedule(window):
    from PyQt5.QtCore import QTimer
    from app.core.conversation.action_queue import get_action_queue

    available = list(listeners())
    if not available:
        return
    sid = sid_of(window)
    if not sid:
        return
    token = getattr(window, "_reply_token", None)
    candidates = []
    for name, cb, caps in available:
        if "session.send" not in caps:
            continue
        out = invoke(cb, "pending", session_id=sid)
        notice(window, out.get("notice"))
        if out.get("key") is not None:
            candidates.append((name, cb, sid, out["key"]))
    if not candidates:
        return

    def attempt():
        if getattr(window, "_is_destroyed", False) or token is not window._reply_token or sid != sid_of(window):
            return
        entries_for = getattr(window, "_pending_entries_for", None)
        own_pending = entries_for(sid) if callable(entries_for) else window._pending_message_queue
        if window._is_streaming or window._deferred_send_pending or own_pending:
            return
        if getattr(window, "_pending_history_load", None) or getattr(window, "_pending_close_after_leave", False):
            return
        for ticket in candidates:
            if not valid(ticket, sid):
                continue
            actions = get_action_queue().peek(window._window_id)
            if window._worker_actually_busy() or any(
                item["payload"].get("expected_session_id") in (None, "", sid) for item in actions
            ):
                QTimer.singleShot(100, attempt)
                return
            name, cb, _, key = ticket
            out = invoke(cb, "idle", session_id=sid, key=key)
            if not out.get("text"):
                continue
            try:
                window._on_send_clicked(
                    "SessionIdle",
                    hook_event="SessionIdle",
                    preserve_input=True,
                    ephemeral=True,
                    session_ticket=ticket,
                    session_input=context_messages(name, out["text"], out.get("untrusted")),
                )
            except Exception:
                log.exception("空闲会话动作启动失败: %s", name)
            if not window._is_streaming:
                invoke(cb, "rejected", session_id=sid, key=key)
            break

    QTimer.singleShot(0, attempt)
