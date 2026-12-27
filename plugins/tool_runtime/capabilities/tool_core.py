"""工具运行时在工具上下文中的能力。"""

from __future__ import annotations

from typing import Any

from . import process_core
from ._shared_policy import tool_policy_api as _tool_policy_api

from .injection import tool_inject


def _active_tool_session_id(host: Any) -> str:
    from ..execution.execution_context import get_active_tool_context

    context = get_active_tool_context()
    if context.get("tool_executor") is not host:
        return ""
    return str(context.get("session_id") or "")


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


def _manage_capabilities(host: Any, ctx: Any):
    if ctx.plugin != "capability-manager":
        return None
    from functools import partial

    from ..runtime.capability_management import manage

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
        from ..toolkit.mcp_tools import MCPClientManager

        return MCPClientManager.get_instance()
    except Exception:
        return None


def _subagent(host: Any):
    """子智能体窗口服务（按 ToolExecutor 所属窗口查插件注册的门面）。"""
    from ..dependencies import ui_window_services

    backend = getattr(host, "_backend", None)
    window_id = str(getattr(backend, "_window_id", "") or "")
    if not window_id:
        try:
            from ..dependencies import extensions_capabilities

            window_id = str(getattr(extensions_capabilities.active_main_widget(), "_window_id", "") or "")
        except Exception:  # noqa: BLE001
            window_id = ""
    return ui_window_services.get_window_services().get("subagent", window_id)


def _workdir_read(host: Any):
    """当前工作目录。

    直读 ``_workdir`` 而非 ``host.get_workdir()``：后者在未经
    ``set_workdir`` 显式设置时返回 None（启动路径不算用户选择），
    而工具侧要的是执行器当前实际工作目录，恒为字符串。
    """
    return lambda: getattr(host, "get_workdir", lambda: getattr(host, "_workdir", None))() or ""


def _tool_register(host: Any, ctx: Any):
    from .ui_core import _tool_register as _impl

    return _impl(host, ctx)


def _tool_unregister(host: Any, ctx: Any):
    from .ui_core import _tool_unregister as _impl

    return _impl(host, ctx)


def _tool_execute(host: Any):
    """工具执行入口（与 ui_core 同口径：backend.tool_executor）。

    工具侧 host 本身就是 ToolExecutor，返回自身即可：工具内再调工具
    时走同一条 _execute_registered_tool 路径（会再建一次池，递归深度
    由调用方控制）。
    """
    return host


def _team_read(host: Any):
    """团队只读面（与 ui_core 同名能力语义一致，声明见 capabilities.facets）。"""
    from .facets import build_facet

    return build_facet("team.read")


def _team_send(host: Any):
    """团队写面：派发任务邮件（声明见 capabilities.facets）。"""
    from .facets import build_facet

    return build_facet("team.send")


def _team_manage(host: Any):
    """团队管理面：建团/入退队/移除成员/群发（声明见 capabilities.facets）。"""
    from .facets import build_facet

    return build_facet("team.manage")


def _team_spawn(host: Any):
    """team.spawn：为团队拉起成员窗口（UI 副作用，入队语义）。

    先例同 _session_control：provider 属主程序侧，直接 import action_queue；
    只暴露语义化方法，不把通用 enqueue 交给插件（权限放大：可塞
    interrupt/new 等非团队动作）。window_id 从 backend → host 逐级取，
    全空拒绝入队（防多窗口串窗）。

    sync/clear_caller_context：窗口团队上下文回填/清空也收在这里——
    插件侧禁止直接碰 builtin_tools（test_impl_source_self_contained 护栏）。
    """
    from ..dependencies import action_queue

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
        from ..dependencies import action_queue

        if action_queue.submit_immediate(target, "team_spawn", payload):
            return {
                "submitted": True,
                "queued": len(entries),
                "pending_window": [entry.get("agent_name") if isinstance(entry, dict) else entry for entry in entries],
                "note": "窗口正在实时创建，请用 team_manage(action=list) 确认目标已登记后派单",
            }
        queue = action_queue.get_action_queue()
        ok = queue.enqueue(target, "team_spawn", payload)
        if not ok:
            return {"submitted": False, "error": "入队被拒（窗口正忙），请重试"}
        pending = [i["payload"].get("agents", []) for i in queue.peek(target) if i.get("action") == "team_spawn"]
        return {
            "submitted": True,
            "queued": len(entries),
            "pending_window": [a.get("agent_name") if isinstance(a, dict) else a for sub in pending for a in sub],
            "note": "成员窗口在本轮对话结束后拉起。请在下一轮用 team_manage(action=list) 确认目标已登记后派单",
        }

    def ensure_leader_watch(window_id: str = "", run_id: str = "", team_label: str = "", team_name: str = ""):
        """按发起会话登记 leader 身份，窗口 ID 只用于投递。"""
        target = _resolve_wid(window_id)
        sid = _caller_session_id()
        if not target or not sid or not run_id:
            return {"ok": False, "error": "缺少窗口、发起会话或团队 ID"}
        ok = action_queue.get_action_queue().enqueue(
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
        from ..toolkit.registry import ToolRegistry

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


def register(registry) -> None:
    registry.register("workdir.read", _workdir_read, surface="tool", owner="tool_runtime")
    registry.register("tool.execute", _tool_execute, surface="tool", owner="tool_runtime")
    registry.register("tool.read", _tool_read, surface="tool", owner="tool_runtime")
    registry.register("capability.manage", _manage_capabilities, surface="tool", owner="tool_runtime")
    registry.register("tool.register", _tool_register, surface="tool", owner="tool_runtime")
    registry.register("tool.unregister", _tool_unregister, surface="tool", owner="tool_runtime")
    registry.register("tool.inject", tool_inject, surface="tool", owner="tool_runtime")
    registry.register("team.read", _team_read, surface="tool", owner="tool_runtime")
    registry.register("team.send", _team_send, surface="tool", owner="tool_runtime")
    registry.register("team.manage", _team_manage, surface="tool", owner="tool_runtime")
    registry.register("team.spawn", _team_spawn, surface="tool", owner="tool_runtime")
    registry.register("lsp.query", _lsp, surface="tool", owner="tool_runtime")
    registry.register("mcp.call", _mcp, surface="tool", owner="tool_runtime")
    registry.register("subagent.run", _subagent, surface="tool", owner="tool_runtime")
    registry.register("process.policy", process_core.process_policy, surface="tool", owner="tool_runtime")
    registry.register("process.start", process_core.process_start, surface="tool", owner="tool_runtime")
