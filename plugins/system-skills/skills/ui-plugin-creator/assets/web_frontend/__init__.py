"""独立 Web 前端。仅向本地页面提供当前插件获准的动作。"""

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


def _preview(value, limit=500):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    return value[:limit] + ("…" if len(value) > limit else "")


def _tool_view(entry, arguments, value=None, patch=None):
    """以公开的工具参数构造预览，不能把编辑建议误报为落盘差异。"""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            arguments = {}
    args = arguments if isinstance(arguments, dict) else {}
    name = entry["name"]
    entry["path"] = str(args.get("path") or args.get("file_path") or args.get("filePath") or "")
    if name in ("edit", "multiedit", "multi_edit", "write", "apply_patch", "patch"):
        entry["kind"] = "edit"
        parts = []
        if patch:
            entry["patch"] = _preview(patch, 30000)
        elif name == "write":
            entry["source"] = _preview(args.get("content", ""), 30000)
        elif name in ("patch", "apply_patch"):
            entry["proposal"] = _preview(args.get("patch") or args.get("patchText") or args.get("input") or "", 30000)
        else:
            import difflib

            edits = args.get("edits") or [args]
            for edit in edits[:60] if isinstance(edits, list) else []:
                if not isinstance(edit, dict):
                    continue
                old = str(edit.get("oldString", edit.get("old_string", edit.get("oldText", ""))))
                new = str(edit.get("newString", edit.get("new_string", edit.get("newText", ""))))
                if len(old) + len(new) > 30000:
                    parts.extend(["-" + _preview(old, 12000), "+" + _preview(new, 12000)])
                else:
                    parts.extend(list(difflib.unified_diff(old.split("\n"), new.split("\n"), lineterm=""))[2:])
            entry["proposal"] = _preview("\n".join(parts), 30000)
    elif name in ("bash", "shell", "terminal", "powershell"):
        entry.update(kind="command", command=_preview(args.get("command") or args.get("cmd") or "", 4000))
    elif name in ("read", "read_file"):
        entry.update(kind="file", start=args.get("startline") or args.get("offset") or 1)
    elif name in ("grep", "glob", "ls", "search", "tool_search"):
        entry.update(kind="search", pattern=_preview(args.get("pattern") or args.get("query") or ""))
    elif name in ("todowrite", "todoread", "todo_write"):
        entry.update(
            kind="tasks",
            items=[
                {"title": _preview(x.get("content") or x.get("title") or ""), "status": _preview(x.get("status", ""))}
                for x in (args.get("todos") or [])
                if isinstance(x, dict)
            ][:100]
            if isinstance(args.get("todos"), list)
            else [],
        )
    if value is not None and entry.get("kind") in ("command", "file", "search", "edit"):
        entry["output"] = _preview(value, 16000)


def _project(state, running):
    """仅投影公开的正文和工具记录，保留消息顺序，跳过推理及系统内容。"""
    messages, tools = [], []
    calls = {}
    turn = -1
    live = (state.get("stream") or {}).get("text") or "" if running else ""
    emitted = []
    for item in state["messages"]:
        role = item.get("role")
        content = item.get("content")
        if role == "user":
            turn += 1
            emitted.clear()
        if role in ("user", "assistant") and (body := _text(content)):
            messages.append(dict(role=role, text=body))
            if role == "assistant":
                emitted.append(body)
        for call in item.get("tool_calls") or ():
            func = call.get("function") or call
            cid = call.get("id") or call.get("call_id") or ""
            entry = dict(
                turn=turn,
                name=func.get("name") or "tool",
                arguments=_preview(func.get("arguments") or ""),
                status="pending",
            )
            _tool_view(entry, func.get("arguments"))
            tools.append(entry)
            if cid:
                calls[cid] = entry
        blocks = (
            [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
            if isinstance(content, list)
            else []
        )
        if role == "tool" and not blocks:
            blocks = [dict(item, result=_text(content))]
        for block in blocks:
            cid = block.get("tool_call_id") or item.get("tool_call_id")
            entry = calls.get(cid)
            if entry is None:
                entry = dict(
                    turn=turn,
                    name=block.get("name") or item.get("name") or "tool",
                    arguments=_preview(block.get("arguments") or ""),
                )
                tools.append(entry)
                if cid:
                    calls[cid] = entry
            value = block.get("result") or block.get("text") or ""
            if "kind" not in entry or block.get("diff"):
                _tool_view(entry, block.get("arguments") or entry.get("arguments"), value, block.get("diff"))
            elif entry.get("kind") in ("command", "file", "search", "edit"):
                entry["output"] = _preview(value, 16000)
            status = "returned"
            if isinstance(value, str) and value.startswith("Error: Permission denied by user"):
                status = "denied"
            elif block.get("success") is False or (
                role == "tool" and isinstance(value, str) and value.startswith("Error: ")
            ):
                status = "error"
            entry.update(status=status, result=_preview(value))
    if live:
        # 当一轮内多次调用工具时，stream.text 可能包含已落入历史的前几段。
        shown = "".join(emitted)
        if shown and live.startswith(shown):
            live = live[len(shown) :]
        if live and (not emitted or not emitted[-1].endswith(live)):
            messages.append(dict(role="assistant", text=live))
    return messages, tools


class Bridge(QObject):
    changed = pyqtSignal(str)
    decision = pyqtSignal(str)
    sessionEvent = pyqtSignal(str)

    def __init__(self, parent, api, web):
        super().__init__(parent)
        self.api = api
        self.web = web
        self.sid = ""
        self.panels = {}
        self.suspended = set()
        self.deciding = False
        self.opening = set()
        self.actions = {}
        self.rows = {}
        self.unsubscribe = None
        self.refresh = QTimer(self)
        self.refresh.setSingleShot(True)
        self.refresh.timeout.connect(self.push)

    def _decision(self, data):
        from PyQt5 import sip

        # 原生子控件的叠放顺序高于 DOM，确认期间不遮挡插件自绘的按钮。
        self.deciding = data is not None
        for slot, frame in tuple(self.panels.items()):
            if not sip.isdeleted(frame):
                frame.setVisible(not self.deciding and slot not in self.suspended)
        self.decision.emit(json.dumps(data, ensure_ascii=False))

    def _panel(self, slot, panel="", bounds=None, *, hidden=False):
        from PyQt5 import sip

        if not isinstance(slot, str) or not slot or slot in self.opening:
            raise ValueError("重复挂载")
        old = self.panels.get(slot)
        if old is not None and sip.isdeleted(old):
            self.panels.pop(slot)
            old = None
        if hidden:
            if old is not None:
                self.suspended.add(slot)
                old.hide()
            return True
        if not panel:
            self.suspended.discard(slot)
            if old is not None:
                self.panels.pop(slot)
                old.hide()
                old.deleteLater()
            return True
        view = self.web.view
        if not isinstance(bounds, list) or len(bounds) != 4:
            raise ValueError("需要面板范围")
        x, y, w, h = bounds
        if (
            not all(type(v) is int for v in bounds)
            or min(x, y) < 0
            or min(w, h) < 1
            or x + w > view.width() + 1
            or y + h > view.height() + 1
        ):
            raise ValueError("面板超出前端")
        frame = old
        if old is None or old.property("panel") != panel:
            self.opening.add(slot)
            try:
                frame = self.api.panel(panel, view)
                self.panels[slot] = frame
            finally:
                self.opening.remove(slot)
            if old is not None and not sip.isdeleted(old):
                old.hide()
                old.deleteLater()
        if frame is None:
            raise RuntimeError("面板创建失败")
        frame.setGeometry(x, y, w, h)
        self.suspended.discard(slot)
        frame.setVisible(not self.deciding)
        frame.raise_()
        return True

    def _call(self, action, params):
        if action == "describe":
            info = self.api.desktop("describe")
            extra = [
                "session.open",
                "sessions",
                "session.snapshot",
                "session.send",
                "session.stop",
                "session.configure",
                "session.draft",
                "exit",
                *self.actions,
            ]
            if "ui.panels" in info["capabilities"]:
                extra.append("panels.mount")
            if "session.approval" in info["capabilities"]:
                extra.extend(["approval.render", "approval.respond"])
            return dict(info, actions=sorted(set(info["actions"] + extra)))
        if action == "exit":
            QTimer.singleShot(0, self.api.exit)
            return True
        if action == "panels.mount":
            return self._panel(**params)
        if action == "approval.render":
            self.web.use_renderer(self._decision if params.get("enabled") else None)
            return True
        if action == "approval.respond":
            return self.web.submit(**params)
        if action == "sessions":
            rows = self.api.state(query="sessions")
            self.rows = {r["session_id"]: r.get("title") or "新对话" for r in rows}
            self.rows.setdefault(self.sid, "新对话")
            self.push()
            return rows
        if action == "session.open":
            self.select(
                params.get("session_id", ""),
                **{k: v for k, v in params.items() if k in {"title", "project", "agent", "model"}},
            )
            self.push()
            return self.sid
        if (
            action in ("session.stop", "session.configure", "session.send", "session.draft")
            and params.get("session_id") != self.sid
        ):
            raise ValueError("请传入当前 session_id")
        if action == "session.stop":
            return self.api.command("stop", session_id=self.sid, request_id=params["request_id"])
        if action == "session.configure" and self.sid != self.api.current:
            choice = {k: v for k, v in params.items() if k in ("agent", "model")}
            result = self.api.command("configure", session_id=self.sid, **choice)
            self.push()
            return result
        if action == "session.send" and self.sid != self.api.current:
            result = self.api.command(
                "send",
                session_id=self.sid,
                text=params["text"],
                features=["permission", "question"],
                request_id=params.get("request_id", ""),
            )
            self.push()
            return result
        if action == "session.snapshot":
            return self.api.state(self.sid)
        if action == "session.draft" and self.sid == self.api.current:
            return self.api.command("draft", session_id=self.sid, expected=params["expected"], text=params["text"])
        if action == "session.send" and self.sid == self.api.current:
            return self.api.command(
                "send",
                session_id=self.sid,
                text=params["text"],
                with_attachments=params.get("with_attachments") is True,
            )
        if action in self.actions:
            return self.actions[action](**params)
        return self.api.desktop(action, **params)

    @pyqtSlot(str, result="QString")
    def call(self, raw):
        try:
            if not isinstance(raw, str) or len(raw) > 1024 * 1024:
                raise ValueError("操作参数过大")
            req = json.loads(raw)
            action = req["action"]
            params = req.get("params", {})
            if not isinstance(action, str) or not isinstance(params, dict):
                raise ValueError("需要操作名和参数对象")
            return json.dumps({"result": self._call(action, params)}, ensure_ascii=False, allow_nan=False)
        except Exception as exc:
            return json.dumps({"error": str(exc) or type(exc).__name__}, ensure_ascii=False)

    def schedule(self, event):
        if event.get("session_id", self.sid) == self.sid:
            data = {
                k: event[k]
                for k in ("session_id", "type", "seq", "request_id", "call_id")
                if isinstance(event.get(k), (str, int))
            }
            self.sessionEvent.emit(json.dumps(data, ensure_ascii=False))
        if event.get("session_id", self.sid) == self.sid and not self.refresh.isActive():
            self.refresh.start(32)

    def select(self, sid, **options):
        if sid and sid not in self.rows:
            raise ValueError("会话不在本插件的列表中")
        sid = self.api.command("open", session_id=sid, **options)["session_id"]
        self.web.watch(sid)
        off = self.api.events(sid, self.schedule)
        if self.unsubscribe:
            self.unsubscribe()
        self.unsubscribe = off
        self.sid = sid
        self.rows.setdefault(sid, options.get("title") or "新对话")

    def push(self, sent=""):
        try:
            state = self.api.state(self.sid)
            running = bool(state.get("running") or state.get("queued"))
            messages, tools = _project(state, running)
            self.web.format_messages(messages)
            payload = dict(
                id=self.sid,
                sessions=[dict(id=k, title=v) for k, v in self.rows.items()],
                messages=messages,
                tools=tools,
                running=running,
                requestId=state.get("request_id", ""),
                usage=state.get("usage") or {},
                model=state.get("model_name", ""),
                features=list(getattr(self.api, "features", ())),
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
            if op == "copy" and sid and sid == self.sid:
                from PyQt5.QtWidgets import QApplication

                clipboard = QApplication.clipboard()
                if clipboard is not None:
                    clipboard.setText(text)
                return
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
                options = {} if sid == self.api.current else {"features": ["permission", "question"]}
                result = self.api.command("send", session_id=sid, text=text, **options)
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
    web = api.web_chat(view)
    bridge = Bridge(channel, api, web)
    if (_UI / "actions.py").is_file():
        from importlib import import_module

        handlers = import_module(".actions", __package__).register_actions(api)
        bridge.actions = {f"custom.{k}": fn for k, fn in handlers.items() if callable(fn)}
    channel.registerObject("desktop", bridge)
    view.page().setWebChannel(channel)
    document = (_UI / "index.html").read_text(encoding="utf-8")
    script = "\n".join((_UI / f).read_text(encoding="utf-8") for f in ("rich.js", "connection.js"))
    index = document.lower().rfind("</body>")
    if index < 0:
        raise ValueError("ui/index.html 需要完整的 body")
    bootstrap = '<script src="qrc:///qtwebchannel/qwebchannel.js"></script><script>' + script + "</script>"
    view.setHtml(document[:index] + web.assets() + bootstrap + document[index:])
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
        history="session.library" in manifest["capabilities"],
        teams="team.read" in manifest["capabilities"],
        features=manifest["capabilities"],
    )
