"""独立对话视图的开关与会话路由。无内置输入框、气泡或会话导航。"""

import inspect
import json
from pathlib import Path
from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import QTimer

from . import frontend_actions


_LAYOUT = "service.desktop-studio:layout"


def _design(factory):
    """设计参数属于插件。无声明的已有前端继续按原样运行。"""
    try:
        folder = Path(inspect.getfile(factory)).resolve().parent
    except TypeError, OSError:
        return "", {}
    plans = folder / "designs.json"
    path = folder / "active-design.json"
    if not plans.is_file() or not path.is_file():
        return "", {}
    try:
        selected = json.loads(path.read_bytes())
    except ValueError, OSError:
        return "", {}
    if not isinstance(selected, dict) or selected.get("format", "drifox.frontend.v1") != "drifox.frontend.v1":
        return "", {}
    options = json.loads(plans.read_bytes())
    if not isinstance(options, dict) or not options:
        raise ValueError("ui/designs.json 需要以方案名为键")
    name = selected.get("name")
    if not isinstance(name, str) or name not in options or not isinstance(options[name], dict):
        raise ValueError("当前方案不在 designs.json 中")
    return name, options[name]


class _Connection:
    """原会话永远由桌面拥有。私有会话仍通过原来的三个能力操作。"""

    def __init__(self, ready, close, attach, *, history=False, teams=False, features=()):
        if history:
            ready["session.library"]()
        self._teams = ready["team.read"] if teams else None
        self.features = frontend_actions.supported(features)
        self._panels = []
        self._ready = ready
        self._active = ready["session.active"] if attach else None
        self.current = self._active("open")["session_id"] if self._active else ""
        self.exit = close
        self._subscriptions = set()
        self._window_poll = None
        self._closed = False
        self.web = None
        self.design_name = ""
        self.design = {}

    def desktop(self, action, **params):
        self._live()
        return frontend_actions.invoke(self, action, params)

    def panel(self, panel, parent):
        self._live()
        if "ui.panels" not in self.features:
            raise PermissionError("需要 ui.panels")
        frame = self._ready["ui.panels"]("create", panel=panel, parent=parent)
        if self._closed:
            frame.deleteLater()
            raise RuntimeError("前端已退出")
        self._panels = [item for item in self._panels if not sip.isdeleted(item)]
        self._panels.append(frame)
        return frame

    def web_chat(self, view):
        """新版 Web 模板显式接入，既有 Qt 和自绘前端仍保留原来的交还行为。"""
        from .web_chat import WebChat

        self._live()
        if self.web is not None:
            raise RuntimeError("本前端已接入网页交互")
        self.web = WebChat(view, self)
        return self.web

    def _live(self):
        if self._closed:
            raise RuntimeError("界面已退出")

    def state(self, session_id="", *, query="snapshot", **params):
        self._live()
        if query == "pending":
            if "session.approval" not in self.features:
                raise PermissionError("需要 session.approval")
            if self._active and session_id == self.current:
                return self._ready["session.approval"]("pending", session_id=session_id)
            from .active_session import decision_payload

            snap = self.state(session_id)
            request = snap.get("pending")
            return (
                decision_payload(dict(request, session_id=session_id, request_id=snap.get("request_id")))
                if request
                else None
            )
        if query == "teams":
            if self._teams is None:
                raise PermissionError("请声明 team.read 并启用 teams")
            team = self._teams()
            return [dict(run_id=rid, label=team.get_team_label_by_run(rid)) for rid in team.get_team_run_ids()]
        if self._active and session_id == self.current and query != "sessions":
            if query not in ("snapshot", "status"):
                raise ValueError("当前对话仅支持快照和状态")
            return self._active("state", session_id=session_id)
        value = self._ready["session.state"](session_id, query=query, **params)
        if self.current and query == "sessions":
            return [
                {"session_id": self.current, "title": "当前对话"},
                *(r for r in value if r["session_id"] != self.current),
            ]
        return value

    def command(self, action, *, session_id="", **params):
        self._live()
        if self._active and session_id == self.current:
            if action in ("permission", "answer") and "session.approval" in self.features:
                return self._ready["session.approval"](
                    "respond",
                    session_id=session_id,
                    request_id=params.get("request_id"),
                    call_id=params.get("call_id"),
                    decision=params.get("decision") if action == "permission" else "answer",
                    text=params.get("reason", "") if action == "permission" else params.get("answer", ""),
                )
            if action == "open":
                return self.state(session_id)
            if action == "stop" and "request_id" not in params:
                raise ValueError("停止当前对话需要快照中的 request_id")
            if action not in ("send", "stop", "draft"):
                raise ValueError("此操作不适用于桌面对话")
            return self._active(action, session_id=session_id, **params)
        return self._ready["session.command"](action, session_id=session_id, **params)

    def events(self, session_id, callback):
        self._live()
        if self._active and session_id == self.current:
            stop = self._active("events", session_id=session_id, callback=callback)
        else:
            stop = self._ready["session.events"](session_id, callback)

        def release():
            if release in self._subscriptions:
                self._subscriptions.remove(release)
                stop()

        self._subscriptions.add(release)
        return release

    def retire(self):
        self._closed = True
        if self.web is not None:
            self.web.close()
        for frame in self._panels:
            if not sip.isdeleted(frame):
                frame.hide()
                frame.deleteLater()
        self._panels.clear()
        self._window_poll = None
        for release in tuple(self._subscriptions):
            release()


def register_chat_frontend(
    registry, pool, name, command, factory, *, attach=False, history=False, teams=False, features=()
):
    """仅在用户执行命令时挂载。factory(parent, api) 创建全新的根视图。"""
    needs = [_LAYOUT, "session.command", "session.state", "session.events"]
    features = frontend_actions.supported(features)
    needs.extend(features)
    if attach:
        needs.append("session.active")
    if history:
        needs.append("session.library")
    if teams:
        needs.append("team.read")
    handle = None
    current = None
    view = None

    def close():
        nonlocal handle
        old, handle = handle, None
        if old is not None:
            old()

    def setup(ready):
        def create(parent, options):
            nonlocal current, view
            if current is not None:
                current.retire()

            def exit_view():
                if current is link and not link._closed:
                    close()

            link = _Connection(ready, exit_view, attach, history=history, teams=teams, features=features)
            current = link
            try:
                link.design_name, link.design = _design(factory)
                root = factory(parent, link)
                view = ref(root)
                root.destroyed.connect(lambda *_: link.retire())
                return root
            except BaseException:
                link.retire()
                raise

        def healthy():
            root = view() if view else None
            if root is None or sip.isdeleted(root):
                return False
            if (
                current is not None
                and current._active
                and not current._closed
                and current.web is None
                and "session.approval" not in current.features
            ):
                try:
                    pending = current._active("attention", session_id=current.current)
                except PermissionError:
                    pending = True
                if pending:
                    # 交还桌面的原生问答/授权，避开巡检回调里的同步卸载。
                    QTimer.singleShot(0, current.exit)
                    return True
            probe = getattr(root, "frontend_healthy", None)
            return not root.isHidden() and (probe is None or probe() is True)

        steps = [
            dict(
                op="add",
                kind="column",
                target="desktop",
                place="cover",
                id="frontStage",
                style={"background": "#15171a"},
            ),
            dict(op="add", kind="front_view", target="frontStage", id="frontView", stretch=1),
        ]
        undo = ready[_LAYOUT]("mount", steps, widgets={"front_view": create}, health=healthy)

        def release():
            try:
                if current is not None:
                    current.retire()
            finally:
                undo()

        return release

    def toggle(_arg=""):
        nonlocal handle
        root = view() if view else None
        opened = root is not None and not sip.isdeleted(root) and root.isVisible()
        close()
        if not opened:
            handle = pool.inject(needs, setup)

    registry["ui.slots"](
        "register", slot="command", entry_id=command, description=name, handler=toggle, override_external=False
    )
