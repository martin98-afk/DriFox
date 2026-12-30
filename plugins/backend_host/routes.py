"""按原调用方身份在另一端重新授权。订阅 ID 仅在本连接有效。"""

from types import SimpleNamespace
from uuid import uuid4

from drifox_zero.capabilities.providers._subscriptions import listen
from drifox_zero.capabilities.registry import CapabilityRegistry

_ALLOWED = frozenset({
    "session.command", "session.library", "session.state", "session.events", "session.background",
    "session.read", "session.list", "session.interaction", "session.thread", "session.send", "session.write",
    "session.interrupt", "session.new",
})


def remote(desktop, name, host, ctx):
    if not ctx.plugin or name not in _ALLOWED:
        return None
    scope = str(getattr(host, "_window_id", "") or "")

    def invoke(args, kwargs, **options):
        if ctx.check_access:
            ctx.check_access()
        return desktop.channel.call(
            "route", name=name, scope=scope, owner=ctx.plugin, args=args, kwargs=kwargs, **options
        )

    def subscribe(callback, args, kwargs, **options):
        def start(deliver):
            key = uuid4().hex
            desktop.listeners["", key] = deliver
            try:
                invoke(args, kwargs, subscription=key, **options)
            except BaseException:
                desktop.listeners.pop(("", key), None)
                raise

            def close():
                if desktop.listeners.pop(("", key), None) and not desktop.channel.closed.is_set():
                    desktop.channel.send(op="unsubscribe", data={"key": key})

            return close

        return listen(ctx, name, callback, start)

    if name == "session.events":
        return lambda session_id, callback: subscribe(callback, [session_id], {})
    if name == "session.thread":
        return {"open": lambda *args, **kwargs: invoke(args, kwargs)}
    if name == "session.background":
        def open_session(*args, **kwargs):
            info = invoke(args, kwargs)
            target = [info["route"], info["session_id"]]

            def action(method):
                return lambda *a, **kw: invoke(a, kw, target=target, method=method)

            def send(text, callback, *, content_builder=None, **options):
                if content_builder:
                    options["content"] = content_builder(action("info")(vision=True)["supports_vision"])
                return subscribe(callback, [text], options, target=target, method="send")

            return {**{k: action(k) for k in ("info", "configure", "answer", "stop")}, "send": send}

        return open_session

    def request(*args, **kwargs):
        result = invoke(args, kwargs)
        if name == "session.read" and isinstance(result, dict) and result.pop("_extras", False):
            sid = result["session_id"]

            def extras(indices):
                rows = invoke([], dict(kwargs, session_id=sid), indices=indices,
                              target=[args[0]] if args else [])
                return {int(i): row for i, row in rows.items()}

            result["extras"] = extras
        return result

    return request


class Routes:
    def __init__(self, channel):
        self.channel = channel
        self.subscriptions = {}

    def close(self, key):
        if release := self.subscriptions.pop(key, None):
            release()

    def invoke(self, name, owner, scope, args, kwargs, *, subscription="", target=None, method="", indices=None):
        if not owner or name not in _ALLOWED:
            raise PermissionError("未开放的会话能力")
        registry = CapabilityRegistry.get_instance()
        host = SimpleNamespace(_window_id=scope) if scope else None
        pool = registry.build_pool(surface="ui", plugin=owner, host=host)
        handler = pool[name]

        def deliver(event):
            self.channel.send(
                op="notice", data=dict(token="", event=subscription, member="", args=[event], kwargs={}, sessions=[])
            )

        if name == "session.thread":
            handler = handler["open"]
        if name == "session.background":
            if target is None:
                info = handler(*args, **kwargs)["info"]()
                return {"session_id": info["session_id"], "route": args[0] if args else kwargs["route"]}
            if method not in ("info", "configure", "send", "answer", "stop"):
                raise ValueError("未知后台会话操作")
            handler = handler(*target)[method]
            if method == "send" and "content" in kwargs:
                content = kwargs.pop("content")
                kwargs["content_builder"] = lambda _: content
        if name == "session.events" or method == "send":
            if not subscription or subscription in self.subscriptions:
                raise ValueError("订阅无效")
            self.subscriptions[subscription] = handler(*args, deliver, **kwargs)
            return
        if name == "session.read" and target:
            kwargs["window_id"] = target[0]
        result = handler(*args, **kwargs)
        if name == "session.read" and isinstance(result, dict) and (load := result.pop("extras", None)):
            if indices is not None:
                return load(indices)
            result["_extras"] = True
        return result
