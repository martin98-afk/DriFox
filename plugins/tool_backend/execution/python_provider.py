"""Python 工具提供者。向注册函数注入按插件授权的能力与调用上下文。"""

import inspect
import threading
import time
from typing import Callable, Dict, Optional
from loguru import logger
from ..toolkit import ToolResult
from ..dependencies import base_settings

# 插件工具在主线程执行超过此毫秒数即告警（见 bind_python 的 _run）
_MAIN_THREAD_TOOL_WARN_MS = 50.0


def _accepts_tool_context(impl: Callable) -> bool:
    """普通插件函数只检查形参，装饰器、自定义签名和可调用对象沿用反射。"""
    if inspect.isfunction(impl) and not (
        hasattr(impl, "__wrapped__") or hasattr(impl, "__signature__") or getattr(impl, "__text_signature__", None)
    ):
        code = impl.__code__
        count = code.co_argcount + code.co_kwonlyargcount
        if code.co_flags & inspect.CO_VARARGS:
            count += 1
        if code.co_flags & inspect.CO_VARKEYWORDS:
            count += 1
        return "tool_ctx" in code.co_varnames[:count]
    try:
        return "tool_ctx" in inspect.signature(impl).parameters
    except TypeError, ValueError:
        return True


# ============================================================
# A3：工具面 capability 声明制 + 高权限服务审计
# ============================================================


# 旧 services 键的工具面投影键表：进程首次调用时按「tool ∈ spec.surfaces」
# 过滤 LEGACY_MAP 后冻结为 tuple（顺序即 LEGACY_MAP 顺序）。只缓存 (old, cap)
# 键对、不缓存任何能力值：pool.legacy(_old, _cap) 与 "cap in pool" 仍每次调用
# （host 相关值随窗口变化，不可缓存）。惰性构建以避开模块加载期对 catalog 的
# 顶层 import 耦合。
_TOOL_LEGACY_PROJECTION = None


def _tool_legacy_projection():
    """返回工具面投影键表 (old, cap) 元组；首次调用冻结，之后复用。"""
    global _TOOL_LEGACY_PROJECTION
    if _TOOL_LEGACY_PROJECTION is None:
        from drifox_zero.capabilities.catalog import CATALOG as _CAP_CATALOG
        from drifox_zero.capabilities.catalog import LEGACY_MAP as _CAP_LEGACY

        _TOOL_LEGACY_PROJECTION = tuple(
            (_old, _cap)
            for _old, _cap in _CAP_LEGACY.items()
            if _CAP_CATALOG.get(_cap) is not None and "tool" in _CAP_CATALOG[_cap].surfaces
        )
    return _TOOL_LEGACY_PROJECTION


def _entry_pool(registry, entry, host, plugin):
    binding = getattr(entry, "_entry_binding", None)
    if binding is None:
        return registry.build_pool(surface="tool", host=host, plugin=plugin)
    return registry.entry_pool(binding.scope, plugin, host, binding.limit)


def _plugin_label_from_source(source: str) -> str:
    """从注册 source（plugin:<名>）提取插件名，非插件源返回原值。"""
    try:
        if source and source.startswith("plugin:"):
            return source.split(":", 1)[1] or "unknown"
    except Exception:
        pass
    return source or "builtin"


class _AuditedService:
    """高权限服务审计代理：属性/调用透传，首次触达记一行 [ServiceAudit]。

    只包访问层不复制行为；服务对象为 None 时不包装（直接注入 None）。
    """

    def __init__(self, plugin_name: str, service_name: str, inner):
        object.__setattr__(self, "_plugin", plugin_name)
        object.__setattr__(self, "_service", service_name)
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_logged", False)

    def _audit_once(self):
        if not object.__getattribute__(self, "_logged"):
            object.__setattr__(self, "_logged", True)
            logger.warning(
                f"[ServiceAudit] plugin={object.__getattribute__(self, '_plugin')} "
                f"service={object.__getattribute__(self, '_service')}"
            )

    def __getattr__(self, item):
        self._audit_once()
        return getattr(object.__getattribute__(self, "_inner"), item)

    def __call__(self, *args, **kwargs):
        self._audit_once()
        return object.__getattribute__(self, "_inner")(*args, **kwargs)


def bind_python(
    resources, reg, args: dict, session_id: str, hook_context: Optional[Dict] = None, call_id: Optional[str] = None
) -> Callable:
    """构造注册工具（插件）的执行闭包。

    工具插件 impl 签名：
    - 新风格：impl(tool_ctx, **kwargs) — tool_ctx 提供运行环境与平台能力接口
    - 旧风格：impl(**kwargs) — 兼容 dsh_learning 分支纯函数约定

    tool_ctx 设计（插件自包含的关键）：
    - workdir: 当前工作目录
    - session_id / call_id: 会话上下文
    - env: 环境配置（app_data_dir / desktop_automation_enabled）
    - services: 平台能力接口（todo/terminal/subagent/team/lsp/
      mcp/ask_user/skills/diagnostics）— 主程序基础设施按能力注入，
      不暴露 BuiltinTools 内部结构
    """
    impl = reg.impl
    bt = resources._builtin_tools

    # 能力池：插件能力面的唯一真相（旧 services 键由池投影，见 catalog.LEGACY_MAP）
    plugin_name = _plugin_label_from_source(reg.source)
    try:
        from drifox_zero.capabilities.bootstrap import ensure_registered
        from drifox_zero.capabilities.registry import CapabilityRegistry

        ensure_registered("tool")
        pool = _entry_pool(CapabilityRegistry.get_instance(), reg, resources, plugin_name)
    except Exception as e:
        if getattr(reg, "_entry_binding", None) is not None:
            raise
        logger.warning(f"[PythonTool] 能力池构建失败，退回空池: {e}")
        from drifox_zero.capabilities.pool import CapabilityPool

        pool = CapabilityPool.empty(plugin_name, "tool", resources)

    env = {"desktop_automation_enabled": True}
    try:
        settings = base_settings()
        env["desktop_automation_enabled"] = bool(
            getattr(settings, "llm_desktop_automation_enabled", None) and settings.llm_desktop_automation_enabled.value
        )
    except Exception:
        pass
    try:
        from ..dependencies import base_paths

        env["app_data_dir"] = base_paths.get_app_data_dir()
    except Exception:
        pass

    # 旧 services 键由能力池投影：只有一份实现（providers/tool_core.py）。
    # 键表进程级冻结（_tool_legacy_projection），只消除重复的静态过滤；
    # pool.legacy / "cap in pool" 仍每次调用，host 相关值不缓存。
    # 显式声明所需旧键的工具只投影这些键，避免纯脚本和读文件也初始化 MCP、子代理。
    # 未声明的插件仍保留全部兼容键。这里仅收窄投影，授权仍由能力池判定。
    requested = (getattr(reg, "metadata", None) or {}).get("legacy_services")
    services = {}
    for _old, _cap in _tool_legacy_projection():
        if (requested is None or _old in requested) and _cap in pool:
            # 用 pool.legacy 而非 pool[_cap]：一个能力可对应多个语义不同的
            # 旧键（如 agent.read → get_agent_manager / get_agent_prompt），
            # 直接取主实现会让两个键拿到同一个值。
            services[_old] = pool.legacy(_old, _cap)

    # 高权限旧键保持 [ServiceAudit] 语义（历史测试与日志口径不变）
    for _svc_key in ("lsp", "mcp"):
        if services.get(_svc_key) is not None:
            services[_svc_key] = _AuditedService(plugin_name, _svc_key, services[_svc_key])

    # subagent 历史上走 ctx["sub_agent_manager"] 而非 services 键，单独取
    needs_subagent = requested is None or "sub_agent_manager" in requested
    sub_agent = pool["subagent.run"] if needs_subagent and "subagent.run" in pool else None
    if sub_agent is not None:
        sub_agent = _AuditedService(plugin_name, "subagent", sub_agent)

    # 团队身份（会话化）：成员身份 = session_id。优先按执行会话查 TeamManager；
    # 只有无会话调用才允许使用旧窗口级 builtin_tools 上下文。
    team_member_id = ""
    team_agent_name = ""
    try:
        from ..team.team_manager import TeamManager

        tm = TeamManager.get_instance()
        sid_key = str(session_id or "")
        if sid_key and tm.is_team_member(sid_key):
            team_member_id = sid_key
            team_agent_name = tm.get_member_agent_name(sid_key) or ""
    except Exception:
        pass
    if not session_id and bt is not None:
        member_id = getattr(bt, "_team_window_id", "") or ""
        if member_id:
            try:
                from ..team.team_manager import TeamManager

                if TeamManager.get_instance().is_team_member(member_id):
                    team_member_id = member_id
                    team_agent_name = getattr(bt, "_team_agent_name", "") or ""
            except Exception:
                pass

    bound = resources._bound_context(session_id)
    ctx = {
        "workdir": bound.get("workdir") or resources._resolve_session_workdir(session_id),
        "session_id": session_id,
        "call_id": call_id or resources._call_id,
        "sub_agent_manager": sub_agent,
        "window_id": getattr(resources._backend, "_window_id", "") or team_member_id,
        "team_window_id": team_member_id,
        "team_agent_name": team_agent_name,
        # #4（team_create 回填通道）：工具 impl 经此引用调
        # set_team_context 回填窗口团队上下文（快照 key 依赖）。
        # 拿不到实例时为 None，impl 判空跳过回填并提示，不抛异常。
        "builtin_tools": bt,
        "env": env,
        "services": services,
        "capabilities": pool,
        # schema 层已按角色裁过；tool_search 的搜索/名录/精确三条路径
        # 用同一集合过滤，避免「搜到但调不动」的误导。
        "denied_tools": resources._denied_tools_for_call(hook_context, session_id),
    }

    if (hook_context or {}).get("is_subagent_call"):
        ctx["is_subagent_call"] = True
    is_search = plugin_name == "assistant_hub" and getattr(reg, "name", "") == "tool_search"
    if is_search or (plugin_name == "system-interact" and getattr(reg, "name", "") == "mcp_manage"):
        from ..toolkit.tool_loading import can_discover

        child = bool((hook_context or {}).get("is_subagent_call"))
        denied = ctx["denied_tools"]
        ctx["allow_deferred"] = lambda name: can_discover(name, session_id, denied, child=child)

    # 仅按需查询工作区，按发起会话定位项目，不读取前台窗口的当前项目。
    if getattr(reg, "metadata", {}).get("project_workspaces") and session_id and resources._backend:
        project = bound["project"] if "project" in bound else resources._backend.get_session_project(session_id)
        ctx["project"] = project
        memory = resources._backend.memory_manager
        if project and memory and not getattr(resources._backend.get_current_session(session_id), "is_temp", False):
            ctx["additional_workspaces"] = memory.additional_workspaces(project, ctx["workdir"])

    cancelled = (hook_context or {}).get("_cancelled")
    if (bridge := (hook_context or {}).get("_nested_dispatch")) and reg.metadata.get("nested_tools"):
        ctx["dispatch_readonly"] = bridge.dispatch
        ctx["is_cancelled"] = bridge.cancelled
        if bridge.dynamic:
            ctx["dispatch_tool"] = bridge.dispatch
            ctx["describe_tools"] = bridge.describe
    elif (hook_context or {}).get("_expected_entry") is reg:
        ctx["structured_result"] = True
        ctx["deadline"] = (hook_context or {}).get("_nested_deadline")
        ctx["is_cancelled"] = cancelled

    events = (hook_context or {}).get("_session_events")
    if events and events.sid == session_id and (slot := events.state.get(plugin_name)):
        ctx["turn_local"] = slot[1]
    if getattr(reg, "metadata", {}).get("cancellable"):
        from ..toolkit.registry import ToolRegistry

        # 另一会话可能仍持有旧入口，不能等整份旧能力池销毁才结束本次等待。
        # get 按当前回合读取，固定旧版本的会话和未改动的入口不受新版本影响。
        cancel_request = ctx.get("is_cancelled") or cancelled

        def should_cancel():
            return (
                (callable(cancel_request) and cancel_request())
                or not resources.is_valid()
                or ToolRegistry.get_instance().get(reg.name) is not reg
            )

        ctx["is_cancelled"] = should_cancel
        if events and events.sid and events.sid != session_id:
            return lambda: ToolResult(False, error="工具调用会话上下文不一致，操作已取消")

    if (hook_context or {}).get("is_subagent_call") and reg.name == "send_parent":
        ctx["parent_messenger"] = hook_context.get("parent_messenger")

    has_ctx = _accepts_tool_context(impl)

    evidence = getattr(events, "evidence", None) if events and events.sid == session_id else None

    if (hook_context or {}).get("_provider_entry") is reg:
        ctx.update(hook_context["_provider_context"])

    def _run():
        # 能力加载和等待文件锁期间也可能收到中止，调用插件前再确认一次。
        if resources._closed or (cancelled and cancelled()):
            return ToolResult(False, error="用户中止")
        if evidence and evidence.blocked(reg.source, reg.name, args, call_id):
            return ToolResult(False, error="该请求已执行但结果未确认，已跳过重复操作。请按已有结果答复。")
        if batch := (hook_context or {}).get("_explicit_read"):
            if not batch.matches(reg, ctx, call_id, args):
                return ToolResult(False, error="读取目标或权限已变更，请重新确认。")
            if args.get("mode") == "symbols":
                ctx["explicit_symbol_limit"] = batch.symbol_limit
        # 主线程守卫：工具 impl 的正常执行面是 worker 线程 / 工具线程池，
        # 落到主线程就是 UI 冻结源（hook、能力池构建也在 _run 外，这里只量
        # impl 本身）。只告警不改行为——存量调用点（如插件自动化工具）会
        # 立刻炸，需要逐个改造而不是拦死。
        _t0 = time.monotonic()
        try:
            if has_ctx:
                if (
                    plugin_name == "system-core"
                    and (reg.metadata or {}).get("versioned_write")
                    and session_id
                    and ctx["call_id"]
                ):
                    if "file.history" not in pool:
                        return ToolResult(False, error="文件版本库能力不可用，已停止编辑")
                    ctx["edit_history"] = pool["file.history"]
                if plugin_name == "system-core" and evidence:
                    if reg.name in ("edit", "write", "multi_edit"):
                        ctx["verify_write"] = True
                    elif reg.name == "bash":
                        from ..runtime.capability_acceptance import is_test_command

                        if is_test_command(str(args.get("command") or "")):
                            ctx["verify_tests"] = True
            if "delivery_guard" in (getattr(reg, "metadata", None) or {}):
                from ..runtime.delivery_guard import dispatch

                result = dispatch(reg, args, ctx, lambda: impl(tool_ctx=ctx, **args) if has_ctx else impl(**args))
            else:
                result = impl(tool_ctx=ctx, **args) if has_ctx else impl(**args)
        finally:
            if threading.current_thread() is threading.main_thread():
                _ms = (time.monotonic() - _t0) * 1000
                if _ms > _MAIN_THREAD_TOOL_WARN_MS:
                    logger.warning(
                        f"[ToolOnMainThread] tool={reg.name} 在主线程执行 {_ms:.0f}ms"
                        "（应走 worker/工具线程池，长时间持有会冻结界面）"
                    )
        if not isinstance(result, ToolResult):
            result = ToolResult(True, content=str(result))
        if evidence:
            evidence.capture(call_id, reg, args, result, ctx.get("workdir") or "")
        return result

    return _run
