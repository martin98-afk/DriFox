# -*- coding: utf-8 -*-
"""
内置工具集 - 深度重构：自动聚合工具模块，消除手动委托

This module provides a dynamic tool registry that automatically discovers
and aggregates tools from separate tool modules, eliminating the need
for manual method forwarding in a shallow facade.
"""

import platform
import time
from pathlib import Path
from threading import RLock
from typing import Any, Dict, List, Optional
from weakref import ref

from loguru import logger

# [PERF] 以下重依赖导入全部延迟到实例化/调用点，避免 import plugins.tool_runtime.toolkit 时拉起
# mcp(247ms)/lsprotocol(255ms)/plugin_tool_loader(262ms) 三条重链：
# - get_lsp_manager / LspToolsIntegration → 首次访问 LSP 桥接器时导入
# - MCPClientManager → BuiltinTools.__init__() 内导入
from .registry import ToolRegistry, _copy_schema
from .result import ToolResult


class BuiltinTools:
    """
    Builtin tools registry - automatically aggregates methods from tool modules.

    This is a deep module: it handles dynamic dispatch to registered tools
    and manages session state, without requiring manual method forwarding
    for every tool method.
    """

    def __init__(self, homepage=None, workdir: str | None = None):
        super().__init__()
        self.homepage = homepage

        # 团队上下文（不依赖 homepage，由 backend 设置）
        self._team_window_id: str = ""
        self._team_agent_name: str = ""

        if workdir:
            self._workdir = Path(workdir)
        else:
            try:
                from ..dependencies import base_resources

                self._workdir = Path(base_resources.resource_path("/"))
            except Exception:
                self._workdir = Path.cwd()
        self._tool_executor = None

        # 平台工具按需创建
        self._tools: Dict[str, Any] = {}
        self._integration_lock = RLock()

        # MCP 客户端管理器（全局单例，多窗口共享连接）
        # [PERF #36] 惰性加载：mcp SDK 冷导入实测 ~550ms/569 模块，未配置 MCP
        # 服务器的用户完全不付这笔成本。改为首次经 mcp_manager property 访问时
        # 加载，且守卫读配置（mcp_enabled + 已配置 servers）——已配置用户行为
        # 不变（首次访问即加载），未配置用户恒 None（get_tool_schemas 注入点
        # 已有 except 吞护）。幂等：Settings/PluginManager 在启动同步段已就绪。
        self._mcp_manager = None

        # Dependencies injected later
        self._agent_manager = None
        self._set_stage_callback = None
        self._memory_manager = None
        self._get_llm_config = None
        self._get_session_messages = None
        self._current_project = "默认项目"  # 当前项目（由 set_current_project() 设置）

        logger.info(f"[BuiltinTools] Workdir: {self.workdir}, loaded {len(self._tools)} tool modules")

    @property
    def _lsp_tools(self):
        # 每个执行器只创建一个桥接器，未调用 LSP 的窗口不持有 owner 引用环。
        with self._integration_lock:
            if "lsp" not in self._tools:
                from ..lsp.lsp_tools import LspToolsIntegration

                self._tools["lsp"] = LspToolsIntegration(owner=self)
            return self._tools["lsp"]

    @property
    def mcp_manager(self):
        """MCP 管理器惰性访问点：首次访问时按配置加载（mcp SDK 按需化 #36）。

        守卫语义：mcp_enabled 开启且存在已配置 servers 才加载；未配置返回 None
        （调用方自行处理），不再无条件付出 mcp SDK import 成本。单例加载后
        后续访问短路，幂等。
        """
        if self._mcp_manager is None:
            try:
                from ..dependencies import base_settings
                from ..dependencies import extensions_manager

                if not base_settings().mcp_enabled.value:
                    return None
                if not extensions_manager().get_mcp_servers():
                    return None
            except Exception:
                # 配置读不到时保守照旧加载（行为回退到无条件加载，不误伤已配置用户）
                pass
            from .mcp_tools import MCPClientManager

            self._mcp_manager = MCPClientManager.get_instance()
            self._mcp_manager.acquire()
        return self._mcp_manager

    @property
    def workdir(self) -> Path:
        """Return the active tool call's workdir, or the UI fallback when idle."""
        try:
            from ..execution.execution_context import get_active_tool_context

            context = get_active_tool_context()
            if context.get("builtin_tools") is self and context.get("workdir"):
                return Path(context["workdir"])
        except Exception:
            pass
        return self._workdir

    @workdir.setter
    def workdir(self, value) -> None:
        self._workdir = Path(value)

    @property
    def _current_project(self) -> str:
        """Return the active tool call's project when executing in the background."""
        try:
            from ..execution.execution_context import get_active_tool_context

            context = get_active_tool_context()
            if context.get("builtin_tools") is self and "project" in context:
                return str(context["project"])
        except Exception:
            pass
        return self.__current_project

    @_current_project.setter
    def _current_project(self, value: str) -> None:
        self.__current_project = str(value or "")

    def __getattr__(self, name: str):
        """
        Dynamic dispatch: look for method on tool modules.

        This eliminates the need for manual method forwarding.
        If a method isn't found on this class, it searches all
        registered tool modules and dispatches to the first match.
        """
        # 保持原动态转发契约。查询其它缺失属性不能触发 LSP 初始化。
        from ..lsp.lsp_tools import LspToolsIntegration

        if name in vars(LspToolsIntegration) or name in {"_manager", "_owner"}:
            return getattr(self._lsp_tools, name)
        for tool in tuple(self._tools.values()):
            if hasattr(tool, name):
                method = getattr(tool, name)
                return method

        # If not found, raise AttributeError (Python default)
        raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{name}'")

    # The following methods have special handling (additional logic)
    # so they are kept here instead of dynamic dispatch

    def set_team_context(self, window_id: str, agent_name: str):
        """设置团队上下文（由 ChatBackend 在初始化/切换 agent 时调用）"""
        self._team_window_id = window_id
        self._team_agent_name = agent_name

    def cleanup(self):
        """
        彻底清理 BuiltinTools 的所有缓存，防止内存泄漏。
        应该在对话结束后或切换会话时调用。
        """
        # 释放 MCP 引用（引用计数归零时才真正断开）；惰性加载后可能从未
        # acquire（未配置 MCP），None 检查保持 acquire/release 配对平衡
        if self._mcp_manager is not None:
            self._mcp_manager.release()

    def set_memory_manager(self, memory_manager):
        self._memory_manager = memory_manager

    def set_llm_config_getter(self, getter):
        self._get_llm_config = getter

    def set_session_messages_getter(self, getter):
        self._get_session_messages = getter

    def set_agent_manager(self, agent_manager):
        """设置 AgentManager 实例，用于动态生成工具 schema"""
        self._agent_manager = agent_manager

    def set_current_project(self, project: str):
        """设置当前项目（供更新项目笔记时使用）"""
        self._current_project = project

    def set_workdir(self, workdir: str):
        """动态更新工作目录（用于 AutoLoop 自定义项目路径）

        各工具模块通过 workdir 属性动态获取最新值，无需逐个传播。
        """
        from pathlib import Path

        self.workdir = Path(workdir)
        logger.info(f"[BuiltinTools] Workdir updated to: {self.workdir}")




# Tool schema definitions - keep separate from class
# Each tool module can provide its own schema in the future

# ============================================================
# 工具插件化：系统插件工具加载 + schema 聚合（registry 驱动）
# ============================================================
# 系统工具插件位于 plugins/system-*/tools/*.py（2026-11 由 system-tools 拆分），通过 register(registry) 注册
# schema / impl / icon / cn_name / danger / group / description / aliases。
# 模块导入时加载一次（幂等），热重载由 PluginToolWatcher 后台轮询驱动。

_CACHE_LOCK = RLock()
_CACHE_REGISTRY_REF = None
_CACHE_RESULT: Optional[List[Dict]] = None
_CACHE_TIMESTAMP: float = 0.0
_CACHE_VERSION: int = -1  # 缓存对应的 registry 版本（版本变化即失效）
_CACHE_AGENT_REF: Optional[object] = None  # 缓存对应的 agent_manager 引用（is 比对，换 agent 实例即失效）
_CACHE_TTL = 5.0  # 秒

_plugin_tools_loaded = False
_plugin_tools_last_fail_ts = 0.0
_PLUGIN_TOOLS_RETRY_INTERVAL = 60.0  # 秒；加载失败后的节流重试间隔


_startup_scan = None
_scan_lock = RLock()


def startup_tool_steps():
    """桌面冷启动分片注册。同步消费者提前到达时接管同一迭代器，避免重复执行入口。"""
    global _startup_scan, _plugin_tools_loaded, _plugin_tools_last_fail_ts
    from ..loaders.plugin_tool_loader import _load_steps, ensure_plugin_tool_watcher

    with _scan_lock:
        if _plugin_tools_loaded:
            return
        if _startup_scan is None:
            _startup_scan = _load_steps({})
        scan = _startup_scan
    while True:
        with _scan_lock:
            if _startup_scan is not scan or scan.gi_running:
                return
            try:
                next(scan)
            except StopIteration:
                _startup_scan = None
                ensure_plugin_tool_watcher()
                _plugin_tools_loaded = True
                return
            except Exception:
                _startup_scan = None
                _plugin_tools_last_fail_ts = time.monotonic()
                logger.exception("[BuiltinTools] 启动工具装载失败")
                return
        yield None


def _ensure_plugin_tools_loaded() -> None:
    """确保系统插件工具已加载（幂等；失败不置位，60s 节流重试）

    [T17-2] 原实现在 try 前置位：首次加载失败（插件文件瞬时锁/半写、门禁异常等）
    后进程内永不重试，工具永久缺失。改为成功才置位；失败记时间戳，60s 内直接
    返回（消费方每次读 registry 都会进来，节流避免频繁真扫盘）。
    """
    global _plugin_tools_loaded, _plugin_tools_last_fail_ts
    if _plugin_tools_loaded:
        return
    if _startup_scan is not None:
        for _ in startup_tool_steps():
            pass
        return
    import time as _time

    if _time.monotonic() - _plugin_tools_last_fail_ts < _PLUGIN_TOOLS_RETRY_INTERVAL:
        return
    try:
        from ..loaders.plugin_tool_loader import ensure_plugin_tool_watcher, load_plugin_tools

        load_plugin_tools()
        ensure_plugin_tool_watcher()
        _plugin_tools_loaded = True
    except Exception as e:
        _plugin_tools_last_fail_ts = _time.monotonic()
        logger.warning(f"[BuiltinTools] 插件工具加载失败（60s 后可重试）: {e}")


def plugin_tools_ready() -> bool:
    """只读判定：系统插件工具是否已加载（不触发加载，不碰保险丝本体）

    [PERF #5f] 供启动期消费方（tool_permission_controller._complete_toggles）
    短路同步加载：首窗构造段不付 163ms 保险丝成本，完整补全由注册完成后
    的 on_change 补跑链负责。
    """
    return _plugin_tools_loaded

def _invalidate_schema_cache(version: int) -> None:
    """ToolRegistry 变更监听：registry 版本变化时失效 get_builtin_tools_schema 缓存"""
    global _CACHE_RESULT
    with _CACHE_LOCK:
        _CACHE_RESULT = None


# 注册缓存失效钩子（模块加载时；立即回调一次用于初始化）
try:
    ToolRegistry.get_instance().on_change(_invalidate_schema_cache)
except Exception:
    pass

# [PERF] 插件工具全量扫描（load_plugin_tools，含 bs4 等重依赖 ~230ms）
# 不再在模块导入时同步执行，改由消费方入口惰性触发：
# - get_builtin_tools_schema()（本文件，已内置）
# - tool_classifier._registry()（权限控制器/危险分类）
# - tool_name_mapper 各 registry 读取点
# 语义等价：任何 ToolRegistry 消费者首次读取前插件必已加载（幂等）。


def get_builtin_tools_schema(
    agent_manager=None, builtin_tools=None, session_id: str = "", *, projection=None
) -> List[Dict]:
    """获取工具的 schema 定义（用于给 LLM 调用，registry 驱动）

    系统插件工具（plugins/system-*/tools/*.py）与第三方插件工具经
    ToolRegistry 注册后自动进入 schema 流；MCP 工具在此动态注入。

    出口统一应用 registry 注册的 schema 过滤器（如 assistant_hub 按
    助手权限档位裁剪）：过滤发生在缓存之后，不污染缓存。

    Args:
        agent_manager: AgentManager 实例，用于动态注入可用子智能体列表
        builtin_tools: BuiltinTools 实例，用于动态注入 MCP 工具 schema
        session_id: 当前会话 id（供过滤器按会话归属解析，空走全局默认）
        projection: 主对话传入的空字典，收集常驻范围。调用方须在权限过滤后执行最终投影。
    """
    global _CACHE_RESULT, _CACHE_TIMESTAMP, _CACHE_VERSION, _CACHE_AGENT_REF, _CACHE_REGISTRY_REF

    _ensure_plugin_tools_loaded()

    # 不同注册表可能有相同版本号。锁内只读写缓存，避免持锁调用插件或会话过滤器。
    _tool_registry = None
    try:
        _tool_registry = ToolRegistry.get_instance()
        current_version = _tool_registry.version()
    except Exception:
        current_version = -1

    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE_RESULT
        if not (
            cached is not None
            and now - _CACHE_TIMESTAMP < _CACHE_TTL
            and _CACHE_VERSION == current_version
            and _tool_registry is not None
            and _CACHE_REGISTRY_REF is not None
            and _CACHE_REGISTRY_REF() is _tool_registry
            and _CACHE_AGENT_REF is agent_manager
        ):
            cached = None
    if cached is not None:
        return _session_schemas(_shallow_clone_schemas(cached), builtin_tools, session_id, projection)

    # 动态获取子智能体名称列表
    subagent_names = []
    if agent_manager and hasattr(agent_manager, "list_subagent_names"):
        try:
            subagent_names = agent_manager.list_subagent_names(include_hidden=True)
        except Exception:
            pass

    # 从 registry 读取全部 schema（深拷贝，避免 description 改写污染注册数据）
    try:
        schemas = _tool_registry.schemas() if _tool_registry is not None else []
    except Exception as e:
        logger.warning(f"[BuiltinTools] 读取 registry schema 失败: {e}")
        schemas = []
        _tool_registry = None

    # 通用动态描述：工具注册时带 metadata.description_builder(subagent_names)->str
    # 即可运行时重写 description（如注入可用角色列表）。主程序不感知具体工具，
    # 也不 import 插件模块（打包环境 plugins/ 是数据目录，包导入不可用）。
    description_builders = {}
    if _tool_registry is not None:
        try:
            for reg in _tool_registry.list():
                builder = (reg.metadata or {}).get("description_builder")
                if callable(builder):
                    description_builders[reg.name] = builder
        except Exception as e:
            logger.warning(f"[BuiltinTools] 读取动态描述构造器失败: {e}")

    for schema in schemas:
        name = schema.get("function", {}).get("name", "")
        if name == "bash":
            schema["function"]["description"] += f"\n\n当前平台: {platform.system()}。"
        elif name == "lsp":
            # 静态文案：不拼已启动 LSP 清单（启停会改 tools 前缀）
            schema["function"]["description"] += "\n\n用 lsp 工具查询当前 LSP 状态。"
        else:
            builder = description_builders.get(name)
            if callable(builder):
                schema["function"]["description"] = builder(subagent_names)

    if _tool_registry is not None and current_version != -1:
        with _CACHE_LOCK:
            _CACHE_REGISTRY_REF = ref(_tool_registry)
            _CACHE_RESULT = schemas
            _CACHE_TIMESTAMP = now
            _CACHE_VERSION = current_version
            _CACHE_AGENT_REF = agent_manager

    return _session_schemas(_copy_schema(schemas, {}), builtin_tools, session_id, projection)


def _snapshot_mcp_manager(builtin_tools):
    if type(builtin_tools) is BuiltinTools and builtin_tools._mcp_manager is None:
        from .mcp_tools import MCPClientManager

        if MCPClientManager._instance is None:
            return None
    # 其他窗口可能刚建立连接。仍由原属性做配置检查和引用计数，兼容插件提供的 owner。
    return builtin_tools.mcp_manager


def _session_schemas(result: List[Dict], builtin_tools, session_id: str, projection=None) -> List[Dict]:
    # 只缓存注册表。每次新建会话快照都重读当前连接，避免复用已关闭服务或漏掉新连接。
    # 工具目录只读取已有连接。首次构造管理器会同步加载 SDK 并启动循环，
    # 却不建立连接。真正的启用和调用入口仍经 mcp_manager 走完整的懒加载。
    if builtin_tools is not None:
        try:
            manager = _snapshot_mcp_manager(builtin_tools)
            mcp_schemas = manager.get_tool_schemas() if manager else None
            if mcp_schemas:
                result.extend(mcp_schemas)
                logger.debug(f"[BuiltinTools] 注入 {len(mcp_schemas)} 个 MCP 工具 schema")
        except Exception:
            pass

    # 对话前 schema 过滤（缓存之后应用，助手权限档位等按 owner 裁剪）
    try:
        ctx: Dict[str, Any] = {"session_id": session_id}
        if projection is not None:
            ctx["tool_projection"] = projection
            # 仅在建立主会话快照时传递接管开关，逐次权限检查不需要读取配置。
            try:
                from ..dependencies import base_settings

                ctx["ai_capability_management"] = base_settings().ai_capability_management.value is True
            except Exception:
                # 配置未就绪也必须继续执行会话权限过滤。
                pass
        result = ToolRegistry.get_instance().apply_schema_filters(result, ctx)
    except Exception as e:
        logger.warning(f"[BuiltinTools] schema 过滤失败，返回全量: {e}")
    return result


def copy_tool_schemas(schemas: List[Dict]) -> List[Dict]:
    """为本次请求复制冻结目录。共用一次 memo，保留跨工具的共享参数和自定义复制协议。"""
    return _copy_schema(schemas, {})


def compact_tool_schemas(schemas: List[Dict], *, is_subagent_call: bool = False) -> List[Dict]:
    """投影本次调用的工具，并把高频编排路径稳定放在 schema 前部。"""
    if not schemas:
        return []
    registry = ToolRegistry.get_instance()
    # 嵌套调用会在审批前后分别复核单项，不为此复制整个注册表。
    if len(schemas) == 1:
        name = schemas[0]["function"]["name"]
        if not is_subagent_call and name == "send_parent":
            return []
        entry = registry.get(name)
        return [] if entry and entry.metadata.get("superseded_by") == name else list(schemas)
    visible = {schema["function"]["name"] for schema in schemas}
    hidden = registry.superseded_names(visible)
    if not is_subagent_call and "send_parent" in visible:
        hidden.add("send_parent")
    projected = [schema for schema in schemas if schema["function"]["name"] not in hidden]
    priority = {
        "programmatic": 0,
        "read": 10,
        "grep": 20,
        "glob": 30,
        "list": 40,
        "edit": 50,
        "multi_edit": 60,
    }
    projected.sort(key=lambda schema: priority.get(schema["function"]["name"], 100))
    return projected


def _shallow_clone_schemas(schemas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """schema 两层浅克隆（O(n) 指针级）：新 list + 每项顶层 dict 克隆 + 其
    "function" 子 dict 克隆，parameters/description 等叶子共享。

    [PERF] 2026-11-19 #12：替换每轮 LLM 调用的全量 deepcopy（35+ 工具规模
    下递归深拷贝是主线程热点）。唯一已知写点（get_builtin_tools_schema 内
    description 注入 / lsp 状态追加 / schema 过滤器裁剪）均落在克隆层，
    不穿透 _CACHE_RESULT 与 registry 原始注册数据；叶子共享依赖约定：
    调用方不得原地改 parameters 等叶子（未来新增写点须同步扩层）。
    """
    out: List[Dict[str, Any]] = []
    for s in schemas:
        if isinstance(s, dict):
            s = dict(s)
            fn = s.get("function")
            if isinstance(fn, dict):
                s["function"] = dict(fn)
        out.append(s)
    return out
