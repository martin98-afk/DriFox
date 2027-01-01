"""单次工具绑定。固定会话和提供者，调用前重新检查授权目标，始终回收上下文。"""

from threading import Lock
from typing import Any
from loguru import logger
from ..toolkit import ToolResult
from ..toolkit.registry import ToolRegistry
from .python_provider import bind_python
from .mcp_provider import call_mcp
from .execution_context import activate_tool_context, reset_tool_context

# 单参数值写入日志的上限（字符）：write/edit 的 content 可达数十 KB，
# 全量 repr 会让单条日志膨胀到 22KB（实测 all.log 最大一条），既占磁盘
# 也拖慢 loguru 入队（enqueue 的 put 会阻塞调用线程）。
_LOG_ARG_VALUE_LIMIT = 200


def _brief_args(args: Any, limit: int = _LOG_ARG_VALUE_LIMIT) -> str:
    """日志用参数摘要：保留键名，长值截断并标注省略长度。

    字符串走快速路径，先判长度再截，避免为一条 DEBUG 日志先构造完整 repr。
    """
    if not isinstance(args, dict):
        s = repr(args)
        return s if len(s) <= limit else f"{s[:limit]}…(+{len(s) - limit} chars)"
    parts = []
    for k, v in args.items():
        if isinstance(v, (list, tuple, dict)):
            # 大批量 edits 和嵌套调用包含完整文件，不能先构造整份 repr 再截断。
            parts.append(f"{k}=<{type(v).__name__} len={len(v)}>")
        elif isinstance(v, str) and len(v) > limit:
            parts.append(f"{k}={v[:limit]!r}…(+{len(v) - limit} chars)")
        else:
            s = repr(v)
            if len(s) > limit:
                s = f"{s[:limit]}…(+{len(s) - limit} chars)"
            parts.append(f"{k}={s}")
    return "{" + ", ".join(parts) + "}"


def bind(resources, tool_name, *, call_id=None, context=None):
    supplied_context = dict(context or {})
    events = supplied_context.get("_session_events")
    with resources._lock:
        session_id = str(
            supplied_context.get("session_id") or getattr(events, "sid", "") or resources._session_id or ""
        )
        call_id = call_id or resources._call_id
    read_batch = supplied_context.get("_explicit_read")
    expected = (
        read_batch.entry
        if read_batch
        else supplied_context.get("_expected_entry") or supplied_context.get("_provider_entry")
    )
    if expected is None and resources.is_valid():
        tool_name = resources._try_recover_mcp_prefix(tool_name) or tool_name
    entry = ToolRegistry.get_instance().get(tool_name)
    workdir = resources._resolve_session_workdir(session_id)

    consumed = Lock()

    def call(args):
        if not consumed.acquire(blocking=False):
            return ToolResult(False, error="工具绑定已使用，请重新绑定")
        if (cancelled := supplied_context.get("_cancelled")) and cancelled():
            return ToolResult(False, error="用户中止")
        if not resources.is_valid():
            return ToolResult(False, error="UI has been closed, tool execution unavailable")
        if workdir != resources._resolve_session_workdir(session_id):
            return ToolResult(False, error="工具工作目录已变更，请重新绑定")
        if entry is not ToolRegistry.get_instance().get(tool_name):
            return ToolResult(False, error="工具已更新，请重新绑定")
        project = ""
        if resources._backend is not None and session_id:
            get_project = getattr(resources._backend, "get_session_project", None)
            if callable(get_project):
                try:
                    project = str(get_project(session_id) or "")
                except Exception:
                    project = ""
        context_token = activate_tool_context(
            {
                "tool_resources": resources,
                "builtin_tools": resources._builtin_tools,
                "session_id": session_id,
                "workdir": workdir,
                "project": project,
                "agent_name": resources._current_agent_name(supplied_context, session_id),
                "events": events,
                "nested": supplied_context.get("_expected_entry") is not None,
                "call_id": call_id,
                "cancelled": supplied_context.get("_cancelled"),
            }
        )
        try:
            return _call_provider(resources, tool_name, args, call_id, supplied_context, session_id, expected, entry)
        finally:
            reset_tool_context(context_token)

    return call


def _call_provider(resources, tool_name, args, local_call_id, hook_context, local_session_id, expected, entry):
    if isinstance(expected, tuple):
        if not tool_name.startswith("mcp__") or expected[0] != tool_name:
            return ToolResult(False, error="MCP 调用目标不一致")
    elif expected is not None and (expected.name != tool_name or tool_name.startswith("mcp__")):
        return ToolResult(False, error="已审批的工具与调用目标不一致")
    logger.debug(f"[ToolBinding] Executing tool: {tool_name}, args: {_brief_args(args)}")

    # 🛡️ 自杀守卫（宿主统一闸门，永久开启，先于 hook 与参数校验）
    # 任何带 command 参数的工具都在这里过一遍，与工具来自哪个插件无关；
    # 新增命令工具无需做任何适配。判定逻辑见 plugins/tool_backend/toolkit/self_guard.py。
    from ..toolkit.self_guard import guard_tool_call

    _self_kill_reason = guard_tool_call(tool_name, args)
    if _self_kill_reason:
        logger.warning(f"[ToolBinding] Self-kill guard blocked tool={tool_name} command={args.get('command')!r}")
        return ToolResult(False, error=_self_kill_reason)
    # 必填字段需区分缺失与合法的 false、0 和清空列表。保留对空字符串的原有保护。
    missing = [key for key in resources.required_for_call(tool_name, args) if not args.get(key)]
    if missing:
        props = entry.schema["function"]["parameters"].get("properties", {}) if entry else {}

        def valid_empty(key: str) -> bool:
            value = args.get(key)
            spec = props.get(key) if isinstance(props, dict) else None
            if value is None or not isinstance(spec, dict):
                return False
            # 仅显式允许零长度时承认空串。缺省字符串仍要求有内容。
            variants = spec.get("anyOf")
            fields = variants if isinstance(variants, list) else [spec]
            if not any(
                isinstance(field, dict) and (
                    field.get("type") in ("array", "boolean", "integer", "number") and value != ""
                    or field.get("type") == "string" and value == "" and field.get("minLength") == 0
                )
                for field in fields
            ):
                return False
            # 只在确有空值时检查该字段，遵守 minItems、minimum 和 enum 等约束。
            from jsonschema import Draft7Validator
            from referencing import Registry

            try:
                return Draft7Validator(spec, registry=Registry()).is_valid(value)
            except Exception:
                # 第三方 schema 无效或引用不可解析时，沿用必填参数缺失提示。
                return False

        missing = [key for key in missing if not valid_empty(key)]
    if missing:
        from ..toolkit.usage_hint import build_usage_hint

        message = f"Missing required arguments: {missing}"
        hint = build_usage_hint(tool_name, missing)
        return ToolResult(False, error=f"{message}\n\n{hint}" if hint else message)

    # 运行时许可只能收窄宿主授权，钩子修改参数后禁止沿用旧许可。
    validate_target = (hook_context or {}).get("_runtime_target")
    if validate_target is not None and not validate_target(tool_name, args):
        return ToolResult(False, error="已审批的工具、参数或工作目录已变化，请重新请求授权。")

    # MCP 工具调用：工具名以 "mcp__" 开头
    if tool_name.startswith("mcp__") and resources._builtin_tools:
        return call_mcp(resources, tool_name, args, expected)
    _reg = entry
    if _reg is not ToolRegistry.get_instance().get(tool_name) or (expected is not None and _reg is not expected):
        return ToolResult(False, error="审批期间工具已变更，请重新调用")
    executor = None
    if _reg is not None and _reg.impl is not None:
        if _reg.team_only and not resources._check_team_member(local_session_id):
            return ToolResult(False, error="当前会话未加入团队，无法使用团队专用工具。")
        executor = bind_python(resources, _reg, args, local_session_id, hook_context, local_call_id)

    if executor:
        try:
            result = resources._run_with_history(_reg, args, executor, local_session_id, local_call_id)
            # ========== 工具执行后的有效性检查（防御性）==========
            # 对于耗时操作（bash、subagent_batch），执行期间 UI 可能被关闭
            if not resources.is_valid():
                logger.warning(f"[ToolBinding] ToolBinding became invalid after tool execution: {tool_name}")
                # 结果可能已被 UI 关闭中断，标记为不完整
                if result and result.success:
                    result.success = False
                    result.content = (result.content or "") + "\n[警告: UI 在执行过程中已关闭]"
            # 自动 LSP 诊断：文件编辑成功后，若开启则自动诊断
            if result and result.success and resources._is_write_group(tool_name):
                result = resources._try_auto_lsp_diagnose(tool_name, args, result)

            return result
        except Exception as e:
            return ToolResult(False, error=f"Execution error: {e}")
    return ToolResult(False, error=f"Unknown tool: {tool_name}")
