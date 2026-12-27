"""独立对话视图的开关与会话路由。无内置输入框、气泡或会话导航。"""

from weakref import ref

from PyQt5 import sip


_LAYOUT = "service.desktop-studio:layout"


class _Connection:
    """原会话永远由桌面拥有。私有会话仍通过原来的三个能力操作。"""

    def __init__(self, ready, close, attach):
        self._ready = ready
        self._active = ready["session.active"] if attach else None
        self.current = self._active("open")["session_id"] if self._active else ""
        self.exit = close
        self._subscriptions = set()
        self._closed = False

    def _live(self):
        if self._closed:
            raise RuntimeError("界面已退出")

    def state(self, session_id="", *, query="snapshot", **params):
        self._live()
        if self._active and session_id == self.current:
            if query not in ("snapshot", "status"):
                raise ValueError("当前对话仅支持快照和状态")
            return self._active("state", session_id=session_id)
        value = self._ready["session.state"](session_id, query=query, **params)
        if self.current and query == "sessions":
            return [{"session_id": self.current, "title": "当前对话"}, *value]
        return value

    def command(self, action, *, session_id="", **params):
        self._live()
        if self._active and session_id == self.current:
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
        for release in tuple(self._subscriptions):
            release()


def register_chat_frontend(registry, pool, name, command, factory, *, attach=False):
    """仅在用户执行命令时挂载。factory(parent, api) 创建全新的根视图。"""
    needs = [_LAYOUT, "session.command", "session.state", "session.events"]
    if attach:
        needs.append("session.active")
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

            link = _Connection(ready, exit_view, attach)
            current = link
            try:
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

    registry.register_ui_command(command, name, toggle, owner=name, override_external=False)
