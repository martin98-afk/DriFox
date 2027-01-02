"""宿主在原 Web 前端上显示单独的本地审批页。插件页拿不到该页的交互通道。"""

import html
import json
from pathlib import Path

from PyQt5 import sip
from PyQt5.QtCore import QObject, QTimer, pyqtSlot
from PyQt5.QtWebChannel import QWebChannel

from .active_session import decision_payload, manual_request, respond_manual
from .web_markdown import markdown_html, math_assets

_WEB = Path(__file__).resolve().parents[1] / "resources/web"


def _identity(sid, snap):
    p = snap.get("pending") or {}
    rid = snap.get("request_id")
    cid = p.get("call_id")
    kind = p.get("type")
    if sid and rid and cid and kind in ("permission_requested", "question_requested"):
        return (sid, rid, cid, kind)


def _active_owner(sid):
    from .ui_core import _window_active

    owner = _window_active(None)()
    if (
        owner is not None
        and not getattr(owner, "_is_destroyed", False)
        and owner._current_session_id == sid
        and owner.backend.selected_session_id == sid
    ):
        return owner
    return None


class WebChat(QObject):
    def __init__(self, view, api):
        super().__init__(view)
        self.view = view
        self.api = api
        self.panel = None
        self.renderer = None
        self.key = None
        self.private = {}
        self.waiting = {}
        self.cache = {}
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(190)

    def assets(self):
        try:
            return math_assets()
        except OSError:
            return ""

    def format_messages(self, messages):
        cache = {}
        for message in messages:
            if message["role"] != "assistant":
                continue
            text = message["text"]
            markup = self.cache.get(text) or markdown_html(text)
            message["html"] = markup
            cache[text] = markup
        self.cache = cache

    def watch(self, sid):
        if sid == self.api.current or sid in self.private:
            return

        def event(data):
            if data.get("type") in (
                "permission_requested",
                "question_requested",
                "question_answered",
                "permission_decided",
                "run_finished",
                "run_stopped",
            ):
                self.waiting[sid] = None
                self.refresh()

        self.private[sid] = self.api.events(sid, event)
        self.waiting[sid] = None

    def _next(self):
        sid = self.api.current
        if sid and self.api._active:
            owner = _active_owner(sid)
            pending = manual_request(owner, sid)
            if pending:
                return (sid, pending["request_id"], pending["call_id"], pending["type"]), pending, owner
        # 等待中的会话由事件标记。避免每个时钟周期遍历全部历史会话。
        for sid in tuple(self.waiting):
            state = self.api.state(sid)
            if key := _identity(sid, state):
                return key, state["pending"], None
            self.waiting.pop(sid, None)
        return None

    def use_renderer(self, renderer):
        if "session.approval" not in self.api.features:
            raise PermissionError("自绘审批需要 session.approval")
        self._dismiss()
        self.renderer = renderer
        self.refresh()

    def submit(self, request, decision, text):
        if not self.renderer or not isinstance(text, str):
            raise PermissionError("未接入自绘审批")
        key = tuple(request[k] for k in ("session_id", "request_id", "call_id", "type"))
        if key != self.key or not self.respond(key, decision, text):
            raise ValueError("审批已过期或决定无效")
        return True

    def _dismiss(self):
        previous, self.key = self.key, None
        if previous and self.renderer and not self.api._closed:
            self.renderer(None)
        panel, self.panel = self.panel, None
        if panel is not None and not sip.isdeleted(panel):
            panel.hide()
            panel.deleteLater()

    def close(self):
        if sip.isdeleted(self):
            return
        self.timer.stop()
        self._dismiss()
        self.renderer = None
        self.private.clear()
        self.waiting.clear()
        self.cache.clear()

    def refresh(self):
        if self.api._closed or sip.isdeleted(self.view):
            return
        try:
            current = self._next()
        except RuntimeError, ValueError, PermissionError, KeyError:
            self._dismiss()
            return
        if not current:
            self._dismiss()
            return
        key, pending, owner = current
        if key != self.key:
            from ..widgets.plugin_webview import WebView

            self._dismiss()
            self.key = key
            if self.renderer:
                try:
                    if owner:
                        request = self.api.state(key[0], query="pending")
                        if not request or (request["request_id"], request["call_id"], request["type"]) != key[1:]:
                            self.key = None
                            return
                    else:
                        request = decision_payload(dict(pending, session_id=key[0], request_id=key[1]))
                    self.renderer(request)
                    return
                except PermissionError, ValueError, TypeError, RuntimeError, KeyError:
                    self.renderer = None
            panel = self.panel = WebView(self.view, isolated=True)
            panel.setObjectName("drifoxWebDecision")
            channel = QWebChannel(panel)
            channel.registerObject("approval", _Reply(channel, self, key))
            panel.page().setWebChannel(channel)
            doc = (_WEB / "chat-decision.html").read_text(encoding="utf-8")
            display = dict(
                name=pending.get("name") or "工具",
                arguments=pending.get("arguments") or {},
                question=pending.get("questions") or pending.get("question") or "",
                active=owner is not None,
                kind=key[3],
                session=key[0][-8:],
            )
            if owner and key[3] == "permission_requested":
                display["workdir"] = pending.get("workdir", "")
            doc = doc.replace("<!--REQUEST-->", html.escape(json.dumps(display, ensure_ascii=False)))
            panel.setHtml(doc)
        panel = self.panel
        if panel is not None:
            w, h = min(540, max(1, self.view.width() - 32)), min(448, max(1, self.view.height() - 32))
            panel.setGeometry(self.view.width() - w - 16, self.view.height() - h - 16, w, h)
            panel.show()
            panel.raise_()

    def respond(self, key, decision, text):
        if self.key != key or self.api._closed:
            return
        current = self._next()
        if not current or current[0] != key:
            self.refresh()
            return
        sid, rid, cid, kind = key
        owner = current[2]
        if kind == "permission_requested" and decision in ("allow", "deny"):
            if owner and not self.renderer:
                if not respond_manual(
                    owner, current[1], decision, text,
                    lambda: self.key == key and not self.api._closed and _active_owner(sid) is owner,
                ):
                    return False
            else:
                result = self.api.command(
                    "permission", session_id=sid, request_id=rid, call_id=cid, decision=decision, reason=text
                )
                if isinstance(result, dict) and result.get("accepted") is False:
                    return False
        elif kind == "question_requested" and decision == "answer":
            if owner and not self.renderer:
                if not respond_manual(owner, current[1], decision, text, lambda: _active_owner(sid) is owner):
                    return False
            else:
                result = self.api.command("answer", session_id=sid, request_id=rid, call_id=cid, answer=text)
                if isinstance(result, dict) and result.get("accepted") is False:
                    return False
        else:
            return
        if self.key == key:
            self._dismiss()
        return True


class _Reply(QObject):
    def __init__(self, parent, owner, key):
        super().__init__(parent)
        self.owner = owner
        self.key = key

    @pyqtSlot(str, str)
    def submit(self, decision, text):
        try:
            if self.owner.panel is not None and self.owner.panel.page().webChannel() is self.parent():
                self.owner.respond(self.key, decision, text)
        except PermissionError, RuntimeError, ValueError, KeyError:
            self.owner._dismiss()
