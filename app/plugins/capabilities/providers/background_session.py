"""通过宿主的后台会话入口驱动插件会话。调用方仅持有路由与会话 ID。"""

from __future__ import annotations

from uuid import uuid4

from app.plugins.capabilities.providers._subscriptions import listen


def _owner(host, sid):
    """已存在的 runner 由原窗口继续驱动。窗口关闭后可在存活窗口恢复。"""
    from app.plugins.capabilities.providers.session_lifecycle import registered_windows
    from app.plugins.capabilities.resolve import host_alive

    windows = [w for w in [host, *registered_windows().values()] if host_alive(w) and getattr(w, "backend", None)]
    if not windows:
        raise RuntimeError("请先打开 DriFox 聊天窗口")
    if sid:
        for window in windows:
            if window.backend.session_runner(sid) is not None:
                return window
        for window in windows:
            if window.backend.owns_session(sid):
                return window
    return windows[0]


def _selection(model):
    """会话元数据只保存模型标识。"""
    return {k: str(model[k]) for k in ("config_id", "model_name", "provider_name") if model and model.get(k)}


def _model(window, selection):
    """模型和密钥只在宿主内解析。显式指定的配置失效时不改用其他供应商。"""
    valid = window._valid_configs
    cid = selection.get("config_id", "")
    if not cid:
        cid = window.cfg.llm_selected_model.value
        if cid not in valid:
            cid = next((k for k, v in valid.items() if v.get("capability_type", "chat") == "chat"), "")
    if cid not in valid or valid[cid].get("capability_type", "chat") != "chat":
        return {}
    name = selection.get("model_name") or valid[cid].get("模型名称")
    return window._resolve_model_config_for(cid, name) if name else {}


def _observe(ctx, service, sid, rid, callback):
    """先订阅再提交，覆盖同步失败、队列丢弃和窗口关闭。只转发本次请求。"""
    from app.core.conversation import events as ev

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
            elif active and kind in (ev.RUN_STARTED, ev.STREAM_CHUNK, ev.TOOL_STARTED, ev.TOOL_FINISHED, ev.QUESTION_REQUESTED,
                                     ev.QUESTION_ANSWERED):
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
    """返回按插件和路由限定的会话操作，始终在 Qt 主线程调用。"""
    def open_session(route, session_id="", *, title="", project="默认项目", agent="build", model=None):
        if not route or not ctx.plugin:
            raise ValueError("缺少会话归属")
        owner = [ctx.plugin, str(route)]
        window = _owner(host, session_id)
        backend = window.backend
        history = backend.history_manager
        if history is None:
            raise RuntimeError("会话历史尚未就绪")
        service = backend.bind_service()

        if session_id:
            runner = backend.session_runner(session_id)
            session = runner.session if runner else backend.get_current_session(session_id)
            if session is None:
                record = history.get_session_by_session_id(session_id, cache_messages=False)
                if not record:
                    raise KeyError(session_id)
                session = backend._session_from_history_record(session_id, record)
            if (session is None or session.session_id != session_id
                    or session.metadata.get("background_owner") != owner):
                raise PermissionError("会话不属于当前通道")
            backend.register_owned_session(session)
        else:
            if project != "默认项目" and project not in history.get_project_list():
                raise ValueError("项目不存在")
            session = backend.create_detached_session()
            session.set_topic_summary(title or ctx.plugin)
            session.originating_project = project
            session.metadata.update(background_owner=owner, agent=agent, model=_selection(model))
            history.save_session([], title=session.name, session_id=session.session_id, project=project,
                                 metadata=dict(session.metadata), allow_empty=True)

        sid = session.session_id

        def selection():
            return _selection(session.metadata.get("model"))

        def info(*, usage=False):
            snap = service.snapshot(sid)
            config = _model(window, selection())
            data = dict(session_id=sid, project=session.originating_project or "默认项目",
                        model=selection(), model_name=config.get("模型名称", ""),
                        config_id=config.get("config_id", ""), agent=session.metadata.get("agent", ""),
                        message_count=len(session.messages), running=snap["running"], queued=snap["queued"])
            if usage and config:
                from app.core.context.budget import compute_usage, resolve_context_budget

                data["usage"] = compute_usage(session.get_context_messages(), resolve_context_budget(config))
            return data

        def configure(*, model=None, agent=None, clear=False):
            if backend.session_removal_busy(sid):
                raise ValueError("会话正在生成或保存，请稍后重试")
            if clear:
                if not history.save_cleared_session(sid, compaction_state={}, compaction_cache={},
                                                    last_api_prompt_tokens=0, last_api_message_count=0):
                    raise RuntimeError("未能清空会话")
                session.clear()
                return
            changes = {}
            if agent:
                if not backend.agent_manager.get_agent(agent):
                    raise ValueError("Agent 不可用")
                changes["agent"] = agent
            if model is not None:
                if not _model(window, model):
                    raise ValueError("模型不可用")
                changes["model"] = _selection(model)
            meta = {k: v for k, v in session.metadata.items() if not k.startswith("_")}
            meta.update(changes)
            state = dict(system_prompt="", metadata=meta, compaction_state=session.compaction_state,
                         compaction_cache=session.compaction_cache)
            if not history.update_session_by_id(sid, session.messages, **state):
                # 超出内存历史上限的旧记录需要重新加入索引。
                existing = history.get_session_by_session_id(sid, cache_messages=False)
                if not existing or history.is_archiving(sid):
                    raise RuntimeError("会话配置未能保存")
                history.save_session(session.messages, session_id=sid, title=existing.get("title"),
                                     project=existing.get("project"), worktree_path=existing.get("worktree_path"),
                                     allow_empty=True, **state)
            session.metadata.update(changes)
            session.system_prompt = ""
            runner = backend.session_runner(sid)
            if agent and runner:
                runner.engine.set_current_agent(agent)

        def send(text, callback, *, content_builder=None, guidance="", excluded_tools=()):
            config = _model(window, selection())
            if not config:
                raise ValueError("模型不可用，请重新选择模型")
            content = None
            if content_builder:
                from app.core.modelmeta.model_capabilities import resolve_model_capabilities

                content = content_builder(bool(resolve_model_capabilities(config).get("supports_vision")))
            rid = uuid4().hex
            close = _observe(ctx, service, sid, rid, callback)
            try:
                if not backend.send_to_session(
                    sid, text, session=session, title=session.name, project=session.originating_project,
                    request_id=rid, _llm_config=config, _user_content=content, _turn_guidance=guidance,
                    _excluded_tools=tuple(excluded_tools), _interactive_permissions=False,
                ):
                    raise RuntimeError("后台会话未能启动")
            except Exception:
                close()
                raise
            return close

        def answer(call_id, text):
            pending = service.snapshot(sid).get("pending") or {}
            if pending.get("type") != "question_requested" or pending.get("call_id") != call_id:
                return False
            return backend.provide_question_answer(text, session_id=sid)

        return {"info": info, "configure": configure, "send": send, "answer": answer, "stop": lambda: service.stop(sid)}

    return open_session
