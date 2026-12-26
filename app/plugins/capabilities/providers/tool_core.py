# -*- coding: utf-8 -*-
"""工具 surface 的能力 provider（host = ToolExecutor）。

覆盖 catalog 里标 ``_BOTH`` 的能力面。工具调用点没有 MainWidget（host 是
ToolExecutor），因此与 ui_core 的同名能力**不能直接复用 provider**：两者的
host 形状不同，数据源解析路径也不同。本模块按 ToolExecutor / BuiltinTools
实际持有的引用逐条实现，语义与 ui_core 对齐。

已覆盖：窗口级 KV、LSP、MCP、子智能体、团队读写、工具读写与注入、
模型元数据 / schema / 配置、会话读写、agent 读取、工作目录、上下文压缩、
插件 logger。
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from app.plugins.capabilities.providers import model_meta, net_sync, plugin_host, process_core
from app.plugins.capabilities.providers._shared_policy import tool_policy_api as _tool_policy_api


def register(registry) -> None:
    def _kv(host: Any):
        """窗口级 KV。

        host 有两种形态：工具 impl 里是 ToolExecutor（自身带 window_state_*），
        hook 里是 MainWidget（方法在它的 backend.tool_executor 上）。两种都要认，
        否则 hook 侧调 state.kv 会直接 AttributeError → 插件静默跳过。
        """
        target = host
        if not hasattr(target, "window_state_get"):
            backend = _backend(host)
            target = getattr(backend, "tool_executor", None) if backend is not None else None
        if target is None or not hasattr(target, "window_state_get"):
            return None
        return {
            "get": target.window_state_get,
            "set": target.window_state_set,
            "delete": target.window_state_delete,
        }

    def _manage_capabilities(host: Any, ctx: Any):
        if ctx.plugin != "capability-manager":
            return None
        from functools import partial

        from app.core.services.capability_management import manage

        return partial(manage, executor=host) if host is not None else manage

    def _lsp(host: Any):
        bt = getattr(host, "_builtin_tools", None)
        return getattr(bt, "_lsp_tools", None) if bt is not None else None

    def _mcp(host: Any):
        # MCP 连接与 schema 是全局单例（多窗口共享；BuiltinTools._mcp_manager
        # 也指向它）。后台 pool_for / hook 路径的 host 是窗口，没有 _builtin_tools
        # 属性，经 host 链取会恒 None（值班轮「MCP 未连接」误报的根因）。
        # 直接取单例：未连接时 _connections 为空，get_tool_schemas_by_server
        # 自然返回空 dict，无需守卫配置开关。
        try:
            from app.tools.mcp_tools import MCPClientManager

            return MCPClientManager.get_instance()
        except Exception:
            return None

    def _subagent(host: Any):
        """子智能体窗口服务（按 ToolExecutor 所属窗口查插件注册的门面）。"""
        from app.plugins.registries.window_services import get_window_services

        backend = getattr(host, "_backend", None)
        window_id = str(getattr(backend, "_window_id", "") or "")
        if not window_id:
            try:
                from app.plugins.capabilities.resolve import active_main_widget

                window_id = str(getattr(active_main_widget(), "_window_id", "") or "")
            except Exception:  # noqa: BLE001
                window_id = ""
        return get_window_services().get("subagent", window_id)

    def _model_config_for(host: Any):
        """按 query 解析完整模型配置（复用所属窗口的 ui_core 实现）。

        工具侧 host 是 ToolExecutor，没有窗口的模型配置缓存；优先从后端的模型
        getter 反查所属窗口，取不到时再回退到活跃窗口。无窗口时返回 None。
        """
        real = _tool_window(host)
        if real is None:
            return lambda query: None
        from app.plugins.capabilities.providers.ui_core import _model_config_for as _impl

        return _impl(real)

    def _model_complete(host: Any):
        """tool 面的 model.complete：委托所属窗口实现并传入工具会话 ID。

        ToolExecutor 自身没有模型配置缓存；优先从后端 getter 反查所属窗口，
        取不到窗口时返回空实现（无窗口后台任务是正常态）。
        """
        real = _tool_window(host)
        if real is None:
            return lambda *args, **kwargs: ""
        from app.plugins.capabilities.providers.ui_core import _model_complete as _impl

        complete = _impl(real)

        def run(*args, **kwargs):
            session_id = _active_tool_session_id(host)
            if session_id:
                kwargs.setdefault("session_id", session_id)
            return complete(*args, **kwargs)

        return run

    def _storage_db(host: Any, ctx: Any):
        """通用数据库执行权限（与 ui_core 同一受限代理实现）。"""
        from app.plugins.capabilities.providers.db_guard import PluginDBProxy

        return PluginDBProxy(getattr(ctx, "plugin", "") or "", check_access=getattr(ctx, "check_access", None))

    def _artifacts_show(host: Any):
        """tool surface 的成果推送：host 是 ToolExecutor，无窗口引用。

        经 UIPluginRegistry 解析活跃 MainWidget 后复用 ui_core 同名实现；
        取不到窗口返回恒 0 的空实现（后台工具无窗口是正常状态，非错误）。
        工具插件的常规通道是 ``ToolResult.artifacts`` 字段（自动挂成果栏），
        本能力用于异步任务完成后显式回填原卡（target="call"）。
        """
        real = None
        try:
            from app.plugins.capabilities.resolve import active_main_widget

            real = active_main_widget()
        except Exception:  # noqa: BLE001 - 无窗口场景返回空实现
            real = None
        if real is None:
            return lambda items, target="latest", call_id="": 0
        from app.plugins.capabilities.providers.ui_core import _ui_artifacts_show

        return _ui_artifacts_show(real)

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
        from app.core.tools.execution_context import get_active_tool_context

        context = get_active_tool_context()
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

    def _tool_window(host: Any):
        backend = _backend(host)
        getter = getattr(backend, "_get_model_config", None) if backend is not None else None
        window = getattr(getter, "__self__", None)
        if window is not None:
            try:
                from app.plugins.capabilities.resolve import host_alive

                if host_alive(window):
                    return window
            except Exception:
                pass
        try:
            from app.plugins.capabilities.resolve import active_main_widget

            return active_main_widget()
        except Exception:
            return None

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
                from app.tools import compact_tool_schemas, get_builtin_tools_schema

                all_tools = get_builtin_tools_schema(agent_manager=am, builtin_tools=_builtin(host))
            except Exception:
                return []
            allowed = [t for t in all_tools if t.get("function", {}).get("name", "") not in denied]
            return compact_tool_schemas(allowed)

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
            from app.core.tools.execution_context import get_active_tool_context

            context = get_active_tool_context()
            target_sid = str(session_id or context.get("session_id") or "")
            session = (
                backend.get_current_session(target_sid or None)
                if backend is not None
                else None
            )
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
            from app.core.tools.execution_context import get_active_tool_context

            context = get_active_tool_context()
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
        from app.core.conversation.action_queue import get_action_queue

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
            from app.plugins.capabilities.providers.ui_core import _resolve_window_by_id, _send_with_mode

            target_wid = str(window_id or "").strip() or wid
            target_sid = str(expected_session_id or "").strip()
            if not target_sid and target_wid == wid:
                target_sid = _active_tool_session_id(host)
            target_backend = backend
            if target_wid != wid or target_backend is None:
                # 定时器只提供 window_id；判忙与 hook 注入都必须使用目标窗口 backend。
                target_win = _resolve_window_by_id(target_wid)
                if target_win is None and target_wid:
                    from app.plugins.capabilities.providers.session_lifecycle import registered_windows

                    target_win = registered_windows().get(target_wid)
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
                            from app.core.conversation.backend import _format_hook_output, _put_hook_message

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
        from app.core.conversation.action_queue import get_action_queue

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
            accepted = queue.enqueue(wid, "handoff", {
                "expected_session_id": sid, "source_request_id": rid,
                "title": title, "content": content, "text": text,
            })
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
        from app.core.conversation import delegated_threads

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

    def _workdir_read(host: Any):
        """当前工作目录。

        直读 ``_workdir`` 而非 ``host.get_workdir()``：后者在未经
        ``set_workdir`` 显式设置时返回 None（启动路径不算用户选择），
        而工具侧要的是执行器当前实际工作目录，恒为字符串。
        """
        return lambda: getattr(host, "get_workdir", lambda: getattr(host, "_workdir", None))() or ""

    def _storage_data_dir(host: Any):
        """插件持久化数据根目录（<app_data>）。

        只给根目录不给插件专属目录：CapabilityPool 的 provider 是全局
        共享的，构建时虽知插件名但 _call 不传，per-plugin 隔离没有现成
        机制。插件自拼 plugin_data/<name>/（与 E1 配置契约同目录约定）。
        """
        from app.utils.utils import get_app_data_dir

        return get_app_data_dir()

    def _secret_read(host: Any, ctx: Any):
        """tool 面凭据读取：与 ui 面同一实现（不依赖窗口）。"""
        from app.plugins.capabilities.providers.ui_core import _secret_read as _impl

        return _impl(host, ctx)

    def _secret_write(host: Any, ctx: Any):
        from app.plugins.capabilities.providers.ui_core import _secret_write as _impl

        return _impl(host, ctx)

    def _net_http(host: Any, ctx: Any):
        from app.plugins.capabilities.providers.ui_core import _net_http as _impl

        return _impl(host, ctx)

    def _task_compute(host: Any, ctx: Any):
        from app.plugins.capabilities.providers.ui_core import _task_compute as _impl

        return _impl(host, ctx)

    def _task_background(host: Any, ctx: Any):
        from app.plugins.capabilities.providers.ui_core import _task_background as _impl

        return _impl(host, ctx)

    def _tool_register(host: Any, ctx: Any):
        from app.plugins.capabilities.providers.ui_core import _tool_register as _impl

        return _impl(host, ctx)

    def _tool_unregister(host: Any, ctx: Any):
        from app.plugins.capabilities.providers.ui_core import _tool_unregister as _impl

        return _impl(host, ctx)

    def _plugin_deps(host: Any, ctx: Any):
        from app.plugins.capabilities.providers.ui_core import _plugin_deps as _impl

        return _impl(host, ctx)

    def _plugin_config_read(host: Any, ctx: Any):
        """tool 面读配置：工具执行时要拿插件自己的 key（system-web 典型）。"""
        from app.plugins.capabilities.providers.ui_core import _plugin_config_read as _impl

        return _impl(host, ctx)

    def _plugin_log(host: Any, ctx: Any):
        """插件专属 logger：name 恒为 ``plugin.<插件名>``（与 ui_core 同实现）。

        记录名带 ``plugin.`` 前缀 → 路由进 plugins.log，不再混入 all.log。
        诊断信息用 ``.info()``：打包版 sink 级别是 INFO，``.debug()`` 会被过滤。
        """
        name = ctx.plugin or "(builtin)"
        return logger.bind(plugin=name).patch(lambda r: r.update(name=f"plugin.{name}"))

    def _tool_execute(host: Any):
        """工具执行入口（与 ui_core 同口径：backend.tool_executor）。

        工具侧 host 本身就是 ToolExecutor，返回自身即可：工具内再调工具
        时走同一条 _execute_registered_tool 路径（会再建一次池，递归深度
        由调用方控制）。
        """
        return host

    def _team_read(host: Any):
        """团队只读面（与 ui_core 同名能力语义一致，声明见 capabilities.facets）。"""
        from app.plugins.capabilities.facets import build_facet

        return build_facet("team.read")

    def _team_send(host: Any):
        """团队写面：派发任务邮件（声明见 capabilities.facets）。"""
        from app.plugins.capabilities.facets import build_facet

        return build_facet("team.send")

    def _team_manage(host: Any):
        """团队管理面：建团/入退队/移除成员/群发（声明见 capabilities.facets）。"""
        from app.plugins.capabilities.facets import build_facet

        return build_facet("team.manage")

    def _action_queue(host: Any):
        """动作队列只读面：仅 peek（pending 开窗回执；声明见 capabilities.facets）。"""
        from app.plugins.capabilities.facets import build_facet

        return build_facet("action.queue")

    def _team_spawn(host: Any):
        """team.spawn：为团队拉起成员窗口（UI 副作用，入队语义）。

        先例同 _session_control：provider 属主程序侧，直接 import action_queue；
        只暴露语义化方法，不把通用 enqueue 交给插件（权限放大：可塞
        interrupt/new 等非团队动作）。window_id 从 backend → host 逐级取，
        全空拒绝入队（防多窗口串窗）。

        sync/clear_caller_context：窗口团队上下文回填/清空也收在这里——
        插件侧禁止直接碰 builtin_tools（test_impl_source_self_contained 护栏）。
        """
        from app.core.conversation.action_queue import get_action_queue

        backend = _backend(host)
        wid = str(getattr(backend, "_window_id", "") or getattr(host, "_window_id", "") or "")

        def _resolve_wid(window_id: str = "") -> str:
            return str(window_id or wid or "")

        def _caller_session_id() -> str:
            sid = _active_tool_session_id(host)
            if sid:
                return sid
            session = getattr(backend, "get_current_session", lambda: None)()
            sid = getattr(session, "session_id", None)
            return sid if isinstance(sid, str) else ""

        def _builtin_tools():
            bt = getattr(host, "_builtin_tools", None)
            if bt is None:
                bt = getattr(backend, "_builtin_tools", None)
            return bt if hasattr(bt, "set_team_context") else None

        def spawn_members(
            agents,
            run_id,
            team_label="",
            team_name="",
            start_idx=0,
            leader_agent="",
            keep_current_active=False,
        ):
            """入队 team_spawn 开窗请求，返回结构化回执（submitted/pending_window）。

            leader_agent：开窗清单里由哪个角色担任 leader（create 路径传
            "leader"，drain 侧在该窗口创建后回写 leader_window_id）；
            keep_current_active：True 时搭建过程不抢当前焦点 tab（create
            路径用——原窗口保持非团队成员且不被切走）。
            """
            target = _resolve_wid()
            if not target:
                return {"submitted": False, "error": "无法定位调用方窗口（window_id 缺失）"}
            if not run_id:
                return {"submitted": False, "error": "run_id 必填（防团队框漂移）"}
            entries = []
            for entry in agents or []:
                if isinstance(entry, dict):
                    name = str(entry.get("agent_name") or "").strip()
                    if name:
                        entries.append(dict(entry))
                elif str(entry or "").strip():
                    entries.append(str(entry).strip())
            if not entries:
                return {"submitted": False, "error": "agents 为空，无成员可开窗"}
            payload = {
                "agents": entries,
                "run_id": run_id,
                "team_label": team_label,
                "team_name": team_name,
                "start_idx": int(start_idx or 0),
                "leader_agent": str(leader_agent or ""),
                "keep_current_active": bool(keep_current_active),
            }
            if leader_agent and keep_current_active and backend is not None:
                # 在投递动作前锁定发起会话，防止后台开窗时用户已切换会话。
                sid = _caller_session_id()
                if sid:
                    payload["origin_session"] = sid
            # 实时路径优先：主窗口注册了 team_spawn 实时处理器时，窗口在本轮
            # 对话进行中就开始创建（用户要求创建即生效，不等流结束）。
            from app.core.conversation.action_queue import submit_immediate

            if submit_immediate(target, "team_spawn", payload):
                return {
                    "submitted": True,
                    "queued": len(entries),
                    "pending_window": [
                        entry.get("agent_name") if isinstance(entry, dict) else entry for entry in entries
                    ],
                    "note": "窗口正在实时创建，请用 team_manage(action=list) 确认目标已登记后派单",
                }
            queue = get_action_queue()
            ok = queue.enqueue(target, "team_spawn", payload)
            if not ok:
                return {"submitted": False, "error": "入队被拒（窗口正忙），请重试"}
            pending = [
                i["payload"].get("agents", [])
                for i in queue.peek(target)
                if i.get("action") == "team_spawn"
            ]
            return {
                "submitted": True,
                "queued": len(entries),
                "pending_window": [
                    a.get("agent_name") if isinstance(a, dict) else a for sub in pending for a in sub
                ],
                "note": "成员窗口在本轮对话结束后拉起。请在下一轮用 team_manage(action=list) 确认目标已登记后派单",
            }

        def ensure_leader_watch(window_id: str = "", run_id: str = "", team_label: str = "", team_name: str = ""):
            """按发起会话登记 leader 身份，窗口 ID 只用于投递。"""
            target = _resolve_wid(window_id)
            sid = _caller_session_id()
            if not target or not sid or not run_id:
                return {"ok": False, "error": "缺少窗口、发起会话或团队 ID"}
            ok = get_action_queue().enqueue(
                target,
                "team_leader_watch",
                {
                    "expected_session_id": sid,
                    "run_id": str(run_id or ""),
                    "team_label": str(team_label or ""),
                    "team_name": str(team_name or ""),
                },
            )
            if not ok:
                return {"ok": False, "error": "入队被拒（窗口正忙），请重试"}
            return {"ok": True, "note": "已登记 leader 会话与邮箱监听"}

        def sync_caller_context(agent_name: str = ""):
            """执行中的工具按会话解析，只有旧版无会话调用使用窗口上下文。"""
            sid = _active_tool_session_id(host)
            if sid:
                return {"ok": True, "window_id": sid, "session_id": sid}
            bt = _builtin_tools()
            if bt is None:
                return {"ok": False, "error": "builtin_tools 不可用，窗口上下文未同步"}
            target = str(getattr(bt, "_team_window_id", "") or "")
            if not target:
                homepage = getattr(bt, "homepage", None)
                target = str(getattr(homepage, "_window_id", "") or "")
            if not target:
                return {"ok": False, "error": "无法定位调用窗口（window_id 缺失）"}
            if agent_name:
                # agent_name 空串 = 仅解析 window_id（不触碰现有上下文）
                try:
                    bt.set_team_context(target, agent_name)
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "error": f"set_team_context 失败: {e}"}
            session = getattr(backend, "get_current_session", lambda: None)()
            sid = getattr(session, "session_id", None)
            context = {"ok": True, "window_id": target}
            if isinstance(sid, str) and sid:
                context["session_id"] = sid
            return context

        def clear_caller_context():
            """有会话时由定向 leave 动作清理，不重置共享工具宿主。"""
            if _active_tool_session_id(host):
                return {"ok": True}
            bt = _builtin_tools()
            if bt is None:
                return {"ok": False, "error": "builtin_tools 不可用"}
            try:
                bt.set_team_context("", "")
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": f"set_team_context 失败: {e}"}
            return {"ok": True}

        return {
            "spawn_members": spawn_members,
            "ensure_leader_watch": ensure_leader_watch,
            "sync_caller_context": sync_caller_context,
            "clear_caller_context": clear_caller_context,
        }

    def _tool_read(host: Any):
        """工具注册表只读面（与 ui_core 的同名能力语义一致）。"""

        def api() -> dict:
            from app.tools.registry import ToolRegistry

            reg = ToolRegistry.get_instance()
            return {
                "names": reg.names,
                "version": reg.version,
                "list": reg.list,
                "schemas": reg.schemas,
                "get": reg.get,
                "has": reg.has,
                "groups": reg.group_map,
                "is_no_prune": reg.is_no_prune,
                "is_no_offload": reg.is_no_offload,
                "is_danger": reg.get_danger,
                "is_protected": reg.is_protected,
                "policy": _tool_policy_api(),
            }

        return api

    registry.register("state.kv", _kv, surface="tool", owner="core:tool")
    registry.register("plugin.log", _plugin_log, surface="tool", owner="core:tool")
    registry.register("model.metadata", _model_metadata, surface="tool", owner="core:tool")
    registry.register("model.schema", _model_schema, surface="tool", owner="core:tool")
    registry.register("model.config", _model_config, surface="tool", owner="core:tool")
    registry.register("model.config_for", _model_config_for, surface="tool", owner="core:tool")
    registry.register("model.complete", _model_complete, surface="tool", owner="core:tool")
    registry.register("agent.read", _agent_read, surface="tool", owner="core:tool")
    registry.register(
        "agent.read", _agent_prompt, surface="tool", owner="core:tool", legacy_key="get_agent_prompt"
    )
    registry.register("session.read", _session_read, surface="tool", owner="core:tool")
    registry.register("session.write", _session_write, surface="tool", owner="core:tool")
    registry.register("session.interrupt", _session_interrupt, surface="tool", owner="core:tool")
    registry.register("session.handoff", _session_handoff, surface="tool", owner="core:tool")
    registry.register("session.new", _session_new, surface="tool", owner="core:tool")
    registry.register("session.thread", _session_thread, surface="tool", owner="core:tool")
    registry.register("session.send", _session_send, surface="tool", owner="core:tool")
    registry.register("workdir.read", _workdir_read, surface="tool", owner="core:tool")
    registry.register("storage.data_dir", _storage_data_dir, surface="tool", owner="core:tool")
    registry.register("secret.read", _secret_read, surface="tool", owner="core:tool")
    registry.register("secret.write", _secret_write, surface="tool", owner="core:tool")
    registry.register("net.http", _net_http, surface="tool", owner="core:tool")
    registry.register("task.background", _task_background, surface="tool", owner="core:tool")
    registry.register("task.compute", _task_compute, surface="tool", owner="core:tool")
    registry.register("storage.db", _storage_db, surface="tool", owner="core:tool")
    registry.register("tool.execute", _tool_execute, surface="tool", owner="core:tool")
    registry.register("provider.list", model_meta.provider_list, surface="tool", owner="core:tool")
    registry.register("model.enumerate", model_meta.model_enumerate, surface="tool", owner="core:tool")
    registry.register("tool.read", _tool_read, surface="tool", owner="core:tool")
    registry.register("capability.manage", _manage_capabilities, surface="tool", owner="core:tool")
    registry.register("tool.register", _tool_register, surface="tool", owner="core:tool")
    registry.register("tool.unregister", _tool_unregister, surface="tool", owner="core:tool")
    registry.register("plugin.deps", _plugin_deps, surface="tool", owner="core:tool")
    registry.register("plugin.config.read", _plugin_config_read, surface="tool", owner="core:tool")
    registry.register("tool.inject", plugin_host.tool_inject, surface="tool", owner="core:tool")
    registry.register("team.read", _team_read, surface="tool", owner="core:tool")
    registry.register("team.send", _team_send, surface="tool", owner="core:tool")
    registry.register("team.manage", _team_manage, surface="tool", owner="core:tool")
    registry.register("team.spawn", _team_spawn, surface="tool", owner="core:tool")
    registry.register("action.queue", _action_queue, surface="tool", owner="core:tool")
    registry.register("lsp.query", _lsp, surface="tool", owner="core:tool")
    registry.register("mcp.call", _mcp, surface="tool", owner="core:tool")
    registry.register("subagent.run", _subagent, surface="tool", owner="core:tool")
    registry.register("process.policy", process_core.process_policy, surface="tool", owner="core:tool")
    registry.register("process.start", process_core.process_start, surface="tool", owner="core:tool")
    registry.register("ui.artifacts.show", _artifacts_show, surface="tool", owner="core:tool")
