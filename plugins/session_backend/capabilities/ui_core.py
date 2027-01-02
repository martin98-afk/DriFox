"""已绑定客户端的会话能力。window_id 保留既有插件协议中的作用域键名。"""

from __future__ import annotations

from typing import Any, Dict

from loguru import logger

from ..dependencies import model_meta_api as model_meta


def _resolve_window_by_id(window_id):
    """兼容既有 window_id 参数。它在这里仅标识一个已连接的客户端。"""
    from ..services.clients import by_scope

    return by_scope(window_id)


def _live_session(window_id, session_id):
    if not window_id or not session_id:
        return None
    target = _resolve_window_by_id(window_id)
    if target is None:
        return None
    if callable(owns := getattr(target.backend, "owns_session", None)):
        return target if owns(session_id) else None
    manager = getattr(target, "session_manager", None)
    if manager is not None:
        if callable(sessions := getattr(manager, "get_all_sessions", None)):
            if any(session.session_id == session_id for session in sessions()):
                return target
        current = manager.get_current_session()
        if current and current.session_id == session_id:
            return target
    return None


def _resolve_active_host(host):
    from ..dependencies import selection_api
    ModelSelection = selection_api.ModelSelection
    from ..services.clients import context

    return context(host) if host is not None else ModelSelection()


def _model_config(host: Any):
    def current(config_id: str = "", model_name: str = "") -> dict:
        """当前模型配置；传入 config_id 时按该服务商取（utility_model 场景）。

        两种形态共用同一能力：无参 = 本窗口当前模型；带参 = 指定
        服务商/模型（内部走 _resolve_provider_config 的五级匹配，回填空密钥）。
        """
        real = _resolve_active_host(host)
        if real is None:
            return {}
        try:
            if config_id:
                return dict(real._resolve_provider_config(config_id, model_name) or {})
            return real._get_current_model_config() or {}
        except Exception:
            return {}

    return current


def _model_schema(host: Any):
    return host._build_agent_tools_schema if host is not None else lambda agent_name="": []


def _model_metadata(host: Any):
    def metadata() -> dict:
        cfg = _resolve_active_host(host)._get_current_model_config() or {}
        return {
            "provider": cfg.get("provider_name") or cfg.get("provider") or "",
            "model": cfg.get("模型名称") or cfg.get("model") or "",
        }

    return metadata


def _agent_manager(host: Any):
    from .agent_catalog import agent_catalog

    return agent_catalog(getattr(getattr(host, "backend", None), "agent_manager", None))


def _agent_prompt(host: Any):
    def prompt(name: str) -> str:
        am = _agent_manager(host)
        agent = am.get_agent(name) if am else None
        return agent.prompt if agent else ""

    return prompt


def _engine_stack(host: Any):
    def factory():
        from ..core.conversation.stack_factory import ConversationStackImpl

        return ConversationStackImpl(getattr(getattr(host, "backend", None), "tool_resources", None))

    return factory


def _engine_session(host: Any):
    def create(engine_name: str, **kwargs):
        from ..core.conversation.engine_session import EngineSessionImpl

        backend = getattr(host, "backend", None)
        return EngineSessionImpl(
            engine_name=engine_name,
            get_model_config=_resolve_active_host(host)._get_current_model_config,
            tool_resources=getattr(backend, "tool_resources", None) if backend else None,
            agent_manager=getattr(backend, "agent_manager", None) if backend else None,
            backend=backend,
            **kwargs,
        )

    return create


def _engine_session_resume(host: Any):
    """按 session_id 恢复已有会话（IM 等 headless 会话跨轮/跨进程续用）。

    EngineSessionImpl 默认自建 SessionManager + 一个 ``plugin:<name>`` 会话；
    恢复路径把目标 ChatSession 换进去，后续 turn() 直接续写这份历史。
    会话落库由调用方经 ``session.persist`` 负责（宿主不猜持久化时机）。
    """

    def resume(session_id: str, engine_name: str = "im", **kwargs):
        from ..core.conversation.chat_session import ChatSession
        from ..core.conversation.engine_session import EngineSessionImpl
        from ..dependencies import storage_store

        store = storage_store()
        data = store.get_session(str(session_id))
        if not data:
            raise KeyError(f"session {session_id} not found")
        reader = getattr(store, "get_full_messages", None)
        if callable(reader):
            try:
                data["messages"] = reader(str(session_id))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[ui_core] 恢复会话读取完整消息失败 {str(session_id)[:8]}: {e}")
        session = ChatSession.from_dict(data)
        backend = getattr(host, "backend", None)
        impl = EngineSessionImpl(
            engine_name=engine_name,
            get_model_config=_resolve_active_host(host)._get_current_model_config,
            tool_resources=getattr(backend, "tool_resources", None) if backend else None,
            agent_manager=getattr(backend, "agent_manager", None) if backend else None,
            backend=backend,
            **kwargs,
        )
        sm = impl.core.session_manager
        sm.sessions.clear()
        sm.sessions.append(session)
        sm.current_index = 0
        sm._touch_session(session.session_id)
        return impl

    return resume


def _session_persist(host: Any):
    """把会话快照落库（不依赖窗口；IM 等 headless 会话每轮结束调用）。

    snapshot 为 ``ChatSession.to_dict()`` 形态；返回是否写入成功。
    """

    def persist(snapshot: Dict[str, Any]) -> bool:
        if not isinstance(snapshot, dict) or not snapshot.get("session_id"):
            return False
        try:
            from ..dependencies import shared_history

            if snapshot.get("is_temp"):
                return False
            fields = (
                "session_id", "compaction_state", "compaction_cache", "system_prompt",
                "last_api_prompt_tokens", "last_api_message_count", "last_api_prompt_from_usage",
                "token_calibration", "token_calibration_model", "team_run_id", "team_name",
                "agent_name", "team_members", "metadata", "worktree_path", "user_edited_title",
            )
            return shared_history().save_session(
                snapshot.get("messages") or [],
                title=snapshot.get("title") or snapshot.get("topic_summary") or snapshot.get("name"),
                project=snapshot.get("project") or snapshot.get("originating_project") or None,
                allow_empty=True,
                **{key: snapshot[key] for key in fields if key in snapshot},
            )
        except Exception as e:  # noqa: BLE001 — 落库失败不抛给插件
            logger.warning(f"[Capability] session.persist 失败: {e}")
            return False

    return persist


def _session_interaction(host: Any, *, bound=False):
    """已连接客户端的待处理请求。读取和提交均按会话寻址，不借用显示中的卡片。"""
    import time

    from ..dependencies import sandbox
    from .session import public_data

    def invoke(action, *, window_id, session_id, request_id="", call_id="", decision="", text="", interaction_seq=None):
        if action not in ("pending", "respond"):
            raise ValueError("未知的交互操作")
        rejected = {"accepted": False} if action == "respond" else {}
        target = _live_session(window_id, session_id)
        if target is None or (bound and target is not host):
            return rejected
        backend = target.backend
        state = backend.session_snapshot(session_id)
        pending = state.get("pending") or {}
        rid, cid = state.get("request_id"), pending.get("call_id")
        if not state.get("running") or state.get("session_id") != session_id or not rid or not cid:
            return rejected
        if (request_id and request_id != rid) or (call_id and call_id != cid):
            return rejected
        if interaction_seq is not None and interaction_seq != pending.get("seq"):
            return rejected
        kind = pending.get("type")
        question = kind == "question_requested"
        if not question:
            if kind != "permission_requested" or not pending.get("name"):
                return rejected
            read_review = getattr(backend, "approval_state", None)
            review = read_review(session_id, cid) if callable(read_review) else None
            if isinstance(review, dict) and review:
                if not review["manual"]:
                    return {**rejected, "handled_by": "review"}
                if review["expired"]:
                    return rejected
                elapsed = time.monotonic() - review["since"]
            else:
                # 尚未绑定协调器的旧会话只允许处理有效的人工请求。
                policy = sandbox.read_approval_policy()
                since = pending.get("since")
                if policy["mode"] != "manual":
                    return {**rejected, "handled_by": "host"}
                if not isinstance(since, (int, float)):
                    return rejected
                elapsed = time.monotonic() - since
                if policy["timeout_sec"] and elapsed >= policy["timeout_sec"]:
                    return rejected
            # 无原生卡的客户端也需防止误触。拒绝始终可以立即提交。
            if action == "respond" and decision == "allow" and elapsed < 0.5:
                return {"accepted": False}
        if action == "pending":
            data: dict[str, Any] = dict(session_id=session_id, request_id=rid, call_id=cid, type=kind)
            if bound:
                data["interaction_seq"] = pending.get("seq")
            if question:
                data.update(question=pending.get("question", ""), questions=pending.get("questions") or [])
            else:
                data.update(
                    name=pending["name"],
                    tool_name=pending["name"],
                    review_note=review.get("note", "") if isinstance(review, dict) else "",
                    arguments=pending.get("arguments") or {},
                    workdir=backend.get_session_workdir(session_id),
                )
            return public_data(data)
        if request_id != rid or call_id != cid or not isinstance(text, str):
            return {"accepted": False}
        if question and decision == "answer" and text.strip():
            accepted = backend.provide_question_answer(text, session_id=session_id, call_id=cid, request_id=rid)
        elif not question and decision in ("allow", "deny"):
            accepted = backend.decide_tool_permission(
                cid, decision, reason=text if decision == "deny" else "", session_id=session_id, request_id=rid
            )
        else:
            accepted = False
        return {"accepted": bool(accepted)}

    return invoke


def _session_read(host: Any):
    """当前会话的只读快照（插件拿消息内容，不拿会话对象）。

    给副本而非对象：插件无法直接 mutate 会话（改会话走 session.write / manage）。
    """

    def read(
        window_id: str = "", session_id: str = "", *, runtime_only: bool = False,
        identity_only: bool = False, version_only: bool = False,
        chat_tail: int = 0, chat_before: int | None = None, chat_version: str = "",
        runtime_text: bool = True,
    ) -> dict:
        target_host = host
        if str(window_id or "").strip():
            target_host = _resolve_window_by_id(str(window_id))
            if target_host is None:
                return {"session_id": "", "name": "", "messages": [], "system_prompt": ""}
        backend = getattr(target_host, "backend", None)
        want_sid = str(session_id or "").strip()
        session = None
        if want_sid and backend is not None:
            # [统一会话] 定向到指定会话：异步回调期间窗口可能已切会话
            getter = getattr(backend, "_session_by_id", None)
            if callable(getter):
                session = getter(want_sid)
            if session is None:
                return {"session_id": "", "name": "", "messages": [], "system_prompt": ""}
        else:
            session = backend.get_current_session() if backend is not None else None
        if session is None:
            return {"session_id": "", "name": "", "messages": [], "system_prompt": ""}
        session_id = str(getattr(session, "session_id", "") or "")
        if identity_only:
            return {"session_id": session_id}
        if version_only or chat_tail:
            if not want_sid or session_id != want_sid or not backend.owns_session(want_sid):
                return {}
            from .chat_projection import chat_page, message_version
            if chat_tail:
                return chat_page(session, chat_tail, chat_before, chat_version)
            version = message_version(session)
            return {"session_id": session_id, "message_version": version} if version else {}
        if runtime_only:
            # 仅借阅此客户端持有的会话，不绑定前台、不创建 runner、不返回推理和审批载荷。
            if not want_sid or session_id != want_sid or not backend.owns_session(want_sid):
                return {}
            service = backend.bind_service()
            state = service.frontend_snapshot(want_sid)
            pending = state.get("pending") or {}
            # 只读目标会话现有的工作线程，不能借用前台窗口的生成进度。
            runner = service.runner_of(want_sid) if runtime_text and state["running"] else None
            get_worker = getattr(getattr(runner, "engine", None), "get_current_worker", None)
            worker = get_worker() if callable(get_worker) else None
            count = getattr(worker, "pending_delivery_chars", 0)
            return {
                "session_id": want_sid,
                "running": state["running"],
                "request_id": state["request_id"],
                "queued": state["queued"],
                "pending": {key: pending.get(key) for key in ("type", "call_id")},
                "text": ((state.get("stream") or {}).get("text") or "") if runtime_text else "",
                "pending_chars": count if isinstance(count, int) and count > 0 else 0,
            }

        def load_extras(idxs: list) -> dict:
            """按消息序号懒读 extras（reasoning 等大字段，按需加载）。"""
            try:
                from ..core.conversation.backend import get_session_storage

                storage = get_session_storage()
                fn = getattr(storage, "load_msg_extras", None)
                if not callable(fn):
                    return {}
                return dict(fn(session_id, list(idxs)) or {})
            except Exception:
                return {}

        return {
            "session_id": session_id,
            "name": str(getattr(session, "name", "") or ""),
            "messages": list(getattr(session, "messages", None) or []),
            "system_prompt": str(getattr(session, "system_prompt", "") or ""),
            "extras": load_extras,
        }

    return read




def _send_background_thread(client, session, text, attachments):
    sid = session.session_id
    extra = {}
    if attachments:
        build = client.listeners.get("prepare_attachments")
        if not build:
            return False
        text, extra = build(sid, text, attachments)
    if session.metadata.pop("_thread_draft", False):
        if not session.topic_summary:
            session.set_topic_summary(
                " ".join(str(extra.get("_raw_input_text", text)).split())[:60] or "附件消息"
            )
        client.backend.trigger_session_start_hook(session)
    return bool(
        client.backend.send_to_session(
            sid, text, session=session, title=session.name, project=session.originating_project, **extra
        )
    )


def _remote_thread_has_input(backend, session):
    if any(msg.get("role") == "user" for msg in session.messages):
        session.__dict__.pop("_remote_first_send_pending", None)
        return True
    state = backend.session_snapshot(session.session_id)
    return bool(state.get("running") or state.get("queued"))


def _ensure_thread_runner(client, session):
    if not (session.metadata.get("model") or {}).get("model_name"):
        cfg = client._get_current_model_config() or {}
        session.metadata["model"] = {
            "model_name": cfg.get("模型名称", ""),
            "config_id": cfg.get("config_id", ""),
            "provider_name": cfg.get("provider_name", ""),
        }
    return client.backend.ensure_session_runner(session.session_id, session)


def _session_thread(host: Any):
    """以现有客户端为执行环境，创建或恢复独立会话，不绑定窗口。"""
    from ..core.conversation.delegated_threads import prepare

    def open_thread(window_id, *, session_id):
        client = _resolve_window_by_id(window_id)
        if not client or not session_id:
            return {}
        backend = client.backend
        history = backend.history_manager
        record = history.peek_session_record(session_id) or history.get_session_by_session_id(
            session_id, cache_messages=False
        )
        if not record or record.get("archived") or record.get("is_temp") or record.get("team_run_id"):
            return {}
        if "background_owner" in (record.get("metadata") or {}):
            return {}
        if backend.bind_service().runner_of(session_id) and not backend.owns_session(session_id):
            return {}
        session = backend.get_current_session(session_id)
        if session is None:
            backend.register_owned_session(record)
            session = backend._load_session_from_history(session_id)
        if not session or session.session_id != session_id or not _ensure_thread_runner(client, session):
            return {}
        client.open_threads[session_id] = {}
        return {"session_id": session_id, "window_id": window_id}

    def start_thread(window_id, *, source_id, text, project="", attachments=None, provider="", model=""):
        client = _live_session(window_id, source_id)
        if not client or not (str(text or "").strip() or attachments):
            return {}
        backend = client.backend
        if source_id in client.open_threads and not backend.ensure_session_runner(source_id):
            return {}
        model_meta = None
        if provider or model:
            selection = client.selection()
            config = selection._valid_configs.get(provider, {})
            if (
                not provider or not model
                or config.get("capability_type") != "chat"
                or model not in selection._get_model_list_for_provider(provider)
            ):
                return {"error": "请选择该服务商下可用的聊天模型"}
            resolved = selection._resolve_model_config_for(provider, model)
            if not resolved:
                return {"error": "所选模型已不可用，请重新选择"}
            model_meta = {"config_id": provider, "model_name": model, "provider_name": resolved.get("provider_name", "")}
        session = prepare(backend, source_id, project=project, title="", draft=True)
        sid = session.session_id
        accepted = False
        try:
            session.name = "新对话"
            if model_meta is not None:
                session.metadata["model"] = model_meta
            if not _ensure_thread_runner(client, session):
                return {}
            # send_to_session 返回的是队列回执；引擎也可能同步拒绝派发，例如模型未配置。
            session._remote_first_send_pending = True
            accepted = _send_background_thread(client, session, text, attachments) and _remote_thread_has_input(
                backend, session
            )
            if not accepted:
                return {}
            client.open_threads[sid] = {}
            return {"session_id": sid, "window_id": window_id}
        finally:
            if not accepted:
                backend.forget_session(sid)

    return {"open": open_thread, "start": start_thread}



def _session_message_action(host):
    """只允许精确归属会话的普通用户轮次操作，不接受任意消息正文补丁。"""
    from ..services.message_actions import edit_round

    def action(window_id, session_id, operation, index, version):
        client = _live_session(window_id, session_id)
        if client is None:
            return {"ok": False, "error": "该会话已关闭"}
        try:
            return edit_round(client.backend, session_id, operation, index, version)
        except Exception as exc:
            logger.warning(f"[Capability] 用户轮次修改失败: {exc}")
            return {"ok": False, "error": "会话修改失败，请刷新后重试"}

    return action


def _session_list(host: Any):
    """历史会话列表（只读元数据，不含完整消息）。"""

    def list_sessions(*, window_id: str = "", metadata_only: bool = False) -> list:
        target = _resolve_window_by_id(window_id) if window_id else host
        sm = getattr(target, "session_manager", None)
        if sm is None:
            return []
        out = []
        sessions = list(getattr(sm, "sessions", None) or [])
        threads = getattr(target, "open_threads", {}) if metadata_only else {}
        existing = {s.session_id for s in sessions}
        # 桌面切走后仍在运行的会话可能只在 runner 中，按本客户端归属补齐。
        if metadata_only:
            runners = getattr(target.backend, "_session_runners", {})
            if isinstance(runners, dict):
                for sid, runner in list(runners.items()):
                    if sid not in existing and sid not in threads and target.backend.owns_session(sid):
                        state = target.backend.session_snapshot(sid)
                        if state.get("running") or state.get("pending") or state.get("queued"):
                            sessions.append(runner.session)
        for sid, cached in list(threads.items()):
            if sid in existing:
                continue
            if not target.backend.owns_session(sid):
                threads.pop(sid, None)
                continue
            if thread := target.backend.get_current_session(sid):
                if getattr(thread, "_remote_first_send_pending", False) and not _remote_thread_has_input(target.backend, thread):
                    # 排队的首条消息也可能在稍后派发时被拒绝，不能留下空线程。
                    threads.pop(sid, None)
                    target.backend.forget_session(sid)
                    continue
                sessions.append(thread)
            elif cached and target.backend.history_manager.peek_session_record(sid):
                out.append(dict(cached))
            else:
                threads.pop(sid, None)
        for s in sessions:
            sid = str(getattr(s, "session_id", "") or "")
            title = str(getattr(s, "title", "") or getattr(s, "name", "") or "")
            if metadata_only:
                # 不触碰 messages，轮询会话列表时不能逐个唤醒已释放的历史消息。
                if not sid or not target.backend.owns_session(sid):
                    continue
                meta = getattr(s, "metadata", None) or {}
                model = meta.get("model") or {}
                out.append(
                    {
                        "session_id": sid,
                        "title": title,
                        "project": str(getattr(s, "originating_project", "") or meta.get("project") or ""),
                        "empty": not (getattr(s, "message_count", 0) or getattr(s, "_messages", None)),
                        "model": str(model.get("model_name") or "") if isinstance(model, dict) else "",
                        "config_id": str(model.get("config_id") or "") if isinstance(model, dict) else "",
                    }
                )
                if sid in threads:
                    out[-1]["thread"] = True
                    threads[sid] = dict(out[-1])
            else:
                out.append(
                    {"session_id": sid, "title": title, "message_count": len(getattr(s, "messages", None) or [])}
                )
        return out

    return list_sessions


def _session_invalidate(host: Any):
    """缓存归执行端会话所有，按会话 ID 或全局清理。"""
    from ..core.conversation.backend import ChatBackend

    def invalidate(session_id: str = "") -> int:
        return sum(backend.invalidate_session_prompts(session_id) for backend in ChatBackend.active_instances())

    return invalidate


def _session_write(host: Any):
    """消息写回会话（可按 window_id 定向到其他窗口）。

    宿主无 _save_messages_to_session / 写入失败返回 0（与 tool 面同语义）。
    """

    def write(messages, task_prompt: str = "", window_id: str = "") -> int:
        target_host = host
        if str(window_id or "").strip():
            target_host = _resolve_window_by_id(str(window_id))
            if target_host is None:
                return 0
        fn = getattr(target_host, "_save_messages_to_session", None)
        if not callable(fn):
            return 0
        try:
            fn(messages, task_prompt=task_prompt)
            return len(messages) if messages is not None else 0
        except Exception as e:  # noqa: BLE001 — 写回失败不抛给插件
            logger.warning(f"[Capability] session.write 失败: {e}")
            return 0

    return write


def _engine_busy(backend: Any) -> bool:
    """worker 真实繁忙判据（core 层 chat_engine.is_streaming）。

    与 main_widget._worker_actually_busy 同源；backend 拿不到 / engine 未建
    一律视为不忙（安全默认：普通入队路径兜底）。
    """
    engine = getattr(backend, "chat_engine", None)
    if engine is None:
        return False
    try:
        return bool(engine.is_streaming)
    except Exception:  # noqa: BLE001 - 状态读取失败按空闲处理
        return False


def _send_with_mode(
    backend: Any,
    queue: Any,
    wid: str,
    text: str,
    *,
    ephemeral: bool = False,
    mode: str = "queue",
    hook_event: str = "SessionSend",
    event_id: str = "",
) -> bool:
    """session.send 三模式（queue 默认 / skip 流式中忽略 / hook 流式中注入消息列表）。

    - queue：入队等本轮结束 drain 后发送（原契约）。
    - skip：流式中直接拒绝（返回 False，调用方感知被忽略）；空闲正常入队。
    - hook：流式中经 backend._hook_message_queue 注入当前对话上下文，worker
      工具循环下一轮消费（不建卡不打断，同 SubAgentFinished 通道）；无 event_id
      的普通 hook 仍沿用队列降级语义，可靠内部投递由 _session_control.send
      的 mailbox 分支处理。
    hook_event：注入消息的 _hook_event 事件标记（也用作 _format_hook_output
    标签），调用方可自定义（如 SubAgentFinished）保留语义。

    判忙 stale 误判方向保守：skip 可能误拒（语义安全），hook 注入可能落到
    下轮开头消费（行为安全）。
    """
    mode = str(mode or "queue").strip().lower()
    if mode not in ("queue", "skip", "hook"):
        mode = "queue"
    hook_event = str(hook_event or "SessionSend").strip() or "SessionSend"
    text = str(text or "")
    if mode != "queue":
        if _engine_busy(backend):
            if mode == "skip":
                return False
            hook_q = getattr(backend, "_hook_message_queue", None)
            if hook_q is not None:
                try:
                    from ..core.conversation.backend import (
                        _format_hook_output,
                        _put_hook_message,
                    )

                    current_session = None
                    getter = getattr(backend, "get_current_session", None)
                    if callable(getter):
                        current_session = getter()

                    accepted = _put_hook_message(
                        hook_q,
                        {
                            "role": "user",
                            "content": _format_hook_output(hook_event, text, wrap_system_reminder=False),
                            "_hook_event": hook_event,
                            "_hook_injected": True,
                            **({"_delivery_id": str(event_id)} if event_id else {}),
                            **(
                                {"_delivery_session_id": current_session.session_id}
                                if current_session is not None
                                else {}
                            ),
                        },
                    )
                    if not accepted:
                        return False
                    return True
                except Exception as e:  # noqa: BLE001 - 注入失败退化为普通入队
                    import logging

                    logging.getLogger(__name__).warning(f"[session.send] hook 注入失败，退化排队: {e}")
        elif mode == "skip":
            pass  # 空闲：skip 与 queue 同路径
    # hook_event 必须随队列入参一起带过去：空闲降级为普通发送时，主窗口
    # 经 _on_send_clicked 重建这条消息，标记丢了就会被当成真实用户发言
    # （用户气泡 + 参与标题/历史指纹）。流式分支已直接写进 _hook_event。
    payload = {
        "text": text,
        "ephemeral": bool(ephemeral),
        "hook_event": hook_event,
    }
    if event_id:
        payload["event_id"] = str(event_id)
    return queue.enqueue(
        wid,
        "send",
        payload,
    )


def _session_control(host: Any):
    """会话控制三件套（入队语义，不直接操作 UI）。

    调用方可能在 worker 线程（工具 impl），所以只往窗口队列里塞动作，
    真正执行由 main_widget 在本轮结束时 drain。window_id 只做精确匹配，
    拿不到就拒绝——写操作回退「活跃窗口」会在多窗口同时交接时串窗。
    send 支持三模式（queue/skip/hook），见 _send_with_mode。
    """
    from ..core.conversation.action_queue import get_action_queue

    wid = str(getattr(host, "_window_id", "") or "")
    queue = get_action_queue()
    backend = getattr(host, "backend", None)

    def interrupt(*, window_id="", expected_session_id="", request_id="") -> bool:
        if window_id or expected_session_id:
            # [并发] 定向中断：按 session_id 经统一服务停止该会话的 run；
            # 不得调 window._on_stop_clicked（那只停窗口当前会话，会误停用户眼前的会话）。
            if not expected_session_id:
                return False
            target = _live_session(window_id, expected_session_id)
            if not target:
                return False
            try:
                from ..core.conversation.service import ConversationService

                svc = ConversationService.get_instance()
                snap = svc.snapshot(str(expected_session_id)) or {}
                if request_id:
                    return snap.get("request_id") == request_id and svc.cancel_request(expected_session_id, request_id)
                if not snap.get("running") and not snap.get("queued"):
                    return False
                return bool(svc.stop(str(expected_session_id)))
            except Exception:  # noqa: BLE001 - 服务不可用按失败返回
                return False
        # 无定向：入队（带出入队时会话 id，drain 时按该会话校验/定向停流）
        payload = {}
        try:
            sid = str(getattr(getattr(host, "backend", None), "_ui_session_id", "") or "")
            if sid:
                payload["expected_session_id"] = sid
        except Exception:  # noqa: BLE001 - 拿不到 sid 保持空 payload（旧语义）
            payload = {}
        return queue.enqueue(wid, "interrupt", payload)

    def new_session(title: str = "", *, window_id="", expected_session_id="") -> bool:
        payload = {"title": str(title or "").strip()}
        if window_id or expected_session_id:
            if not _live_session(window_id, expected_session_id):
                return False
            payload["expected_session_id"] = expected_session_id
        return queue.enqueue(window_id or wid, "new", payload)

    def send(
        text: str,
        *,
        ephemeral: bool = False,
        mode: str = "queue",
        hook_event: str = "SessionSend",
        window_id: str = "",
        expected_session_id: str = "",
        attachments=None,
        event_id: str = "",
        subagent_mail=None,
        subagent_batch=None,
        request_id: str = "",
        direct_background: bool = False,
    ) -> bool:
        if direct_background:
            client = _live_session(window_id, expected_session_id)
            if not client or mode != "queue" or event_id or request_id:
                return False
        if direct_background and expected_session_id != client.backend._ui_session_id:
            sid = expected_session_id
            if not str(text or "").strip() and not attachments:
                return False
            runner = client.backend.ensure_session_runner(sid)
            if not runner:
                return False
            session = runner.session
            return _send_background_thread(client, session, text, attachments)
        if request_id:
            # 限本轮的用户插话必须走 worker 的插话回收路径。普通 mailbox 会留给下一轮。
            if mode != "hook" or not event_id or not str(text or "").strip() or attachments:
                return False
            target = _live_session(window_id or wid, expected_session_id)
            if not target:
                return False
            from ..services.session_actions import interject

            return interject(target.backend, expected_session_id, request_id, text, event_id)
        if event_id:
            if not expected_session_id or not str(text or "").strip():
                return False
            target = _live_session(window_id or wid, expected_session_id)
            options = {}
            if target is None:
                from ..core.conversation.detached import delivery_target

                target = delivery_target(window_id or wid, expected_session_id)
                if target is None:
                    return False
                # 自动续轮不假定原客户端仍然在线，不能留下无人处理的交互。
                options = {"_interactive_permissions": False, "_excluded_tools": ("question",)}
            # 先可靠写入。空闲会话通过同一个运行器承接后续回复，不伪造用户轮次。
            backend_delivery = getattr(type(target.backend), "deliver_internal_message", None)
            if callable(backend_delivery):
                from ..core.conversation.backend import ChatBackend

                if isinstance(target.backend, ChatBackend) and mode == "queue" and subagent_mail:
                    return target.backend.deliver_internal_message(
                        str(text), event_id=str(event_id), hook_event=hook_event,
                        expected_session_id=str(expected_session_id), subagent_mail=subagent_mail,
                        reply_options=options, subagent_batch=subagent_batch,
                    )
                if subagent_batch:
                    return False
                # mailbox 内部已经按 expected_session_id 判断忙态。这里沿用同一
                # 判据，避免窗口当前引擎与后台目标会话不一致时错误启动新轮次。
                busy_checker = getattr(target.backend, "_internal_delivery_is_busy", None)
                if callable(busy_checker):
                    try:
                        busy_before = bool(busy_checker(str(expected_session_id)))
                    except Exception:  # noqa: BLE001 - 回退到公开引擎状态
                        busy_before = bool(_engine_busy(target.backend))
                else:
                    busy_before = bool(_engine_busy(target.backend))
                try:
                    accepted = bool(
                        target.backend.deliver_internal_message(
                            str(text),
                            event_id=str(event_id),
                            hook_event=hook_event,
                            expected_session_id=str(expected_session_id),
                            **({'subagent_mail': subagent_mail} if isinstance(subagent_mail, dict) else {}),
                        )
                    )
                except Exception as e:  # noqa: BLE001 - 收件箱保留事件等待重试
                    from loguru import logger

                    logger.warning(f"[session.send] mailbox 投递失败，等待收件箱重试: {e}")
                    return False
                # 子代理完成通知采用 queue 模式时，空闲父会话需要真正开始一轮
                # 对话。消息已经由 mailbox 写入，会话引擎只复用 delivery_id 做
                # 去重，避免再追加一条相同的隐藏消息。
                if accepted and not busy_before and mode == "queue":
                    target_session = target.backend.get_current_session(str(expected_session_id))
                    sender = getattr(target.backend, "send_to_session", None)
                    if callable(sender) and target_session is not None:
                        started = sender(
                            str(expected_session_id),
                            str(text),
                            session=target_session,
                            **options,
                            _hook_event=hook_event,
                            _delivery_id=str(event_id),
                            _hook_injected=True,
                        )
                    else:
                        started = target.backend.send_message_to_engine(
                            str(text),
                            _target_session_id=str(expected_session_id),
                            _hook_event=hook_event,
                            _delivery_id=str(event_id),
                            _hook_injected=True,
                        )
                    if not started:
                        return False
                return accepted
            if _engine_busy(target.backend):
                try:
                    from ..core.conversation.backend import _put_hook_message

                    accepted = _put_hook_message(
                        target.backend._hook_message_queue,
                        {
                            "role": "user",
                            "content": text,
                            "_hook_event": hook_event,
                            # 投递 ID 只做幂等回执，不能冒充真实用户轮次 ID。
                            "_delivery_id": event_id,
                            "_delivery_session_id": expected_session_id,
                            "_hook_injected": True,
                            **({"_subagent_mail": dict(subagent_mail)} if isinstance(subagent_mail, dict) else {}),
                        },
                    )
                    if not accepted:
                        return False
                except Exception as e:  # noqa: BLE001 - 通知不可入队时由 inbox 重试
                    from loguru import logger

                    logger.warning(f"[session.send] 子代理通知未能入队，等待收件箱重试: {e}")
                    return False
                return True
            return queue.enqueue(
                window_id or wid,
                "send",
                {
                    "text": text,
                    "expected_session_id": expected_session_id,
                    "hook_event": hook_event,
                    "event_id": event_id,
                },
            )
        if expected_session_id:
            if not str(text or "").strip() and not attachments:
                return False
            if mode != "queue" or not _live_session(window_id or wid, expected_session_id):
                return False
            return queue.enqueue(
                window_id or wid,
                "send",
                {
                    "text": text,
                    "expected_session_id": expected_session_id,
                    "attachments": list(attachments or ()),
                    "ephemeral": ephemeral,
                    "hook_event": None,
                },
            )
        if attachments:
            return False
        target_wid = str(window_id or "").strip() or wid
        if not target_wid:
            return False
        target_backend = backend
        if target_wid != wid:
            target_win = _resolve_window_by_id(target_wid)
            target_backend = getattr(target_win, "backend", None) if target_win is not None else None
        return _send_with_mode(
            target_backend,
            queue,
            target_wid,
            text,
            ephemeral=ephemeral,
            mode=mode,
            hook_event=hook_event,
        )

    return {"interrupt": interrupt, "new": new_session, "send": send}


def _session_interrupt(host: Any):
    return _session_control(host)["interrupt"]


def _session_new(host: Any):
    return _session_control(host)["new"]


def _session_send(host: Any):
    return _session_control(host)["send"]


def _model_config_for(host: Any):
    """按 query 解析出可执行的完整模型配置（含明文 key）。

    query 三种格式与 ``/subagents --model=`` / 标题生成默认模型一致：
    模型名（当前服务商模糊匹配）/ 服务商名（config_id、display_name、provider_name
    皆可）/ ``服务商:模型名``。解析逻辑留在宿主窗口（`_resolve_model_config_by_query`）：
    它依赖窗口内的 ``_valid_configs`` 与模型列表缓存，插件侧没有等价数据源。

    capability_type 由调用方按意图传入（缺省 chat）；宿主解析器据此过滤候选集。
    """

    def config_for(query: str, capability_type: str = "chat") -> Any:
        if not query:
            return None
        real = _resolve_active_host(host)
        if real is None:
            return None
        resolver = getattr(real, "_resolve_model_config_by_query", None)
        if not callable(resolver):
            logger.debug("[Capability] model.config_for 宿主无模型解析器")
            return None
        try:
            config = resolver(query, show_error=False, capability_type=capability_type)
            if isinstance(config, dict):
                config.setdefault("capability_type", capability_type)
            return config
        except TypeError:
            # 旧宿主解析器不接受新参数：退回原签名，避免能力池整体不可用
            try:
                return resolver(query, show_error=False)
            except Exception as e:
                logger.warning(f"[Capability] model.config_for 解析失败 {query!r}: {e}")
                return None
        except Exception as e:
            logger.warning(f"[Capability] model.config_for 解析失败 {query!r}: {e}")
            return None

    return config_for


def _model_complete(host: Any):
    """绑定当前会话的配置查询，补全协议和请求生命周期由模型服务管理。"""
    from ..dependencies import requests

    def resolve(model_query: str, session_id: str):
        real = _resolve_active_host(host)
        if real is None:
            return {}, ""
        if model_query:
            cfg = dict(_model_config_for(real)(model_query) or {})
        elif session_id:
            backend = getattr(real, "backend", None)
            getter_factory = getattr(backend, "_session_model_config_getter", None) if backend else None
            getter = getter_factory(session_id) if callable(getter_factory) else None
            if callable(getter):
                cfg = dict(getter() or {})
            else:
                session_getter = getattr(real, "_get_session_model_config", None)
                source = (
                    session_getter(session_id) if callable(session_getter) else real._get_current_model_config()
                )
                cfg = dict(source or {})
        else:
            cfg = dict(real._get_current_model_config() or {})
        session_id = str(session_id or "")
        if not session_id:
            try:
                backend = getattr(real, "backend", None)
                session = backend.get_current_session() if backend is not None else None
                session_id = str(getattr(session, "session_id", "") or "")
            except Exception:  # noqa: BLE001 - 会话不可用则不注入会话头
                session_id = ""
        return cfg, session_id

    from drifox_zero.application import owns_service

    from ..dependencies import start_completion

    if owns_service(start_completion):
        return requests.completion_for(resolve)
    return requests.completion_for(resolve, worker=start_completion)


def publish(services):
    def bind(factory):
        def provide(host, ctx):
            from ..services.clients import context

            return factory(context(host))

        return provide

    services.provide("ui_agent_read", bind(_agent_manager))
    services.provide("ui_get_agent_prompt", bind(_agent_prompt))
    services.provide("ui_engine_stack", bind(_engine_stack))
    services.provide("ui_engine_session", bind(_engine_session))
    services.provide("ui_engine_session_resume", bind(_engine_session_resume))
    services.provide("ui_session_read", bind(_session_read))
    services.provide("ui_session_list", bind(_session_list))
    services.provide("ui_session_invalidate", bind(_session_invalidate))
    services.provide("ui_session_write", bind(_session_write))
    services.provide("ui_session_persist", bind(_session_persist))
    services.provide("ui_session_interrupt", bind(_session_interrupt))
    services.provide("ui_session_new", bind(_session_new))
    services.provide("ui_session_thread", bind(_session_thread))
    services.provide("ui_session_message_action", bind(_session_message_action))
    services.provide("ui_session_send", bind(_session_send))


def publish_model(services):
    def bind(factory):
        def provide(host, ctx):
            from ..services.clients import context

            return factory(context(host))

        return provide

    services.provide("ui_model_config", bind(_model_config))
    services.provide("ui_model_config_for", bind(_model_config_for))
    services.provide("ui_model_complete", bind(_model_complete))
    services.provide("ui_model_schema", bind(_model_schema))
    services.provide("ui_model_metadata", bind(_model_metadata))
    services.provide("ui_provider_list", bind(lambda host: model_meta.provider_list(host)))
    services.provide("ui_model_enumerate", bind(lambda host: model_meta.model_enumerate(host)))
    services.provide("ui_model_directory", bind(lambda host: model_meta.directory(host)))


def publish_interaction(services):
    def bind(factory):
        def provide(host, ctx):
            from ..services.clients import context

            return factory(context(host))

        return provide

    services.provide("ui_session_interaction", bind(_session_interaction))
