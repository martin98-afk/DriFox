"""工具资源与生命周期。按调用绑定会话和工具版本，执行策略归运行时。"""

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from loguru import logger
from .python_provider import _entry_pool, _plugin_label_from_source
from ..toolkit import BuiltinTools, ToolResult
from ..dependencies import base_resources
from ..dependencies import base_settings
from ..dependencies import file_operation_recorder


class ToolResources:
    """持有窗口级资源。绑定时快照本次调用，禁止把可变的前台会话当作后台调用目标。"""

    # 文件写入分组（registry 驱动）：自动 LSP 诊断与备份跟踪的判定依据
    _WRITE_GROUP = "文件写入"
    _closed = False

    @staticmethod
    def _is_write_group(tool_name: str) -> bool:
        """工具是否属于文件写入分组（registry 驱动，不写死工具名）"""
        try:
            from ..toolkit.registry import ToolRegistry

            reg = ToolRegistry.get_instance().get(tool_name)
            if reg is not None:
                return reg.group == ToolResources._WRITE_GROUP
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

        logger.info(f"[ToolResources] Initialized with workdir: {workdir}")
        self._builtin_tools = BuiltinTools(self._homepage, workdir)
        self._builtin_tools._tool_resources = self

    @property
    def builtin_tools(self) -> Optional[BuiltinTools]:
        return self._builtin_tools

    def is_valid(self) -> bool:
        """检查 ToolResources 是否仍然有效（UI 未关闭）"""
        return not self._closed and self._builtin_tools is not None

    # ========== 通用窗口级状态（services["window_state"] 注入） ==========

    def window_state_get(self, key: str, default=None):
        """读取窗口级状态（键值容器，线程安全）"""
        with self._window_state_lock:
            return self._window_state.get(key, default)

    def window_state_set(self, key: str, value) -> None:
        """写入窗口级状态"""
        with self._window_state_lock:
            if not self._closed:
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
                logger.exception("[ToolResources] 关闭子任务失败")
        # 已分发的插件回调可能在窗口关闭后仍持有执行器。锁外释放快照，避免析构重入。
        with self._window_state_lock:
            self._closed = True
            state, self._window_state = self._window_state, {}
        state.clear()
        self._file_recorder = None

        # 清理会话上下文
        self._session_id = None
        self._call_id = None

        # 清理当前窗口的 BuiltinTools
        if self._builtin_tools:
            try:
                self._builtin_tools.cleanup()
            except Exception as e:
                logger.warning(f"[ToolResources] cleanup builtin_tools: {e}")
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

    def native_edit_history(self, session_id, call_id, tool_name, target):
        """固定已授权的调用和路径，避免并发编辑借用窗口当前会话。"""
        self._init_file_recorder()
        recorder = self._file_recorder
        target = target.resolve()

        def history(path, before, after):
            if path != target or not self.is_valid():
                raise PermissionError("编辑目标或工具环境已变化")
            return recorder.edit_transaction(session_id, call_id, tool_name, target, before, after)

        return history

    def versioned_edit(self, path, before, after):
        """file.history 仅对当前写工具调用开放。会话、调用和工具身份由宿主提供。"""
        from .execution_context import get_active_tool_context

        context = get_active_tool_context()
        scope = context.get("edit_scope")
        if context.get("tool_resources") is not self or not scope:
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
        workdir = self._bound_context(sid).get("workdir") or self._resolve_session_workdir(sid)
        target = (Path(workdir or ".") / Path(os.path.expandvars(path)).expanduser()).resolve()
        with file_operation_recorder.file_lock(target):
            recorder = self._file_recorder
            backup = self._record_file_operation_before(reg.name, target, sid, cid)
            result = None
            try:
                result = executor()
                return result
            finally:
                recorder.finish_operation(sid, cid, target, backup, bool(result and result.success))

    @staticmethod
    def guard_native_tool(name, args):
        from ..toolkit.self_guard import guard_tool_call

        if reason := guard_tool_call(name, args):
            raise PermissionError(reason)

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
            logger.debug(f"[ToolResources] 自动诊断开关读取失败: {e}")
            return result

        # 2. 获取文件路径并解析
        file_path = args.get("path")
        if not file_path:
            return result

        try:
            full_path = base_resources.resolve_path(self._builtin_tools.workdir, file_path)
        except Exception as e:
            logger.debug(f"[ToolResources] 自动诊断路径解析失败: {e}")
            return result

        # 3. 检查是否有对应的 LSP 客户端
        try:
            from ..lsp.lsp_manager import get_lsp_manager

            lsp_mgr = get_lsp_manager()
            client = lsp_mgr.get_client_for_file(str(full_path))
            if not client:
                return result  # 无对应 LSP 服务器
        except Exception as e:
            logger.debug(f"[ToolResources] 自动诊断 LSP 路由失败: {e}")
            return result

        # 4. 运行快速诊断（跳过 LSP 协议握手，直接 CLI）
        try:
            diag_result = lsp_mgr.sync_quick_diagnostics(str(full_path), timeout=5.0)
        except Exception as e:
            logger.warning(f"[ToolResources] 自动 LSP 快速诊断失败: {e}")
            return result

        # 诊断文本追加到 result.content 末尾，使其自然通过消息持久化路径保留（
        # consolidate_messages → normalize_message 保留 content 字段），
        # 确保 LLM 在各轮次都能看到诊断结果，避免跨轮 content 变化导致 KV 缓存命中丢失。
        diag_msg = "[LSP 自动诊断] 未发现问题" if not diag_result else diag_result
        result.content = f"{result.content}\n\n{diag_msg}"

        logger.debug(f"[ToolResources] 自动 LSP 诊断完成: {tool_name} → {file_path}")
        return result

    def set_memory_manager(self, memory_manager):
        if self._builtin_tools:
            self._builtin_tools.set_memory_manager(memory_manager)
            logger.info("[ToolResources] MemoryManager attached to BuiltinTools")

    def set_llm_config_getter(self, getter: Callable):
        if self._builtin_tools:
            self._builtin_tools.set_llm_config_getter(getter)
            logger.info("[ToolResources] LLM config getter attached to BuiltinTools")

    def set_session_messages_getter(self, getter: Callable):
        if self._builtin_tools:
            self._builtin_tools.set_session_messages_getter(getter)
            logger.info("[ToolResources] Session messages getter attached to BuiltinTools")

    def set_agent_manager(self, agent_manager):
        """设置 AgentManager 实例，用于动态生成工具 schema"""
        if self._builtin_tools:
            self._builtin_tools.set_agent_manager(agent_manager)

    def set_current_project(self, project: str):
        """设置当前项目"""
        if self._builtin_tools:
            self._builtin_tools.set_current_project(project)
            logger.info(f"[ToolResources] set_current_project({project})")

    def get_workdir(self) -> Optional[str]:
        """获取当前工作目录（执行工具时按会话隔离，空闲时使用 UI 值）

        返回 None 表示用户未设置根目录（已清除，或仍处于初始化默认兜底状态）。
        上游调用方需自行处理 None 情况（如回退到 os.getcwd() 或""）。
        """
        try:
            from .execution_context import get_active_tool_context

            context = get_active_tool_context()
            if context.get("tool_resources") is self and context.get("workdir"):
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
        logger.info(f"[ToolResources] Workdir updated: {workdir or 'cleared'}")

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

    def _bound_context(self, session_id):
        """仅在执行阶段复用已复核的工作目录和项目。绑定和复核仍独立查询。"""
        from .execution_context import get_active_tool_context

        context = get_active_tool_context()
        if context.get("tool_resources") is self and context.get("session_id") == session_id:
            return context
        return {}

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
            from ..dependencies import permission_rules

            return permission_rules.resolve_denied_tools(getattr(self._backend, "_agent_manager", None), agent_name)
        except Exception as e:
            logger.warning(f"[ToolResources] denied_tools 计算失败，退化为不过滤: {e}")
            return frozenset()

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
        matches: list[str] = []
        for server_name, conn in mcp_manager._connections.copy().items():
            if not getattr(conn, "session", None) or not getattr(conn, "enabled", True):
                continue
            server_prefix = f"{server_name}__"
            names = (
                (tool_name, tool_name[len(server_prefix) :]) if tool_name.startswith(server_prefix) else (tool_name,)
            )
            for tool in matching_tools(conn, names):
                matches.append(f"{prefix}{server_name}__{tool.name}")

        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            logger.warning(f"[ToolResources] MCP 前缀恢复歧义：'{tool_name}' 命中多个候选 {matches}，放弃补全")
        return None

    def bind(self, name, *, call_id=None, context=None):
        from .binding import bind

        return bind(self, name, call_id=call_id, context=context)


def open_resources(*, homepage=None, workdir=None, backend=None):
    return ToolResources(homepage=homepage, workdir=workdir, backend=backend)
