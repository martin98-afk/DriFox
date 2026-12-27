"""独立 Web 聊天前端。只给本地页面提供当前插件的会话操作。"""

import json
from pathlib import Path

from PyQt5.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtWebChannel import QWebChannel

from drifox_zero.sdk import WebView, pool_for, register_chat_frontend

_UI = Path(__file__).resolve().parent
_NAME = _UI.parent.name


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") in ("text", "output_text", "input_text")
        )
    return ""


class Bridge(QObject):
    changed = pyqtSignal(str)

    def __init__(self, parent, api):
        super().__init__(parent)
        self.api = api
        self.sid = ""
        self.rows = {}
        self.unsubscribe = None
        self.refresh = QTimer(self)
        self.refresh.setSingleShot(True)
        self.refresh.timeout.connect(self.push)

    def schedule(self, event):
        if event.get("session_id", self.sid) == self.sid and not self.refresh.isActive():
            self.refresh.start(32)

    def select(self, sid):
        if sid and sid not in self.rows:
            raise ValueError("会话不在本插件的列表中")
        sid = self.api.command("open", session_id=sid)["session_id"]
        off = self.api.events(sid, self.schedule)
        if self.unsubscribe:
            self.unsubscribe()
        self.unsubscribe = off
        self.sid = sid
        self.rows.setdefault(sid, "新对话")

    def push(self, sent=""):
        try:
            state = self.api.state(self.sid)
            messages = []
            for item in state["messages"]:
                role = item.get("role")
                if role in ("user", "assistant") and (body := _text(item.get("content"))):
                    messages.append(dict(role=role, text=body))
            running = bool(state.get("running") or state.get("queued"))
            live = (state.get("stream") or {}).get("text", "")
            if running and live and (not messages or messages[-1] != dict(role="assistant", text=live)):
                messages.append(dict(role="assistant", text=live))
            payload = dict(
                id=self.sid,
                sessions=[dict(id=k, title=v) for k, v in self.rows.items()],
                messages=messages,
                running=running,
                draft=state.get("draft", ""),
                sent=sent,
                design=self.api.design,
                designName=self.api.design_name,
            )
            self.changed.emit(json.dumps(payload, ensure_ascii=False))
        except Exception as exc:
            self.error(exc)

    def error(self, exc):
        self.changed.emit(json.dumps(dict(error=str(exc)), ensure_ascii=False))

    @pyqtSlot(str, str, str)
    def action(self, op, sid, text):
        try:
            if op == "exit":
                QTimer.singleShot(0, self.api.exit)
                return
            if op == "ready":
                if not self.sid:
                    self.rows = {r["session_id"]: r.get("title") or "新对话" for r in self.api.state(query="sessions")}
                    self.select(self.api.current or next(iter(self.rows), ""))
            elif op == "open":
                self.select(sid)
            elif sid and sid == self.sid and op == "send":
                if not text.strip():
                    return
                result = self.api.command("send", session_id=sid, text=text)
                if not (result.get("accepted") or result.get("request_id")):
                    raise RuntimeError("未发送，内容已保留")
                if self.rows[sid] == "新对话":
                    self.rows[sid] = text.strip()[:20]
                self.push(sent=text)
                return
            elif sid and sid == self.sid and op == "stop":
                request = self.api.state(sid).get("request_id")
                if request:
                    self.api.command("stop", session_id=sid, request_id=request)
            else:
                raise ValueError("会话已切换或操作无效")
            self.push()
        except Exception as exc:
            self.error(exc)


def create(parent, api):
    view = WebView(parent)
    view.setObjectName("drifoxWebFrontend")
    channel = QWebChannel(view)
    channel.registerObject("desktop", Bridge(channel, api))
    view.page().setWebChannel(channel)
    document = (_UI / "index.html").read_text(encoding="utf-8")
    script = (_UI / "connection.js").read_text(encoding="utf-8")
    index = document.lower().rfind("</body>")
    if index < 0:
        raise ValueError("ui/index.html 需要完整的 body")
    bootstrap = '<script src="qrc:///qtwebchannel/qwebchannel.js"></script><script>' + script + "</script>"
    view.setHtml(document[:index] + bootstrap + document[index:])
    return view


def register_ui(registry):
    manifest = json.loads((_UI.parent / ".drifox-plugin/plugin.json").read_bytes())
    register_chat_frontend(
        registry,
        pool_for(surface="ui"),
        _NAME,
        _NAME.replace("-", ""),
        create,
        attach="session.active" in manifest["capabilities"],
    )
