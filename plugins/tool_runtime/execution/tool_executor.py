# -*- coding: utf-8 -*-
"""
工具执行器模块 - 统一处理各种工具调用
"""

import json as _json
import inspect
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import orjson
from loguru import logger

from ..dependencies import hook_events
from ..dependencies import engine_messages
from ..toolkit.tool_name_mapper import ToolNameMapper

# 插件工具在主线程执行超过此毫秒数即告警（见 _execute_registered_tool 的 _run）
_MAIN_THREAD_TOOL_WARN_MS = 50.0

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
    except (TypeError, ValueError):
        return True


def _has_tool_hooks(manager, event: str) -> bool:
    """按事件实时判断。旧宿主未提供查询方法时仍完整执行钩子。"""
    if not manager:
        return False
    check = getattr(manager, "has_event_rules", None)
    return not callable(check) or check(event) is not False


def _hook_tool_input(args: dict, *, pre: bool) -> dict:
    """为 Hook 单独补全字段别名，保留实际执行和记录使用的原参数。"""
    normalized = dict(args)
    aliases = [("newString", "new_string"), ("oldString", "old_string"), ("path", "file_path"), ("file", "file_path")]
    if pre:
        aliases.append(("content", "tool_input_content"))
    for source, target in aliases:
        if source in normalized:
            normalized.setdefault(target, normalized[source])
        elif target in normalized:
            normalized[source] = normalized[target]
    for key in ("edits", "corrections"):
        items = args.get(key)
        if not isinstance(items, list):
            continue
        copied = [dict(item) if isinstance(item, dict) else item for item in items]
        for item in copied:
            if isinstance(item, dict):
                if "newString" in item:
                    item.setdefault("new_string", item["newString"])
                if "oldString" in item:
                    item.setdefault("old_string", item["oldString"])
        normalized[key] = copied
    return normalized


from ..toolkit import BuiltinTools, ToolResult
from ..dependencies import base_resources
from ..dependencies import base_settings
from ..dependencies import file_operation_recorder


# ============================================================
# A3：工具面 capability 声明制 + 高权限服务审计
# ============================================================


# 旧 services 键的工具面投影键表：进程首次调用时按「tool ∈ spec.surfaces」
# 过滤 LEGACY_MAP 后冻结为 tuple（顺序即 LEGACY_MAP 顺序）。只缓存 (old, cap)
# 键对、不缓存任何能力值：pool.legacy(_old, _cap) 与 "cap in pool" 仍每次调用
#（host 相关值随窗口变化，不可缓存）。惰性构建以避开模块加载期对 catalog 的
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
            if _CAP_CATALOG.get(_cap) is not None
            and "tool" in _CAP_CATALOG[_cap].surfaces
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


class ToolExecutor:
    """工具执行器 - 统一调度各种工具"""

    # 文件写入分组（registry 驱动）：自动 LSP 诊断与备份跟踪的判定依据
    _WRITE_GROUP = "文件写入"

    @staticmethod
    def _is_write_group(tool_name: str) -> bool:
        """工具是否属于文件写入分组（registry 驱动，不写死工具名）"""
        try:
            from ..toolkit.registry import ToolRegistry

            reg = ToolRegistry.get_instance().get(tool_name)
            if reg is not None:
                return reg.group == ToolExecutor._WRITE_GROUP
        except Exception:
            pass
        # registry 不可用/工具未注册：不视为文件写入。
        # 调用点均在工具执行路径（registry 注册必然已完成），兜底不可达。
        return False

    # 注意：BuiltinTools 不再跨窗口共享，每个窗口拥有独立实例
    # 确保工作目录（workdir）完全隔离，多窗口互不影响
    # MCPClientManager 本身已是全局单例，连接仍跨窗口共享

    def __init__(self, homepage=None, workdir: str = None, backend=None):
        self._homepage = homepage
        self._backend = backend  # ChatBackend 引用，用于访问 HookManager
        self._builtin_tools: Optional[BuiltinTools] = None
        # 通用窗口级状态容器（每窗口独立；插件经 services["window_state"] 存取，
        # 任何工具声明即用，无需为主程序加特制代码）
        self._window_state: Dict[str, Any] = {}
        self._window_state_lock = threading.Lock()
        # P002: 初始就用默认路径兜底，避免 self._workdir 与 _builtin_tools.workdir 不一致
        self._workdir = workdir or self._default_workdir()
        # 【修复】区分"用户显式设置"与"初始化默认兜底"：
        # 构造传入的 workdir 是给 BuiltinTools 的默认路径（源码根/exe 目录=软件启动路径），
        # 不代表用户选择了项目工作目录。只有 set_workdir() 显式调用后才算用户设置。
        # 否则 get_workdir() 在 _sync_working_directory 同步前会返回启动路径，
        # 被 PreUserMessage hook（format_memory_context）误注入为"项目根目录"。
        self._workdir_user_set = False
        self._session_id: Optional[str] = None
        self._call_id: Optional[str] = None

        # 文件操作记录器
        self._file_recorder: Optional[file_operation_recorder.FileOperationRecorder] = None

        # 线程安全锁：保护文件记录等非线程安全操作
        self._lock = threading.Lock()

        self._initialize_builtin_tools()
        from .workspace import attach

        self._detach_workspace = attach(getattr(backend, "_window_id", ""), self)

    def _initialize_builtin_tools(self):
        """初始化内置工具（每个窗口独立实例，不复用）"""
        # 使用已设置的 _workdir（用户可能已通过 set_workdir 或构造函数设置）
        # 仅当 _workdir 为 None 时才回退到默认路径
        workdir = self._workdir or self._default_workdir()

        logger.info(f"[ToolExecutor] Initialized with workdir: {workdir}")
        self._builtin_tools = BuiltinTools(self._homepage, workdir)
        self._builtin_tools._tool_executor = self

    @property
    def builtin_tools(self) -> Optional[BuiltinTools]:
        return self._builtin_tools

    def is_valid(self) -> bool:
        """检查 ToolExecutor 是否仍然有效（UI 未关闭）"""
        if self._builtin_tools is None:
            return False
        return True

    # ========== 通用窗口级状态（services["window_state"] 注入） ==========

    def window_state_get(self, key: str, default=None):
        """读取窗口级状态（键值容器，线程安全）"""
        with self._window_state_lock:
            return self._window_state.get(key, default)

    def window_state_set(self, key: str, value) -> None:
        """写入窗口级状态"""
        with self._window_state_lock:
            self._window_state[key] = value

    def window_state_delete(self, key: str):
        """删除窗口级状态"""
        with self._window_state_lock:
            return self._window_state.pop(key, None)

    def cleanup(self):
        """
        清理窗口独有状态。

        清理当前窗口的 BuiltinTools（释放 MCP 引用计数），
        其他窗口不受影响。
        """
        # 子任务与本执行环境共用工具，在释放工作目录和会话资源前先取消。
        for close in tuple(self.__dict__.pop("_child_cleanup", ())):
            try:
                close()
            except Exception:
                logger.exception("[ToolExecutor] 关闭子任务失败")
        # 清理文件操作记录器
        self._file_recorder = None

        # 清理会话上下文
        self._session_id = None
        self._call_id = None

        # 清理当前窗口的 BuiltinTools
        if self._builtin_tools:
            try:
                self._builtin_tools.cleanup()
            except Exception as e:
                logger.warning(f"[ToolExecutor] cleanup builtin_tools: {e}")
            self._builtin_tools = None

        if detach := getattr(self, "_detach_workspace", None):
            detach()
            self._detach_workspace = None

        # 释放 backend 引用（打破循环引用链）
        self._backend = None
        self._homepage = None

    def _init_file_recorder(self):
        """初始化文件操作记录器"""
        if self._file_recorder is None:
            self._file_recorder = file_operation_recorder.FileOperationRecorder()

    def set_session_context(self, session_id: str, call_id: str = None):
        """
        设置会话上下文（用于文件操作记录）

        Args:
            session_id: 会话 ID
            call_id: 当前调用 ID（可选）
        """
        self._session_id = session_id
        self._call_id = call_id
        self._init_file_recorder()

    def set_call_id(self, call_id: str):
        """设置当前调用 ID"""
        self._call_id = call_id

    @property
    def file_recorder(self) -> Optional[file_operation_recorder.FileOperationRecorder]:
        """获取文件操作记录器"""
        return self._file_recorder

    def _check_team_member(self, session_id: str = "") -> bool:
        """有执行会话时只查询该会话的团队身份。"""
        from ..team.team_manager import check_team_member

        return check_team_member(session_id or self._backend)

    def versioned_edit(self, path, before, after):
        """file.history 仅对当前写工具调用开放。会话、调用和工具身份由宿主提供。"""
        from .execution_context import get_active_tool_context

        context = get_active_tool_context()
        scope = context.get("edit_scope")
        if context.get("tool_executor") is not self or not scope:
            raise PermissionError("当前工具没有编辑事务")
        return self._file_recorder.edit_transaction(*scope, path, before, after)

    def _record_file_operation_before(self, tool_name, target, session_id, call_id):
        backup = self._file_recorder.record_operation(session_id, call_id, tool_name, str(target))
        if not backup:
            raise OSError("写入前备份失败，已停止编辑")
        return Path(backup)

    def _run_with_history(self, reg, args, executor, sid, cid):
        if not sid or not cid or reg.group != self._WRITE_GROUP:
            return executor()
        self._init_file_recorder()
        if (reg.metadata or {}).get("versioned_write") and _plugin_label_from_source(reg.source) == "system-core":
            from .execution_context import get_active_tool_context

            context = get_active_tool_context()
            context["edit_scope"] = (sid, cid, reg.name)
            try:
                return executor()
            finally:
                context.pop("edit_scope", None)

        # 旧写工具不提供提交字节，按目标串行捕获前后内容，锁不跨诊断、Hook。
        path = args.get("path") or args.get("filePath")
        if not path:
            return executor()
        if str(path).startswith("file:"):
            path = Path.from_uri(str(path))
        target = (Path(self._resolve_session_workdir(sid) or ".") / Path(os.path.expandvars(path)).expanduser()).resolve()
        with file_operation_recorder.file_lock(target):
            recorder = self._file_recorder
            backup = self._record_file_operation_before(reg.name, target, sid, cid)
            result = None
            try:
                result = executor()
                return result
            finally:
                recorder.finish_operation(sid, cid, target, backup, bool(result and result.success))

    # ========== PostToolUse hook 统一触发 ==========

    # Auto-compact 防重复触发冷却（秒）
    _AUTO_COMPACT_COOLDOWN = 30.0

    def _get_context_usage_info(self, session_id: str = "") -> tuple:
        """获取当前会话的 token 使用量和上下文限制

        与上下文圆环同源（backend.get_context_usage_snapshot）：API 精确
        prompt_tokens 优先 + 工具结果截断投影 + tools schema + 预算分母，
        保证 auto-compact hook 的触发占比与圆环显示一致。
        修复：旧口径 count_messages_tokens(session.messages) 对超长工具结果
        不截断、不含 tools/system，重度工具会话下估算可达实际 2~3 倍，
        导致圆环显示 50% 时 hook 已判 80%+ 提前触发。

        Returns:
            (token_count, token_limit):
                token_count: 当前对话已占用的 token 数（与圆环同口径）
                token_limit: 上下文预算（圆环同款 get_budget 口径）
                任一为 0 表示无法获取。
        """
        if not (self._backend and self._backend.session_manager):
            return 0, 0

        session = self._backend.get_current_session(session_id or None)
        if not session or not getattr(session, "messages", None):
            return 0, 0

        from ..dependencies import engine_usage

        llm_config = None
        getter_factory = getattr(self._backend, "_session_model_config_getter", None)
        if session_id and callable(getter_factory):
            try:
                getter = getter_factory(session_id)
                llm_config = getter() if callable(getter) else None
            except Exception:
                llm_config = None
        return engine_usage.snapshot_usage_for_hooks(self._backend, session=session, llm_config=llm_config)

    def _trigger_pre_tool_use(self, tool_name, args, local_session_id, trigger_hooks, hook_context, hook_messages, expected):
        # Trigger PreToolUse hook（同步执行，支持跳过和输出回填）
        # trigger_hooks=False 时整体跳过（引擎 HookPolicy.NONE）。
        # 仅有 PostToolUse 时，由它自行提取最近用户消息。
        current_message_text = None
        if trigger_hooks and self._backend and _has_tool_hooks(self._backend.hook_manager, "PreToolUse"):
            _normalized_input = _hook_tool_input(args, pre=True)

            # 调用方 hook context 覆盖（如 subagent 传入 current_role="subagent"）
            _hook_ctx = hook_context or {}

            context = {
                "project_root": self._resolve_session_workdir(local_session_id) or os.getcwd(),
                # Claude Code 风格工具名（PascalCase），使第三方插件能通过
                # 'Edit|Write|MultiEdit' 等大小写敏感匹配识别工具
                "tool_name": ToolNameMapper.to_claude_style(tool_name),
                # 保留 DriFoxx 原生小写名（向后兼容）
                "tool_name_native": tool_name,
                # Claude Code 兼容字段（字段名已标准化）
                "tool_input": _normalized_input,
                "session_id": local_session_id,
                # 默认角色：主智能体。调用方可通过 hook_context 覆盖
                "current_role": _hook_ctx.get("current_role", "primary"),
                "is_subagent_call": _hook_ctx.get("is_subagent_call", False),
                "is_team_member": (
                    _hook_ctx["is_team_member"]
                    if "is_team_member" in _hook_ctx
                    else self._check_team_member(local_session_id)
                ),
            }
            file_path = args.get("path") or args.get("file")
            if file_path:
                context["file"] = file_path
            # 将工具参数注入 context，供 hook 脚本通过 stdin JSON 读取
            # webfetch 需要 url，websearch 需要 query，bash 需要 command
            if "url" in args:
                context["url"] = args["url"]
            if "query" in args:
                context["query"] = args["query"]
            if "command" in args:
                context["command"] = args["command"]
            if "format" in args:
                context["format"] = args["format"]
            # 完整的 args（DriFoxx 自有格式，向后兼容）
            context["args"] = args
            current_message_text = ""
            if self._backend.session_manager:
                session = self._backend.get_current_session(local_session_id or None)
                if session and hasattr(session, "messages"):
                    for msg in reversed(session.messages):
                        if msg.get("role") == "user":
                            current_message_text = engine_messages.content_to_text(msg.get("content", ""))
                            break

            # 同步执行 PreToolUse hooks
            results = self._backend.hook_manager.trigger_event(
                "PreToolUse",
                context=context,
                current_message=current_message_text,
                trigger_async=False,  # 关键：同步执行，才能检测 BLOCK 决策
                skip_finished_callback=hook_messages is not None,
            )

            # 检查是否有 hook 要求跳过工具执行（exit 2 或 JSON {"decision":"block"}）
            for result in results:
                if result.decision == hook_events.HookDecision.BLOCK:
                    # Hook 要求跳过工具执行，将 hook 输出作为工具结果回填
                    logger.info(
                        f"[ToolExecutor] PreToolUse hook BLOCK: {tool_name}, output={result.output[:100] if result.output else 'empty'}"
                    )

                    # 🔧 Claude Code 语义对齐：BLOCK 时 hook 输出只通过 result.content 传递，
                    # 不同时走队列。避免 _inject_pending_pretool_messages() 和
                    # _build_response_message_sequence(tool_results) 双重注入。
                    # 清空队列中本应属于此 BLOCK hook 的输出（如果 add_output_to_context=True）。
                    _q = getattr(self._backend, "_pre_tool_message_queue", None)
                    if hook_messages is None and _q is not None:
                        import queue as _queue

                        while True:
                            try:
                                _q.get_nowait()
                                _q.task_done()
                            except _queue.Empty:
                                break

                    if expected is not None:
                        return current_message_text, ToolResult(False, error=result.output or "调用被 PreToolUse 阻止")
                    # 返回 hook 输出作为工具结果（单来源：result.content）
                    return current_message_text, ToolResult(
                        True,
                        content=result.output
                        or f"Tool '{tool_name}' was blocked by PreToolUse hook (exit code 2 / decision:block).",
                    )

            if hook_messages is not None:
                from ..dependencies import session_hooks

                for r in results:
                    if r.success and r.add_to_context and r.output and r.output.strip():
                        hook_messages.append({
                            "role": "user", "_hook_event": "PreToolUse",
                            "content": session_hooks.format_hook_output("PreToolUse", r.output, r.status_message),
                        })

        return current_message_text, None

    @staticmethod
    def guard_native_tool(name, args):
        from ..toolkit.self_guard import guard_tool_call

        if reason := guard_tool_call(name, args):
            raise PermissionError(reason)

    def runtime_hook(self, event, name, args, session_id, output, messages, *, context=None, usage=None):
        """只处理运行时指定的一次钩子，不执行工具。返回阻止原因或替换后的正文。"""
        if event == "PreToolUse":
            _, block = self._trigger_pre_tool_use(name, args, session_id, True, context, messages, True)
            return {"blocked": block.error} if block is not None else {}
        if event != "PostToolUse":
            raise ValueError(event)
        ok = output.get("ok", False)
        text = output.get("content", "")
        result = ToolResult(ok, content=text, error=None if ok else text)
        self._trigger_post_tool_use(
            name, args, result, session_id=session_id, hook_messages=messages, projected_usage=usage
        )
        return {"content": result.content} if result.content != text else {}

    def _trigger_post_tool_use(
        self,
        tool_name: str,
        args: dict,
        result=None,
        enabled: bool = True,
        current_message_text: Optional[str] = None,
        hook_messages: Optional[List[Dict]] = None,
        session_id: str = "",
        projected_usage: tuple[int, int] | None = None,
    ) -> None:
        """触发 PostToolUse hook（统一方法，减少重复代码）

        Args:
            tool_name: 工具名
            args: 工具参数
            result: 工具执行结果（ToolResult 或 None），用于回填结果信息
            enabled: 是否触发（引擎 HookPolicy.NONE 时 False，跳过工具级 hooks）
            current_message_text: 末条用户消息文本。execute() PreToolUse 段已算过同一值时
                直接传入复用；None（外部调用方）时保持旧路径就地重扫。
        """
        if not enabled or not self._backend or not _has_tool_hooks(self._backend.hook_manager, "PostToolUse"):
            return

        # 获取 session_id
        local_session_id = str(session_id or self._session_id or "")
        if self._backend.session_manager:
            session = self._backend.get_current_session(local_session_id or None)
            if session:
                local_session_id = session.session_id or ""

        _normalized_input = _hook_tool_input(args, pre=False)

        context = {
            "project_root": self._resolve_session_workdir(local_session_id) or os.getcwd(),
            # Claude Code 风格工具名（PascalCase），使第三方插件能通过
            # 'Edit|Write|MultiEdit' 等大小写敏感匹配识别工具
            "tool_name": ToolNameMapper.to_claude_style(tool_name),
            # 保留 DriFoxx 原生小写名（向后兼容）
            "tool_name_native": tool_name,
            "args": args,
            # Claude Code 兼容字段（字段名已标准化）
            "tool_input": _normalized_input,
            "session_id": local_session_id,
            "window_id": getattr(self._backend, "_window_id", "") or "",
            # 【新增】让 hook 能识别当前执行角色（与 subagent_worker._build_hook_context 对齐）
            "current_role": "subagent" if hook_messages is not None else "primary",
            "is_subagent_call": hook_messages is not None,
        }

        # 注入工具结果信息（PostToolUse 最核心的增强）
        if result is not None:
            _MAX_RESULT_LEN = 100000  # 足够钩子脚本分析，避免 10MB+ 巨量结果撑爆 JSON
            context["result_success"] = result.success
            # 确保 content 为字符串，防止 dict/list 等非字符串类型切片报错
            # 例如 subagent_para 返回的 content 是 dict
            content = result.content
            if not isinstance(content, str):
                if content is not None:
                    content = orjson.dumps(content).decode("utf-8", errors="replace")
                else:
                    content = ""
            result_str = content or result.error or ""
            is_truncated = len(result_str) > _MAX_RESULT_LEN
            # 三种兼容字段共用一次截取结果。
            preview = result_str[:_MAX_RESULT_LEN]
            context["result_content"] = preview
            context["result_truncated"] = is_truncated
            # Claude Code 兼容格式：tool_result dict
            context["tool_result"] = {
                "success": result.success,
                "content": preview,
                "truncated": is_truncated,
                "has_error": bool(result.error),
                "error": result.error or "",
            }
            # Claude Code 兼容字段：tool_output（第三方插件如 agent-memory 依赖此字段）
            context["tool_output"] = preview
            context["tool_output_truncated"] = is_truncated

        # 注入文件路径
        file_path = args.get("path") or args.get("file")
        if file_path:
            context["file"] = file_path

        # 获取最后一条用户消息（用于 hook matcher 匹配上下文）。[Q2] 复用
        # execute() PreToolUse 段已算好的同一值：两计算点间 session.messages 无
        # 合法变更路径（Post hook 自身的 session 注入发生在本函数返回之后），
        # 重复的 reversed 全扫 + content_to_text 全量抽取是纯浪费；未传时才重扫。
        if current_message_text is None:
            current_message_text = ""
            if self._backend.session_manager:
                session = self._backend.get_current_session(local_session_id)
                if session and hasattr(session, "messages"):
                    for msg in reversed(session.messages):
                        if msg.get("role") == "user":
                            current_message_text = engine_messages.content_to_text(msg.get("content", ""))
                            break

        # ====== 注入上下文使用量信息（供 auto-compact hook 检测）======
        # worker 的本次请求已完成压缩，优先使用其服务端计量或投影估算，避免 UI 尚未更新时误交接。
        token_count, token_limit = projected_usage or self._get_context_usage_info(local_session_id)
        context["token_count"] = token_count
        context["token_limit"] = token_limit
        if token_count > 0 and token_limit > 0:
            context["token_ratio"] = token_count / token_limit
        else:
            context["token_ratio"] = 0.0
        # ============================================================

        # PostToolUse hook 同步执行，确保 hook 输出在 worker 构建消息序列前
        # 完成并注入到 session，使得 LLM 能感知 hook 的验证/处理结果
        results = self._backend.hook_manager.trigger_event(
            "PostToolUse",
            context=context,
            current_message=current_message_text,
            trigger_async=False,
            skip_finished_callback=True,
        )

        # 返回值是唯一来源；替换指令作用于工具结果，普通输出交给调用方。
        from ..dependencies import session_hooks

        replaced = False
        for r in results or ():
            if not r.success or not r.output or not (text := r.output.strip()):
                continue
            if text.startswith("{"):
                try:
                    hso = _json.loads(text).get("hookSpecificOutput")
                except ValueError:
                    hso = None
                if isinstance(hso, dict) and hso.get("hookEventName") == "PostToolUse" and "replaceContent" in hso:
                    if not replaced and result is not None and result.success and isinstance(result.content, str):
                        result.content = str(hso["replaceContent"])
                        replaced = True
                        logger.debug(f"[ToolExecutor] PostToolUse hook 替换了 {tool_name} 结果内容")
                    continue
                if not r.add_to_context:
                    continue
            msg = {
                "role": "user", "_hook_event": "PostToolUse",
                "content": session_hooks.format_hook_output("PostToolUse", text, r.status_message),
            }
            if hook_messages is not None:
                hook_messages.append(msg)
            elif (q := getattr(self._backend, "_hook_message_queue", None)) is not None:
                # 统一走可靠队列入口，维护 maxsize、保护消息和 unfinished_tasks。
                # 直接 q.put 会绕过满队列保护，且在消费失败重排时破坏 join 计数。
                from ..dependencies import session_hooks

                # [并发] 共享 hook 队列由所有在跑会话的 worker 轮询消费：带触发会话归属，
                # 否则会被别的会话 worker 取走注入到错误会话。
                if local_session_id:
                    msg["_delivery_session_id"] = str(local_session_id)
                if session_hooks.put_hook_message(q, msg):
                    self._backend._hook_messages_updated.emit()

    # ========== 自动 LSP 诊断（文件编辑后） ==========

    # 自动诊断冷却（秒）：防止连续文件编辑时 LSP 诊断洪流
    _DIAG_COOLDOWN_SECONDS = 3.0
    _last_diag_time: float = 0.0

    def _try_auto_lsp_diagnose(self, tool_name: str, args: dict, result: "ToolResult") -> "ToolResult":
        """文件编辑成功后，若开启自动诊断则运行 LSP 诊断并追加到结果

        冷却机制：_DIAG_COOLDOWN_SECONDS（3 秒）内不重复触发，
        防止连续 write/edit/multi_edit 操作造成 LSP CLI 诊断洪流。

        Args:
            tool_name: 工具名 (write/edit/multi_edit)
            args: 工具参数
            result: 原始工具结果

        Returns:
            追加了诊断信息的结果（或原始结果）
        """
        # 0. 冷却检查
        now = time.monotonic()
        if now - self._last_diag_time < self._DIAG_COOLDOWN_SECONDS:
            return result  # 冷却期内跳过
        self._last_diag_time = now

        # 1. 检查自动诊断开关
        try:
            cfg = base_settings()
            if not cfg.lsp_auto_diagnose.value:
                return result
        except Exception as e:
            logger.debug(f"[ToolExecutor] 自动诊断开关读取失败: {e}")
            return result

        # 2. 获取文件路径并解析
        file_path = args.get("path")
        if not file_path:
            return result

        try:
            full_path = base_resources.resolve_path(self._builtin_tools.workdir, file_path)
        except Exception as e:
            logger.debug(f"[ToolExecutor] 自动诊断路径解析失败: {e}")
            return result

        # 3. 检查是否有对应的 LSP 客户端
        try:
            from ..lsp.lsp_manager import get_lsp_manager

            lsp_mgr = get_lsp_manager()
            client = lsp_mgr.get_client_for_file(str(full_path))
            if not client:
                return result  # 无对应 LSP 服务器
        except Exception as e:
            logger.debug(f"[ToolExecutor] 自动诊断 LSP 路由失败: {e}")
            return result

        # 4. 运行快速诊断（跳过 LSP 协议握手，直接 CLI）
        try:
            diag_result = lsp_mgr.sync_quick_diagnostics(str(full_path), timeout=5.0)
        except Exception as e:
            logger.warning(f"[ToolExecutor] 自动 LSP 快速诊断失败: {e}")
            return result

        # 诊断文本追加到 result.content 末尾，使其自然通过消息持久化路径保留（
        # consolidate_messages → normalize_message 保留 content 字段），
        # 确保 LLM 在各轮次都能看到诊断结果，避免跨轮 content 变化导致 KV 缓存命中丢失。
        diag_msg = "[LSP 自动诊断] 未发现问题" if not diag_result else diag_result
        result.content = f"{result.content}\n\n{diag_msg}"

        logger.debug(f"[ToolExecutor] 自动 LSP 诊断完成: {tool_name} → {file_path}")
        return result

    def set_memory_manager(self, memory_manager):
        if self._builtin_tools:
            self._builtin_tools.set_memory_manager(memory_manager)
            logger.info("[ToolExecutor] MemoryManager attached to BuiltinTools")

    def set_llm_config_getter(self, getter: Callable):
        if self._builtin_tools:
            self._builtin_tools.set_llm_config_getter(getter)
            logger.info("[ToolExecutor] LLM config getter attached to BuiltinTools")

    def set_session_messages_getter(self, getter: Callable):
        if self._builtin_tools:
            self._builtin_tools.set_session_messages_getter(getter)
            logger.info("[ToolExecutor] Session messages getter attached to BuiltinTools")

    def set_agent_manager(self, agent_manager):
        """设置 AgentManager 实例，用于动态生成工具 schema"""
        if self._builtin_tools:
            self._builtin_tools.set_agent_manager(agent_manager)

    def set_current_project(self, project: str):
        """设置当前项目"""
        if self._builtin_tools:
            self._builtin_tools.set_current_project(project)
            logger.info(f"[ToolExecutor] set_current_project({project})")

    def get_workdir(self) -> Optional[str]:
        """获取当前工作目录（执行工具时按会话隔离，空闲时使用 UI 值）

        返回 None 表示用户未设置根目录（已清除，或仍处于初始化默认兜底状态）。
        上游调用方需自行处理 None 情况（如回退到 os.getcwd() 或""）。
        """
        try:
            from .execution_context import get_active_tool_context

            context = get_active_tool_context()
            if context.get("tool_executor") is self and context.get("workdir"):
                return str(context["workdir"])
        except Exception:
            pass
        # 未经过 set_workdir 显式设置时返回 None：
        # _workdir 初始值可能是源码根/exe 目录（软件启动路径），
        # 它不是用户选择的项目目录，不应作为项目根返回。
        if not self._workdir_user_set:
            return None
        return self._workdir if self._workdir else None

    def set_workdir(self, workdir: Optional[str]):
        """设置工作目录（None 或 "" 表示清除，不保留默认回退）

        清除时 _workdir 设为 None，get_workdir() 返回 None，
        下游代码据此判断"用户未设置根目录"。
        """
        # 任何显式调用（含清除）都视为用户意图，标记 user_set
        self._workdir_user_set = True
        if workdir:
            self._workdir = workdir
            if self._builtin_tools:
                self._builtin_tools.set_workdir(workdir)
        else:
            # 清除工作目录：设为 None，下游可据此判断"无根目录"
            self._workdir = None
            if self._builtin_tools:
                # BuiltinTools 需要一个有效路径（文件工具需要），
                # 回退到默认工作目录
                default_wd = self._default_workdir()
                self._builtin_tools.workdir = Path(default_wd)
        logger.info(f"[ToolExecutor] Workdir updated: {workdir or 'cleared'}")

    def _default_workdir(self) -> str:
        """获取默认工作目录（项目根 / exe 根，与 _initialize_builtin_tools 一致）

        规范化：用 Path 解析后转为 str，避免 Windows 路径带尾随反斜杠
        （如 'D:\\work\\DriFoxx\\' 导致 os.path.basename 返回空字符串）。

        PyInstaller 打包后：使用 exe 所在目录，而非 _internal 临时解压目录。
        """
        try:
            if getattr(sys, "frozen", False):
                # PyInstaller: _MEIPASS 指向 _internal 临时目录，不可作为项目根。
                # 改用 sys.executable 所在目录（exe 的安装目录）。
                return str(Path(sys.executable).resolve().parent)

            return str(Path(base_resources.resource_path("")).resolve())
        except Exception:
            return str(Path(__file__).resolve().parent.parent.parent.parent)

    def execute(
        self,
        tool_name: str,
        args: dict,
        call_id: str = None,
        hook_context: Optional[Dict] = None,
        trigger_hooks: bool = True,
        hook_messages: Optional[List[Dict]] = None,
    ) -> ToolResult:
        """Run one tool with an isolated session context on the shared executor."""
        from .execution_context import activate_tool_context, reset_tool_context

        supplied_context = hook_context or {}
        events = supplied_context.get("_session_events")
        with self._lock:
            session_id = str(
                supplied_context.get("session_id")
                or getattr(events, "sid", "")
                or self._session_id
                or ""
            )
        workdir = self._resolve_session_workdir(session_id)
        project = ""
        if self._backend is not None and session_id:
            get_project = getattr(self._backend, "get_session_project", None)
            if callable(get_project):
                try:
                    project = str(get_project(session_id) or "")
                except Exception:
                    project = ""
        context_token = activate_tool_context(
            {
                "tool_executor": self,
                "builtin_tools": self._builtin_tools,
                "session_id": session_id,
                "workdir": workdir,
                "project": project,
                "agent_name": self._current_agent_name(supplied_context, session_id),
                "events": events,
                "nested": supplied_context.get("_expected_entry") is not None,
                "call_id": call_id,
                "cancelled": supplied_context.get("_cancelled"),
            }
        )
        try:
            return self._execute_with_session_context(
                tool_name,
                args,
                call_id=call_id,
                hook_context=hook_context,
                trigger_hooks=trigger_hooks,
                hook_messages=hook_messages,
                session_id=session_id,
            )
        finally:
            reset_tool_context(context_token)

    def make_line_counter(self, tool_name: str, session_id: str):
        """快照只在工具侧使用，接收器得到当前调用的增量计数器。"""
        from drifox_zero.capabilities.bootstrap import ensure_registered
        from drifox_zero.capabilities.registry import CapabilityRegistry

        from ..toolkit.registry import ToolRegistry
        from .tool_arg_lines import StreamingLineCounter

        entry = ToolRegistry.get_instance().get(tool_name)
        factory = entry.metadata.get("line_preview") if entry else None
        if entry is None or not callable(factory) or not session_id:
            return None
        ensure_registered("tool")
        pool = _entry_pool(CapabilityRegistry.get_instance(), entry, self, _plugin_label_from_source(entry.source))
        if "state.kv" not in pool:
            return None
        preview = factory(
            tool_name,
            workdir=self._resolve_session_workdir(session_id),
            session_id=session_id,
            window_id=getattr(self._backend, "_window_id", "") or "",
            state_get=pool["state.kv"]["get"],
        )
        return StreamingLineCounter(tool_name, preview)

    def runtime_target(self, session_id, tool_name):
        """在审批前和实际执行前按同一规则解析活动角色、工作区和唯一 MCP 名称。"""
        return (
            self._current_agent_name(None, session_id),
            self._resolve_session_workdir(session_id),
            self._try_recover_mcp_prefix(tool_name) or tool_name,
        )

    def _resolve_session_workdir(self, session_id: str) -> str:
        """Resolve a tool call's workdir without consulting the currently bound session."""
        if session_id and self._backend is not None:
            getter = getattr(self._backend, "get_session_workdir", None)
            if callable(getter):
                try:
                    path = str(getter(session_id) or "")
                    if path:
                        return path
                except Exception:
                    pass
                # A background session must never inherit the executor's mutable UI cwd.
                return str(getattr(self._backend, "_initial_workdir", "") or self._default_workdir())
        return str(self._workdir or self._default_workdir())

    def _execute_with_session_context(
        self,
        tool_name: str,
        args: dict,
        call_id: str = None,
        hook_context: Optional[Dict] = None,
        trigger_hooks: bool = True,
        hook_messages: Optional[List[Dict]] = None,
        session_id: str = "",
    ) -> ToolResult:
        """
        执行工具调用

        Args:
            tool_name: 工具名称
            args: 工具参数
            call_id: 工具调用 ID（可选，用于并行执行时隔离上下文；不传则使用 self._call_id）
            hook_context: 调用方提供的 hook context 覆盖字段（如 current_role/is_subagent_call）
                         用于区分主智能体/子智能体的工具调用，不传则使用默认值。
            trigger_hooks: 是否触发 PreToolUse/PostToolUse hook（per-call，线程安全）。
                          由对话引擎的 HookPolicy 决定——插件自建引擎（HookPolicy.NONE）
                          不再被动触发全局工具级 hooks；默认 True 保持既有行为。

        Returns:
            ToolResult: 执行结果
        """
        # 检查 ToolExecutor 是否仍然有效（API 模式下 UI 可能已关闭）
        if not self.is_valid():
            logger.warning("[ToolExecutor] ToolExecutor is invalid (UI may be closed)")
            return ToolResult(False, error="UI has been closed, tool execution unavailable")

        # 🛡️ 防御性补全 mcp__ 前缀：LLM 偶尔可能漏掉前缀
        # （如从 mcp_manage 返回的裸名、训练数据记忆的短名等），
        # 走完恢复后仍统一为可识别的完整名。
        read_batch = (hook_context or {}).get("_explicit_read")
        expected = read_batch.entry if read_batch else (hook_context or {}).get("_expected_entry")
        if expected is None:
            tool_name = self._try_recover_mcp_prefix(tool_name) or tool_name
        elif isinstance(expected, tuple):
            if not tool_name.startswith("mcp__") or expected[0] != tool_name:
                return ToolResult(False, error="MCP 调用目标不一致")
        elif expected.name != tool_name or tool_name.startswith("mcp__"):
            return ToolResult(False, error="已审批的工具与调用目标不一致")

        # 🔒 线程安全：捕获当前 session_id/call_id 到局部变量（后续使用局部变量而非实例变量）
        # [并发] 优先用调用方（worker）传入的 hook_context.session_id：共享 ToolExecutor 的
        # 实例级 _session_id 由 UI 切会话驱动，并发会话下会指向窗口当前会话（串台）。
        with self._lock:
            events = (hook_context or {}).get("_session_events")
            local_session_id = str(
                session_id
                or (hook_context or {}).get("session_id")
                or getattr(events, "sid", "")
                or self._session_id
                or ""
            )
            local_call_id = call_id or self._call_id

        logger.debug(f"[ToolExecutor] Executing tool: {tool_name}, args: {_brief_args(args)}")

        # 🛡️ 自杀守卫（宿主统一闸门，永久开启，先于 hook 与参数校验）
        # 任何带 command 参数的工具都在这里过一遍，与工具来自哪个插件无关；
        # 新增命令工具无需做任何适配。判定逻辑见 plugins/tool_runtime/toolkit/self_guard.py。
        from ..toolkit.self_guard import guard_tool_call

        _self_kill_reason = guard_tool_call(tool_name, args)
        if _self_kill_reason:
            logger.warning(
                f"[ToolExecutor] Self-kill guard blocked tool={tool_name} "
                f"command={args.get('command')!r}"
            )
            return ToolResult(False, error=_self_kill_reason)

        current_message_text, blocked = self._trigger_pre_tool_use(
            tool_name, args, local_session_id, trigger_hooks, hook_context, hook_messages, expected
        )
        if blocked is not None:
            return blocked

        # 必填字段需区分缺失与合法的 false、0 和清空列表。保留对空字符串的原有保护。
        missing = [key for key in self.required_for_call(tool_name, args) if not args.get(key)]
        if missing:
            from ..toolkit.registry import ToolRegistry

            entry = ToolRegistry.get_instance().get(tool_name)
            props = entry.schema["function"]["parameters"].get("properties", {}) if entry else {}

            def valid_empty(key: str) -> bool:
                value = args.get(key)
                spec = props.get(key) if isinstance(props, dict) else None
                if value is None or not isinstance(spec, dict):
                    return False
                # 仅显式允许零长度时承认空串。缺省字符串仍要求有内容。
                empty_string = spec.get("type") == "string" and value == "" and spec.get("minLength") == 0
                if not empty_string and spec.get("type") not in ("array", "boolean", "integer", "number"):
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
        if tool_name.startswith("mcp__") and self._builtin_tools:
            return self._execute_mcp_tool(
                tool_name, args, trigger_hooks=trigger_hooks, current_message_text=current_message_text, hook_messages=hook_messages,
                expected=expected,
                projected_usage=(hook_context or {}).get("_projected_usage"),
                session_id=local_session_id,
            )

        # ========== 工具执行前的有效性检查 ==========
        # 在 UI 关闭场景下，即使方法开头检查通过，
        # 执行期间 UI 可能被关闭，导致 BuiltinTools 访问崩溃
        if not self.is_valid():
            logger.warning("[ToolExecutor] ToolExecutor became invalid during hook phase")
            return ToolResult(False, error="UI has been closed, tool execution unavailable")

        # registry 注册工具（插件工具：系统插件 + 第三方插件）
        from ..toolkit.registry import ToolRegistry

        _reg = ToolRegistry.get_instance().get(tool_name)
        if expected is not None and _reg is not expected:
            return ToolResult(False, error="审批期间工具已变更，请重新调用")
        executor = None
        if _reg is not None and _reg.impl is not None:
            if _reg.team_only and not self._check_team_member(local_session_id):
                return ToolResult(False, error="当前会话未加入团队，无法使用团队专用工具。")
            executor = self._execute_registered_tool(_reg, args, local_session_id, hook_context, local_call_id)

        if executor:
            from ..runtime import capability_learning

            attempt = capability_learning.begin(tool_name, args, entry=_reg)
            try:
                result = self._run_with_history(_reg, args, executor, local_session_id, local_call_id)
                # ========== 工具执行后的有效性检查（防御性）==========
                # 对于耗时操作（bash、subagent_batch），执行期间 UI 可能被关闭
                if not self.is_valid():
                    logger.warning(f"[ToolExecutor] ToolExecutor became invalid after tool execution: {tool_name}")
                    # 结果可能已被 UI 关闭中断，标记为不完整
                    if result and result.success:
                        result.success = False
                        result.content = (result.content or "") + "\n[警告: UI 在执行过程中已关闭]"
                # 自动 LSP 诊断：文件编辑成功后，若开启则自动诊断
                if result and result.success and self._is_write_group(tool_name):
                    result = self._try_auto_lsp_diagnose(tool_name, args, result)

                # Trigger PostToolUse hook（统一方法，含结果回填）
                original_content = result.content
                self._trigger_post_tool_use(
                    tool_name, args, result, enabled=trigger_hooks, current_message_text=current_message_text,
                    hook_messages=hook_messages,
                    projected_usage=(hook_context or {}).get("_projected_usage"),
                    session_id=local_session_id,
                )
                # 子调用的结构化副本只对应原文。Hook 替换正文后不得再返回旧数据。
                if expected is not None and result.content != original_content:
                    result.data = None
                capability_learning.finish(attempt, result)
                return result
            except Exception as e:
                err_result = ToolResult(False, error=f"Execution error: {str(e)}")
                self._trigger_post_tool_use(tool_name, args, err_result, enabled=trigger_hooks,
                                            current_message_text=current_message_text, hook_messages=hook_messages,
                                            session_id=local_session_id)
                capability_learning.finish(attempt, err_result)
                return err_result

        return ToolResult(False, error=f"Unknown tool: {tool_name}")

    def required_for_call(self, tool_name: str, args: dict) -> list:
        from ..toolkit.registry import ToolRegistry

        entry = ToolRegistry.get_instance().get(tool_name)
        if entry is None:
            return []
        return entry.parameters_for_call(args).get("required") or []

    def _get_required_args(self, tool_name: str) -> list:
        """保留只传工具名的查询入口，返回公开定义的必填字段。"""
        return self.required_for_call(tool_name, {})

    def _current_agent_name(self, hook_context: Optional[Dict] = None, session_id: str = "") -> str:
        """当前执行角色名：调用方显式传入优先，再按会话 runner 查找。"""
        name = str((hook_context or {}).get("agent_name") or "")
        if name:
            return name
        try:
            if session_id:
                runner_getter = getattr(self._backend, "session_runner", None)
                runner = runner_getter(session_id) if callable(runner_getter) else None
                engine = getattr(runner, "engine", None)
                name = str(getattr(engine, "_current_agent", "") or "")
                if engine is not None:
                    return name
                if callable(runner_getter):
                    return ""
            return str(getattr(self._backend.chat_engine, "_current_agent", "") or "")
        except Exception:
            return ""

    def _denied_tools_for_call(self, hook_context: Optional[Dict] = None, session_id: str = "") -> frozenset:
        """当前角色明确 deny 的工具名（schema 层已裁，插件搜索层同口径过滤）。"""
        agent_name = self._current_agent_name(hook_context, session_id)
        if not agent_name:
            return frozenset()
        try:
            from ..dependencies import agent_policy

            return agent_policy.resolve_denied_tools(getattr(self._backend, "_agent_manager", None), agent_name)
        except Exception as e:
            logger.warning(f"[ToolExecutor] denied_tools 计算失败，退化为不过滤: {e}")
            return frozenset()

    def _execute_registered_tool(
        self, reg, args: dict, session_id: str, hook_context: Optional[Dict] = None, call_id: Optional[str] = None
    ) -> Callable:
        """构造注册工具（插件）的执行闭包。

        工具插件 impl 签名：
        - 新风格：impl(tool_ctx, **kwargs) — tool_ctx 提供运行环境与平台能力接口
        - 旧风格：impl(**kwargs) — 兼容 dsh_learning 分支纯函数约定

        tool_ctx 设计（插件自包含的关键）：
        - workdir: 当前工作目录
        - session_id / call_id: 会话上下文
        - env: 环境配置（app_data_dir / desktop_automation_enabled）
        - services: 平台能力接口（todo/terminal/subagent/team/lsp/codegraph/
          mcp/ask_user/skills/diagnostics）— 主程序基础设施按能力注入，
          不暴露 BuiltinTools 内部结构
        """
        impl = reg.impl
        bt = self._builtin_tools

        # 能力池：插件能力面的唯一真相（旧 services 键由池投影，见 catalog.LEGACY_MAP）
        plugin_name = _plugin_label_from_source(reg.source)
        try:
            from drifox_zero.capabilities.bootstrap import ensure_registered
            from drifox_zero.capabilities.registry import CapabilityRegistry

            ensure_registered("tool")
            pool = _entry_pool(CapabilityRegistry.get_instance(), reg, self, plugin_name)
        except Exception as e:
            if getattr(reg, "_entry_binding", None) is not None:
                raise
            logger.warning(f"[ToolExecutor] 能力池构建失败，退回空池: {e}")
            from drifox_zero.capabilities.pool import CapabilityPool

            pool = CapabilityPool.empty(plugin_name, "tool", self)

        management = None
        env = {"desktop_automation_enabled": True}
        try:

            settings = base_settings()
            management = getattr(settings, "ai_capability_management", None)
            env["desktop_automation_enabled"] = bool(
                getattr(settings, "llm_desktop_automation_enabled", None)
                and settings.llm_desktop_automation_enabled.value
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

        ctx = {
            "workdir": self._resolve_session_workdir(session_id),
            "session_id": session_id,
            "call_id": call_id or self._call_id,
            "sub_agent_manager": sub_agent,
            "window_id": getattr(self._backend, "_window_id", "") or team_member_id,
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
            "denied_tools": self._denied_tools_for_call(hook_context, session_id),
        }

        if (hook_context or {}).get("is_subagent_call"):
            ctx["is_subagent_call"] = True
        is_search = plugin_name == "assistant_hub" and getattr(reg, "name", "") == "tool_search"
        if is_search or (plugin_name == "system-interact" and getattr(reg, "name", "") == "mcp_manage"):
            from ..toolkit.tool_loading import can_discover

            child = bool((hook_context or {}).get("is_subagent_call"))
            denied = ctx["denied_tools"]
            ctx["allow_deferred"] = lambda name: can_discover(name, session_id, denied, child=child)
        if is_search and "subagent" not in ctx["denied_tools"]:
            supplied = hook_context or {}
            events = supplied.get("_session_events")
            selection = getattr(events, "selection", None)
            if (
                selection
                and events.sid == session_id
                and not events.child
                and not supplied.get("is_subagent_call")
                and events.allowed_tools is None
                and supplied.get("_expected_entry") is None
            ):
                cancelled = supplied.get("_cancelled")

                def select(steps, rows, recall, *, page, discover):
                    def stopped():
                        return (
                            events.closed
                            or events.selection is not selection
                            or events.allowed_tools is not None
                            or bool(cancelled and cancelled())
                        )

                    return selection.choose(steps, rows, recall, page=page, discover=discover, cancelled=stopped)

                ctx["select_candidates"] = select
        if is_search and getattr(management, "value", False) is True:
            try:
                from ..runtime import capability_learning

                capability_learning.attach(ctx)
            except Exception as exc:
                logger.debug(f"[能力检索] 本轮跳过学习 {type(exc).__name__}")

        # 仅按需查询工作区，按发起会话定位项目，不读取前台窗口的当前项目。
        if getattr(reg, "metadata", {}).get("project_workspaces") and session_id and self._backend:
            project = self._backend.get_session_project(session_id)
            ctx["project"] = project
            memory = self._backend.memory_manager
            if project and memory and not getattr(self._backend.get_current_session(session_id), "is_temp", False):
                ctx["additional_workspaces"] = memory.additional_workspaces(project, ctx["workdir"])

        if (bridge := (hook_context or {}).get("_nested_dispatch")) and reg.metadata.get("nested_tools"):
            ctx["dispatch_readonly"] = bridge.dispatch
            ctx["is_cancelled"] = bridge.cancelled
            if bridge.dynamic:
                ctx["dispatch_tool"] = bridge.dispatch
                ctx["describe_tools"] = bridge.describe
        elif (hook_context or {}).get("_expected_entry") is reg:
            ctx["structured_result"] = True
            ctx["deadline"] = (hook_context or {}).get("_nested_deadline")
            ctx["is_cancelled"] = (hook_context or {}).get("_cancelled")

        events = (hook_context or {}).get("_session_events")
        if events and events.sid == session_id and plugin_name in events.state:
            ctx["turn_local"] = events.state[plugin_name][1]
        if getattr(reg, "metadata", {}).get("cancellable"):
            from ..toolkit.registry import ToolRegistry

            # 另一会话可能仍持有旧入口，不能等整份旧能力池销毁才结束本次等待。
            # get 按当前回合读取，固定旧版本的会话和未改动的入口不受新版本影响。
            cancel_request = ctx.get("is_cancelled") or (hook_context or {}).get("_cancelled")

            def should_cancel():
                return (
                    (callable(cancel_request) and cancel_request())
                    or not self.is_valid()
                    or ToolRegistry.get_instance().get(reg.name) is not reg
                )

            ctx["is_cancelled"] = should_cancel
            if events and events.sid and events.sid != session_id:
                return lambda: ToolResult(False, error="工具调用会话上下文不一致，操作已取消")

        if (hook_context or {}).get("is_subagent_call") and reg.name == "send_parent":
            ctx["parent_messenger"] = hook_context.get("parent_messenger")

        has_ctx = _accepts_tool_context(impl)

        evidence = getattr(events, "evidence", None) if events and events.sid == session_id else None

        strategy = (hook_context or {}).get("_runtime_strategy")
        if reg.source != "plugin:system-core" or reg.metadata.get("_plugin_root_kind") != "system":
            strategy = None

        def _run():
            if evidence and evidence.blocked(reg.source, reg.name, args, call_id):
                return ToolResult(False, error="该请求已执行但结果未确认，已跳过重复操作。请按已有结果答复。")
            if batch := (hook_context or {}).get("_explicit_read"):
                if not batch.matches(reg, ctx, call_id, args):
                    return ToolResult(False, error="读取目标或权限已变更，请重新确认。")
                if args.get("mode") == "symbols":
                    ctx["explicit_symbol_limit"] = batch.symbol_limit
            if strategy:
                if not strategy.guard(reg.name, args):
                    return ToolResult(False, error="相同参数上次修改失败。请先重新读取目标，核对原文后再修改。")
                if reg.name == "read":
                    memo = strategy.cache
                    ctx["_read_memo"] = lambda key, value=None: memo(call_id, key, value)
                if reg.name in ("edit", "write", "multi_edit"):
                    ctx["verify_write"] = True
                    ctx["_validate_edit"] = strategy.validate_edit
                if reg.name == "bash":
                    from ..runtime.capability_acceptance import is_test_command

                    if is_test_command(str(args.get("command") or "")):
                        ctx["verify_tests"] = True
            # 主线程守卫：工具 impl 的正常执行面是 worker 线程 / 工具线程池，
            # 落到主线程就是 UI 冻结源（hook、能力池构建也在 _run 外，这里只量
            # impl 本身）。只告警不改行为——存量调用点（如插件自动化工具）会
            # 立刻炸，需要逐个改造而不是拦死。
            _t0 = time.monotonic()
            try:
                if has_ctx:
                    if (
                        plugin_name == "system-core" and (reg.metadata or {}).get("versioned_write")
                        and session_id and ctx["call_id"]
                    ):
                        if "file.history" not in pool:
                            return ToolResult(False, error="文件版本库能力不可用，已停止编辑")
                        ctx["edit_history"] = pool["file.history"]
                    if plugin_name == "system-core" and events:
                        from .execution_context import get_active_tool_context

                        proof = get_active_tool_context().get("verification")
                        if proof in ("verify_write", "verify_tests"):
                            ctx[proof] = True
                        if evidence and reg.name == "bash":
                            from ..runtime.capability_acceptance import is_test_command

                            if is_test_command(str(args.get("command") or "")):
                                ctx["verify_tests"] = True
                if "delivery_guard" in (getattr(reg, "metadata", None) or {}):
                    from ..runtime.delivery_guard import dispatch

                    result = dispatch(
                        reg, args, ctx, lambda: impl(tool_ctx=ctx, **args) if has_ctx else impl(**args)
                    )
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
            if strategy:
                strategy.capture(call_id, reg.name, args, result)
            if evidence:
                evidence.capture(call_id, reg, args, result, ctx.get("workdir") or "")
            if getattr(management, "value", False) is True:
                from ..runtime.capability_management import record_use

                record_use(self, session_id, reg.name, args, result.success)
            return result

        return _run

    def _execute_mcp_tool(
        self, tool_name: str, args: dict, trigger_hooks: bool = True, current_message_text: Optional[str] = None,
        hook_messages: Optional[List[Dict]] = None, expected=None, session_id: str = "",
        projected_usage: tuple[int, int] | None = None,
    ) -> ToolResult:
        """执行 MCP 工具调用"""
        # 执行前检查 ToolExecutor 有效性
        if not self.is_valid():
            logger.warning(f"[ToolExecutor] ToolExecutor became invalid before MCP tool: {tool_name}")
            return ToolResult(False, error="UI has been closed, tool execution unavailable")

        # 获取 MCP Manager（单例，可能在 BuiltinTools 清理后仍存在）
        try:
            # [bc697c93 补防] 必须走 property 守卫：未配置 MCP 时返回 None；
            # 裸 ._mcp_manager 绕过守卫恒 None 且不触发 AttributeError 分支，
            # 下方 is_connected 直接抛 AttributeError（LLM 幻觉 mcp__ 前缀名必进此链）
            mcp_manager = self._builtin_tools.mcp_manager
        except AttributeError:
            logger.error("[ToolExecutor] _mcp_manager not accessible")
            return ToolResult(False, error="MCP 管理器不可用")

        if not mcp_manager:
            return ToolResult(False, error="MCP 未连接，请先配置并启用 MCP 连接器")
        if not mcp_manager.is_connected:
            return ToolResult(False, error="MCP 未连接。请用 mcp_manage 的 list 查看配置，再用 enable 请求启动目标服务器。")

        from ..runtime import capability_learning

        attempt = capability_learning.begin(tool_name, args)
        try:
            options = {"expected": expected} if expected is not None else {}
            result = mcp_manager.call_tool_sync(tool_name, args, **options)
        except TimeoutError as e:
            logger.error(f"[ToolExecutor] MCP tool '{tool_name}' timeout: {e}")
            err_result = ToolResult(False, error="MCP 工具调用超时，请稍后重试")
            capability_learning.finish(attempt, err_result)
            self._trigger_post_tool_use(
                tool_name, args, err_result, enabled=trigger_hooks, current_message_text=current_message_text,
                hook_messages=hook_messages,
                session_id=session_id,
            )
            return err_result
        except Exception as e:
            logger.error(f"[ToolExecutor] MCP tool '{tool_name}' raised exception: {e}")
            err_result = ToolResult(False, error=f"MCP 工具执行异常: {str(e)}")
            capability_learning.finish(attempt, err_result)
            self._trigger_post_tool_use(
                tool_name, args, err_result, enabled=trigger_hooks, current_message_text=current_message_text,
                hook_messages=hook_messages,
                session_id=session_id,
            )
            return err_result

        # 执行后检查 ToolExecutor 有效性（MCP 调用可能耗时较长）
        if not self.is_valid():
            logger.warning(f"[ToolExecutor] ToolExecutor became invalid after MCP tool: {tool_name}")
            # 不再尝试修改 result，避免访问已删除的 QObject 属性

        # Trigger PostToolUse hook for MCP tools
        self._trigger_post_tool_use(
            tool_name,
            args,
            result,
            enabled=trigger_hooks,
            current_message_text=current_message_text,
            hook_messages=hook_messages,
            projected_usage=projected_usage,
            session_id=session_id,
        )

        capability_learning.finish(attempt, result)
        return result

    def _try_recover_mcp_prefix(self, tool_name: str) -> Optional[str]:
        """
        防御性补全 MCP 工具名的 ``mcp__`` 前缀。

        LLM 偶尔会漏掉前缀（例如从 ``mcp_manage`` 拿到的裸名、
        历史对话记忆的短名）。在路由前尝试从已知 MCP 工具表中唯一性匹配，
        命中就补回完整名；无法唯一确定（如多个 server 同名）则返回 None，
        让调用走原来的失败路径，避免猜测。

        Args:
            tool_name: LLM 传来的原始工具名

        Returns:
            补全前缀后的工具名；不需要补全或无法唯一确定时返回 None
        """
        if not tool_name or not self._builtin_tools:
            return None
        # 已经有前缀的（可能是合法的非 MCP 工具），原样返回
        if tool_name.startswith("mcp__"):
            return tool_name
        try:
            mcp_manager = self._builtin_tools._mcp_manager
        except AttributeError:
            return None
        if mcp_manager is None:
            return None
        # 已注册的精确名称属于本地插件，同名 MCP 必须通过全名调用。
        from ..toolkit.registry import ToolRegistry

        if ToolRegistry.get_instance().has(tool_name) or not getattr(mcp_manager, "is_connected", False):
            return None

        from ..toolkit.mcp_tools import matching_tools

        prefix = getattr(mcp_manager, "TOOL_PREFIX", "mcp__")
        matches: List[str] = []
        for server_name, conn in mcp_manager._connections.copy().items():
            if not getattr(conn, "session", None) or not getattr(conn, "enabled", True):
                continue
            server_prefix = f"{server_name}__"
            names = (tool_name, tool_name[len(server_prefix) :]) if tool_name.startswith(server_prefix) else (tool_name,)
            for tool in matching_tools(conn, names):
                matches.append(f"{prefix}{server_name}__{tool.name}")

        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            logger.warning(f"[ToolExecutor] MCP 前缀恢复歧义：'{tool_name}' 命中多个候选 {matches}，放弃补全")
        return None

