"""通过宿主的后台会话入口驱动插件会话。调用方仅持有路由与会话 ID。"""

from __future__ import annotations

from hashlib import sha256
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


def _header(history, sid, owner):
    from ..core.conversation.owned_session import may_open

    if history is None:
        raise RuntimeError("会话历史尚未就绪")
    if history.is_archiving(sid):
        return None
    record = history.get_session_header(sid)
    if not record or record.get("session_id") != sid or not may_open(record.get("metadata"), owner):
        return None
    return {"title": record.get("title") or record.get("name") or "", "project": record.get("project") or "默认项目"}


def _final_text(messages, fingerprint):
    """只读最终文本。旧会话允许没有阶段标识的普通助手消息。"""
    for message in reversed(messages):
        if message.get("role") != "assistant" or message.get("_output_phase", "final") != "final":
            continue
        if any(message.get(k) for k in ("tool_calls", "function_call", "_partial", "_hook_event", "error")):
            continue
        text = message.get("content")
        if (
            isinstance(text, str)
            and text.strip()
            and (not fingerprint or sha256(text.encode()).hexdigest() == fingerprint)
        ):
            return text
    return ""


def background_session(host, ctx):
    """返回按插件和路由限定的会话操作，在运行时主线程调用。"""

    def open_session(
        route,
        session_id="",
        *,
        title="",
        project="默认项目",
        agent="build",
        model=None,
        defaults_only=False,
        inspect_ids=None,
    ):
        if not route or not ctx.plugin:
            raise ValueError("缺少会话归属")
        owner = [ctx.plugin, str(route)]
        backend, catalog = _owner(host, ctx)
        from ..core.conversation.owned_session import default_model_info, open_owned

        if inspect_ids is not None:
            if session_id or defaults_only:
                raise ValueError("查询会话列表时不能同时打开会话或查询默认值")
            return {key: header for key in inspect_ids if (header := _header(backend.history_manager, key, owner))}

        if defaults_only:
            if session_id:
                raise ValueError("查询默认值时不能指定会话")
            return default_model_info(catalog)

        # 已归档的会话可能仍有缓存执行器，不能仅凭内存中的 owner 重新打开。
        header = _header(backend.history_manager, session_id, owner) if session_id else None
        if session_id and not header:
            if backend.get_current_session(session_id) or backend.history_manager.get_session_header(session_id):
                raise PermissionError("会话不属于当前通道或已归档")
            raise KeyError(session_id)
        owned = open_owned(
            backend, owner, session_id, title=title, project=project, agent=agent, model=model, catalog=catalog
        )
        sid = owned.session.session_id
        service = backend.bind_service()

        if header and not backend.session_removal_busy(sid):
            owned.session.originating_project = header["project"]
            if header["title"] and header["title"] != owned.session.name:
                owned.session.set_topic_summary(header["title"])

        def final_text(fingerprint=""):
            # 从宿主历史重读，避免桌面已清空或改写时重放执行器缓存。
            from ..core.conversation.owned_session import may_open

            history = backend.history_manager
            if history.is_archiving(sid):
                return ""
            record = history.get_session_by_session_id(sid, cache_messages=False)
            if not record or record.get("session_id") != sid or not may_open(record.get("metadata"), owner):
                return ""
            return _final_text(record.get("messages") or (), fingerprint)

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
            "final_text": final_text,
            "configure": owned.configure,
            "send": send,
            "answer": owned.answer,
            "stop": lambda: service.stop(sid),
        }

    return open_session
