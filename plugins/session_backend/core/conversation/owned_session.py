"""按所有者创建和恢复会话。IM 与独立前端使用同一套模型选择、历史校验和派发。"""

from dataclasses import dataclass
from typing import Any, Callable


def _selection(model):
    """会话元数据只保存模型标识。"""
    return {k: str(model[k]) for k in ("config_id", "model_name", "provider_name") if model and model.get(k)}


def _model(catalog, selection):
    """模型和密钥只在宿主内解析。显式指定的配置失效时不改用其他供应商。"""
    if catalog is None:
        from ...dependencies import selection_api
        ModelSelection = selection_api.ModelSelection

        return ModelSelection(selection)._get_current_model_config()
    valid = catalog._valid_configs
    cid = selection.get("config_id", "")
    if not cid:
        cid = catalog.cfg.llm_selected_model.value
        if cid not in valid:
            cid = next((k for k, v in valid.items() if v.get("capability_type", "chat") == "chat"), "")
    if cid not in valid or valid[cid].get("capability_type", "chat") != "chat":
        return {}
    name = selection.get("model_name") or valid[cid].get("模型名称")
    return catalog._resolve_model_config_for(cid, name) if name else {}


def default_model_info(catalog):
    """查询后台默认模型，无需创建会话，也不向调用方返回完整配置。"""
    config = _model(catalog, {})
    return {"model_name": config.get("模型名称", ""), "config_id": config.get("config_id", "")}


@dataclass(frozen=True)
class OwnedSession:
    session: Any
    info: Callable
    configure: Callable
    answer: Callable
    submit: Callable


def may_open(metadata, owner, *, personal=False):
    """后台路由需要精确匹配。普通会话必须显式获准访问用户历史。"""
    if not isinstance(metadata, dict):
        return False
    if "background_owner" in metadata:
        return metadata["background_owner"] == owner
    return personal


def open_owned(
    backend,
    owner,
    session_id="",
    *,
    title="",
    project="默认项目",
    agent="build",
    model=None,
    catalog=None,
    personal=False,
    initial_messages=None,
    persist_empty=True,
):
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
        if session is None or session.session_id != session_id or not may_open(session.metadata, owner, personal=personal):
            raise PermissionError("会话不属于当前通道")
        backend.register_owned_session(session)
    else:
        if project != "默认项目" and project not in history.get_project_list():
            raise ValueError("项目不存在")
        session = backend.create_detached_session()
        session.set_topic_summary(title or owner[0])
        session.originating_project = project
        session.metadata.update(agent=agent, model=_selection(model))
        if not personal:
            session.metadata["background_owner"] = owner
        if initial_messages:
            from ...services.session_actions import replace_messages

            replace_messages(session, initial_messages)
        if (persist_empty or initial_messages) and not history.save_session(
            session.messages,
            title=session.name,
            session_id=session.session_id,
            project=project,
            metadata=dict(session.metadata),
            allow_empty=True,
        ):
            raise RuntimeError("未能保存新会话")

    sid = session.session_id

    def selection():
        return _selection(session.metadata.get("model"))

    def info(*, usage=False, vision=False):
        snap = service.snapshot(sid)
        config = _model(catalog, selection())
        data = dict(
            session_id=sid,
            project=session.originating_project or "默认项目",
            model=selection(),
            model_name=config.get("模型名称", ""),
            config_id=config.get("config_id", ""),
            agent=session.metadata.get("agent", ""),
            message_count=len(session.messages),
            running=snap["running"],
            queued=snap["queued"],
        )
        if vision:
            from ...dependencies import model_capabilities_api

            data["supports_vision"] = bool(model_capabilities_api.resolve_model_capabilities(config).get("supports_vision"))
        if usage and config:
            from ...dependencies import usage_api
            session_usage = usage_api.session_usage

            data["usage"] = session_usage(backend, session, config)
        return data

    def configure(*, model=None, agent=None, clear=False):
        if backend.session_removal_busy(sid):
            raise ValueError("会话正在生成或保存，请稍后重试")
        if clear:
            if not history.save_cleared_session(
                sid, compaction_state={}, compaction_cache={}, last_api_prompt_tokens=0, last_api_message_count=0
            ):
                raise RuntimeError("未能清空会话")
            session.clear()
            return
        changes = {}
        if agent:
            if not backend.agent_manager.get_agent(agent):
                raise ValueError("Agent 不可用")
            changes["agent"] = agent
        if model is not None:
            if not _model(catalog, model):
                raise ValueError("模型不可用")
            changes["model"] = _selection(model)
        meta = {k: v for k, v in session.metadata.items() if not k.startswith("_")}
        meta.update(changes)
        state = dict(
            system_prompt="",
            metadata=meta,
            compaction_state=session.compaction_state,
            compaction_cache=session.compaction_cache,
        )
        if not history.update_session_by_id(sid, session.messages, **state):
            # 超出内存历史上限的旧记录需要重新加入索引。
            existing = history.get_session_by_session_id(sid, cache_messages=False)
            if not existing or history.is_archiving(sid):
                raise RuntimeError("会话配置未能保存")
            if not history.save_session(
                session.messages,
                session_id=sid,
                title=existing.get("title"),
                project=existing.get("project"),
                worktree_path=existing.get("worktree_path"),
                allow_empty=True,
                **state,
            ):
                raise RuntimeError("会话配置未能保存")
        session.metadata.update(changes)
        session.system_prompt = ""
        runner = backend.session_runner(sid)
        if agent and runner:
            runner.engine.set_current_agent(agent)

    def answer(call_id, text):
        pending = service.snapshot(sid).get("pending") or {}
        if pending.get("type") != "question_requested" or pending.get("call_id") != call_id:
            return False
        return backend.provide_question_answer(text, session_id=sid)

    def submit(text, request_id, *, interactive=False, content_builder=None, guidance="", excluded_tools=()):
        config = _model(catalog, selection())
        if not config:
            raise ValueError("模型不可用，请重新选择模型")
        content = None
        if content_builder:
            from ...dependencies import model_capabilities_api
            resolve_model_capabilities = model_capabilities_api.resolve_model_capabilities

            content = content_builder(bool(resolve_model_capabilities(config).get("supports_vision")))
        if not backend.send_to_session(
            sid,
            text,
            session=session,
            title=session.name,
            project=session.originating_project,
            request_id=request_id,
            _llm_config=config,
            _user_content=content,
            _turn_guidance=guidance,
            _excluded_tools=tuple(excluded_tools),
            _interactive_permissions=interactive,
        ):
            raise RuntimeError("后台会话未能启动")
        return request_id

    return OwnedSession(session, info, configure, answer, submit)
