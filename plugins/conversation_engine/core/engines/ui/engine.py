# -*- coding: utf-8 -*-
"""
UI 对话引擎 — 处理桌面 LLM 对话的核心逻辑

从 plugins/conversation_engine/core/chat_engine.py 迁移而来，类名改为 UIEngine。
保留 ChatEngine 别名在 __init__.py 中提供向后兼容。
"""

import copy
import hashlib
import json
import os
import threading
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional

from loguru import logger
from ....dependencies import dispatch

from ...conversation.agent import PermissionResolver
from ...conversation.chat_session import (
    ChatSession,
    SessionManager,
)
from ...conversation.adapters import UIConversationAdapter
from ...conversation.config import ConversationConfig, PermissionStrategy
from ...context.budget import empty_compaction_state
from ...conversation.core import ConversationCore
from ..base import BaseEngine
from ...conversation.message_content import content_to_text, unanswered_team_mail
from ....dependencies import base_tokens
from ...modelmeta.provider_profile import resolve_token_ratio
from ....dependencies import schemas as _schemas_service


_PRESEND_TIMEOUT_MS = 30_000


def _copy_tools(tools: List[Dict]) -> List[Dict]:
    # 热更新时旧服务仍可能在处理前一轮，保留原深拷贝路径。
    clone = getattr(_schemas_service, "copy_tool_schemas", copy.deepcopy)
    return clone(tools)


def _tools_schema_hash(tools: List[Dict]) -> str:
    """沿用完整 JSON 的日志指纹。大目录按批编码，避免同时持有整份宽字符串和 UTF-8。"""
    batch = 32
    if type(tools) is not list or len(tools) <= batch:
        try:
            blob = json.dumps(tools, sort_keys=True, ensure_ascii=False)
        except TypeError, ValueError:
            blob = repr(tools)
        return hashlib.md5(blob.encode("utf-8")).hexdigest()[:8]

    digest = hashlib.md5(b"[")
    for start in range(0, len(tools), batch):
        try:
            group = json.dumps(tools[start : start + batch], sort_keys=True, ensure_ascii=False)
        except TypeError, ValueError:
            # 任一批含非 JSON 类型时，整个目录仍按原来的 repr 计算。
            return hashlib.md5(repr(tools).encode("utf-8")).hexdigest()[:8]
        if start:
            digest.update(b", ")
        digest.update(memoryview(group.encode("utf-8"))[1:-1])
    digest.update(b"]")
    return digest.hexdigest()[:8]


def _restore_tool_order(session, key: tuple, tools: list, pins: set | None) -> list:
    """只持久化顺序指纹。定义、权限、固定项和按需提示始终取当前已过滤的目录。"""
    sid = key[0]
    meta = getattr(session, "metadata", None)
    if not sid or getattr(session, "session_id", None) != sid or not isinstance(meta, dict):
        return tools
    if not tools or len(tools) > 512:
        return tools
    scope = [*key, sorted(pins) if pins is not None else None]
    scope_id = hashlib.sha256(json.dumps(scope).encode()).hexdigest()[:24]
    order = [hashlib.sha256(t["function"]["name"].encode()).hexdigest()[:24] for t in tools]
    if len(set(order)) != len(order):
        return tools
    saved = meta.get("prompt_tool_order_v1")
    if isinstance(saved, dict) and saved.get("scope") == scope_id:
        previous = saved.get("order")
        if (
            isinstance(previous, list)
            and len(previous) == len(order)
            and all(isinstance(item, str) for item in previous)
            and set(previous) == set(order)
        ):
            by_name = dict(zip(order, tools))
            tools = [by_name[item] for item in previous]
            order = previous
    meta["prompt_tool_order_v1"] = {"scope": scope_id, "order": order}
    return tools


class UIEngine(BaseEngine):
    """UI 对话引擎 — 负责组装上下文并驱动 worker。"""

    def __init__(
        self,
        session_manager: SessionManager,
        get_model_config: Callable[[], Dict[str, Any]],
        tool_executor: Optional[Any] = None,
        agent_manager: Any = None,
        get_chat_cards: Callable[[], List[Any]] = None,
        get_memory_context: Optional[Callable[[], str]] = None,
        worker_callbacks: Optional[Dict[str, Callable]] = None,
        api_mode: bool = False,
        backend: Any = None,
        hook_policy_id: Optional[str] = None,
    ):
        self._session_manager = session_manager
        self._get_model_config = get_model_config
        self._tool_executor = tool_executor
        self._agent_manager = agent_manager
        self._get_chat_cards = get_chat_cards
        self._get_memory_context = get_memory_context
        self._backend = backend
        self._callbacks: Dict[str, Callable] = {}
        self._current_agent: Optional[str] = "build"
        self._presend = None
        self._presend_workers: set[dispatch.Worker] = set()
        self._callback_token = None

        # API 模式专用：直接回调（使用同步事件，避免跨线程事件循环问题）
        self._worker_callbacks = worker_callbacks or {}
        self._api_mode = api_mode

        # ===== ConversationCore（聚合 Compactor + PermissionCache + ContextBudgetAllocator）=====
        self._conversation_core = ConversationCore.create(
            get_model_config=get_model_config,
            agent_manager=agent_manager,
            backend=backend,
            session_manager=self._session_manager,
        )

        # ===== ConversationExecutor（统一 Worker 执行）=====
        from ...conversation.executor import ConversationExecutor

        config = ConversationConfig(
            permission_strategy=PermissionStrategy.INTERACTIVE,
            interactive_check_callback=self._check_tool_permission,
            hook_policy_id=hook_policy_id,
        )
        # 热更新不会重新生成旧 dataclass 的 __init__，在实例上标记主对话。
        config.primary_runtime = True
        self._conversation_executor = ConversationExecutor(
            core=self._conversation_core,
            config=config,
            tool_executor=tool_executor,
            agent_manager=agent_manager,
        )

        # ===== UIConversationAdapter（会话事件转发）=====
        self._adapter = UIConversationAdapter(
            core=self._conversation_core,
            executor=self._conversation_executor,
        )

        # ===== 工具 schema 会话级快照：会话内完全冻结，保证 tools 前缀稳定 =====
        # 动机：tools 在请求前缀最外层，服务端 prompt cache 按前缀匹配；
        # 每轮从活注册表聚合 → 工具热重载即击穿整段缓存。
        # 冻结粒度：换会话 / 换 agent / 进出团队才换代（见 _tools_snapshot_key）。
        # 插件工具增删改、MCP 启停一律不换代：新增工具由 PluginChanged hook
        # 注入 schema + tool_execute 中转调用，移除工具调用时返 Unknown tool。
        self._tools_snapshot: Optional[Dict[str, Any]] = None
        self._tools_snapshot_lock = threading.Lock()
        self._recent_tool_snapshots = OrderedDict()
        # token 计算缓存（count_tools_tokens 要跑分词）：键 = (快照指纹, 模型, 校正比)
        self._tools_schema_cache: Dict[str, Any] = {
            "key": None,
            "timestamp": 0.0,
            "tokens": None,
        }

        # ===== Adapter 信号 → UIEngine 回调 =====
        self._adapter.content_received.connect(lambda p: self._emit("content_received", p))
        self._adapter.reasoning_content_received.connect(lambda p: self._emit("reasoning_content_received", p))
        self._adapter.thinking_started.connect(lambda: self._emit("thinking_started"))
        self._adapter.output_phase_finished.connect(lambda phase: self._emit("output_phase_finished", phase))
        self._adapter.tool_call_started.connect(lambda i, n, a, r: self._emit("tool_call_started", i, n, a, r))
        self._adapter.tool_args_updated.connect(lambda i, n, p: self._emit("tool_args_updated", i, n, p))
        self._adapter.tool_result_received.connect(lambda i, n, a, r: self._emit("tool_result_received", i, n, a, r))
        self._adapter.question_asked.connect(lambda i, q, e: self._emit("question_asked", i, q, e))
        self._adapter.permission_approval_requested.connect(self._on_permission_approval_requested)
        self._adapter.stream_finished.connect(lambda r: self._on_worker_finished(r))
        self._adapter.messages_updated.connect(lambda ms: self._emit("messages_updated", ms))
        self._adapter.queued_user_injected.connect(lambda c: self._emit("queued_user_injected", c))
        self._adapter.error_occurred.connect(lambda e: self._on_error(e))
        self._adapter.retry_status.connect(lambda *a: self._emit("retry_status", *a))
        self._adapter.retry_resolved.connect(lambda: self._emit("retry_resolved"))
        self._adapter.stream_started.connect(lambda: self._emit("stream_started"))
        self._adapter.context_updated.connect(lambda tc, lim, fa=False: self._emit("context_updated", tc, lim, fa))
        self._adapter.context_activity.connect(lambda event: self._emit("context_activity", event))
        self._adapter.context_checkpoint.connect(lambda checkpoint: self._emit("context_checkpoint", checkpoint))

        # 调用父类构造
        super().__init__(self._conversation_core, self._conversation_executor)

    # ========== 向后兼容属性 ==========

    @property
    def _permission_cache(self):
        """向后兼容：权限缓存已移至 ConversationCore"""
        return self._conversation_core.permission_cache

    @property
    def _current_worker(self):
        """向后兼容：Worker 已由 ConversationExecutor 管理"""
        return getattr(self._conversation_executor, "_current_worker", None)

    # ========== 属性访问（正式接口）==========

    @property
    def current_agent(self) -> str:
        """获取当前 Agent"""
        return self._current_agent or "build"

    def set_current_agent(self, value: str):
        """设置当前 Agent"""
        self._current_agent = value

    @property
    def session_manager(self) -> SessionManager:
        return self._session_manager

    @property
    def is_streaming(self) -> bool:
        return self._presend is not None or super().is_streaming

    def _invalidate_request(self):
        self._callback_token = None
        if self._presend is not None:
            worker, done = self._presend
            self._presend = None
            if worker in self._presend_workers:
                worker.requestInterruption()
            done.set()

    def cancel_streaming(self):
        self._invalidate_request()
        # cancel_worker 会摘除 _current_worker，先落一次本轮缓存统计再取消
        self._save_cache_stats()
        super().cancel_streaming()

    def stop(self, timeout_ms: Optional[int] = None) -> List[Dict]:
        self._invalidate_request()
        self._save_cache_stats()
        return super().stop(timeout_ms)

    def cleanup(self):
        self._invalidate_request()
        super().cleanup()

    def set_streaming(self, value: bool):
        """设置流式状态（已由 ConversationExecutor 管理，忽略手动设置）"""
        pass

    def get_context_usage(self) -> tuple:
        """获取上下文使用情况（用于兼容性）"""
        return (0, 0)

    def get_current_session(self):
        """实现 BaseEngine 接口 — 获取当前会话"""
        return self._session_manager.get_current_session()

    # ========== Agent 管理 ==========

    def _get_agent_manager(self):
        return self._agent_manager

    def set_session_manager(self, session_manager):
        """Update the session manager reference (used when session is archived)."""
        if self._session_manager is not session_manager:
            if self.is_streaming:
                self.stop(timeout_ms=400)
            else:
                self._invalidate_request()
        self._session_manager = session_manager
        # 🔧 修复：同步 ConversationCore 的 session_manager 引用
        # 否则 ConversationExecutor.execute() 会通过 ConversationCore 读到旧的 session_manager
        if hasattr(self, "_conversation_core"):
            self._conversation_core.session_manager = session_manager

    # ========== 权限检查 ==========

    def _check_tool_permission(self, tool_name: str, arguments: dict) -> str:
        if tool_name in getattr(self, "_excluded_tools", ()):
            return "deny"
        result = self._resolve_tool_permission(tool_name, arguments)
        if not getattr(self, "_interactive_permissions", True) and result != "allow":
            return "deny"
        return result

    def _resolve_tool_permission(self, tool_name: str, arguments: dict) -> str:
        # 团队工具无条件放行
        # 团队工具在 schema 层已按 is_in_team 过滤（get_agent_tools_schema），
        # 仅团队成员可见。因此到执行层的工具调用必然来自团队成员，
        # 无需再经过工具开关和 Agent 权限检查，直接放行。
        # 与角色裁剪互补：schema 层还按 agent 静态 permission/tools 裁 deny
        # （resolve_denied_tools），运行态权限仍由本函数实时拦，两层不重叠。
        from ....dependencies import tools_registry

        if tool_name in tools_registry().team_only_tools():
            return "allow"
        # ========== 工具开关过滤（优先于 Agent 权限检查） ==========
        # 前移至此以接入 PermissionStrategy.INTERACTIVE 的 ask/deny 对话框机制。
        # 此前在 ToolExecutor 中检查，"ask" 只能返回错误文本，无法弹出确认对话框。
        # 数据源：per-window controller (多窗口隔离) → 兜底：全局 Settings
        check_name = tool_name
        if tool_name.startswith("mcp__"):
            parts = tool_name.split("__", 2)
            check_name = parts[2] if len(parts) > 2 else tool_name

        controller = None
        if self._backend is not None:
            controller = getattr(self._backend, "tool_permission_controller", None)

        # 会话级团队角色（metadata.agent）：成员会话的权限属于会话自身，不能依赖
        # 窗口级 controller 的 active 层——同窗口其它会话绑定/切换角色会覆盖它，
        # 让后台运行中的会话（建团开成员会话时尤甚）工具短暂被误禁。
        session_role = ""
        try:
            from ....dependencies import tools_team_members

            _sess = self._session_manager.get_current_session() if self._session_manager is not None else None
            if _sess is not None:
                session_role = str(tools_team_members.session_agent(_sess) or "")
        except Exception:
            session_role = ""

        policies: Dict[str, str] = {}
        use_controller_layer = False
        if controller is not None:
            active_agent = str(controller.get_active_agent_name() or "")
            engine_role = str(self._current_agent or "")
            # 窗口 controller 的 active 层属于当前绑定会话：与引擎角色一致或处于
            # 用户模式（无激活角色，active==user 偏好）时可用；否则退回用户偏好层。
            use_controller_layer = (not active_agent) or active_agent == engine_role
            if use_controller_layer:
                toggles = controller.get_toggles()
                behavior = controller.get_behavior()
            else:
                toggles = controller.get_user_toggles()
                behavior = controller.get_user_behavior()
                policies = controller.get_user_tool_policies()
        else:
            # 兜底：全局 Settings（API 模式等无 controller 的场景）
            from ....dependencies import base_settings

            settings = base_settings()
            toggles = dict(settings.tool_toggles.value)
            behavior = settings.tool_off_behavior.value
            policies = dict(settings.tool_permission_policy.value)

        is_enabled = toggles.get(check_name, True)
        if not is_enabled:
            # per-tool 关闭策略优先，缺失回退全局 behavior（ask/deny 由 INTERACTIVE 策略驱动对话框）
            from ....dependencies import tool_permission_controller

            policy = tool_permission_controller.resolve_tool_off_policy(
                check_name,
                controller if use_controller_layer else None,
                policies,
                behavior,
            )
            logger.info(f"[ToolToggle] tool={tool_name} check_name={check_name} enabled=False policy={policy}")
            return policy
        # ★ T28：UI 显式开启（用户调整过该工具）→ UI 为准，放行（跳过模板 deny）
        # 与子智能体 _check_ui_tool_permission 语义一致："UI 覆盖模板"
        # 本地同名工具的显式开启不能代替 MCP 工具的角色授权。
        if (
            controller is not None
            and use_controller_layer
            and check_name == tool_name
            and controller.is_user_modified(check_name)
        ):
            logger.debug(f"[ToolToggle] tool={tool_name} 用户显式开启，放行（覆盖模板）")
            return "allow"
        # ========== 工具开关过滤结束 ==========

        agent_manager = self._get_agent_manager()
        if not agent_manager or not self._current_agent:
            return "allow"

        # ★ 方案 B：agent 模板仅在 agent 命令激活时拦截。
        # 用户点「↺ 恢复」(restore_user) / 未激活 agent 时，权限完全由
        # UI 开关(user toggles)控制，不再受 _current_agent(团队角色 /
        # UI 切换角色)的 permission 模板限制——否则恢复后执行行为与
        # agent 激活期间一致，用户感觉"权限控制没生效"。
        # 例外：团队会话自带角色（session_role 非空）→ 始终按本会话角色模板判定，
        # 不受窗口 controller 当前激活角色/用户模式切换影响。
        if not session_role and controller is not None:
            if not controller.is_agent_active() or not use_controller_layer:
                return "allow"

        try:
            agent = agent_manager.get_agent(self._current_agent)
            if not agent:
                logger.warning(f"[_check_tool_permission] Agent not found: {self._current_agent}")
                return "allow"

            perm_resolver = PermissionResolver(agent.permission, {}, agent.tools)
            result = perm_resolver.resolve(tool_name)
            # 每次工具调用都会走这里：allow 是常态，降 DEBUG；deny/ask 才留 INFO。
            _perm_log = logger.debug if result == "allow" else logger.info
            _perm_log(
                f"[_check_tool_permission] agent={self._current_agent}, tool={tool_name}, result={result}"
            )

            # 权限参数提取由工具插件声明（metadata）驱动，主程序不写死工具名；
            # 统一走 registry.permission_resolve_args（与子智能体/CLI 同口径）
            try:
                from ....dependencies import tools_registry

                _mode, _arg = tools_registry().permission_resolve_args(tool_name, arguments)
            except Exception:
                _mode, _arg = "plain", ""
            if _mode == "task":
                return perm_resolver.resolve_task(_arg)
            if _arg:
                return perm_resolver.resolve(tool_name, _arg)
            return perm_resolver.resolve(tool_name)

        except Exception as e:
            logger.warning(f"[ChatEngine] Permission check error: {e}")
            return "allow"

    def _on_permission_approval_requested(self, tool_call_id: str, tool_name: str, arguments: dict):
        if not getattr(self, "_interactive_permissions", True):
            self.deny_tool_permission(tool_call_id, "本轮不支持交互审批")
            return
        self._emit("permission_approval_requested", tool_call_id, tool_name, arguments)

    def approve_tool_permission(self, tool_call_id: str, auto_allow: bool = False, session_allow: bool = False):
        """批准工具权限请求（转发给 Worker）"""
        worker = getattr(self._conversation_executor, "_current_worker", None)
        if worker:
            return worker.approve_permission(tool_call_id, auto_allow, session_allow)
        else:
            # 流已结束（executor 置 worker=None）或 _current_worker 被摘除时，
            # 原实现静默 return；显式告警让"点了没反应"可排障（S4）
            logger.warning(f"[Permission] 无法投递 approve：worker 不存在 id={tool_call_id}")
            return False

    def deny_tool_permission(self, tool_call_id: str, reason: str = ""):
        worker = getattr(self._conversation_executor, "_current_worker", None)
        if worker:
            return worker.deny_permission(tool_call_id, reason)
        else:
            logger.warning(f"[Permission] 无法投递 deny：worker 不存在 id={tool_call_id}")
            return False

    def decide_tool_permission(self, tool_call_id: str, decision: str, remember: str = "", reason: str = "") -> bool:
        """结构化审批决策回传（替代文本标签反解析）。

        - decision="allow" + remember="tool"    → 仅当前工具调用放行（不写缓存）
        - decision="allow" + remember="round"   → 本轮对话内不再询问
        - decision="allow" + remember="session" → 本次会话内不再询问
        - decision="deny"                        → 拒绝（可带 reason 回填给模型）
        非法 decision 一律按 deny 处理（安全默认：不因参数异常而放行）。
        """
        if decision == "allow":
            return self.approve_tool_permission(
                tool_call_id,
                auto_allow=(remember == "round"),
                session_allow=(remember == "session"),
            )
        return self.deny_tool_permission(tool_call_id, reason)

    # ========== 回调管理 ==========

    def set_callback(self, event: str, callback: Callable):
        self._callbacks[event] = callback

    def clear_callbacks(self):
        """清除所有 UI 回调，防止异步回调访问已销毁的 widget"""
        self._callbacks.clear()

    def _emit(self, event: str, *args, **kwargs):
        # API 模式优先使用 _worker_callbacks
        callback = self._callbacks.get(event)
        if not callback and self._api_mode:
            callback = self._worker_callbacks.get(event)

        if callback:
            callback(*args, **kwargs)

    # ========== Agent 切换 ==========

    def switch_agent(self, agent_name: Optional[str]):
        agent_manager = self._get_agent_manager()
        if agent_name is None or agent_name.lower() in ("default", "通用"):
            self._current_agent = "build"
            self._invalidate_session_system_prompt_cache()
            logger.info("[ChatEngine] Switched to default agent: build")
            self._emit("agent_switched", "build")
            return

        agent = agent_manager.get_agent(agent_name)
        if not agent:
            logger.warning(f"[ChatEngine] Agent not found: {agent_name}")
            return

        self._current_agent = agent_name
        # 🔧 修复：切换智能体时必须清空当前 session 的 system_prompt 缓存，
        # 否则下次 build_messages 会复用旧 agent 的 prompt（包括 BuildSystemPrompt hook 注入的身份定义）
        self._invalidate_session_system_prompt_cache()
        logger.info(f"[ChatEngine] Switched to agent: {agent_name}")
        self._emit("agent_switched", agent_name)

    def _invalidate_session_system_prompt_cache(self):
        """清空当前 session 的 system_prompt 缓存，强制下次重建

        当智能体切换、agent 配置变更、hook 配置变更时调用，
        避免 BuildSystemPrompt hook 注入的旧 agent 身份定义残留。
        """
        try:
            session = self._session_manager.get_current_session()
            if session is None:
                return
            session.system_prompt = ""
            if hasattr(session, "_system_prompt_agent"):
                session._system_prompt_agent = ""
            logger.debug(f"[ChatEngine] Invalidated system_prompt cache for session {session.session_id}")
        except Exception as e:
            logger.warning(f"[ChatEngine] Failed to invalidate system_prompt cache: {e}")

    # ========== 工具 schema 快照（会话内冻结）==========

    def _tools_snapshot_key(self, session_id: str) -> tuple:
        """快照键：只含用户显式切换的状态，**故意不含 registry 版本**。

        冻结语义（见 get_session_tools_schema）：插件工具增删改、热重载、
        MCP 启停一律不换代，保证 tools 前缀稳定、服务端 KV 缓存可复用。
        新工具经 PluginChanged hook 注入 schema + tool_execute 中转调用。
        换会话 / 换 agent / 进出团队属显式动作，换代可接受（system prompt
        本身也变了，缓存段本来就会断）。
        """
        in_team = False
        sid_key = str(session_id or "")
        if sid_key:
            try:
                from ....dependencies import teams

                in_team = teams().is_team_member(sid_key)
            except Exception:
                in_team = False
        if not in_team:
            builtin_tools = getattr(self._tool_executor, "_builtin_tools", None) if self._tool_executor else None
            window_id = getattr(builtin_tools, "_team_window_id", "") if builtin_tools else ""
            if window_id:
                try:
                    from ....dependencies import teams

                    in_team = teams().is_team_member(window_id)
                except Exception:
                    pass
        return (session_id, self._current_agent or "", bool(in_team))

    def _aggregate_tools(self, session_id: str) -> tuple[List[Dict], dict]:
        """聚合工具 schema（含 MCP/LSP/subagent 动态注入 + schema 过滤器）"""
        builtin_tools = getattr(self._tool_executor, "_builtin_tools", None) if self._tool_executor else None
        agent_manager = self._get_agent_manager()
        projection = {}
        if self._current_agent and agent_manager is None:
            return [], projection
        if self._current_agent:
            schemas = agent_manager.get_agent_tools_schema(
                self._current_agent,
                builtin_tools=builtin_tools,
                session_id=session_id,
                projection=projection,
            )
        else:
            schemas = _schemas_service.get_builtin_tools_schema(
                agent_manager, builtin_tools=builtin_tools, session_id=session_id, projection=projection
            )
            if not self._tools_snapshot_key(session_id)[2]:
                from ....dependencies import tools_registry

                team_only = tools_registry().team_only_tools()
                schemas = [s for s in schemas if s["function"]["name"] not in team_only]
            schemas = _schemas_service.compact_tool_schemas(schemas)
        return schemas, projection

    def _get_tools_snapshot(self, session_id: str) -> Dict[str, Any]:
        """取（或建立）当前会话的工具 schema 快照，返回快照字典（调用方只读）"""
        key = self._tools_snapshot_key(session_id)
        snap = getattr(self, "_tools_snapshot", None)
        if snap is not None and snap.get("key") == key:
            return snap
        lock = getattr(self, "_tools_snapshot_lock", None)
        if lock is None:
            self._tools_snapshot_lock = lock = threading.Lock()
        with lock:
            snap = getattr(self, "_tools_snapshot", None)
            if snap is not None and snap.get("key") == key:
                return snap
            # 每个会话仅保留一份，角色或团队变化时丢弃该会话旧版本。
            # 未分配 ID 的临时对话不能跨切换复用。
            recent = getattr(self, "_recent_tool_snapshots", None)
            if recent is None:
                self._recent_tool_snapshots = recent = OrderedDict()
            cached = recent.pop(session_id, None)
            if snap is not None and snap["key"][0] and snap["key"][0] != session_id:
                recent[snap["key"][0]] = snap
                if len(recent) > 7:
                    recent.popitem(last=False)
            if cached is not None and cached["key"] == key:
                self._tools_snapshot = cached
                return cached
            from ....dependencies import tool_loading
            from ....dependencies import base_settings

            cfg = base_settings()
            catalog = self._aggregate_tools(session_id)
            schemas, projection = catalog if isinstance(catalog, tuple) else (catalog, {})
            direct = projection.get("direct")
            tools = tool_loading.conversation_tools(
                schemas, settings=cfg, direct_names=direct, allow_mcp=projection.get("allow_mcp", True)
            )
            pins = tool_loading.pinned_names(cfg) if cfg.tool_loading.value == "auto" or direct is not None else None
            manager = getattr(self, "_session_manager", None)
            if manager is not None and session_id:
                session = manager.get_current_session()
                tools = _restore_tool_order(session, key, tools, pins)
            snap = {"key": key, "tools": tools, "hash": _tools_schema_hash(tools), "pins": pins}
            self._tools_snapshot = snap
            logger.info(
                f"[ToolsSchema] 快照建立 snap={snap['hash']} tools={len(tools)} "
                f"agent={self._current_agent or '(default)'} session={session_id[:8] or '(none)'}"
            )
            return snap

    def _model_tools_snapshot(self, session_id: str, llm_config: Optional[Dict]) -> Dict[str, Any]:
        from ....dependencies import tool_loading

        snap = self._get_tools_snapshot(session_id)
        cache = snap.setdefault("_budget_cache", {})
        tools = tool_loading.fit_tool_budget(snap["tools"], llm_config or {}, snap.get("pins"), snapshot_cache=cache)
        if tools is snap["tools"]:
            return snap
        # 按投影对象复用指纹。预发送线程与用量快照并发时只替换完整记录。
        cached = cache.get("fingerprint")
        if not cached or cached[0] is not tools:
            cache["fingerprint"] = cached = tools, _tools_schema_hash(tools)
        return {**snap, "tools": tools, "hash": cached[1]}

    def get_session_tools_schema(self, session_id: str = "", llm_config: Optional[Dict] = None) -> List[Dict]:
        """本轮发送用工具 schema（会话内冻结）。

        冻结动机：tools 是请求前缀最外层，任何变动都会击穿服务端 prompt cache。
        插件工具增删改、热重载、MCP 启停均不影响快照——新工具经 PluginChanged
        hook 注入 schema 后用 tool_execute 中转调用，调用时按注入的最新 schema 传参。
        同一窗口保留最近 8 个会话，切 agent / 进出团队时重新建立（_tools_snapshot_key）。
        角色裁剪（agent.permission/tools → denied）只读静态配置，同一 key 下
        结果确定，不会让同一会话的快照内容漂移。
        """
        snap = self._model_tools_snapshot(session_id, llm_config)
        return _copy_tools(snap["tools"])

    # ========== 消息发送 ==========

    def send_message(self, user_text: str, *args, **kwargs) -> bool:
        """发送用户消息（非阻塞：hooks + build_messages 在后台线程执行，主线程处理 UI 事件）

        主线程快速验证后启动预处理任务，等待期间继续处理主队列
        → 主线程继续 executor.execute()。
        """
        if self.is_streaming:
            logger.warning("[ChatEngine] Already streaming, ignoring new message")
            return False

        session = self._session_manager.get_current_session()
        if not session:
            logger.error("[ChatEngine] No current session")
            return False

        # 上一轮的排队信号在本轮预处理的嵌套事件循环中也可能送达。
        self._callback_token = None
        # 每次派发重新读取，后台任务的限制不能延续到下一轮。
        guidance = kwargs.pop("_turn_guidance", "")
        self._excluded_tools = frozenset(kwargs.pop("_excluded_tools", ()))
        self._interactive_permissions = kwargs.pop("_interactive_permissions", True)
        llm_config = kwargs.pop("_llm_config", None) or self._get_model_config()
        if not llm_config:
            logger.error("[ChatEngine] No LLM config available")
            self._emit("error", "配置无效，请检查模型设置")
            return False

        # ---- 提取多模态内容（含图片的 _user_content），用于 session 存储和 LLM 消息构建 ----
        _user_content = kwargs.pop("_user_content", None)
        content_to_store = _user_content or user_text

        # ---- 提取图片附件路径（仅用户主动上传的图片，供 session 标记 + UI 预览）----
        _image_attachments = kwargs.pop("_image_attachments", None)

        # ---- 提取原始输入元数据（全量附件 + 占位符正文，供撤回保真回填）----
        _input_attachments = kwargs.pop("_input_attachments", None)
        _raw_input_text = kwargs.pop("_raw_input_text", None)
        session_refs = kwargs.pop("_session_refs", None)

        # ---- 提取 hook_event 标记（团队任务邮件等），写入 session 消息时打标 ----
        hook_event = kwargs.pop("_hook_event", None)
        delivery_id = kwargs.pop("_delivery_id", None)
        hook_injected = kwargs.pop("_hook_injected", False)

        # ---- 提取 ephemeral 标记（交接自动继续等系统触发：不写 session、不渲染气泡）----
        _ephemeral = bool(kwargs.pop("_ephemeral", False))
        internal = kwargs.pop("_session_input", None) if _ephemeral else None

        # ---- 主线程准备 context（无 I/O，纯数据组装） ----
        _session_id = session.session_id if session else ""
        get_session_workdir = getattr(self._backend, "get_session_workdir", None) if self._backend else None
        _window_workdir = (
            get_session_workdir(_session_id)
            if _session_id and callable(get_session_workdir)
            else (self._backend.tool_executor.get_workdir() if self._backend and self._backend.tool_executor else None)
        )
        if not _window_workdir:
            _window_workdir = os.getcwd()
        hook_mgr = getattr(self._backend, "hook_manager", None) if self._backend else None

        # 预构建 hook context dicts（主线程，快速；实际 hook 执行在 worker 线程）
        if internal:
            hook_mgr = None
        user_prompt_ctx = {"message": user_text, "session_id": _session_id} if hook_mgr else None

        pre_user_ctx = None
        if hook_mgr:
            worktree_ctx = {}
            try:
                if self._backend:
                    worktree_ctx = self._backend._build_worktree_context_dict(_session_id) or {}
            except Exception:
                pass
            # ⚠️ metadata.pop 必须在主线程（避免与 worker 线程竞态）
            pending_cmd = session.metadata.pop("_pending_command", None) if session else None
            pending_skill = session.metadata.pop("_pending_skill", None) if session else None
            # 从本条消息取得，不让排队、系统插话或已删除的引用串到下一轮。
            from ...context.session_reference import reference_ids

            pending_session_refs = reference_ids(session_refs) if session_refs else []
            pre_user_ctx = {
                "message": user_text,
                "session_id": _session_id,
                "current_role": "primary",
                **worktree_ctx,
            }
            if pending_cmd:
                pre_user_ctx["pending_command"] = pending_cmd
            if pending_skill:
                pre_user_ctx["pending_skill"] = pending_skill
            if pending_session_refs:
                pre_user_ctx["pending_session_refs"] = pending_session_refs

        post_user_ctx = {"message": user_text, "session_id": _session_id} if hook_mgr else None
        if post_user_ctx and _user_content is not None and _user_content != user_text:
            post_user_ctx["user_content"] = _user_content

        # ---- 启动后台 Worker：hooks + build_messages ----
        worker = _PreSendWorker(
            hook_mgr=hook_mgr,
            session=session,
            user_text="" if internal else user_text,
            content_to_store=content_to_store,
            user_prompt_ctx=user_prompt_ctx,
            pre_user_ctx=pre_user_ctx,
            post_user_ctx=post_user_ctx,
            llm_config=llm_config,
            adapter=self._adapter,
            current_agent=self._current_agent,
            window_workdir=_window_workdir,
            agent_manager=self._get_agent_manager(),
            tool_executor=self._tool_executor,
            tools_provider=lambda sid: self._model_tools_snapshot(sid, llm_config),
            hook_event=hook_event,
            team_mail=kwargs.pop("_team_mail", None),
            delivery_id=delivery_id,
            hook_injected=hook_injected,
            image_attachments=_image_attachments,
            input_attachments=_input_attachments,
            turn_id=kwargs.pop("_turn_id", None),
            raw_input_text=_raw_input_text,
            session_refs=session_refs,
            ephemeral=_ephemeral,
        )
        # 允许调用者在等待预处理时处理取消、切换会话和其他任务。
        done = threading.Event()
        pending = (worker, done)
        self._presend = pending

        # 用户问题在后台预处理期间就已写入会话，不能等网络响应才保存。
        def on_user_added():
            if self._presend is pending and self.get_current_session() is session:
                self._emit("user_added", session)

        worker.user_added.connect(on_user_added)
        self._presend_workers.add(worker)

        def release_worker():
            self._presend_workers.discard(worker)
            done.set()

        worker.finished.connect(release_worker)
        try:
            worker.start()
            if dispatch.is_owner_thread():
                completed = dispatch.wait_for(done.is_set, _PRESEND_TIMEOUT_MS)
            else:
                completed = done.wait(_PRESEND_TIMEOUT_MS / 1000)
            if self._presend is not pending or self.get_current_session() is not session:
                return False
            if not completed and worker.isRunning():
                worker.requestInterruption()
                logger.error(f"[ChatEngine] PreSendWorker timeout after {_PRESEND_TIMEOUT_MS}ms, aborting send")
                self._emit("error", f"消息预处理超时（{_PRESEND_TIMEOUT_MS // 1000}s），已中止本次发送")
                return False
            if worker._error:
                logger.error(f"[ChatEngine] PreSendWorker failed: {worker._error}")
                self._emit("error", f"消息预处理失败: {worker._error}")
                return False

            if self._backend and hook_mgr:
                self._backend._hook_messages_updated.emit()
            if self._presend is not pending or self.get_current_session() is not session:
                return False
            self._presend = None
            if internal:
                from ....session_events import valid

                ticket, fragments = internal
                if not valid(ticket, _session_id):
                    return False
                worker._messages.extend(fragments)
                return self._start_worker(worker._messages, llm_config, worker._available_tools, ticket=ticket)
            if self._excluded_tools:
                blocked = self._excluded_tools
                worker._available_tools = [
                    t for t in worker._available_tools
                    if t.get("function", {}).get("name") not in blocked and t.get("name") not in blocked
                ]
            if guidance:
                # 不修改会话缓存的 system_prompt，避免影响后续桌面轮次。
                messages = worker._messages
                if messages and messages[0].get("role") == "system":
                    messages[0] = {**messages[0], "content": (messages[0].get("content") or "") + "\n\n" + guidance}
                else:
                    messages.insert(0, {"role": "system", "content": guidance})
            return self._start_worker(worker._messages, llm_config, worker._available_tools)
        finally:
            if self._presend is pending:
                self._presend = None

    # ========== 消息构建 ==========

    def _build_messages(
        self,
        session: ChatSession,
        llm_config: Dict,
    ) -> List[Dict]:
        """委托给 ContextBudgetAllocator 构建消息"""
        from ....dependencies import tool_loading

        snapshot = self._get_tools_snapshot(session.session_id)
        return self._conversation_core.context_builder.build_messages(
            session=session,
            llm_config=llm_config,
            current_agent=self._current_agent,
            tool_guidance=tool_loading.discovery_rule(snapshot),
        )

    def get_context_usage_snapshot(
        self,
        session: Optional[ChatSession] = None,
        llm_config: Optional[Dict] = None,
        api_prompt_tokens: int = 0,
        api_message_count: int = 0,
        from_api: Optional[bool] = None,
    ) -> Dict[str, int]:
        """上下文用量快照。

        from_api 为三态：
            True  → api_prompt_tokens 来自 API usage，直接作为权威占用值
            False → 来自本地估算（口径与全量消息数不匹配，不能当权威值）
            None  → 未知（历史会话老记录），按 True 处理
        """
        session = session or self._session_manager.get_current_session()
        llm_config = llm_config or self._get_model_config()
        if not session or not llm_config:
            return {
                "used_tokens": 0,
                "budget_tokens": 0,
                "percent": 0,
                "compaction": empty_compaction_state(),
                "normal_tokens": 0,
                "compacted_tokens": 0,
                "breakdown": [],
                "pruned_tokens": 0,
            }

        # 快速路径：直接用 session.messages + system prompt 算 token
        # 不走 _build_messages → build_messages → compactor.compact 全流程，
        # 避免在主线程上阻塞 UI 事件循环（anyio.run(to_thread.run_sync, compactor.compact)）。
        # session.system_prompt 已在 context_builder.build_messages 中缓存，
        # session.messages 由 _on_messages_updated → set_messages 更新，两者都是现成的。
        system_prompt = getattr(session, "system_prompt", "") or ""
        # 若 session 尚未缓存 system prompt（如刚创建、尚未 build_messages），
        # 主动从 agent_manager 取当前 agent 的 system prompt，确保「系统提示」类别
        # 始终被统计并显示，避免系统提示既不出现在 breakdown 也不计入总量。
        if not system_prompt:
            try:
                am = self._get_agent_manager()
                if am:
                    # 构建 extra_context，与 context_builder.build_messages 行为一致
                    # （否则 ProjectNotesHook 等依赖 project_root/project_name 的 hook 会拿到空值）
                    extra_context: Dict[str, Any] = {}
                    try:
                        sid = str(getattr(session, "session_id", "") or "")
                        get_workdir = getattr(self._backend, "get_session_workdir", None) if self._backend else None
                        if sid and callable(get_workdir):
                            extra_context["project_root"] = get_workdir(sid) or ""
                        elif self._tool_executor and hasattr(self._tool_executor, "get_workdir"):
                            extra_context["project_root"] = self._tool_executor.get_workdir() or ""
                        get_project = getattr(self._backend, "get_session_project", None) if self._backend else None
                        if sid and callable(get_project):
                            extra_context["project_name"] = get_project(sid) or ""
                        elif self._backend and hasattr(self._backend, "current_project"):
                            extra_context["project_name"] = self._backend.current_project or ""
                        # session_id 必须透传：assistant_hub 等插件按它解析会话级助手，
                        # 缺了会按主助手构建；而本方法会把结果缓存回 session.system_prompt，
                        # 后续 build_messages 命中缓存 → 选中的助手身份被主助手顶掉。
                        if sid:
                            extra_context["session_id"] = sid
                    except Exception:
                        pass
                    system_prompt = (
                        am.get_agent_system_prompt(
                            self._current_agent,
                            is_subagent_call=False,
                            extra_context=extra_context,
                        )
                        or ""
                    )
                    # 缓存回 session，与 context_builder.build_messages 行为一致
                    if system_prompt and not getattr(session, "system_prompt", ""):
                        try:
                            session._system_prompt_workdir = str(extra_context.get("project_root") or "")
                            session.system_prompt = system_prompt
                        except Exception:
                            pass
            except Exception:
                system_prompt = ""
        from ....dependencies import tool_loading

        sid = str(getattr(session, "session_id", "") or "")
        # 预算裁剪保留搜索和中转入口。统一缓存命中时无需重复对工具分词。
        frozen = self._get_tools_snapshot(sid)
        if rule := tool_loading.discovery_rule(frozen):
            system_prompt = f"{system_prompt}\n\n{rule}" if system_prompt else rule
        model = str(llm_config.get("模型名称", "gpt-4o") or "gpt-4o")
        # 本地估算校正系数（除数）：服务商能力 > app.config 覆盖 > 模型名兜底
        ratio = resolve_token_ratio(llm_config, model)
        from ....registries.context_policy_registry import ContextPolicyRegistry

        policy_registry = ContextPolicyRegistry.get_instance()
        project_request = policy_registry.projects_requests()
        # Codex 圆环按有效窗口计算，包含系统提示和工具定义。
        budget_tokens = max(1, self._conversation_core.context_builder.get_context_budget(llm_config))
        if project_request:
            resolver = policy_registry.get_budget_resolver()
            try:
                resolved = resolver.resolve(llm_config, system_prompt) if resolver else None
                if resolved is not None:
                    budget_tokens = max(1, int(resolved.window_tokens or resolved.budget))
            except Exception as exc:
                logger.debug(f"[UIEngine] 上下文预算解析失败，使用内置预算: {type(exc).__name__}")

        if api_message_count > len(session.messages):
            # 撤回或分支已越过上次请求的计量边界。
            api_prompt_tokens = 0
        tools_key = frozen["key"]

        # [PERF] 快照级缓存：键含消息版本/模型/权威值/系统提示/预算，命中即返回拷贝。
        # 背景：下方 project_for_ui（全量消息过 8 层 tier）+ 逐条 token 估算 +
        # breakdown 重算全部在主线程；消费方 _refresh_context_usage_indicator
        # 每轮落定/每工具结果后都调（500ms 节流只限频不限量），长会话线性劣化。
        # session._messages_version 由 set_messages/append 等写入口 bump，
        # 键不匹配即失效，无 TTL 也正确；校准因子 EMA 写回属副作用，同版本
        # 重复调用跳过无碍（同一观测不二次并入）。
        # ⚠ budget_tokens / ratio 必须入键：二者来自 llm_config（用户改「上下文长度」/
        # 声明_上下文长度），与消息版本、模型名、系统提示都不挂钩。漏掉会让改配置后
        # 未发新消息时永久命中旧快照，圆环预算停在旧值，只有新建标签页（新 engine →
        # 空缓存）才恢复（2026-11-16 用户实测）。
        _cache_key = (
            id(session),
            getattr(session, "_messages_version", 0),
            model,
            api_prompt_tokens,
            from_api,
            api_message_count,
            tools_key,
            len(session.messages),
            hash(system_prompt),
            budget_tokens,
            ratio,
        )
        # [B3] 命中读走 hooks/UI 统一 store（键与 usage.py 同构）：同状态
        # 的 hook 取用不再迫使 UI 侧失效重算，反之亦然。
        from ...context.usage import _unified_snap_store, _unified_snapshot_key, _store_snapshot

        _unified_key = _unified_snapshot_key(
            session,
            llm_config,
            backend=self._backend,
            api_prompt_tokens=api_prompt_tokens,
            from_api=from_api,
            budget_tokens=budget_tokens,
            ratio=ratio,
            api_message_count=api_message_count,
            tools_key=tools_key,
        )
        _cached = _unified_snap_store.get(_unified_key)
        if _cached is not None:
            return self._snapshot_copy(_cached)

        # 获取工具 schema（与实际 API 请求同一份会话快照），必须计入上下文占用
        # ⚠️ 旧实现此处漏传 tools，导致工具定义（35+ 工具）的 token 完全未计入，
        # 是本地估算与 API 返回的 prompt_tokens 差异巨大的主因之一。
        #
        # 🚀 tools_tokens 缓存：count_tools_tokens 要逐工具跑分词，此处按
        # （快照指纹, 模型, 校正比）缓存——快照换代或切模型才重算，其余直接复用。
        # 快照本身冻结，故不再需要 TTL：指纹不变即内容不变。
        import time as _time

        _tools_snap = self._model_tools_snapshot(sid, llm_config)
        available_tools = _tools_snap["tools"]
        _cache = self._tools_schema_cache
        _token_key = (_tools_snap["hash"], model, ratio)
        if _cache.get("key") == _token_key and _cache.get("tokens") is not None:
            tools_tokens = _cache["tokens"]
        else:
            tools_tokens = int(base_tokens.count_tools_tokens(available_tools, model, ratio)) if available_tools else 0
            _cache.update({"key": _token_key, "tokens": tools_tokens, "timestamp": _time.monotonic()})
        # UI 与真实请求共用工具预算和已落库的摘要。只预览结果，不安装检查点。
        from ...context.pipeline import ContextPipeline

        checkpoint = getattr(session, "compaction_cache", {}) or {}
        history = session.messages
        reported_tokens = None
        if project_request:
            from ...context.request import request_history

            if api_prompt_tokens > 0 and from_api is not False:
                # 复用请求侧的增量算法，避免本地校准系数让圆环和自动压缩判断各用一个值。
                reported_tokens = api_prompt_tokens
                if api_message_count > 0:
                    delta_messages = request_history(history[api_message_count:])
                    reported_tokens += base_tokens.count_messages_tokens(delta_messages, model=model)
            history = request_history(history)
        _ui_view = ContextPipeline().project_for_ui(
            history,
            llm_config,
            system_content=system_prompt,
            cache=checkpoint if project_request else None,
            tools_tokens=tools_tokens,
            reported_tokens=reported_tokens,
            replay_only=project_request,
        )
        _projected = _ui_view.messages
        pruned_tokens = sum(s.saved_tokens for s in _ui_view.stats if not s.skipped)
        # 若本地投影已经换了摘要，上次的 API 输入用量不再对应同一段历史。
        if project_request and _ui_view.compaction_cache != checkpoint:
            api_prompt_tokens = 0

        # 估算总量：系统提示 + 全部消息 + 工具定义（含模型分词校正系数）
        # est_total = sum(per_message_tokens) + tools_tokens，保证与下方 breakdown 之和
        # 内部自洽（scale 等比缩放基线准确）。
        # 单遍遍历同时完成角色拆分（原 O-01 优化保留）：此前 est_raw 与 breakdown
        # 对同一组投影消息各跑一遍 per_message_tokens，长会话每次快照多一遍 hash 全扫。
        system_tokens = 0
        user_tokens = assistant_tokens = tool_tokens = hook_tokens = 0
        est_raw = tools_tokens
        per_message = base_tokens.per_message_tokens
        if system_prompt:
            system_tokens = per_message({"role": "system", "content": system_prompt}, model, ratio)
            est_raw += system_tokens
        for msg in _projected:
            t = per_message(msg, model, ratio)
            est_raw += t
            if msg.get("_hook_event"):
                hook_tokens += t
            elif msg.get("role") == "user":
                user_tokens += t
            elif msg.get("role") == "assistant":
                assistant_tokens += t
            elif msg.get("role") == "tool":
                tool_tokens += t
            else:
                # 其它角色（如内联 system 消息）兜底归入用户侧
                user_tokens += t
        # 本地估算 → 真实占用：用 API usage 反推的自适应校准因子修正。
        # 本地 cl100k_base/快估对中文会话常比真实值高 1.5~3 倍（中文模型分词更
        # 高效），静态 ratio 表已统一为 1.0 无法覆盖各厂商差异，故按会话自适应。
        calibration = base_tokens.resolve_calibration(
            getattr(session, "token_calibration", 0),
            getattr(session, "token_calibration_model", ""),
            model,
        )
        est_total = int(est_raw * calibration)

        breakdown = [
            {"key": "tools", "label": "工具定义", "tokens": tools_tokens, "color": "#f472b6"},
            {"key": "system", "label": "系统提示", "tokens": system_tokens, "color": "#5aa9ff"},
            {"key": "user", "label": "用户消息", "tokens": user_tokens, "color": "#34d399"},
            {"key": "hook", "label": "Hook 注入", "tokens": hook_tokens, "color": "#fb923c"},
            {"key": "assistant", "label": "助手消息", "tokens": assistant_tokens, "color": "#fbbf24"},
            {"key": "tool", "label": "工具结果", "tokens": tool_tokens, "color": "#a78bfa"},
        ]
        # breakdown 与 est_total 同源：分量同样按校准因子缩放，保证
        # sum(breakdown) ≈ est_total（否则占比条与总量各说各话）。
        if calibration != 1.0:
            for b in breakdown:
                b["tokens"] = int(b["tokens"] * calibration)

        breakdown = [b for b in breakdown if b["tokens"] > 0]

        # ---- 确定上下文占用量 ----
        # 优先使用 API 返回的精确 prompt_tokens 作为权威值；
        # 若有 message_count 且新增了消息，估算增量：API值 + 新增消息估算
        # 若无 API 返回值（冷启动、无活跃对话），回退到本地估算。
        # ⚠️ from_api=False 表示 api_prompt_tokens 来自本地估算
        #   （count_messages_tokens），其覆盖口径（built_messages 的压缩子集）
        #   与 api_message_count（len(session.messages) 全量）不匹配，
        #   此时 delta 增量路径会导致严重低估甚至越来越小，直接跳过。
        # ⚠️ from_api=None 表示"未知"（历史会话老记录未持久化该标记）→ 按可用
        #   处理：那些值本来就是为了跨会话复用才落库的，判 False 会让它们被
        #   丢弃、退回本地重算（与真实差几倍）。
        if api_prompt_tokens > 0 and from_api is not False:
            current_msg_count = len(session.messages)
            if api_message_count > 0 and current_msg_count > api_message_count:
                if reported_tokens is not None:
                    used_tokens = reported_tokens
                else:
                    new_msgs = session.messages[api_message_count:]
                    delta = sum(per_message(m, model, ratio) for m in new_msgs)
                    used_tokens = api_prompt_tokens + int(delta * calibration)
            else:
                used_tokens = api_prompt_tokens
                # 同覆盖校准：消息数与上次 API 调用**完全一致**时，本地估算与 API
                # 值覆盖的是同一份内容，二者比值才可作为校准因子（EMA 平滑后写回
                # session，随保存落库）。消息数不等说明覆盖了不同上下文，比值无意义
                # （此时若强行校准会把因子带偏，后续估算越算越歪）。
                if (
                    from_api is True
                    and est_raw > 0
                    and api_message_count > 0
                    and current_msg_count == api_message_count
                ):
                    self._update_token_calibration(session, model, api_prompt_tokens / est_raw)
            # 按最终总量与本地估算的比例，等比缩放 breakdown 分量，
            # 保持视觉占比关系不变，总量锚定最终值。
            if est_total > 0:
                scale = used_tokens / est_total
                for b in breakdown:
                    b["tokens"] = max(1, int(b["tokens"] * scale))
        else:
            used_tokens = est_total

        percent = max(0, min(100, int((used_tokens / budget_tokens) * 100)))

        # 计算普通上下文和压缩上下文的 token 分解（供圆环绘制压缩段）
        compaction = dict(getattr(session, "compaction_state", {}) or {})
        if project_request:
            compaction = dict(_ui_view.compaction_state or empty_compaction_state())
            checkpoint = _ui_view.compaction_cache
        elif checkpoint.get("prefix_digest"):
            compaction = empty_compaction_state()
        normal_tokens = used_tokens
        compacted_tokens = 0

        if compaction.get("active"):
            summary_msg = checkpoint.get("summary_message")
            if summary_msg:
                # 性能优化（O-01）：per_message_tokens 直接处理单条 summary_msg
                compacted_tokens = min(used_tokens, per_message(summary_msg, model, ratio))
                normal_tokens = used_tokens - compacted_tokens
            else:
                summarized_count = compaction.get("summarized_count", 0)
                kept_count = compaction.get("kept_count", 0)
                total_count = summarized_count + kept_count
                if total_count > 0:
                    compacted_tokens = int(used_tokens * summarized_count / total_count * 0.3)
                    normal_tokens = used_tokens - compacted_tokens

        snapshot = {
            "used_tokens": used_tokens,
            "budget_tokens": budget_tokens,
            "percent": percent,
            "compaction": compaction,
            "normal_tokens": normal_tokens,
            "compacted_tokens": compacted_tokens,
            "breakdown": breakdown,
            "pruned_tokens": pruned_tokens,
        }
        # [B3] 写入统一 store（engine 旧 _ctx_usage_cache 退役）：hooks 侧
        # 同键取用直接复用本产物。
        _store_snapshot(_unified_key, snapshot)
        return self._snapshot_copy(snapshot)

    @staticmethod
    def _snapshot_copy(snapshot: Dict[str, Any]) -> Dict[str, Any]:
        """快照浅重建（含嵌套 breakdown/compaction 拷贝）。

        缓存的写入值与返回值必须隔离：消费方（ring.set_usage / tooltip）会原地
        改写 breakdown 等字段，直接回传缓存对象会反向污染缓存，之后每个命中者
        都拿到脏值（2026-11-16 回归测试发现）。
        """
        snap = snapshot or {}
        return {
            **snap,
            "compaction": dict(snap.get("compaction", {}) or {}),
            "breakdown": [dict(b) for b in (snap.get("breakdown") or [])],
        }

    @staticmethod
    def _update_token_calibration(session, model: str, observed_ratio: float) -> None:
        """用一次 API usage 观测更新会话级 token 校准因子（写回 session，随保存落库）。

        只在「当前消息数 == 上次 API 调用时消息数」时调用：此时本地估算与 API
        值覆盖同一份内容，比值才有意义（否则比的是两份不同的上下文）。

        换模型即作废旧因子（分词器不同，偏差方向可能相反），重新累计。
        """
        try:
            stored_model = str(getattr(session, "token_calibration_model", "") or "")
            old = getattr(session, "token_calibration", 0) or 0
            if stored_model and stored_model != str(model or ""):
                old = 0.0
            session.token_calibration = base_tokens.blend_calibration(old, observed_ratio)
            session.token_calibration_model = str(model or "")
        except Exception as e:
            logger.debug(f"[UIEngine] token 校准因子更新失败: {e}")

    def _start_worker(
        self,
        messages: List[Dict],
        llm_config: Dict,
        tools: List[Dict],
        ticket=None,
    ):
        """启动 Worker（委托 ConversationExecutor + UIConversationAdapter）"""
        token = self._callback_token = object()
        origin = self.get_current_session()

        def bind(name, callback):
            def deliver(*args):
                if self._callback_token is not token:
                    return
                # 会话已切换时，旧请求的片段、完整回复和用量均不得写入当前会话。
                if name in (
                    "context_updated",
                    "context_checkpoint",
                    "context_activity",
                    "content_received",
                    "reasoning_content_received",
                    "messages_updated",
                ):
                    if self.get_current_session() is not origin:
                        return
                callback(*args)

            return deliver

        # 队列中可能残留上一次请求的回调，按本轮请求身份过滤。
        callbacks = {name: bind(name, callback) for name, callback in self._adapter.get_callbacks().items()}
        # ⚠️ stream_started 由 executor.execute() 统一发射（执行 callbacks 里的
        # adapter 回调 → 本类 _emit → 各消费者）。这里**不能再补发一次**：
        # 2026-05 重构后两处各发一次 → 双信号 → agent_trace 每轮多出 2 条
        # 「正在生成」尾巴 + 流 timing 表错位（end=0 僵尸流 → 时长异常）。
        return self._conversation_executor.execute(
            messages=messages,
            llm_config=llm_config,
            tools=tools,
            callbacks=callbacks,
            **({"session_ticket": ticket} if ticket else {}),
        )

    def _on_worker_finished(self, response: str):
        # 🛡️ 防御性检查：如果 Executor 已不在流式状态（stop() 已调用或被新 worker 覆盖），
        # 忽略队列中已停止请求的 finished_with_content 事件。
        if not self._conversation_executor.is_streaming:
            logger.debug("[UIEngine] Ignoring stale stream_finished (stream already stopped)")
            return

        token = self._callback_token
        self._emit("stream_finished", response)
        if token is not self._callback_token:
            return

        # ⚠️ 注意：不在此处触发 PostAssistantMessage hook
        # chat_worker 内部已经在 _process_iteration 中通过 _trigger_worker_hook()
        # 触发了 PostAssistantMessage（同步模式），且在 engine 层面再次触发会导致
        # 所有 PostAssistantMessage hook 被调用两次（如语音播报播两遍）。
        # Worker 内部触发也会将 hook 输出注入到消息流，而 engine 层面不会，
        # 因此保留 worker 的触发即可覆盖所有场景（含错误路径由 chat_worker 的 Stop hook 处理）。

        # 保存缓存统计（在 worker 被清理前）
        self._save_cache_stats()
        # 对话结束后清理 worker，释放内存
        self.cleanup()

    def _save_cache_stats(self):
        """保存 Worker 的缓存统计到 Backend（Worker 被清理后仍可访问；按会话归属隔离）"""
        from loguru import logger

        worker = getattr(self._conversation_executor, "_current_worker", None)
        if not worker:
            logger.debug("[_save_cache_stats] No worker found")
            return
        try:
            if hasattr(worker, "get_cache_stats"):
                stats = worker.get_cache_stats()
                if stats:
                    # stats 可能是 dict 或带 to_dict() 的对象
                    if isinstance(stats, dict):
                        stats_dict = stats
                    else:
                        stats_dict = stats.to_dict()
                    if not isinstance(stats_dict, dict):
                        logger.debug("[_save_cache_stats] stats_dict is not dict")
                        return
                    # 请求尚未返回 usage 时停止，不要抹掉该会话上一轮的真实读数。
                    if stats_dict.get("requests") == 0:
                        return
                    hit_rate = stats_dict.get("hit_rate", 0.0)
                    cache_read = stats_dict.get("cache_read_tokens", 0)
                    logger.debug(f"[_save_cache_stats] hit_rate={hit_rate}, read={cache_read}")
                    session_id = self._cache_stats_session_id(worker)
                    if session_id:
                        self._backend.set_last_cache_stats(stats_dict, session_id)
                    else:
                        self._backend.set_last_cache_stats(stats_dict)
                else:
                    logger.debug("[_save_cache_stats] stats is None")
            else:
                logger.debug("[_save_cache_stats] worker has no get_cache_stats")
        except Exception as e:
            logger.debug(f"[_save_cache_stats] Error: {e}")

    def _cache_stats_session_id(self, worker=None) -> str:
        """统计归属的会话 id：worker 自身携带优先，回退引擎当前会话。"""
        sid = getattr(worker, "session_id", "") if worker is not None else ""
        if isinstance(sid, str) and sid:
            return sid
        try:
            getter = getattr(self, "get_current_session", None)
            session = getter() if callable(getter) else None
            sid = getattr(session, "session_id", "") if session is not None else ""
            return sid if isinstance(sid, str) else ""
        except Exception:
            return ""

    def _trigger_post_assistant_message(self, error: str):
        """在错误发起的会话中触发 PostAssistantMessage hook。"""
        # 多窗口隔离：使用当前窗口 Backend 的 HookManager
        hook_mgr = getattr(self._backend, "hook_manager", None) if self._backend else None
        if not hook_mgr:
            return

        session = self._session_manager.get_current_session()
        last_user_msg = ""
        session_id = ""
        if session:
            session_id = session.session_id or ""
            if hasattr(session, "messages"):
                for msg in reversed(session.messages):
                    if msg.get("role") == "user":
                        last_user_msg = content_to_text(msg.get("content", ""))
                        break

        # 多窗口隔离：使用当前窗口的工作目录
        get_session_workdir = getattr(self._backend, "get_session_workdir", None) if self._backend else None
        project_root = (
            get_session_workdir(session_id)
            if session_id and callable(get_session_workdir)
            else (self._backend.tool_executor.get_workdir() if self._backend and self._backend.tool_executor else None)
        )
        if not project_root:
            project_root = os.getcwd()
        context = {
            "project_root": project_root,
            "session_id": session_id,  # Claude Code 兼容字段
            # 【新增】让 hook 能识别当前执行角色（与 subagent_worker._build_hook_context 对齐）
            "current_role": "primary",
            "is_subagent_call": False,
            "error": error,
        }

        # 启动后台任务之前捕获会话、消息和工作目录，切换窗口后仍属于原请求。
        threading.Thread(
            target=hook_mgr.trigger_event,
            args=("PostAssistantMessage",),
            kwargs=dict(context=context, current_message=last_user_msg, trigger_async=False),
            daemon=True,
            name="post-assistant-error-hook",
        ).start()

    def _on_error(self, error: str):
        # 错误结束不经过 _on_worker_finished：worker 被清理前先落一次缓存统计，
        # 否则报错/中止时本轮 usage 丢失。
        try:
            self._save_cache_stats()
        except Exception:
            logger.debug("[ChatEngine] 错误路径缓存统计保存失败")
        try:
            self._trigger_post_assistant_message(error)
        except Exception:
            logger.exception("[ChatEngine] 无法调度错误回复 hook")
        self._emit("error", error)

    def _on_retry_status(self, error_type: str, attempt: int, max_retries: int, wait_time: float):
        """API 重试状态通知"""
        self._emit("retry_status", error_type, attempt, max_retries, wait_time)

    def provide_question_answer(self, answer: str):
        worker = getattr(self._conversation_executor, "_current_worker", None)
        if worker and hasattr(worker, "provide_answer"):
            worker.provide_answer(answer)

    def cleanup_worker(self):
        """清理当前 Worker 资源（用于切换会话前清理）

        由 Backend.cleanup_worker() 调用，委托 ConversationExecutor.cleanup() 实现。
        """
        self.cleanup()

    def get_current_worker(self):
        """获取当前 Worker 实例（供外部获取缓存统计等）"""
        return getattr(self._conversation_executor, "_current_worker", None)


# ============================================================
# _PreSendWorker — 后台线程执行 hooks + build_messages
# ============================================================


class _PreSendWorker(dispatch.Worker):
    """在后台线程执行消息预处理的 Worker。

    负责：hook 触发、session 注入、工具快照获取和请求消息构建。
    所有操作不涉及 GUI，可以在非主线程安全执行。

    主线程等待期间继续处理回调和定时任务，非主线程直接等待完成通知。
    """

    user_added = dispatch.Event()

    def __init__(
        self,
        *,
        hook_mgr,
        session,
        user_text: str,
        content_to_store,
        user_prompt_ctx: dict | None,
        pre_user_ctx: dict | None,
        post_user_ctx: dict | None,
        llm_config: dict,
        adapter,
        current_agent: str | None,
        window_workdir: str,
        agent_manager,
        tool_executor,
        tools_provider=None,
        hook_event: str | None = None,
        team_mail: dict | None = None,
        image_attachments: list | None = None,
        input_attachments: list | None = None,
        turn_id: str | None = None,
        delivery_id: str | None = None,
        hook_injected: bool = False,
        raw_input_text: str | None = None,
        session_refs: list | None = None,
        ephemeral: bool = False,
    ):
        super().__init__()
        self._hook_mgr = hook_mgr
        self._session = session
        self._user_text = user_text
        self._content_to_store = content_to_store
        self._user_prompt_ctx = user_prompt_ctx
        self._pre_user_ctx = pre_user_ctx
        self._post_user_ctx = post_user_ctx
        self._llm_config = llm_config
        self._adapter = adapter
        self._current_agent = current_agent
        self._window_workdir = window_workdir
        self._agent_manager = agent_manager
        self._tool_executor = tool_executor
        # 工具 schema 提供方：优先走引擎的会话级快照（会话内冻结，
        # 插件热重载不换代）；未传时回退到自聚合（子智能体等旧调用点）。
        self._tools_provider = tools_provider
        self._hook_event = hook_event
        self._team_mail = team_mail
        self._image_attachments = image_attachments
        self._input_attachments = input_attachments
        self._turn_id = turn_id
        self._delivery_id = delivery_id
        self._hook_injected = hook_injected
        self._raw_input_text = raw_input_text
        self._session_refs = session_refs
        self._ephemeral = ephemeral

        # 结果
        self._messages: list = []
        self._available_tools: list = []
        self._error: str | None = None

        # 线程安全锁（保护 _session.messages 写入）
        self._lock = threading.Lock()

    def run(self):
        """在后台线程执行所有预处理工作。"""
        # [T15/M6] 退出期中断检查：atexit 收敛时本线程若未启动/刚启动，
        # 直接返回避免进入 hook 链拖住 wait(500)
        if self.isInterruptionRequested():
            return
        try:
            self._do_hooks_and_build()
            if not self._error and not self.isInterruptionRequested():
                # 第一次发送时在已有的预处理线程完成导入，主线程只负责构造和接线。
                from ...workers import chat_worker  # noqa: F401
        except Exception as e:
            logger.exception(f"[PreSendWorker] Unexpected error: {e}")
            self._error = str(e)

    def _do_hooks_and_build(self):
        """执行 hooks → 注入 session → build_messages → tools"""
        from ...context.session_reference import ReferencedContext
        from ...conversation.backend import _inject_hook_to_session

        snapshots = {}
        hook_mgr = self._hook_mgr
        session = self._session
        user_text = self._user_text
        window_workdir = self._window_workdir

        # ---- 辅助：触发 hook 并注入 session ----
        def _trigger_and_inject(event_name, extra_context, inject_to_session):
            if hook_mgr is None or inject_to_session is None:
                return
            ctx = {
                "project_root": window_workdir,
                "current_role": "primary",
                "is_subagent_call": False,
            }
            if extra_context:
                ctx.update(extra_context)
            results = hook_mgr.trigger_event(
                event_name,
                context=ctx,
                current_message=user_text,
                trigger_async=False,
            )
            with self._lock:
                if self.isInterruptionRequested():
                    return
                for r in results:
                    if r.success and r.output:
                        _inject_hook_to_session(inject_to_session, event_name, r.output, r.status_message)
                        if event_name == "PreUserMessage" and isinstance(r.output, ReferencedContext):
                            snapshots.update(r.output.snapshots)

        # 可靠内部投递（子代理完成/进展、其它 session.send hook）已经由
        # 生产端完成上下文分类。它不能再次触发用户输入 hooks，否则会把
        # 系统通知当成用户发言，产生额外 hook 消息甚至再次注入子代理。
        # 同一封独立来信重试时复用原输入和提交钩子，避免上下文和历史多出一轮。
        retry_mail = (
            self._hook_event == "TeamMail"
            and not self._hook_injected
            and unanswered_team_mail(session.messages, self._team_mail) is not None
        )
        if not self._hook_injected and not retry_mail:
            # ---- 1. UserPromptSubmit hooks ----
            _trigger_and_inject("UserPromptSubmit", self._user_prompt_ctx, session)

            # ---- 2. PreUserMessage hooks ----
            if self.isInterruptionRequested():
                return
            _trigger_and_inject("PreUserMessage", self._pre_user_ctx, session)

        # ---- 3. 添加用户消息 ----
        with self._lock:
            if self.isInterruptionRequested():
                return
            _add_kwargs = {}
            if self._turn_id:
                _add_kwargs["_turn_id"] = self._turn_id
            if self._hook_event:
                _add_kwargs["_hook_event"] = self._hook_event
                if self._hook_event == "TeamMail" and self._team_mail:
                    _add_kwargs["_team_mail"] = self._team_mail
            if isinstance(self._delivery_id, str) and self._delivery_id:
                _add_kwargs["_delivery_id"] = self._delivery_id
            if self._hook_injected:
                _add_kwargs["_hook_injected"] = True
            if self._image_attachments:
                _add_kwargs["_image_attachments"] = self._image_attachments
            if self._input_attachments:
                _add_kwargs["_input_attachments"] = self._input_attachments
            if self._session_refs:
                _add_kwargs["_session_refs"] = self._session_refs
                _add_kwargs["_session_snapshots"] = snapshots
            if self._raw_input_text is not None:
                _add_kwargs["_raw_input_text"] = self._raw_input_text
            duplicate_delivery = retry_mail
            if self._hook_injected and isinstance(self._delivery_id, str) and self._delivery_id:
                duplicate_delivery = any(
                    isinstance(message, dict)
                    and message.get("_delivery_id") == self._delivery_id
                    and message.get("_hook_injected") is True
                    for message in session.messages
                )
            if not self._ephemeral and not duplicate_delivery:
                # 交接自动继续等系统触发：消息只进本轮请求，不写 session（不渲染、不进历史）
                session.add_user_message(content=self._content_to_store, **_add_kwargs)
                self.user_added.emit()

        # ---- 4. PostUserMessage hooks ----
        if not self._hook_injected and not retry_mail:
            _trigger_and_inject("PostUserMessage", self._post_user_ctx, session)

        # ---- 5. 获取 tool schema ----
        session_id = str(getattr(self._session, "session_id", "") or "")
        # 防御式取值：__new__ 构造的测试桩不经过 __init__
        _tools_provider = getattr(self, "_tools_provider", None)
        rule = ""
        if _tools_provider is not None:
            # 引擎会话级快照：会话内冻结，保证 tools 前缀稳定（不随热重载漂移）
            snapshot = _tools_provider(session_id)
            if isinstance(snapshot, dict):
                from ....dependencies import tool_loading

                rule = tool_loading.discovery_rule(snapshot)
                self._available_tools = _copy_tools(snapshot["tools"])
            else:
                self._available_tools = snapshot
        elif self._current_agent:
            self._available_tools = self._agent_manager.get_agent_tools_schema(
                self._current_agent,
                builtin_tools=self._tool_executor._builtin_tools if self._tool_executor else None,
                session_id=session_id,
            )
        else:
            schemas = _schemas_service.get_builtin_tools_schema(
                self._agent_manager,
                builtin_tools=self._tool_executor._builtin_tools if self._tool_executor else None,
                session_id=session_id,
            )
            self._available_tools = _schemas_service.compact_tool_schemas(schemas)

        # ---- 6. build_messages ----
        if self.isInterruptionRequested():
            return
        self._messages = self._adapter.build_messages(
            self._session,  # 使用捕获的 session，避免 loop.exec() 期间会话切换导致不一致
            self._llm_config,
            current_agent=self._current_agent,
            **({"tool_guidance": rule} if rule else {}),
        )
        if self._ephemeral and self._user_text:
            # session 里没有这条消息（未写盘），但本轮请求需要一条 user 消息驱动生成
            self._messages.append({"role": "user", "content": self._user_text})
