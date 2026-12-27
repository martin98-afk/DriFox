"""对话引擎在工具上下文中的能力。"""

from __future__ import annotations

from typing import Any

from loguru import logger

from . import model_meta


def _model_config_for(host: Any):
    """优先使用工具所属客户端，独立运行时用已保存的模型配置。"""
    real = _tool_context(host)
    if real is None:
        return lambda query: None
    from .ui_core import _model_config_for as _impl

    return _impl(real)


def _model_complete(host: Any):
    """按调用工具的会话 ID 解析模型并补全。"""
    real = _tool_context(host)
    if real is None:
        return lambda *args, **kwargs: ""
    from .ui_core import _model_complete as _impl

    complete = _impl(real)

    def run(*args, **kwargs):
        session_id = _active_tool_session_id(host)
        if session_id:
            kwargs.setdefault("session_id", session_id)
        return complete(*args, **kwargs)

    return run


def _backend(host: Any):
    """→ ChatBackend。

    ToolExecutor 自身持 `_backend`；MainWidget（hook 侧 host）则用 `backend` 属性。
    两种形态都要认，否则 hook 里取不到 backend → session.* 能力全部失效。
    """
    backend = getattr(host, "_backend", None)
    if backend is not None:
        return backend
    candidate = getattr(host, "backend", None)
    return candidate if hasattr(candidate, "get_current_session") else None


def _active_tool_session_id(host: Any) -> str:
    from ..dependencies import invocations

    context = invocations.get_active_tool_context()
    if context.get("tool_executor") is not host:
        return ""
    return str(context.get("session_id") or "")


def _session_model_config_getter(host: Any):
    backend = _backend(host)
    session_id = _active_tool_session_id(host)
    factory = getattr(backend, "_session_model_config_getter", None) if backend is not None else None
    if session_id and callable(factory):
        try:
            getter = factory(session_id)
            if callable(getter):
                return getter
        except Exception:
            pass
    return getattr(_builtin(host), "_get_llm_config", None)


def _tool_context(host: Any):
    from ..services.clients import by_backend
    from ..core.modelmeta.selection import ModelSelection

    backend = _backend(host)
    client = by_backend(backend)
    if client:
        return client
    selection = ModelSelection()
    if backend is not None:
        selection.backend = backend
    return selection


def _builtin(host: Any):
    return getattr(host, "_builtin_tools", None)


def _model_metadata(host: Any):
    """当前模型元数据（与 ui_core 同口径：provider / model）。"""

    def metadata() -> dict:
        getter = _session_model_config_getter(host)
        if not callable(getter):
            return {"provider": "", "model": ""}
        try:
            cfg = getter() or {}
        except Exception:
            return {"provider": "", "model": ""}
        return {
            "provider": cfg.get("provider_name") or cfg.get("provider") or "",
            "model": cfg.get("\u6a21\u578b\u540d\u79f0") or cfg.get("model") or "",
        }

    return metadata


def _model_config(host: Any):
    """当前模型完整配置（含已解密明文 API key）。

    密钥模式下磁盘 app.config 是密文/空串，唯一可用来源是主程序装配给
    BuiltinTools 的 getter（backend.initialize 时注入，见
    ChatBackend._deferred_create_tool_executor）。
    """

    def current() -> dict:
        getter = _session_model_config_getter(host)
        if not callable(getter):
            return {}
        try:
            return getter() or {}
        except Exception:
            return {}

    return current


def _model_schema(host: Any):
    """指定 agent 视角的工具 schema（含 deny 过滤，与 ui_core 同口径）。"""

    def schema(agent_name: str = "") -> list:
        am = getattr(_builtin(host), "_agent_manager", None)
        agent = am.get_agent(agent_name) if (am and agent_name) else None
        agent_perms = agent.permission if agent else {}
        denied = {name for name, val in agent_perms.items() if val in ("deny", False)}
        try:
            from ..dependencies import schemas

            all_tools = schemas.get_builtin_tools_schema(agent_manager=am, builtin_tools=_builtin(host))
        except Exception:
            return []
        allowed = [t for t in all_tools if t.get("function", {}).get("name", "") not in denied]
        return schemas.compact_tool_schemas(allowed)

    return schema


def _agent_read(host: Any):
    """agent 管理器（与 ui_core 同口径：返回裸 manager 对象）。

    按名取提示词走 legacy 键 get_agent_prompt（语义不同的 API 单位，
    不能与主实现共用同一个返回值）。
    """
    return getattr(_builtin(host), "_agent_manager", None)


def _agent_prompt(host: Any):
    """get_agent_prompt 旧键的专属实现（按名取提示词）。"""

    def prompt(name: str) -> str:
        am = _agent_read(host)
        agent = am.get_agent(name) if am else None
        return agent.prompt if agent else ""

    return prompt


def _session_read(host: Any):
    """当前会话只读快照（拿副本，不拿会话对象）。"""

    def read(session_id: str = "") -> dict:
        backend = _backend(host)
        from ..dependencies import invocations

        context = invocations.get_active_tool_context()
        target_sid = str(session_id or context.get("session_id") or "")
        session = backend.get_current_session(target_sid or None) if backend is not None else None
        if session is None:
            return {"session_id": "", "name": "", "messages": [], "system_prompt": ""}
        return {
            "session_id": str(getattr(session, "session_id", "") or ""),
            "name": str(getattr(session, "name", "") or ""),
            "messages": list(getattr(session, "messages", None) or []),
            "system_prompt": str(getattr(session, "system_prompt", "") or ""),
        }

    return read


def _session_write(host: Any):
    """消息写回当前会话。

    工具侧没有 MainWidget._save_messages_to_session（那是 UI 侧封装），
    改为委托 ChatBackend 暴露的同名入口；缺失时返回 0 表示未写入。
    """

    def write(messages, task_prompt: str = "", session_id: str = "") -> int:
        backend = _backend(host)
        fn = getattr(backend, "save_messages_to_session", None) if backend is not None else None
        if not callable(fn):
            return 0
        from ..dependencies import invocations

        context = invocations.get_active_tool_context()
        target_sid = str(session_id or context.get("session_id") or "")
        try:
            if not fn(messages, task_prompt=task_prompt, session_id=target_sid or None):
                return 0
            return len(messages) if messages is not None else 0
        except Exception:
            return 0

    return write


def _session_control(host: Any):
    """会话控制三件套（入队语义；host 是 ToolExecutor）。

    工具 impl 跑在 worker 线程，直接停流会杀掉自己所在的 worker，
    所以只入队，由 main_widget 在本轮结束时 drain。
    window_id 从 backend 精确取，拿不到一律拒绝入队（防多窗口串窗）。
    send 支持三模式（queue/skip/hook），见 ui_core._send_with_mode；另支持
    显式 window_id 定向——hook 无 ctx、host 是活跃窗口，不指定就会把消息
    发进用户正看着的窗口。
    """
    from ..core.conversation.action_queue import get_action_queue

    backend = _backend(host)
    wid = str(getattr(backend, "_window_id", "") or getattr(host, "_window_id", "") or "")
    queue = get_action_queue()

    def interrupt() -> bool:
        session_id = _active_tool_session_id(host)
        payload = {"expected_session_id": session_id} if session_id else {}
        return queue.enqueue(wid, "interrupt", payload)

    def new_session(title: str = "") -> bool:
        """新建会话；title 非空时新会话直接用它作标题（交接沿用源会话主题）"""
        payload = {"title": str(title or "").strip()}
        session_id = _active_tool_session_id(host)
        if session_id:
            payload["expected_session_id"] = session_id
        return queue.enqueue(wid, "new", payload)

    def send(
        text: str,
        *,
        ephemeral: bool = False,
        mode: str = "queue",
        hook_event: str = "SessionSend",
        window_id: str = "",
        expected_session_id: str = "",
    ) -> bool:
        # 三模式复用 ui_core 同实现（先例：_ui_artifacts_show 跨 provider 复用）
        # window_id 定向：hook 无 ctx、host 常是活跃窗口，不给定向就会把消息
        # 发进用户正看着的窗口（多窗口交接实测：A 窗口超阈值，B 窗口开始写交接）。
        from .ui_core import _resolve_window_by_id, _send_with_mode

        target_wid = str(window_id or "").strip() or wid
        target_sid = str(expected_session_id or "").strip()
        if not target_sid and target_wid == wid:
            target_sid = _active_tool_session_id(host)
        target_backend = backend
        if target_wid != wid or target_backend is None:
            # 定时器只提供 window_id；判忙与 hook 注入都必须使用目标窗口 backend。
            target_win = _resolve_window_by_id(target_wid)
            if target_wid != wid and target_win is None:
                return False
            if target_wid != wid or target_backend is None:
                target_backend = getattr(target_win, "backend", None) if target_win is not None else None

        if target_sid:
            if not str(text or "").strip() or target_backend is None:
                return False
            owns = getattr(target_backend, "owns_session", None)
            if callable(owns):
                try:
                    if not owns(target_sid):
                        return False
                except Exception:  # noqa: BLE001 - 归属无法确认时拒绝定向发送
                    return False
            mode_name = str(mode or "queue").strip().lower()
            if mode_name not in ("queue", "skip", "hook"):
                mode_name = "queue"
            checker = getattr(target_backend, "_internal_delivery_is_busy", None)
            target_busy = False
            if callable(checker):
                try:
                    target_busy = bool(checker(target_sid))
                except Exception:  # noqa: BLE001 - 忙状态查询失败按空闲处理
                    target_busy = False
            if mode_name == "skip" and target_busy:
                return False
            if mode_name == "hook" and target_busy:
                hook_queue = getattr(target_backend, "_hook_message_queue", None)
                if hook_queue is not None:
                    try:
                        from ..core.conversation.backend import (
                            _format_hook_output,
                            _put_hook_message,
                        )

                        event = str(hook_event or "SessionSend").strip() or "SessionSend"
                        accepted = _put_hook_message(
                            hook_queue,
                            {
                                "role": "user",
                                "content": _format_hook_output(event, str(text), wrap_system_reminder=False),
                                "_hook_event": event,
                                "_hook_injected": True,
                                "_delivery_session_id": target_sid,
                            },
                        )
                        return bool(accepted)
                    except Exception as exc:  # noqa: BLE001 - 失败时沿用普通排队路径
                        logger.debug(f"[session.send] 目标会话 hook 注入失败，改为排队: {exc}")
            payload = {
                "text": str(text),
                "expected_session_id": target_sid,
                "mode": mode_name,
                "hook_event": str(hook_event or "SessionSend").strip() or "SessionSend",
                "ephemeral": bool(ephemeral),
            }
            return queue.enqueue(target_wid, "send", payload)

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


def _session_handoff(host: Any):
    from ..core.conversation.action_queue import get_action_queue

    def submit(*, source_session_id: str, title: str, content: str, text: str) -> bool:
        sid = _active_tool_session_id(host)
        if not sid or sid != source_session_id or not content.strip() or not text.strip():
            return False
        backend = _backend(host)
        wid = str(getattr(backend, "_window_id", "") or "")
        if backend is None:
            return False
        rid = backend.session_snapshot(sid).get("request_id")
        if not rid:
            return False
        queue = get_action_queue()
        accepted = queue.enqueue(
            wid,
            "handoff",
            {
                "expected_session_id": sid,
                "source_request_id": rid,
                "title": title,
                "content": content,
                "text": text,
            },
        )
        if accepted and backend.session_snapshot(sid).get("request_id") != rid:
            # 在校验与入队之间用户已停止本轮，不能留下悬空交接。
            queue.settle_handoff(wid, sid, rid, completed=False)
            return False
        return accepted

    return submit


def _session_interrupt(host: Any):
    return _session_control(host)["interrupt"]


def _session_new(host: Any):
    return _session_control(host)["new"]


def _session_thread(host: Any, ctx):
    from ..core.conversation import delegated_threads

    def source():
        backend = _backend(host)
        source_id = _active_tool_session_id(host)
        if backend is None or not source_id or not backend.owns_session(source_id):
            raise RuntimeError("独立会话能力需要一个已绑定的来源会话")
        return backend, source_id

    def create(*, prompt: str, title: str, isolated_worktree: bool = False):
        return delegated_threads.create(*source(), prompt=prompt, title=title, isolated_worktree=isolated_worktree)

    def status(thread_id: str):
        return delegated_threads.status(*source(), thread_id)

    def messages(thread_id: str):
        return delegated_threads.messages(*source(), thread_id)

    def subscribe(thread_id: str, notify):
        if not callable(notify):
            raise TypeError("状态订阅需要一个回调")
        unsubscribe = delegated_threads.subscribe(*source(), thread_id, notify)

        def close():
            unsubscribe()
            notify()

        try:
            return ctx.scope.on_dispose(close)
        except RuntimeError:
            unsubscribe()
            raise

    return {"create": create, "status": status, "messages": messages, "subscribe": subscribe}


def _session_send(host: Any):
    return _session_control(host)["send"]


def _action_queue(host: Any):
    """动作队列只读面：仅 peek（pending 开窗回执；声明见 capabilities.facets）。"""
    from ..dependencies import facets

    return facets.build_facet("action.queue")


def register(registry) -> None:
    registry.register("model.metadata", _model_metadata, surface="tool", owner="conversation_engine")
    registry.register("model.schema", _model_schema, surface="tool", owner="conversation_engine")
    registry.register("model.config", _model_config, surface="tool", owner="conversation_engine")
    registry.register("model.config_for", _model_config_for, surface="tool", owner="conversation_engine")
    registry.register("model.complete", _model_complete, surface="tool", owner="conversation_engine")
    registry.register("agent.read", _agent_read, surface="tool", owner="conversation_engine")
    registry.register(
        "agent.read", _agent_prompt, surface="tool", owner="conversation_engine", legacy_key="get_agent_prompt"
    )
    registry.register("session.read", _session_read, surface="tool", owner="conversation_engine")
    registry.register("session.write", _session_write, surface="tool", owner="conversation_engine")
    registry.register("session.interrupt", _session_interrupt, surface="tool", owner="conversation_engine")
    registry.register("session.handoff", _session_handoff, surface="tool", owner="conversation_engine")
    registry.register("session.new", _session_new, surface="tool", owner="conversation_engine")
    registry.register("session.thread", _session_thread, surface="tool", owner="conversation_engine")
    registry.register("session.send", _session_send, surface="tool", owner="conversation_engine")
    registry.register("provider.list", model_meta.provider_list, surface="tool", owner="conversation_engine")
    registry.register("model.enumerate", model_meta.model_enumerate, surface="tool", owner="conversation_engine")
    registry.register("action.queue", _action_queue, surface="tool", owner="conversation_engine")
