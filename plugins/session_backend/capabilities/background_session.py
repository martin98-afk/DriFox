"""通过宿主的后台会话入口驱动插件会话。调用方仅持有路由与会话 ID。"""

from __future__ import annotations

from uuid import uuid4

from drifox_zero.capabilities.providers._subscriptions import listen


def _owner(host, ctx):
    from ..core.conversation.backend import ChatBackend
    from ..core.conversation.detached import runtime_for

    # 已由引擎绑定的上下文（例如嵌入式运行）保留其独立的会话配置。
    bound = getattr(host, "backend", None)
    if isinstance(bound, ChatBackend):
        return bound, host
    return runtime_for(ctx, "session.background").backend, None


def _observe(ctx, service, sid, rid, callback):
    """先订阅再提交，覆盖同步失败、队列丢弃和会话释放。只转发本次请求。"""
    from ..dependencies import event_types as ev

    active = False

    def connect(deliver):
        def receive(_, event):
            nonlocal active
            kind = event["type"]
            if kind == ev.RUN_STARTED:
                active = event.get("request_id") == rid
            if kind in (ev.RUN_STOPPED, ev.RUN_FINISHED):
                if event.get("request_id") != rid:
                    return
                try:
                    deliver(event)
                finally:
                    close()
            elif active and kind in (
                ev.RUN_STARTED,
                ev.STREAM_CHUNK,
                ev.TOOL_STARTED,
                ev.TOOL_FINISHED,
                ev.QUESTION_REQUESTED,
                ev.QUESTION_ANSWERED,
            ):
                deliver(event)

        def released(session_id):
            if session_id == sid:
                receive(sid, {"type": ev.RUN_STOPPED, "request_id": rid})

        sub = service.subscribe(sid, receive)
        service.add_release_hook(released)

        def disconnect():
            service.remove_release_hook(released)
            sub.unsubscribe()
            # 能力撤销或插件卸载也会走到这里，不能留下无人能回答的挂起请求。
            if service.is_pending(sid, rid):
                service.cancel_request(sid, rid)

        return disconnect

    close = listen(ctx, "session.background", callback, connect)
    return close


def background_session(host, ctx):
    """返回按插件和路由限定的会话操作，在运行时主线程调用。"""

    def open_session(
        route, session_id="", *, title="", project="默认项目", agent="build", model=None, defaults_only=False
    ):
        if not route or not ctx.plugin:
            raise ValueError("缺少会话归属")
        owner = [ctx.plugin, str(route)]
        backend, catalog = _owner(host, ctx)
        from ..core.conversation.owned_session import default_model_info, open_owned

        if defaults_only:
            if session_id:
                raise ValueError("查询默认值时不能指定会话")
            return default_model_info(catalog)

        owned = open_owned(
            backend, owner, session_id, title=title, project=project, agent=agent, model=model, catalog=catalog
        )
        sid = owned.session.session_id
        service = backend.bind_service()

        def send(text, callback, *, content_builder=None, guidance="", excluded_tools=()):
            rid = uuid4().hex
            close = _observe(ctx, service, sid, rid, callback)
            try:
                owned.submit(
                    text, rid, content_builder=content_builder, guidance=guidance, excluded_tools=excluded_tools
                )
            except Exception:
                close()
                raise
            return close

        return {
            "info": owned.info,
            "configure": owned.configure,
            "send": send,
            "answer": owned.answer,
            "stop": lambda: service.stop(sid),
        }

    return open_session
