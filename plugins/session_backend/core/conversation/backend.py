# -*- coding: utf-8 -*-
"""
ChatBackend - 统一后端接口
后端自己创建和管理所有组件，前端只负责 UI 调用
"""

from __future__ import annotations

import copy
import os
import queue
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

import orjson as json
from loguru import logger
from ...dependencies import dispatch

from ...dependencies import event_types as ev

if TYPE_CHECKING:
    from ..engines.ui import ChatEngine
    from ...dependencies import hook_manager_api
    HookManager = hook_manager_api.HookManager
    from .agent import AgentManager
    from .chat_session import ChatSession, SessionManager
    from .memory_manager import MemoryManagerCore

# Auto-compact 防重复触发冷却（秒）
_AUTO_COMPACT_COOLDOWN = 30.0


def _copy_message_data(value: Any, memo: dict[int, Any]) -> Any:
    """在主线程隔离待写入的消息，常见的 JSON 字段无需逐项走通用深拷贝分派。

    只处理精确的内置类型。插件对象及容器子类仍走 deepcopy，共用同一张
    memo 表，使跨消息共享的可变对象、回指和自定义复制逻辑保持原语义。
    """
    kind = type(value)
    if kind is str or kind is int or kind is float or kind is bool or value is None:
        return value
    if kind is not dict and kind is not list:
        return copy.deepcopy(value, memo)
    key = id(value)
    if key in memo:
        return memo[key]
    if kind is list:
        items: list[Any] = []
        memo[key] = items
        for item in value:
            items.append(_copy_message_data(item, memo))
        return items
    result: dict[Any, Any] = {}
    memo[key] = result
    for name, item in value.items():
        field = item if type(item) is str else _copy_message_data(item, memo)
        result[name if type(name) is str else copy.deepcopy(name, memo)] = field
    return result


def _runner_snapshot(session, sid: str, messages: list, project: str) -> dict:
    # 会话级元数据（模型选择等）随会话落盘；_ 前缀临时态不持久化。
    raw_meta = getattr(session, "metadata", None)
    metadata = (
        {k: v for k, v in raw_meta.items() if isinstance(k, str) and not k.startswith("_")}
        if isinstance(raw_meta, dict)
        else {}
    )
    team_meta = {}
    try:
        from ...dependencies import tools_team_members

        team_meta = tools_team_members.session_team_meta(session) or {}
    except Exception:
        team_meta = {}

    export_usage = getattr(session, "api_usage_dict", None)
    usage = export_usage() if callable(export_usage) else {}
    return {
        "session_id": sid,
        "messages": messages,
        "title": str(getattr(session, "topic_summary", "") or getattr(session, "name", "") or "历史对话"),
        "compaction_state": getattr(session, "compaction_state", {}) or {},
        "compaction_cache": getattr(session, "compaction_cache", {}) or {},
        "system_prompt": getattr(session, "system_prompt", "") or "",
        "metadata": metadata,
        "team_meta": team_meta,
        "pin_on_first_save": getattr(session, "pin_on_first_save", False) is True,
        "user_edited_title": getattr(session, "user_edited_title", False) is True,
        "api_usage": usage if isinstance(usage, dict) else {},
        "project": project,
        "worktree_path": (
            str(raw_meta.get("worktree_path") or "")
            if isinstance(raw_meta, dict) and "worktree_path" in raw_meta
            else None
        ),
    }


def get_session_storage():
    from ...dependencies import active_storage

    return active_storage()


def reload_global_hooks(path: str) -> None:
    """重新加载所有已启动的会话，包括独立运行的后台连接。"""
    seen = set()
    for backend in ChatBackend.active_instances():
        manager = backend.hook_manager
        if manager is not None and id(manager) not in seen:
            seen.add(id(manager))
            manager.reload_global_hooks(path)


def _event_to_tag(event_name: str) -> str:
    """将事件名转换为 Claude Code 兼容的 kebab-case 标签

    例:
        UserPromptSubmit → user-prompt-submit
        PreUserMessage   → pre-user-message
        PreToolUse       → pre-tool-use
        PostToolUse      → post-tool-use
        SessionStart     → session-start
        Stop             → stop
    """
    # PascalCase / camelCase → kebab-case
    # UserPromptSubmit → User-Prompt-Submit → user-prompt-submit
    kebab = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", event_name)
    kebab = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", kebab)
    return kebab.lower()




def _format_hook_output(
    event_name: str,
    output: str,
    status_message: str = "",
    wrap_system_reminder: bool = True,
) -> str:
    """格式化 hook 输出为 Claude Code 兼容的 XML 标签格式

    当 wrap_system_reminder=True（默认）：
        外层: <system-reminder>...</system-reminder>
        内层: <{kebab-case-event}-hook>...</{kebab-case-event}-hook>
    当 wrap_system_reminder=False：
        仅输出内层: <{kebab-case-event}-hook>...</{kebab-case-event}-hook>
        （用于团队邮件、子智能体消息等非系统 hook 注入，避免 LLM 误判为系统指令）
        注意：此时 status_message 会被静默丢弃（当前调用方均未传 status_message）

    当传入 status_message 时，在 <system-reminder> 和 <xxx-hook> 之间以纯文本形式插入状态描述。

    与 Claude Code 实际格式对齐：
    - <system-reminder> 是 Claude Code 通用系统注入容器
    - <user-prompt-submit-hook> 等是 Claude Code 提示词中明说的 hook 反馈标签
    LLM 收到时按 system prompt 约定识别为 hook 注入内容。

    🛡️ Stop 事件注入防幻觉：在消息末尾添加明确的「等待用户回复」指令，
    避免 LLM 将 hook 注入的消息误认为用户已确认/同意，导致跳过确认环节。
    """
    tag = _event_to_tag(event_name)
    parts: list[str] = []
    if wrap_system_reminder:
        parts.append("<system-reminder>")
        if status_message:
            parts.append(status_message)
    parts.append(f"<{tag}-hook>")
    parts.append(output)
    parts.append(f"</{tag}-hook>")
    if wrap_system_reminder:
        # 🛡️ Stop 事件：追加「等待用户回复」指令，防止 LLM 将 hook 注入消息
        # 误认为用户已确认。该标记在 <system-reminder> 内部，LLM 可见但明确
        # 告知其系统身份，不污染用户消息流。
        if event_name == "Stop":
            parts.append("以上是系统自动注入的辅助信息，不是用户的输入。")
        parts.append("</system-reminder>")
    return "\n".join(parts)


def _make_hook_message(event_name: str, output: str, status_message: str = "") -> Dict[str, Any]:
    """构建一条 hook 消息 dict（带 _hook_event 标记和 timestamp）"""
    import datetime as _dt

    return {
        "role": "user",
        "content": _format_hook_output(event_name, output, status_message),
        "_hook_event": event_name,
        "timestamp": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        # 毫秒级：hook 常常同秒连发多条，秒级时间戳排不出先后
        "ts_ms": int(time.time() * 1000),
    }


def _inject_hook_to_session(session, event_name: str, output: str, status_message: str = ""):
    """将 hook 输出追加到 session.messages（只追加不删除，保证历史稳定）"""
    if not session:
        return
    if not output or not output.strip():
        return
    msg = _make_hook_message(event_name, output, status_message)
    session.messages.append(msg)
    # [PERF T33] 唯一绕过 ChatSession 写方法的消息追加点，需手动失效发送前缓存
    session.bump_messages_version()
    session._update_timestamp()


# 报错文本 → 粗分类（conversation_error.error_type 字段）。
# worker 侧重试耗尽后最终错误只剩 str，按关键词首命中分类；
# 后续如需精确分类可在 worker 侧透传 retry error_type。
_ERROR_TYPE_PATTERNS: tuple = (
    ("timeout", re.compile(r"tim(e?)d?\.?\s*out|超时", re.IGNORECASE)),
    ("rate_limit", re.compile(r"429|rate.?limit", re.IGNORECASE)),
    ("auth", re.compile(r"401|403|unauthorized|invalid.{0,12}(?:key|credential)|api.?key", re.IGNORECASE)),
    ("network", re.compile(r"connection|network|unreachable|refused|reset|ssl", re.IGNORECASE)),
)


def _resolve_hook_queue_maxsize() -> int:
    """[⑤] hook 队列容量：env DRIFOX_HOOK_QUEUE_MAXSIZE 可配，非法/缺失回退 256，下限 16。"""
    try:
        v = int(os.environ.get("DRIFOX_HOOK_QUEUE_MAXSIZE", "256"))
    except (TypeError, ValueError):
        v = 256
    return max(16, v)


def _is_protected_hook_message(item: Any) -> bool:
    """判断队列满时是否必须保留消息。用户输入与可靠投递不得被淘汰。"""
    if not isinstance(item, dict):
        return False
    event = item.get("_hook_event")
    return bool(
        item.get("_interject") is True
        or item.get("_hook_injected") is True
        or item.get("_delivery_id")
        or item.get("_turn_id")
        or event in {"TeamMail", "SubAgentFinished", "SubAgentMessage"}
        or (item.get("role") == "user" and not event)
    )


def _put_hook_message(q: "queue.Queue", msg: Dict[str, Any]) -> bool:
    """加入 hook 队列，满时只淘汰普通 hook，用户输入和可靠投递可越过容量上限。"""
    with q.mutex:
        items = q.queue
        if not q.maxsize or len(items) < q.maxsize:
            items.append(msg)
            q.unfinished_tasks += 1
            q.not_empty.notify()
            return True
        evict_index = next(
            (index for index, item in enumerate(items) if not _is_protected_hook_message(item)), None
        )
        if evict_index is None:
            if _is_protected_hook_message(msg):
                items.append(msg)
                q.unfinished_tasks += 1
                q.not_empty.notify()
                logger.warning("[ChatBackend] hook 队列已满，暂时突破容量以保留用户输入或可靠投递")
                return True
            logger.warning("[ChatBackend] hook 队列满且没有可淘汰的普通 hook，拒绝新普通 hook")
            return False
        del items[evict_index]
        # 被淘汰项来自 queue.get 前，必须结束它的未完成计数。
        q.unfinished_tasks -= 1
        if q.unfinished_tasks == 0:
            q.all_tasks_done.notify_all()
        items.append(msg)
        q.unfinished_tasks += 1
        q.not_empty.notify()
    logger.warning("[ChatBackend] hook 队列满，淘汰一条普通 hook 输出并保留新消息")
    return True


def _ack_hook_messages(q: "queue.Queue", count: int) -> None:
    """确认已提交或有意丢弃的队列消息，维护 queue.Queue.join 计数。"""
    if count <= 0:
        return
    with q.mutex:
        q.unfinished_tasks -= count
        if q.unfinished_tasks <= 0:
            q.unfinished_tasks = 0
            q.all_tasks_done.notify_all()


def _take_stopped_inputs(q, sid, request_id=""):
    """按任务收尾时仅回收本轮插话。显式停止会话还需清理其 TeamMail。"""
    taken, kept = [], []
    with q.mutex:
        for item in q.queue:
            if not isinstance(item, dict):
                kept.append(item)
                continue
            target = item.get("_delivery_session_id")
            if request_id:
                take = (
                    target == sid and item.get("_delivery_request_id") == request_id
                    and item.get("_interject") is True
                )
            else:
                take = (not sid or not target or target == sid) and (
                    item.get("_interject") is True or item.get("_hook_event") == "TeamMail"
                )
            (taken if take else kept).append(item)
        if taken:
            q.queue.clear()
            q.queue.extend(kept)
            q.not_full.notify_all()
    _ack_hook_messages(q, len(taken))
    return taken


def _requeue_hook_messages(q: "queue.Queue", messages: List[Dict[str, Any]]) -> None:
    """将未能送达的在途消息放回队列，保留其原有未完成任务计数。"""
    if not messages:
        return
    with q.mutex:
        items = q.queue
        for message in reversed(messages):
            if q.maxsize and len(items) >= q.maxsize:
                evict_index = next(
                    (index for index, item in enumerate(items) if not _is_protected_hook_message(item)), None
                )
                if evict_index is None:
                    # 保留重新投递的消息，允许短时超过配置上限。
                    logger.warning("[ChatBackend] 重排可靠投递时队列已满，暂时突破容量")
                else:
                    del items[evict_index]
                    q.unfinished_tasks -= 1
                    if q.unfinished_tasks == 0:
                        q.all_tasks_done.notify_all()
            items.appendleft(message)
        q.not_empty.notify_all()


def _classify_error_text(message: str) -> str:
    text = str(message or "")
    for name, pattern in _ERROR_TYPE_PATTERNS:
        if pattern.search(text):
            return name
    return "unknown"


class ChatBackend:
    """
    聊天后端 - 自己创建所有核心组件，暴露统一接口给前端

    职责：
    1. 创建并管理 ChatEngine, SessionManager, ToolResources 等
    2. 暴露统一的 API 给前端（UI 层）
    3. 发出状态变化信号供前端订阅
    """

    # ========== 信号定义 ==========
    # 会话相关
    # 当前 UI 绑定会话的统一服务事件（跨线程 emit，宿主用 QueuedConnection 在主线程刷新 UI）
    ui_session_event = dispatch.Event()
    session_run_finished = dispatch.Event()
    background_session_created = dispatch.Event()
    _background_session_start = dispatch.Event()
    # 任意会话（含后台）的提问生命周期事件：session_id, {"event": "asked"/"closed", ...}
    # 跨线程 emit，主循环自动排队投回主线程（提问超时控制器据此对后台会话计时）
    service_question_event = dispatch.Event()
    session_created = dispatch.Event()  # session_id
    session_changed = dispatch.Event()  # session_id
    # 任意会话（含后台）的引擎生命周期事件：session_id, event_name, payload。
    # 跨线程 emit 由主循环排队；system-timer 事件任务靠它按真实会话判定 watch。
    session_event = dispatch.Event()
    session_deleted = dispatch.Event()  # index

    # 内部信号：hook 回调添加消息后触发 UI 刷新（跨线程安全）
    _hook_messages_updated = dispatch.Event()
    _deferred_runner_terminal = dispatch.Event()
    _runner_persistence_finished = dispatch.Event()
    # ⚠️ 与引擎回调 ``messages_updated`` 同名：worker 的 ``finished_with_messages``
    # （工具迭代落盘 / 整轮结束）经 executor 回调链到达后转发到此信号。
    # 无此信号时，**落盘事件对插件不可见** —— 工具迭代写入 session.messages 后
    # 没有任何东西通知外部的轨迹/统计消费者，只能等下一次 tool_result_received
    # 或整轮 stream_finished，表现为「记录刷新延迟非常高」。
    # 参数不透传（arity=0）：消费者需要消息时自己从 session 读，避免跨线程
    # 传递大列表；与 _hook_messages_updated 同风格的空信号。
    messages_updated = dispatch.Event()
    model_input_captured = dispatch.Event()  # 会话、协议、发送前的输入字段
    stream_started = dispatch.Event()
    stream_chunk = dispatch.Event()  # 流式内容片段
    # ⚠️ 签名与引擎侧一致（response: str），不再是旧的 dict —— 见 _TRACE_SIGNAL_ARITY
    stream_finished = dispatch.Event()
    reasoning_content = dispatch.Event()  # DeepSeek thinking mode

    # 工具相关
    tool_call_started = dispatch.Event()  # tool_call_id, tool_name, arguments
    # ⚠️ 与引擎回调一致：(tool_call_id, name, arguments, result)；
    # 旧签名 (id, name, result, success) 与 emit 源对不上，从来没有数据。
    tool_result_received = dispatch.Event()
    # 后台会话（非当前 UI 绑定）的工具结果：UI 回调不执行，靠这条通知更新该会话
    # 驻留卡片上的订阅者（如更改栏）。跨线程 emit 由主循环排队投回主线程。
    background_tool_result = dispatch.Event()  # session_id, tool_call_id, tool_name, result

    # 权限相关
    permission_requested = dispatch.Event()  # tool_call_id, tool_name, arguments

    # 错误
    error_occurred = dispatch.Event()
    # 结构化报错事件（window_id/session_id/provider/model/message/error_type/timestamp），
    # 与 error_occurred 同点 emit，旧信号负载不变、UI 主链路零改动。
    # 消费方：能力池 stream.errors（自动换模型插件的信息源）。
    conversation_error = dispatch.Event()

    # 上下文
    context_updated = dispatch.Event()  # token_count, limit

    # ToolResources 延迟创建完成信号（_deferred_create_tool_resources 成功后发射；
    # 供复制窗口的 workdir 同步事件驱动，替代原 showEvent 的 500ms 固定等待）
    tool_resources_ready = dispatch.Event()

    # Hook 执行状态信号（event_name, status_message, is_start）
    # TODO: 当前没有 UI 订阅此信号。状态消息字段 (`statusMessage`) 已可解析但尚未展示。
    #       待 hook_setting_card 或状态栏/通知组件接入后即可移除此 TODO。
    hook_status_changed = dispatch.Event()

    # 活跃 backend 实例集合：PluginHostService 触发 PluginChanged hook 时
    # 需要各 tab 的 hook_manager（hook 输出注入各自对话队列）。
    # __init__ 注册 / cleanup 移除；类级 set（遍历时 discard 安全）。
    _active_instances: set = set()

    @classmethod
    def active_instances(cls):
        """仅供对话引擎内部广播使用，不把活动实例集合交给调用方。"""
        return tuple(cls._active_instances)

    def __init__(self, parent=None, window_id: str = ""):
        super().__init__()

        # 窗口标识（用于 per-window 隔离，如 hook 预设）
        self._window_id: str = window_id
        self._get_chat_cards: Callable[[], list[str]] | None = None
        # 线程安全队列：用于 tool_resources 中触发的 hook 输出传递
        # _hook_message_queue: PostToolUse（异步触发，在 loop 顶部消费）
        # _pre_tool_message_queue: PreToolUse（同步触发，在 tool 执行后立即消费）
        # 预对话 hook（SessionStart/PreUserMessage/PostUserMessage 等）由 engine.py 直接注入
        # 运行时 内部 hook（PreAssistant/PostAssistant/Stop）由 worker 直接注入
        # [⑤内存治理] maxsize 可配（env DRIFOX_HOOK_QUEUE_MAXSIZE，≥16）。普通
        # hook 满时淘汰旧普通 hook 控制堆积，用户插话与可靠投递可以越过容量上限。
        _q_maxsize = _resolve_hook_queue_maxsize()
        self._hook_message_queue: "queue.Queue[Dict]" = queue.Queue(maxsize=_q_maxsize)
        self._pre_tool_message_queue: "queue.Queue[Dict]" = queue.Queue(maxsize=_q_maxsize)

        # 繁忙时插话消息的取消回收：worker 取消排空 hook 队列时，未消费的用户插话
        # 收集到此（供停止后回填输入框，不丢失）；queue.Queue 无法删项，只能取回。
        self._interject_lock = threading.Lock()
        self._recovered_interjects: list = []

        # 统一服务事件桥的流所属会话（ConversationService.publish 的 session_id 来源）
        self._service_session = None
        # 统一会话服务（P2b）：绑定后的服务句柄 + 每会话 runner（session_id → SessionRunner）
        self._service = None
        self._runner_lock = threading.RLock()
        self._session_runners: Dict[str, Any] = {}
        # 会话归属必须由 backend 实例记录。HistoryManager 是全局共享的，
        # 不能用「历史里存在」推断会话属于当前窗口。
        self._owned_session_ids: set[str] = set()
        self._runner_partial_persist_at: Dict[str, float] = {}
        self._logged_turns: set[str] = set()
        self._runner_writing_sid = ""
        self._runner_persist_condition = threading.Condition(threading.RLock())
        self._runner_persist_pending: dict[str, tuple[dict, list[tuple[str, str]]]] = {}
        self._runner_persist_worker_running = False
        self._runner_persist_closing = False
        # 每会话引擎工厂（测试注入；None 时走默认 UIEngine 工厂）
        self._session_engine_factory: Optional[Callable] = None
        # UI 会话绑定（P2b UI 接入）：当前绑定 UI 的会话 id（切走 = 无头继续流）
        self._ui_session_id: str = ""
        # 每会话最近一次缓存命中统计（Worker 清理后仍可回看；切会话不串台）
        self._last_cache_stats_by_session: Dict[str, Dict] = {}
        # 旧窗口级单槽：仅作无会话上下文调用方的兼容兜底
        self._last_cache_stats: Optional[Dict] = None
        # UI 回调（trace 包装后的原始回调），按 _ui_session_id 动态分发给当前 UI 绑定会话
        self._ui_callbacks_wrapped: Dict[str, Callable] = {}
        # 窗口当前 agent（新绑定的会话引擎建好后同步，避免每会话引擎丢失窗口 agent 选择）
        self._ui_agent: str = ""
        self._ensuring_deferred: bool = False
        # 当前 UI 绑定会话的服务订阅句柄（pin 运行时；切走时释放）
        self._ui_subscription = None
        # 后台会话终态回调（session_id, event_name）：团队邮件按会话收尾（main_widget 注入）
        self._session_terminal_hook = None
        self._session_terminal_with_request = False

        # 核心组件（后端自己创建）
        self._session_manager: Optional[SessionManager] = None
        self._chat_engine: Optional[ChatEngine] = None
        self._tool_resources: Optional[Any] = None
        self._agent_manager: Optional[AgentManager] = None
        self._memory_manager: Optional[MemoryManagerCore] = None
        self._hook_manager: Optional[HookManager] = None
        self._session_store = None
        self._history_manager = None
        # 子代理/团队通知的独立 mailbox 投递器。内部通知不能复用普通
        # session.send，否则空闲时会被包装成一轮用户消息并启动父模型。
        self._internal_delivery_persistor: Optional[Callable[[ChatSession], bool]] = None
        self._internal_delivery_lock = threading.RLock()
        self._internal_delivery_pending: set[str] = set()
        self._current_project = None
        # ChatEngine 未创建前暂存的 UI 回调（延迟创建完成后补注册，见 set_all_callbacks）
        self._pending_engine_callbacks: Dict[str, Callable] = {}

        # 配置回调
        self._get_model_config: Optional[Callable] = None
        # 按会话解析模型配置的回调（session_id → config）；未注入时回退窗口级
        self._get_session_model_config: Optional[Callable] = None

        # 线程池
        self._thread_pool = dispatch.TaskPool()
        self._runner_persistence_finished.connect(self._on_runner_persistence_finished)
        self._background_session_pending: set[str] = set()
        self._background_session_start.connect(self._start_background_session, mode="queued")

        # 状态
        self._initialized = False

        # per-window 工具权限控制器（由 main_widget 在 initialize 之前注入）
        self._tool_permission_controller = None

        # ★ T3 修复：注册为活跃实例（插件热更新 plugin_changed 广播目标）。
        # cleanup() 中移除，避免已关闭窗口的 backend 被广播（防泄漏）。
        ChatBackend._active_instances.add(self)

    # ========== 属性访问 ==========

    @property
    def current_project(self) -> str:
        return self._current_project

    @property
    def session_manager(self) -> SessionManager:
        return self._session_manager

    @property
    def tool_permission_controller(self):
        """per-window 工具权限控制器（主窗口注入,供 engine 读取）"""
        return self._tool_permission_controller

    def set_tool_permission_controller(self, controller):
        """注入 per-window 工具权限控制器(必须在 initialize 之前调用)"""
        self._tool_permission_controller = controller

    @property
    def chat_engine(self) -> ChatEngine:
        return self._chat_engine

    @property
    def tool_resources(self):
        return self._tool_resources

    @property
    def agent_manager(self) -> AgentManager:
        return self._agent_manager

    @property
    def memory_manager(self) -> MemoryManagerCore:
        return self._memory_manager

    @property
    def hook_manager(self) -> Optional[HookManager]:
        return self._hook_manager

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    @property
    def session_store(self):
        """活跃存储引擎（StorageRegistry.get_active()，Phase C UI 收口）。

        冷启动防御：warmup 未执行时幂等加载系统插件（复用模块级门面）。
        多窗口共享同一引擎实例（registry 单例），db 连接与 SessionStore 单例一致。
        """
        try:
            return get_session_storage()
        except Exception as e:
            logger.warning(f"[ChatBackend] 存储引擎获取失败，回退 SessionStore: {e}")
            return self._session_store

    def get_session_storage(self):
        """实例门面：获取活跃存储引擎（委托模块级 get_session_storage）"""
        return get_session_storage()

    @property
    def history_manager(self):
        return self._history_manager

    def set_internal_delivery_persistor(self, persistor: Optional[Callable[[ChatSession], bool]]) -> None:
        """设置内部 mailbox 消息的同步持久化回调。

        回调必须在返回前确认消息已经交给存储层。返回 ``False`` 时，
        ``deliver_internal_message`` 会撤销刚追加的消息，让子代理收件箱
        保留事件等待下一次重试。
        """
        self._internal_delivery_persistor = persistor if callable(persistor) else None

    def forget_internal_delivery(self, event_id: str) -> None:
        """丢弃被取消上下文移除的 mailbox 投递号，允许后续重试。"""
        delivery_id = str(event_id or "").strip()
        if delivery_id:
            with self._internal_delivery_lock:
                self._internal_delivery_pending.discard(delivery_id)

    def _internal_delivery_is_busy(self, session_id: str = "") -> bool:
        """目标会话是否正在流式（并发对话：按会话 runner 引擎判定，不读窗口当前引擎）。"""
        sid = str(session_id or "")
        engine = None
        if sid:
            runner = self._session_runners.get(sid)
            if runner is not None:
                engine = getattr(runner, "engine", None)
            if engine is None and sid == self._ui_session_id:
                engine = self._chat_engine
        else:
            engine = self._chat_engine
        if engine is not None:
            try:
                if bool(engine.is_streaming):
                    return True
            except Exception:  # noqa: BLE001 - 服务快照仍可补足判定
                pass
        if sid:
            service = getattr(self, "_service", None)
            snapshot = getattr(service, "snapshot", None)
            if callable(snapshot):
                try:
                    state = snapshot(sid) or {}
                    return bool(state.get("running") or int(state.get("queued", 0) or 0) > 0)
                except Exception:  # noqa: BLE001 - 状态查询失败沿用引擎判定
                    pass
        return False

    def _persist_internal_delivery_fallback(self, session: ChatSession) -> bool:
        """宿主回调不可保存目标会话时，按会话 ID 写入历史。"""
        history = self._history_manager
        if history is None or getattr(session, "is_temp", False):
            return False
        sid = str(getattr(session, "session_id", "") or "")
        if not sid:
            return False
        try:
            update = getattr(history, "update_session_by_id", None)
            if callable(update) and callable(getattr(history, "get_session_by_session_id", None)):
                if history.get_session_by_session_id(sid, cache_messages=False) is not None:
                    return bool(update(sid, list(session.messages)))
            save = getattr(history, "save_session", None)
            if not callable(save):
                return False
            result = save(list(session.messages), title=getattr(session, "topic_summary", ""), session_id=sid)
            # HistoryManager.save_session 的兼容契约没有返回值。只要它没有
            # 抛异常，就表示保存请求已经交给存储层。明确返回 False 的存储
            # 插件才表示失败，不能把正常的 None 当作失败回滚 mailbox。
            return result is not False
        except Exception as exc:  # noqa: BLE001 - 由调用方回滚并保留收件箱
            logger.warning(f"[ChatBackend] 内部 mailbox 兜底保存失败: {exc}")
            return False

    def _persist_internal_delivery(self, session: ChatSession) -> bool:
        """优先由 UI 保存当前会话，后台会话则按 ID 走存储兜底。"""
        if getattr(session, "is_temp", False) is True:
            return True  # 临时会话以内存为准，不能为回执额外写历史。
        session_id = str(getattr(session, "session_id", "") or "")
        if session_id in self.__dict__.get("_logged_turns", ()):
            writer = self.__dict__.get("_turn_writers", {}).get(session_id)
            if writer is not None:
                # 当前轮内的来信占位和回执都是本轮写入，不能让后续工具与回复失去版本归属。
                return writer(self._save_internal_delivery, session, session_id)
        return self._save_internal_delivery(session, session_id)

    def _save_internal_delivery(self, session: ChatSession, session_id: str) -> bool:
        persistor = self._internal_delivery_persistor
        if callable(persistor):
            try:
                if persistor(session):
                    return True
            except Exception as exc:  # noqa: BLE001 - 后台会话仍可走独立存储路径
                logger.warning(f"[ChatBackend] UI mailbox 保存回调失败 {session_id[:8]}: {exc}")
            if session_id == str(self._ui_session_id or ""):
                return False
        return self._persist_internal_delivery_fallback(session)

    def deliver_internal_message(
        self,
        text: str,
        *,
        event_id: str,
        hook_event: str = "SessionSend",
        expected_session_id: str,
        subagent_mail: Optional[Dict[str, Any]] = None,
        subagent_batch: list[dict] | None = None,
        team_mail: Optional[Dict[str, Any]] = None,
        reply_options: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """投递父会话内部消息，允许同一会话的子代理来信合并唤醒。

        这条链对应父子 agent 的 mailbox 语义。父 worker 忙时消息进入可靠
        hook 队列，由当前轮消费。父 worker 空闲时直接追加隐藏消息并同步
        持久化。显式提供 reply_options 时，在同一临界区内决定是否需要唤醒，
        避免重复通知开启两次回复，或投递前后的忙态变化使消息无人消费。
        """
        session_id = str(expected_session_id or "").strip()
        if not session_id:
            return False
        from .message_content import invalidate_consolidate_cache
        from .subagent_quote import QUOTE_HOOK_EVENTS, is_pending_mail, public_delivery, public_mail_content

        # 批内仍是独立的隐藏消息，不能把问题拼成一封信，否则无法单独回答、去重或恢复。
        first = dict(text=text, event_id=event_id, hook_event=hook_event, subagent_mail=subagent_mail)
        items = {}
        for entry in (first, *(subagent_batch or ())):
            key = str(entry.get("event_id") or "").strip()
            body = str(entry.get("text") or "")
            event = str(entry.get("hook_event") or "SessionSend").strip() or "SessionSend"
            raw = entry.get("subagent_mail")
            mail = dict(raw) if isinstance(raw, dict) and raw else None
            if not key or key in items or not body.strip():
                return False
            if subagent_batch and (event not in QUOTE_HOOK_EVENTS or not mail or reply_options is None):
                return False
            if mail or event in QUOTE_HOOK_EVENTS:
                body, mail = public_mail_content(body, mail)
            item = {
                "role": "user", "content": body, "_hook_event": event,
                "_delivery_id": key, "_delivery_session_id": session_id, "_hook_injected": True,
            }
            if mail:
                mail["event_id"] = key
                for flag in ("pending", "starts_reply", "reply_group"):
                    mail.pop(flag, None)
                item["_subagent_mail"] = mail
            if event == "TeamMail" and team_mail:
                from .message_content import team_mail_envelope

                item["_team_mail"] = team_mail_envelope(team_mail)
            items[key] = item

        with self._internal_delivery_lock:
            # [统一会话] 按 session_id 定位目标会话：并发对话下子代理结果可投给
            # 后台会话（不必是窗口当前会话）。
            session = self._session_by_id(session_id)
            if session is None and reply_options is not None and self.owns_session(session_id):
                # 长任务结束前后台 runner 可能已被回收。只恢复此连接接管的会话。
                runner = self.ensure_session_runner(session_id)
                session = runner.session if runner else None
            if session is None:
                return False

            existing = session.messages
            busy = self._internal_delivery_is_busy(session_id)
            previous = {
                m["_delivery_id"]: m for m in existing
                if isinstance(m, dict) and m.get("_hook_injected") is True and m.get("_delivery_id") in items
            }
            # 旧库回执可能刚迁移到内存。只补存已读消息，不能因此重发同批其他来信。
            read = {key for key, message in previous.items() if not is_pending_mail(message)}
            if read:
                try:
                    if not self._persist_internal_delivery(session):
                        return False
                except Exception as exc:  # noqa: BLE001 - 保留收件箱重试
                    logger.warning(f"[ChatBackend] 既有 mailbox 消息迁移保存失败: {exc}")
                    return False
                self._internal_delivery_pending.difference_update(read)
                for key in read:
                    del items[key]
            retry = {key for key in items if key in previous or key in self._internal_delivery_pending}
            if retry:
                # 接管上次排空之后到达或启动失败的占位。用户主动停止的消息留待下次真实输入。
                deferred = retry if busy or reply_options is None else self.deferred_mail(session_id)
                for key in retry & deferred:
                    del items[key]
                for key in retry - deferred:
                    self._take_pending_delivery(session_id, key)
                    self._internal_delivery_pending.discard(key)
                    if key in previous:
                        existing.remove(previous[key])
                        invalidate_consolidate_cache(existing)
                        session.bump_messages_version()
            if not items:
                return True

            delivery_id = next(iter(items))
            if not busy:
                for key, item in items.items():
                    if mail := item.get("_subagent_mail"):
                        if key == delivery_id:
                            mail["starts_reply"] = True
                        else:
                            mail["reply_group"] = delivery_id

            def notify_subscribers():
                service = getattr(self, "_service", None)
                if service is None:
                    return
                for message in items.values():
                    payload = public_delivery(message)
                    if payload is not None:
                        if busy:
                            payload["pending"] = True
                        service.publish(session_id, ev.SUBAGENT_MAIL_DELIVERED, {"payload": payload})

            def append_message(message):
                extra = {}
                if mail := message.get("_subagent_mail"):
                    # 预写只保证可恢复。正式阅读位置由工作线程或空闲会话接手时确定。
                    extra["_subagent_mail"] = {**mail, "pending": True} if busy or reply_options is not None else mail
                if message.get("_team_mail"):
                    extra["_team_mail"] = message["_team_mail"]
                session.add_user_message(
                    message["content"], _hook_event=message["_hook_event"], _delivery_id=message["_delivery_id"],
                    _hook_injected=True, **extra,
                )

            if busy:
                for key, item in items.items():
                    if not _put_hook_message(self._hook_message_queue, dict(item)):
                        return False
                    self._internal_delivery_pending.add(key)
                if len(self._internal_delivery_pending) > 2048:
                    self._internal_delivery_pending = set(list(self._internal_delivery_pending)[-1024:])
                try:
                    if any("_subagent_mail" in item for item in items.values()):
                        for item in items.values():
                            append_message(item)
                        if not self._persist_internal_delivery(session):
                            logger.debug("[ChatBackend] 内部消息占位未保存，保留队列与收件箱")
                except Exception as exc:  # noqa: BLE001
                    logger.debug(f"[ChatBackend] busy prewrite session failed: {exc}")
                notify_subscribers()
                return True

            before_len = len(existing)
            try:
                for item in items.values():
                    append_message(item)
                if not self._persist_internal_delivery(session):
                    raise OSError("内部 mailbox 消息未确认落库")
            except Exception as exc:  # noqa: BLE001 - 失败必须回滚，收件箱稍后重试
                del existing[before_len:]
                session.bump_messages_version()
                session._update_timestamp()
                logger.warning(f"[ChatBackend] 内部 mailbox 投递失败，保留待重试: {exc}")
                return False

            if reply_options is not None:
                # 首封标记回复边界。所有来信必须在构建本轮模型请求前一起可见。
                for key in items:
                    self._set_mail_pending(session, key, False)
                head = items[delivery_id]
                try:
                    started = self.send_to_session(
                        session_id, head["content"], session=session, **reply_options,
                        _hook_event=head["_hook_event"], _delivery_id=delivery_id, _hook_injected=True,
                    )
                except Exception as exc:  # noqa: BLE001 - 保留收件箱重试
                    logger.warning(f"[ChatBackend] 内部消息启动失败: {exc}")
                    started = None
                if not started:
                    for key in items:
                        self._set_mail_pending(session, key, True)
                    return False
                if "_subagent_mail" in head:
                    # 已启动后即使保存失败也不能再次发送。收件箱等到落盘再确认。
                    try:
                        self._persist_internal_delivery(session)
                    except Exception as exc:  # noqa: BLE001 - 保留实时事件，等待空闲补存
                        logger.warning(f"[ChatBackend] 内部消息回执保存失败: {exc}")
            notify_subscribers()
            return True

    def mark_mail_answered(self, session_id: str, delivery_id: str) -> None:
        """只更新原来信的回执。答复内容保留在子线程，不能新增主对话消息或改变其顺序。"""
        if not dispatch.is_owner_thread():
            dispatch.post(lambda: self.mark_mail_answered(session_id, delivery_id))
            return
        from .subagent_quote import public_delivery

        with self._internal_delivery_lock:
            session = self._session_by_id(session_id)
            if session is None or not delivery_id:
                return
            for index in range(len(session.messages) - 1, -1, -1):
                message = session.messages[index]
                if message.get("_delivery_id") != delivery_id:
                    continue
                meta = message.get("_subagent_mail")
                if not isinstance(meta, dict) or meta.get("kind") != "question" or meta.get("answered"):
                    return
                updated = {**message, "_subagent_mail": {**meta, "answered": True}}
                ChatBackend._replace_mail(session, index, updated)
                self._persist_internal_delivery(session)
                if self._service and (payload := public_delivery(updated)):
                    self._service.publish(session_id, ev.SUBAGENT_MAIL_UPDATED, {"payload": payload})
                return

    @staticmethod
    def _replace_mail(session, index, message):
        # 来信可能已在增量缓存的尾部校验窗口之外。
        from .message_content import _TAIL_CHECK_W, invalidate_consolidate_cache

        messages = session.messages
        messages[index] = message
        if index < len(messages) - _TAIL_CHECK_W:
            invalidate_consolidate_cache(messages)
        session.bump_messages_version()

    @staticmethod
    def _set_mail_pending(session, delivery_id, pending):
        for index in range(len(session.messages) - 1, -1, -1):
            message = session.messages[index]
            if message.get("_delivery_id") != delivery_id or not message.get("_subagent_mail"):
                continue
            mail = dict(message["_subagent_mail"])
            if pending:
                mail["pending"] = True
            else:
                mail.pop("pending", None)
            ChatBackend._replace_mail(session, index, {**message, "_subagent_mail": mail})
            return

    def persist_mail_receipt(self, session_id: str, receipt_id: str) -> bool:
        """补存已读取的来信或成功的查询回执，不调用模型，不唤醒已回收的会话。"""
        with self._internal_delivery_lock:
            session = self._session_by_id(session_id)
            if session is None or not receipt_id or self._internal_delivery_is_busy(session_id):
                return False
            for message in reversed(session.messages):
                if message.get("role") == "tool" and message.get("tool_call_id") == receipt_id:
                    return bool(message.get("success", True)) and self._persist_internal_delivery(session)
                if message.get("_delivery_id") != receipt_id or message.get("_hook_injected") is not True:
                    continue
                mail = message.get("_subagent_mail")
                if isinstance(mail, dict) and not mail.get("pending"):
                    return self._persist_internal_delivery(session)
                break
            return False

    def deferred_mail(self, session_id: str) -> set[str]:
        """本进程已停止的请求留下的未读信。下一次真实发送取走后自动失效。"""
        q = self._hook_message_queue
        with q.mutex:
            return {
                item["_delivery_id"] for item in q.queue
                if isinstance(item, dict) and item.get("_defer_until_send")
                and item.get("_delivery_session_id") == session_id and item.get("_delivery_id")
            }

    def watch_internal_delivery(self, session_id, delivery_id, *, retry, stopped):
        """跟踪有时限的内部来信。只在上一轮错过队列项时续发，取消时不能重启会话。"""
        from ...dependencies import event_types as ev

        def on_event(_sid, event):
            if event.get("dropped") or event.get("type") not in (ev.RUN_FINISHED, ev.RUN_STOPPED):
                return
            if event["type"] == ev.RUN_STOPPED or not event.get("ok", True):
                stopped()
                return
            # 只检查尚未被 worker 取走的原件。_internal_delivery_pending 还可能含有
            # 已读但尚未持久化的投递号，单凭它不能开启新一轮。
            q = self._hook_message_queue
            with q.mutex:
                queued = any(
                    isinstance(item, dict)
                    and item.get("_delivery_session_id") == session_id
                    and item.get("_delivery_id") == delivery_id
                    and not item.get("_defer_until_send")
                    for item in q.queue
                )
            if queued:
                retry()

        sub = self._service_instance().subscribe(session_id, on_event)

        def close():
            sub.unsubscribe()
            with self._internal_delivery_lock:
                self._take_pending_delivery(session_id, delivery_id)
                self._internal_delivery_pending.discard(delivery_id)

        return close

    def _take_pending_delivery(self, session_id, delivery_id):
        """接管仅属目标会话的未消费条目，不影响其他会话或插话的次序。"""
        q = self._hook_message_queue
        with q.mutex:
            for index, item in enumerate(q.queue):
                if (
                    isinstance(item, dict)
                    and item.get("_delivery_session_id") == session_id
                    and item.get("_delivery_id") == delivery_id
                ):
                    del q.queue[index]
                    q.not_full.notify()
                    break
            else:
                return
        _ack_hook_messages(q, 1)

    def _reload_session_messages(self, session_id: str):
        """消息体重载器：SessionManager 释放非活跃会话消息体后按需重读。

        返回 None 表示重载器暂不可用，调用方会保持「已释放」状态而不写空消息。
        """
        hm = getattr(self, "_history_manager", None)
        if not hm:
            return None
        try:
            return hm.get_session_messages(session_id)
        except Exception as e:
            logger.warning(f"[ChatBackend] 重载会话消息失败 {session_id[:8]}: {e}")
            return None

    # ========== 初始化 ==========

    def initialize(
        self,
        get_model_config: Callable[[], Dict[str, Any]],
        workdir: str = None,
        get_session_model_config: Optional[Callable[[str], Dict[str, Any]]] = None,
        *,
        get_chat_cards: Callable[[], list[str]] | None = None,
    ):
        """
        后端初始化 - 自己创建所有组件（不依赖 Qt）

        [PERF] 组件创建分两段：
        - 同步段：首帧必需组件（SessionManager / HookManager / create_session /
          AgentManager 骨架 / HistoryManager），setup_ui 的 get_primary_agents
          等路径立即可用。
        - 延迟段：非首帧必需组件（MemoryManager / ToolResources / ChatEngine /
          SubAgentManager + MCP + git 预热）用 主循环定时器
          0/200/400/600ms 错峰创建，失败仅记日志不影响 UI 主流程。

        Args:
            get_model_config: 获取模型配置的回调
            get_session_model_config: 按会话获取模型配置
            get_chat_cards: 可选的后端卡片文本来源，不依赖窗口对象
            workdir: 工作目录
        """
        import time as _time

        _t0 = _time.perf_counter()
        logger.info("[ChatBackend] 初始化中...")

        self._get_model_config = get_model_config
        self._get_session_model_config = get_session_model_config
        self._get_chat_cards = get_chat_cards
        self._initial_workdir = workdir

        # 1. 创建 SessionManager（延迟导入，减少 import 级联）
        from ...dependencies import storage_store
        from .chat_session import SessionManager

        self._session_store = storage_store()
        self._session_manager = SessionManager()
        logger.info(f"[ChatBackend-Perf] SessionManager 创建完成 ({(_time.perf_counter() - _t0) * 1000:.0f}ms)")

        # 2. 创建 HookManager（必须在 create_session 之前）
        from ...dependencies import hook_manager_api
        HookManager = hook_manager_api.HookManager

        self._hook_manager = HookManager(self._thread_pool)
        # UI 有效性标志：当 UI 窗口关闭时应设为 False，防止 hook 回调访问已销毁的 UI
        self._ui_valid = True

        # Hook 完成回调 — 仅处理需要通过队列传递给 worker 的事件
        # 预对话事件（SessionStart, PreUserMessage, PostUserMessage 等）不经过此回调，
        # 由 engine.py 收集 trigger_event 返回值后直接注入 session.messages
        # 🛡️ 这些预对话事件由调用方以 trigger_async=False 同步触发，结果通过返回值 +
        # _inject_hook_to_session 直接写入 session.messages。若在 _execute_hook 同步路径中
        # 再走本回调，会出现「signal 早于 _inject_hook_to_session」竞态：
        # _on_hook_messages_changed 看到 session.messages 还是空的，但此时若处在
        # _create_new_session 留下的 _session_switched 哨兵窗口里，_on_messages_updated 会
        # 误报「worker 过期回调」并在 main_widget 中产生 WARNING 日志。
        # 直接 return 让最终的 signal 由调用方（create_session / trigger_session_event /
        # engine.send_message）在所有 hook 输出注入完成后再 emit。
        _PRE_DIALOG_EVENTS = {"SessionStart", "PreUserMessage", "PostUserMessage"}

        def on_hook_finished(
            event_name: str, output: str, success: bool, status_message: str = "", diff: Optional[dict] = None
        ):
            if not getattr(self, "_ui_valid", True):
                logger.debug("[HookManager] Hook callback skipped: UI already closed")
                return

            is_prompt_hook = event_name.startswith("__prompt__:")
            if is_prompt_hook:
                event_name = event_name[len("__prompt__:") :]

            # 🛡️ W1：异步 worker 完成回调标记（command/http 类型 hook 后台执行后
            # 回补注入用）。同步路径（trigger_async=False）无此前缀。
            # 🛡️ F1(W1-R2)：异步事件名可能携带触发时的 session_id（格式
            # `__async__:<event>:<sid>`），回补注入前校验当前会话一致。
            is_async_hook = event_name.startswith("__async__:")
            async_session_id = ""
            if is_async_hook:
                rest = event_name[len("__async__:") :]
                if ":" in rest:
                    event_name, _, async_session_id = rest.partition(":")
                else:
                    event_name = rest

            # [并发] 触发会话归属：HookManager 用 thread-local 传触发 context（回调 5 参
            # 拿不到 context），取 context.session_id，异步事件名里的 sid 兑底。
            # 入队消息带 _delivery_session_id，worker 消费时按自身 session_id 过滤/requeue。
            _finish_local = getattr(getattr(self, "_hook_manager", None), "_finish_local", None)
            _hook_ctx = getattr(_finish_local, "context", None) or {}
            source_session_id = str(_hook_ctx.get("session_id") or "") or async_session_id

            # BuildSystemPrompt hook 的输出已在 get_agent_system_prompt() 中直接注入 system prompt，
            # 不需要再通过队列注入到 assistant 消息中，跳过回调避免双重注入。
            if event_name == "BuildSystemPrompt":
                return

            # 🛡️ 预对话 hook 的输出由调用方负责直接注入 session.messages；
            # 这里再 emit signal 会和 _session_switched 哨兵冲突，同时还会污染
            # _hook_message_queue（运行时 不会消费 SessionStart 等预对话事件）。
            # 例外（W1）：异步路径（__async__ 前缀，UI 线程 SessionStart 的
            # command/http hook 后台执行）输出仅此一处回补注入，不注入则丢失。
            # 🛡️ F1(W1-R2)：回补注入前校验当前会话 == 触发时会话，不一致则丢弃
            # （用户已切换会话，注入会污染错误 session 的上下文）。
            if event_name in _PRE_DIALOG_EVENTS:
                if is_async_hook and success and output and output.strip():
                    target_sid = async_session_id or source_session_id
                    session = self._session_by_id(target_sid) if target_sid else self.get_current_session()
                    if session is not None and (not target_sid or session.session_id == target_sid):
                        _inject_hook_to_session(session, event_name, output, status_message)
                        if session.session_id == self._ui_session_id:
                            self._hook_messages_updated.emit()
                        else:
                            self._persist_runner_session(session, asynchronous=True)
                        logger.info(f"[HookManager] Async hook output injected: {event_name}")
                    else:
                        logger.info(
                            f"[HookManager] Async hook output dropped: "
                            f"{event_name}, target_sid={target_sid!r}"
                        )
                return

            logger.info(f"[HookManager] Hook callback: event={event_name}, success={success}")

            if not success:
                return

            # 跳过空输出（禁用/无匹配的 hook 不产生实际内容）
            if not output or not output.strip():
                return

            # PreToolUse → 独立队列（worker 在 tool 执行后立即消费，插入 tool result 之前）
            # PostToolUse → 主队列（在 loop 顶部消费，出现在 tool result 之后）
            # PluginChanged → 主队列（环境事件，触发时通常无活跃对话，排队至下轮 loop 顶部
            #   消费，AI 下一轮对话可见工具/MCP/插件增减明细）
            # prompt hooks → 主队列
            if event_name == "PreToolUse":
                pre_msg = _make_hook_message(event_name, output, status_message)
                if source_session_id:
                    pre_msg["_delivery_session_id"] = source_session_id
                _put_hook_message(self._pre_tool_message_queue, pre_msg)
                logger.debug("[HookManager] PreToolUse queued to pre-tool queue")
            elif is_prompt_hook or event_name in ("PostToolUse", "PluginChanged"):
                msg = _make_hook_message(event_name, output, status_message)
                # 结构化 diff 随消息入队：worker 消费时批内合并，开关抵消（净零）整批不注入
                if event_name == "PluginChanged" and diff:
                    msg["_plugin_diff"] = diff
                if source_session_id:
                    msg["_delivery_session_id"] = source_session_id
                _put_hook_message(self._hook_message_queue, msg)
                self._hook_messages_updated.emit()
                logger.debug(f"[HookManager] Hook queued for worker: {event_name}")

        self._hook_manager.set_on_finished_callback(on_hook_finished)

        # Hook 执行状态回调 — 转发为 事件通道供 UI 使用
        def on_hook_status(event_name: str, status_message: str, is_start: bool):
            if not getattr(self, "_ui_valid", True):
                return
            self.hook_status_changed.emit(event_name, status_message, is_start)

        self._hook_manager.set_on_status_callback(on_hook_status)

        # 4. 创建初始会话（不触发 SessionStart hook，避免重复初始化）
        self.create_session(trigger_hook=False)

        # 5. 使用全局共享的 AgentManager（只读数据，跨窗口复用）
        # agents_dir 传 None，智能体从已启用插件动态加载
        from .agent import AgentManager

        self._agent_manager = AgentManager.get_instance(None, self._hook_manager)
        logger.info(f"[ChatBackend] AgentManager 就绪，{len(self._agent_manager.list_agents())} 个 Agent")

        # 加载全局 hooks（从 PluginManager 获取路径）
        from ...dependencies import extensions_manager

        pm = extensions_manager()
        # 全局 hooks 存在 user-custom 插件目录，安全模式只加载系统插件
        from ...dependencies import safe_mode

        if pm.is_initialized() and not safe_mode.is_safe_mode():
            global_hooks_file = pm.get_global_hooks_file()
            if global_hooks_file.exists() and "user-custom" not in self._hook_manager._skill_to_hooks:
                try:
                    with open(global_hooks_file, "rb") as f:
                        config = json.loads(f.read())
                    skill_root = str(global_hooks_file.parent)
                    count = self._hook_manager.register_hooks_from_json(
                        "user-custom", skill_root, config, str(global_hooks_file)
                    )
                    if count > 0:
                        logger.info(f"[ChatBackend] Loaded {count} global hooks from {global_hooks_file}")
                except Exception as e:
                    logger.error(f"[ChatBackend] Failed to load global hooks from {global_hooks_file}: {e}")

        # 6. PluginManager 初始化已上移 PluginHostService（TabManagerWindow 启动时
        # 同步扫描，agent/命令数据经全局单例供本窗口复用）。

        # 旧覆盖层数据一次性迁移：非系统 hook 状态写回源文件、幽灵 id 清理
        # （必须等插件 hooks 全部注册完成后调用，否则会误删禁用插件的状态）
        try:
            self._hook_manager.migrate_legacy_hook_states()
        except Exception as e:
            logger.error(f"[ChatBackend] Hook state migration failed: {e}")

        # 7. HistoryManager（全局单例）
        # [PERF] 保持同步：main_widget 初始化时直接缓存 self.history_manager（92 处引用），
        # 延迟会导致历史面板引用 None 而静默失效。
        from drifox_zero.application import service as _service

        self._history_manager = _service("service.session_storage:history")()
        self._history_manager.set_session_removal_guard(self.session_removal_busy)

        # [MEM] 注入消息体重载器：此后 SessionManager 才会释放非活跃会话的消息体
        # （只保留当前 + 最近 DEFAULT_KEEP_MESSAGES 个常驻；实测单会话 27MB、
        # 15 个常驻 127MB）。未注入前一律不释放，保证数据可恢复。
        try:
            self._session_manager.set_messages_loader(self._reload_session_messages)
        except Exception as e:
            logger.warning(f"[ChatBackend] 注入消息体重载器失败（沿用全量常驻）: {e}")

        # [MEM] 批 IV：淘汰回调 → HistoryManager 权威释放（活跃集合 = 当前持有）。
        # 注入必须在 _history_manager 就绪之后（:612），与 set_messages_loader 同段。
        try:
            _hm = self._history_manager
            _sm = self._session_manager
            if _hm is not None and _sm is not None and hasattr(_hm, "release_messages_except"):
                # 热更新后仍从当前的历史管理器取得释放函数，避免保留旧版绑定方法。
                _sm.set_history_release(lambda active: _hm.release_messages_except(active))
        except Exception as e:
            logger.warning(f"[ChatBackend] 注入 evict 释放回调失败（跳过）: {e}")

        # [MEM] 会话 pin 谓词：运行中（流式未结束）的会话不得被淘汰/释放消息体，
        # 否则 32 并发对话时非当前会话的消息体被释放会丢刚发送的上下文。
        try:
            _sm = self._session_manager
            if _sm is not None and hasattr(_sm, "set_pin_predicate"):
                _sm.set_pin_predicate(self._is_session_pinned)
        except Exception as e:
            logger.warning(f"[ChatBackend] 注入会话 pin 谓词失败（跳过）: {e}")

        # 连接 hook 消息更新信号 → UI 刷新（跨线程安全）
        self._hook_messages_updated.connect(self._on_hook_messages_changed)
        self._deferred_runner_terminal.connect(
            self._on_deferred_runner_terminal, mode="queued"
        )

        # 8. 非首帧必需组件：主循环定时器 错峰创建（Memory/ToolResources/Engine/SubAgent/MCP/git）
        # [PERF] 延迟段组件失败仅记日志，不阻塞 UI 主流程；发送消息路径通过
        # ensure_deferred_components() 同步补建兜底。
        self._defer_non_critical_components()

        self._initialized = True
        self._start_team_delivery()
        logger.info("[ChatBackend] 初始化完成（同步段）")

    def _start_team_delivery(self):
        if self.__dict__.get("_team_delivery") is not None or self._history_manager is None:
            return
        from ...dependencies import team_delivery, teams
        from ...services.team_history import last_assistant_text, mail_was_responded
        from .message_content import team_mail_content, team_mail_envelope

        self._team_delivery = team_delivery.attach(
            self, manager=teams, schedule=dispatch.call_later,
            lookup=self._session_location_record, owned=self.owns_session,
            register=self.register_owned_session, busy=self._internal_delivery_is_busy,
            send=lambda sid, mail: self._submit_team_turn(
                sid, team_mail_content(mail), team_mail_envelope(mail),
            ),
            responded=mail_was_responded, result=last_assistant_text,
        )

    def _release_team_delivery(self):
        # A live source upgrade may leave a previous-generation backend holding
        # the old bare worker and its registry. Detach just this client in that
        # case; worker.close() would stop delivery for every remaining client.
        previous_registry = self.__dict__.pop("_team_delivery_registry", None)
        delivery = self.__dict__.pop("_team_delivery", None)
        if previous_registry is not None:
            previous_registry.detach(self)
        elif delivery is not None:
            delivery.close()

    def _submit_team_turn(self, sid, content, envelope):
        request_id = uuid.uuid4().hex
        service = self._service_instance()
        delivery = self.__dict__.get("_team_delivery")

        def terminal(_, event):
            kind = event.get("type")
            if event.get("request_id") != request_id or kind not in (ev.RUN_FINISHED, ev.RUN_STOPPED):
                return
            subscription.unsubscribe()
            if delivery is not None:
                outcome = "stopped" if kind == ev.RUN_STOPPED else "stream_finished" if event.get("ok", True) else "error"
                delivery.terminal(sid, outcome, self._session_by_id(sid), mail_id=envelope["id"])

        subscription = service.subscribe(sid, terminal)
        accepted = False
        try:
            accepted = self.send_to_session(
                sid, content, request_id=request_id, _hook_event="TeamMail", _team_mail=envelope,
                _turn_id=f"team-mail:{envelope['id']}",
            )
            return accepted
        finally:
            if not accepted:
                subscription.unsubscribe()

    def retry_team_delivery(self, sid):
        if delivery := self.__dict__.get("_team_delivery"):
            if sid in delivery.failed():
                delivery.retry(sid)
                return True
        return False

    def team_delivery_failures(self):
        delivery = self.__dict__.get("_team_delivery")
        return delivery.failed() if delivery else []

    # ========== 非首帧必需组件：主循环定时器 错峰创建 ==========

    def _defer_non_critical_components(self):
        """[PERF] 非首帧必需组件错峰创建（批4：已迁移至窗口 DeferredTaskQueue）

        组件与语义不变：
        - 0ms:   MemoryManagerCore（全局单例，ToolResources 依赖）→ N16
        - 200ms: ToolResources→ N17
        - 400ms: ChatEngine（依赖 tool_resources）→ N18
        - 600ms: SubAgentManager + MCP 连接 + git 缓存预热 → N19

        注册与调度经窗口侧队列（OpenAIChatToolWindow.__init__ 持有
        DeferredTaskQueue，保序 O2 create_memory→create_tool、
        O3 create_tool→create_engines）；本方法保留为空壳兼容调用点。
        失败处理与 None 守卫语义不变；发送消息路径仍由
        ensure_deferred_components() 同步兜底。
        """

    def _deferred_create_memory_manager(self):
        """0ms 批：MemoryManagerCore（全局单例，跨窗口共享）"""
        try:
            from .memory_manager import MemoryManagerCore

            self._memory_manager = MemoryManagerCore.get_instance()
            logger.debug("[ChatBackend] MemoryManager 延迟创建完成")
        except Exception as e:
            logger.error(f"[ChatBackend] MemoryManager 延迟创建失败: {e}")

    def _deferred_create_tool_resources(self):
        """200ms 批：ToolResources（含 plugins.tool_backend.toolkit 级联 import）"""
        if self._tool_resources is not None:
            return
        try:
            from ...dependencies import tool_resources

            self._tool_resources = tool_resources.open_resources(workdir=self._initial_workdir, backend=self)
            if self._memory_manager:
                self._tool_resources.set_memory_manager(self._memory_manager)
            self._tool_resources.set_llm_config_getter(self._get_model_config)
            self._tool_resources.set_agent_manager(self._agent_manager)
            # Startup already selected a project in the initialize receipt.
            # Do not make Qt probe readiness and issue a second project/context RPC.
            if self._current_project:
                self._tool_resources.set_current_project(self._current_project)
            session = self.get_current_session()
            if session is not None:
                self._tool_resources.set_session_context(session.session_id)
            # 初始化团队上下文（窗口 ID + 当前 agent，供团队工具使用）
            if self._tool_resources._builtin_tools:
                agent_name = self._agent_manager.list_agents(include_hidden=False)
                default_agent = agent_name[0].name if agent_name else "build"
                self._tool_resources._builtin_tools.set_team_context(self._window_id, default_agent)
            # 设置 AgentManager 的 builtin_tools 引用（用于获取 MCP 工具 schema）
            self._agent_manager._builtin_tools = self._tool_resources._builtin_tools
            logger.info("[ChatBackend] ToolResources 延迟创建完成")
            self.tool_resources_ready.emit()
        except Exception as e:
            logger.error(f"[ChatBackend] ToolResources 延迟创建失败: {e}")

    def _prewarm_lsp_imports(self):
        """预热前移：LSP 重链 import（lsp_manager→lsp_client→lsprotocol/pygls ~255ms）

        a1 预热前移（#F22）：把 N17 create_tool_resources 里 importlib._lock 上
        的 LSP 级联 import 拆到 60ms 批提前执行，两段均低于 watchdog 500ms 阈值。
        仅 import 不构造：lsp 单例仍由原路径惰性创建，acquire 语义不变。幂等
        （重复 import 命中 sys.modules 缓存）。失败非致命，仅告警。
        """
        try:
            # [PERF #36] LSP 按配置预热：未配置 LSP 服务器时跳过 lsp_manager→
            # lsprotocol/pygls 重链 import（~255ms）。守卫保守：PluginManager
            # 未就绪或读取异常时无法判定 → 照旧预热（不误伤已配置用户）；
            # 已就绪且配置为空 → 跳过（消费接口 _ensure_started 按需拉起，行为不变）。
            try:
                from ...dependencies import extensions_manager

                pm = extensions_manager()
                if pm is not None and pm.is_initialized() and not pm.get_lsp_configs():
                    logger.debug("[ChatBackend] 未配置 LSP 服务器，跳过 import 预热")
                    return
            except Exception:
                pass
            from ...dependencies import lsp_manager

            _ = lsp_manager.get_lsp_manager
        except Exception as e:
            logger.warning(f"[ChatBackend] LSP import 预热失败（非致命）: {e}")

    def _deferred_create_engines(self):
        """400ms 批：ChatEngine（依赖 tool_resources）

        幂等守卫：发送关键路径的 ensure_deferred_components() 可能已同步创建
        （团队 leader 自动开场早于错峰的 create_engines 队列任务）。缺失守卫时
        重复创建会覆盖 _chat_engine，而正在运行的 worker 仍持有旧实例——
        flush 把 UI 回调注册进新实例，旧实例回调字典为空，表现为团队对话
        后台正常但前端卡片空白（2026-09-15 团队成员无法对话的根因）。
        """
        if self._ui_session_id:
            # UI 会话路径：为当前绑定会话建 runner 引擎（每会话独立引擎）
            sid = self._ui_session_id
            runner = self._session_runners.get(sid)
            if runner is not None and runner.engine is self._chat_engine:
                return
            if self._tool_resources is None:
                logger.warning("[ChatBackend] ToolResources 未创建，跳过引擎延迟创建")
                return
            try:
                from ...dependencies import extensions_components

                extensions_components.ensure_runtime_watcher("engines")
                self.bind_ui_session(sid, create=True)
                logger.info("[ChatBackend] 会话引擎延迟创建完成")
            except Exception as e:
                logger.error(f"[ChatBackend] 会话引擎延迟创建失败: {e}")
            return
        if self._chat_engine is not None:
            return
        if self._tool_resources is None:
            logger.warning("[ChatBackend] ToolResources 未创建，跳过引擎延迟创建")
            return
        try:
            from ..engines.ui import ChatEngine
            from ...registries.engine_registry import create_engine_for_slot
            from ...dependencies import extensions_components

            # 触发引擎 watcher（注册/热重载），无插件时 no-op
            extensions_components.ensure_runtime_watcher("engines")
            # 多窗口隔离：团队成员窗口使用 team_member 策略（跳过 Pre/PostAssistant
            # 等主对话语义 hook，避免污染成员的邮件驱动对话流边界）。
            hook_policy_id = self._resolve_hook_policy_id()
            self._chat_engine = create_engine_for_slot(
                "ui",
                ChatEngine,
                session_manager=self._session_manager,
                get_model_config=self._session_model_config_getter(self._ui_session_id or ""),
                tool_resources=self._tool_resources,
                agent_manager=self._agent_manager,
                get_chat_cards=self._build_chat_cards_context,
                backend=self,
                hook_policy_id=hook_policy_id,
            )
            logger.info("[ChatBackend] ChatEngine 延迟创建完成")
            # [审查 #8r Bug C] 窗口构造期暂存的 UI 回调（流式更新等）补注册
            self._flush_pending_engine_callbacks()
        except Exception as e:
            logger.error(f"[ChatBackend] ChatEngine 延迟创建失败: {e}")


    def _deferred_warm_git_cache(self):
        """600ms 批：git 缓存预热（子智能体宿主由 system-subagent 插件自建）"""
        if self._tool_resources is None:
            return
        # MCP 自动发现/连接已上移 PluginHostService（全局一次，非每窗口）。

        # 后台预热 git 缓存，避免 create_session 时同步执行 git 子进程（~1.1s）
        try:
            project_root = self._tool_resources.get_workdir() if self._tool_resources else ""
            if project_root is None:
                project_root = ""
            self._warm_git_cache(project_root)
        except Exception as e:
            logger.error(f"[ChatBackend] git 缓存预热失败: {e}")

    def ensure_deferred_components(self):
        """发送消息等关键路径：同步补建延迟组件（主循环定时器 未触发时兜底）

        用户可能在 600ms 延迟窗口内发起首条消息，此时 chat_engine 尚未创建，
        发送会静默失败。此方法按依赖顺序同步创建缺失组件，保证发送路径可用。
        """
        if getattr(self, "_ensuring_deferred", False):
            return
        self._ensuring_deferred = True
        try:
            if self._ui_session_id:
                sid = self._ui_session_id
                runner = self._session_runners.get(sid)
                if runner is not None and runner.engine is self._chat_engine:
                    return
                if self._memory_manager is None:
                    self._deferred_create_memory_manager()
                if self._tool_resources is None:
                    self._deferred_create_tool_resources()
                if self._tool_resources is not None:
                    self.bind_ui_session(sid, create=True)
                return
            if self._chat_engine is not None:
                return
            if self._memory_manager is None:
                self._deferred_create_memory_manager()
            if self._tool_resources is None:
                self._deferred_create_tool_resources()
            if self._chat_engine is None:
                self._deferred_create_engines()
        finally:
            self._ensuring_deferred = False

    # ========== 统一会话服务：会话级 runner（P2b）==========

    def bind_service(self, service=None):
        """绑定统一会话服务（幂等）：登记运行时释放钩子，返回服务句柄。"""
        from .service import ConversationService

        svc = service or ConversationService.get_instance()
        if self._service is svc:
            return svc
        if self._service is not None:
            try:
                self._service.remove_release_hook(self._on_service_release_runtime)
            except Exception:
                pass
            try:
                self._service.remove_question_listener(self._on_service_question_event)
            except Exception:
                pass
        self._service = svc
        if hasattr(svc, "add_release_hook"):
            svc.add_release_hook(self._on_service_release_runtime)
        try:
            add_question_listener = getattr(svc, "add_question_listener", None)
            if callable(add_question_listener):
                add_question_listener(self._on_service_question_event)
        except Exception:
            pass
        return svc

    def _on_service_question_event(self, session_id: str, event: str, data: dict) -> None:
        """会话级提问生命周期（含后台会话）→ 事件通道，由窗口转给 question.control 订阅者。"""
        try:
            sid = str(session_id or "")
            if not sid:
                return
            if sid not in self._session_runners and sid != self._ui_session_id:
                return
            payload = dict(data or {})
            payload["event"] = str(event or "")
            payload.setdefault("session_id", sid)
            self.service_question_event.emit(sid, payload)
        except Exception as exc:  # noqa: BLE001 - 监听转发失败不得打断服务分发
            logger.debug(f"[ChatBackend] 会话提问事件转发失败 {str(session_id)[:8]}: {exc}")

    def _service_instance(self):
        if self._service is None:
            self.bind_service()
        return self._service

    def _on_service_release_runtime(self, session_id: str) -> None:
        """会话运行时被服务释放（冷却/驱逐/遗忘）：清理该会话 runner 的引擎重对象。

        [并发] 释放钩子是 deferred 执行的：期间会话可能已被 ensure_session_runner
        重建（有新 runtime/新 runner），此时不得把新 runner 当成旧的 pop 并 cleanup。
        """
        svc = self._service
        if svc is not None:
            try:
                if svc.runtime_alive(session_id):
                    return
            except Exception:  # noqa: BLE001 - 状态查询失败按已释放继续清理
                pass
        self._end_approval(session_id)
        self.__dict__.get("_retry_tails", {}).pop(session_id, None)
        self.__dict__.get("_turn_writers", {}).pop(session_id, None)
        self.__dict__.setdefault("_logged_turns", set()).discard(session_id)
        runner = self._session_runners.pop(session_id, None)
        if runner is None:
            return
        try:
            runner.cleanup()
        except Exception as exc:  # noqa: BLE001 - 释放钩子异常不得打断服务
            logger.debug(f"[ChatBackend] 释放会话 runner 失败 {session_id[:8]}: {exc}")

    def ensure_session_runner(self, session_id: str, session=None):
        """获取/创建会话 runner 并挂到 ConversationService 运行时（每会话一份引擎）。

        [并发] get-or-create 在 _runner_lock 内做双重检查：多线程（UI 线程/后台事件）
        同时为同一会话建 runner 时不得各建一个（孤儿引擎 + 回调被覆盖）。
        """
        sid = str(session_id or "")
        if not sid:
            return None
        if session is not None and str(getattr(session, "session_id", "") or "") != sid:
            logger.warning(f"[ChatBackend] 拒绝绑定错位会话对象: {sid[:8]}")
            return None
        if session is not None:
            self._owned_session_ids.add(sid)
        lock = getattr(self, "_runner_lock", None)
        if lock is None:
            lock = self._runner_lock = threading.RLock()
        with lock:
            runner = self._session_runners.get(sid)
            if runner is not None:
                if session is not None and runner.session is not session:
                    self.resolve_session_for_runner(session)
                return runner
            if session is None:
                session = self._session_by_id(sid)
            if session is None and sid in self._owned_session_ids:
                # [统一会话] 已由本 backend 接管的后台会话可能被 sweep 回收；
                # 从历史重建前先校验归属，避免全局 HistoryManager 把别的窗口会话
                # 当成本窗口会话重新启动。
                session = self._load_session_from_history(sid)
            if session is None:
                logger.warning(f"[ChatBackend] ensure_session_runner 找不到本窗口会话: {sid[:8]}")
                return None
            self._owned_session_ids.add(sid)
            engine = self._create_session_engine(session)
            if engine is None:
                return None
            self._install_session_bridge(sid, engine)
            from .runner import SessionRunner

            svc = self._service_instance()
            runner = SessionRunner(sid, session, engine, svc)
            runner.queue_drop_sink = self._on_ui_session_event
            runner.bind_callbacks = self._install_request_bridge
            if getattr(self, "_api_session_id", "") == sid:
                runner.exclusive_request_id = self._api_request_id
            self._session_runners[sid] = runner
            if hasattr(svc, "attach_runner") and svc.attach_runner(sid, runner) is False:
                self._session_runners.pop(sid, None)
                runner.cleanup()
                return None
            return runner

    def _load_session_from_history(self, session_id: str):
        """从历史记录构造 ChatSession（定向发送时内存无会话的兜底）。"""
        hm = self._history_manager
        if hm is None or not session_id or session_id not in self._owned_session_ids:
            return None
        try:
            record = hm.get_session_by_session_id(session_id, cache_messages=False)
        except Exception as exc:  # noqa: BLE001 - 读取失败按无记录处理
            logger.debug(f"[ChatBackend] 读取历史会话失败 {session_id[:8]}: {exc}")
            return None
        return self._session_from_history_record(session_id, record)

    @staticmethod
    def _session_from_history_record(session_id: str, record):
        if not record:
            return None
        try:
            from .chat_session import ChatSession

            title = record.get("title") or record.get("name") or "历史对话"
            metadata = dict(record.get("metadata", {}) or {})
            if record.get("worktree_path") and not metadata.get("worktree_path"):
                metadata["worktree_path"] = record.get("worktree_path")
            return ChatSession.from_dict(
                {
                    **record,
                    "session_id": record.get("session_id") or session_id,
                    "name": title,
                    "topic_summary": title,
                    "messages": record.get("messages") or [],
                    "metadata": metadata,
                    "originating_project": (
                        record.get("originating_project") or record.get("project") or ""
                    ),
                }
            )
        except Exception as exc:  # noqa: BLE001 - 构造失败按无法解析处理
            logger.warning(f"[ChatBackend] 从历史重建会话失败 {session_id[:8]}: {exc}")
            return None

    def resolve_session_for_runner(self, session):
        """Resolve a history-loaded session to the object owned by its runner."""
        if session is None:
            return None
        sid = str(getattr(session, "session_id", "") or "")
        runner = self._session_runners.get(sid)
        if runner is None:
            return session
        current = getattr(runner, "session", None)
        if current is None or current is session:
            return current or session
        # 服务已释放并行槽时，最后一份完整快照仍可能在等写盘。旧历史不能覆盖执行器。
        if self.session_removal_busy(sid):
            return current
        replace = getattr(runner, "replace_session", None)
        if callable(replace) and replace(session):
            return session
        return current

    def bind_ui_session(self, session_id: str, session=None, *, create: Optional[bool] = None):
        """把 UI 绑定切到 session_id：该会话 runner 引擎成为当前引擎并挂 UI 回调。

        切走会话不停止其 run（无头继续流）：事件分发器按 ``_ui_session_id``
        动态决定是否调用 UI 回调。``create=None`` 时按延迟组件是否就绪自动决定
        是否创建引擎（启动早期不建，等延迟批/发送兜底）。
        """
        sid = str(session_id or "")
        if not sid:
            return None
        prev_sid = self._ui_session_id
        self._ui_session_id = sid
        if session is not None:
            session = self.resolve_session_for_runner(session)
        runner = self._session_runners.get(sid)
        if runner is not None and runner.engine is self._chat_engine and prev_sid == sid:
            return runner
        if runner is None:
            if create is None:
                create = self._session_engine_factory is not None or self._tool_resources is not None
            if create:
                runner = self.ensure_session_runner(sid, session)
            if runner is None:
                self._chat_engine = None
                return None
        elif session is not None and runner.session is not session:
            session = self.resolve_session_for_runner(session)
        try:
            from ...dependencies import tools_team_members

            bound_session = getattr(runner, "session", None) or session
            target_agent = tools_team_members.session_agent(bound_session) or self._ui_agent
        except Exception:  # noqa: BLE001 - 读取失败退回窗口 agent
            target_agent = self._ui_agent
        if target_agent:
            set_agent = getattr(runner.engine, "set_current_agent", None)
            if callable(set_agent):
                try:
                    set_agent(target_agent)
                except Exception:  # noqa: BLE001 - agent 同步失败不影响绑定
                    pass
        self._chat_engine = runner.engine
        self._install_session_bridge(sid, runner.engine)
        self._bind_ui_subscription(sid)
        if self._pending_engine_callbacks:
            # UI 回调已由 _ui_callbacks_wrapped 按会话分发，不再走旧暂存补注册
            self._pending_engine_callbacks.clear()
        return runner

    def _bind_ui_subscription(self, sid: str) -> None:
        """当前 UI 绑定会话订阅服务事件流（pin 住运行时，防静止期被 sweep 释放）。"""
        prev = self._ui_subscription
        self._ui_subscription = None
        if prev is not None:
            try:
                prev.unsubscribe()
            except Exception:  # noqa: BLE001 - 取消失败不影响重新订阅
                pass
        if not sid:
            return
        try:
            svc = self._service_instance()
            self._ui_subscription = svc.subscribe(sid, self._on_ui_session_event)
        except Exception:  # noqa: BLE001 - 订阅失败不拦绑定
            self._ui_subscription = None

    def _on_ui_session_event(self, session_id: str, event: dict) -> None:
        """当前 UI 绑定会话的服务事件 sink → 信号（跨线程投回主线程刷新 UI）。

        流式正文仍由引擎 UI 回调驱动；这里补「等待审批/回答」等状态增量：
        后台转 waiting_answer 后切回、或审批/回答后收卡都靠这条事件通知。
        """
        try:
            self.ui_session_event.emit(str(session_id or ""), event)
        except Exception as exc:  # noqa: BLE001 - 信号发射失败不得打断服务分发
            logger.debug(f"[ChatBackend] UI 服务事件转发失败 {str(session_id)[:8]}: {exc}")

    def session_runner(self, session_id: str):
        """取会话 runner（无则 None；不创建）。"""
        return self._session_runners.get(str(session_id or ""))

    def forget_session(self, sid: str) -> None:
        """已确认移除后，撤销订阅、运行时、所有权和仅属该会话的内存数据。"""
        if not sid:
            return
        self.__dict__.get("_retained_temp_sessions", {}).pop(sid, None)
        if self._ui_session_id == sid:
            self._bind_ui_subscription("")
            self._ui_session_id = ""
            self._chat_engine = None
        if self._service is not None:
            self._service.forget_session(sid)
        self._on_service_release_runtime(sid)
        self._owned_session_ids.discard(sid)
        self._runner_partial_persist_at.pop(sid, None)
        self.__dict__.setdefault("_logged_turns", set()).discard(sid)
        self._last_cache_stats_by_session.pop(sid, None)
        # 只清本会话尚未交给 worker 的定向消息，保留其余会话的顺序及 join 计数。
        for q in (self._hook_message_queue, self._pre_tool_message_queue):
            removed = []
            with q.mutex:
                for _ in range(len(q.queue)):
                    item = q.queue.popleft()
                    if isinstance(item, dict) and item.get("_delivery_session_id") == sid:
                        removed.append(item)
                    else:
                        q.queue.append(item)
                if removed:
                    q.not_full.notify_all()
            _ack_hook_messages(q, len(removed))
            for item in removed:
                self.forget_internal_delivery(item.get("_delivery_id", ""))
        with self._interject_lock:
            self._recovered_interjects = [
                item for item in self._recovered_interjects if item.get("_delivery_session_id") != sid
            ]
        manager = self._session_manager
        if manager is not None:
            for index, session in reversed(list(enumerate(manager.get_all_sessions()))):
                if session.session_id == sid:
                    manager.delete_session(index)
        from ...dependencies import event_bus

        event_bus().publish(ev.SESSION_REMOVED, session_id=sid, window_id=self._window_id)

    def refresh_management_session(self, session_id: str) -> bool:
        """桌面用户显式刷新选中会话，不修改会话历史、角色或权限。"""
        from ...dependencies import base_settings, tools_registry

        sid = str(session_id or "")
        if not sid or sid != self._ui_session_id or not self.owns_session(sid):
            return False
        if base_settings().ai_capability_management.value is not True:
            return False
        if self.session_removal_busy(sid):
            return False
        registry = tools_registry()
        if not any(registry.has(name) for name in ("manage_capabilities", "manage_settings")):
            return False
        if not self._service_instance().refresh_idle_session_version(sid):
            return False
        runner = self.session_runner(sid)
        invalidate = getattr(getattr(runner, "engine", None), "invalidate_tools_snapshot", None)
        if callable(invalidate):
            invalidate(sid)
        return True

    def session_removal_busy(self, session_id: str) -> bool:
        """生成、等待派发和最后一次快照写入期间禁止删除或归档。"""
        if self._is_session_pinned(session_id):
            return True
        with self._runner_persist_condition:
            return session_id in self._runner_persist_pending or self._runner_writing_sid == session_id

    def _is_session_pinned(self, session_id: str) -> bool:
        """运行中的会话 pin 住：SessionManager 不淘汰、不释放其消息体。

        判据 = runner 引擎在流式 或 统一服务里该会话有 running/排队请求
        （svc 已派发但引擎还没置 is_streaming 的空窗同样 pin 住）。
        """
        sid = str(session_id or "")
        runner = self._session_runners.get(sid)
        if runner is not None:
            try:
                if bool(getattr(runner, "busy", False)):
                    return True
            except Exception:  # noqa: BLE001 - 状态读取失败继续看服务态
                pass
        svc = self._service
        if svc is not None:
            try:
                snap = svc.snapshot(sid) or {}
                if snap.get("running") or snap.get("queued"):
                    return True
            except Exception:  # noqa: BLE001 - 服务快照失败按未 pin 处理
                pass
        return False

    def session_snapshot(self, session_id: str) -> dict:
        """取统一服务快照（活动表行 / 运行态 / 挂起交互载荷）；失败返回空 dict。"""
        sid = str(session_id or "")
        if not sid:
            return {}
        try:
            return self._service_instance().snapshot(sid) or {}
        except Exception as exc:  # noqa: BLE001 - 快照失败按无快照处理
            logger.debug(f"[ChatBackend] 会话快照获取失败 {sid[:8]}: {exc}")
            return {}

    def approval_state(self, session_id: str, call_id: str) -> dict:
        item = getattr(self, "_session_approvals", {}).get(session_id)
        return item.snapshot() if item and item.cid == call_id and item.current() else {}

    def _end_approval(self, sid, request_id=None):
        items = getattr(self, "_session_approvals", {})
        item = items.get(sid)
        if item and (not request_id or item.rid == request_id):
            items.pop(sid).cancel()

    def _begin_approval(self, sid):
        from ...dependencies import approval_api
        SessionApproval = approval_api.SessionApproval

        self._end_approval(sid)
        state = self.session_snapshot(sid)
        if (state.get("pending") or {}).get("type") != "permission_requested":
            return
        item = SessionApproval(self, sid, state)
        self.__dict__.setdefault("_session_approvals", {})[sid] = item
        try:
            item.start()
        except Exception:
            self._end_approval(sid)
            logger.exception("[Permission] 审批策略不可用，保留人工审批")

    def _session_by_id(self, session_id: str):
        if not session_id:
            return None
        try:
            if self._session_manager is not None:
                for s in self._session_manager.get_all_sessions():
                    if getattr(s, "session_id", "") == session_id:
                        self._owned_session_ids.add(str(session_id))
                        return s
        except Exception:
            pass
        runner = self._session_runners.get(session_id)
        if runner is not None:
            self._owned_session_ids.add(str(session_id))
            return runner.session
        retained = self.__dict__.get("_retained_temp_sessions", {}).get(session_id)
        return retained[0] if retained and retained[0].is_temp else None

    def _retain_current_temp_session(self):
        """临时会话正文由连接持有，仅在内存中保留，绝不进入历史存储。"""
        session = self.get_current_session() if self._session_manager is not None else None
        if session is None or not session.is_temp:
            return
        from .message_content import _is_hook_message

        sid = session.session_id
        if not (self._is_session_pinned(sid) or any(
            m.get("role") in ("user", "assistant", "tool") and not _is_hook_message(m)
            for m in session.messages
        )):
            return
        path = self.tool_resources.get_workdir() if self.tool_resources else None
        if path:
            self.__dict__.setdefault("_retained_temp_sessions", {})[sid] = (session, str(path))

    def owns_session(self, session_id: str) -> bool:
        """判断会话是否由此 backend 接管，包含 runner 被回收后的会话。"""
        sid = str(session_id or "")
        if not sid or (sid not in self._owned_session_ids and self._session_by_id(sid) is None):
            return False
        runner_of = getattr(getattr(self, "_service", None), "runner_of", None)
        attached = runner_of(sid) if callable(runner_of) else None
        return attached is None or attached is self._session_runners.get(sid)

    def _session_location_record(self, sid: str):
        """工具只需顶层项目和路径。流式索引的正文为空，此处无需补读消息或解压附件。"""
        history = self._history_manager
        peek = getattr(history, "peek_session_record", None)
        if callable(peek):
            record = peek(sid)
            if isinstance(record, dict):
                return record
        # 后台和 CLI 会话可能不在列表索引中。按当前会话读表头，避免每个工具解压整个消息日志。
        header = getattr(history, "get_session_header", None)
        if callable(header):
            return header(sid)
        return history.get_session_by_session_id(sid, cache_messages=False)

    def get_session_project(self, session_id: str) -> str:
        """按会话读取项目，后台调用不依赖窗口当前项目。"""
        sid = str(session_id or "")
        session = self._session_by_id(sid)
        if session is not None:
            project = str(getattr(session, "originating_project", "") or "")
            metadata = getattr(session, "metadata", None)
            if not project and isinstance(metadata, dict):
                project = str(metadata.get("project") or "")
            if project:
                return project
        if sid and sid in self._owned_session_ids and self._history_manager is not None:
            try:
                record = self._session_location_record(sid)
                if record:
                    project = str(record.get("project") or "")
                    if project:
                        return project
            except Exception:
                pass
        if sid and sid == self._ui_session_id:
            return str(self._current_project or "")
        return "默认项目"

    def get_session_workdir(self, session_id: str) -> str:
        """按会话解析工作目录，后台 run 不读取前台当前目录。"""
        sid = str(session_id or "")
        executor = self._tool_resources
        if sid and sid == self._ui_session_id and executor is not None:
            path = getattr(executor, "_workdir", None)
            if path:
                return str(path)

        retained = self.__dict__.get("_retained_temp_sessions", {}).get(sid)
        if retained and retained[0].is_temp and os.path.isdir(retained[1]):
            return retained[1]
        session = self._session_by_id(sid)
        metadata = getattr(session, "metadata", None)
        if isinstance(metadata, dict):
            for key in ("worktree_path", "workdir"):
                path = str(metadata.get(key) or "")
                if path and os.path.isdir(path):
                    return path

        # worktree_path is stored as a history column in older records, outside metadata.
        if sid and sid in self._owned_session_ids and self._history_manager is not None:
            try:
                record = self._session_location_record(sid)
                if record:
                    for key in ("worktree_path", "workdir"):
                        path = str(record.get(key) or "")
                        if path and os.path.isdir(path):
                            return path
            except Exception:
                pass

        project = self.get_session_project(sid)
        if self._memory_manager is not None:
            try:
                path = self._memory_manager.get_working_directory(project)
                if path:
                    return str(path)
            except Exception:
                pass

        # Never fall back to the executor's mutable foreground workdir for a background run.
        return str(getattr(self, "_initial_workdir", "") or "")

    def _create_session_engine(self, session):
        """创建会话级独立引擎（测试可注入 ``_session_engine_factory``）。"""
        factory = self._session_engine_factory or self._default_session_engine_factory
        try:
            return factory(session)
        except Exception:
            logger.exception(f"[ChatBackend] 会话引擎创建失败: {getattr(session, 'session_id', '')[:8]}")
            return None

    def _resolve_hook_policy_id(self, session_id: str = ""):
        """团队成员会话使用 team_member hook 策略（跳过主对话语义 hook）。

        会话化后成员身份按 session_id 判定；未命中时回退旧窗口身份
        （兼容无会话上下文的调用方）。
        """
        try:
            from ...dependencies import teams

            tm = teams()
            sid = str(session_id or "")
            if sid and tm.is_team_member(sid):
                return "team_member"
            if tm.is_team_member(self._window_id):
                return "team_member"
        except Exception:
            pass
        return None

    def _session_model_config_getter(self, session_id: str) -> Callable[[], Dict[str, Any]]:
        """按会话解析模型配置的 getter；未注入会话级回调或无 session_id 时回退窗口级。"""
        sid = str(session_id or "")
        getter = self._get_session_model_config
        if callable(getter) and sid:
            return lambda: getter(sid)
        return self._get_model_config

    def _default_session_engine_factory(self, session):
        # 只补组件（memory/tool_resources），不得重入 ensure_deferred_components：
        # 后者会再调 bind_ui_session/建引擎，形成递归并多建一个孤儿引擎。
        if self._tool_resources is None:
            if self._memory_manager is None:
                self._deferred_create_memory_manager()
            if self._tool_resources is None:
                self._deferred_create_tool_resources()
        if self._tool_resources is None:
            return None
        from .chat_session import BoundSessionManager
        from ..engines.ui import ChatEngine
        from ...registries.engine_registry import create_engine_for_slot

        sid = str(getattr(session, "session_id", "") or "")
        engine = create_engine_for_slot(
            "ui",
            ChatEngine,
            session_manager=BoundSessionManager(session),
            get_model_config=self._session_model_config_getter(sid),
            tool_resources=self._tool_resources,
            agent_manager=self._agent_manager,
            get_chat_cards=self._build_chat_cards_context,
            backend=self,
            hook_policy_id=self._resolve_hook_policy_id(sid),
        )
        # 会话级角色：团队会话（或显式带 metadata.agent 的会话）引擎用自己的角色，
        # 不跟随窗口当前 agent；普通会话保持引擎默认（后续由 UI 绑定同步窗口 agent）。
        try:
            from ...dependencies import tools_team_members

            agent = tools_team_members.session_agent(session)
            if agent and engine is not None:
                engine.set_current_agent(agent)
        except Exception:  # noqa: BLE001 - 角色同步失败不拦引擎创建
            pass
        return engine

    def _install_request_bridge(self, session_id: str, engine) -> None:
        # 只在 runner 开始新请求时换代。切换窗口也会重装回调，但仍然属于同一轮。
        self.__dict__.get("_turn_writers", {}).pop(session_id, None)
        self.__dict__.setdefault("_logged_turns", set()).discard(session_id)
        self._install_session_bridge(session_id, engine)

    def _install_session_bridge(self, session_id: str, engine) -> None:
        """给会话引擎装会话回调：服务桥（总是）+ 当前 UI 绑定会话的 UI 回调。

        回调名覆盖服务桥事件与 UI 回调全集：UI 回调可能在引擎创建后才设置
        （set_all_callbacks），届时重调本方法补装分发器。
        """
        set_cb = getattr(engine, "set_callback", None)
        if not callable(set_cb):
            return
        names = self._service_bridge_events() | set(self._ui_callbacks_wrapped)
        if getattr(self._history_manager, "writes_message_log", False) is True:
            names |= {"tool_checkpoint"}
        for name in names:
            try:
                set_cb(name, self._make_session_callback(name, session_id, engine))
            except Exception as exc:  # noqa: BLE001 - 单个事件装不上不拦其余
                logger.debug(f"[ChatBackend] 会话桥回调安装失败 {name}: {exc}")

    def _make_session_callback(self, name: str, session_id: str, engine=None) -> Callable:
        """会话引擎动态分发器：服务桥总是执行；仅当前 UI 绑定会话执行 UI 回调。"""
        runner = self._session_runners.get(session_id)
        gate = getattr(runner, "interjections", None)
        # 角色切换等会话级操作在回合结束后也必须可用。
        tracked = name == "tool_checkpoint" or name in self._service_bridge_events()
        request_id = gate.request_id if gate is not None and tracked else ""
        bridge = self._make_service_bridge(name, session_id, request_id)

        def still_bound():
            current = self._session_runners.get(session_id)
            # 初始化时引擎先安装回调再登记 runner，此时只校验引擎和轮次。
            return (
                (runner is None or current is runner)
                and (engine is None or getattr(current, "engine", None) is engine)
                and getattr(current, "interjections", None) is gate
            )

        def dispatched(*args, **kwargs):
            # 同一引擎跨轮复用。旧回调在触及正文、持久化或 UI 前即失效。
            if not still_bound():
                return None
            if request_id and not self._service_instance().is_current_request(session_id, request_id):
                return None
            if name == "tool_checkpoint":
                return self._checkpoint_runner_tools(session_id, *args)
            result = bridge(*args, **kwargs)
            # 同步订阅者可能已派发下一轮。正常结束的原轮已释放运行槽，仍需按绑定身份收尾。
            if not still_bound():
                return result
            # 会话化后后台会话是常态（团队成员等），引擎回调必须带真实
            # session_id 广播一次，供事件任务按会话/成员匹配；老 trace 信号
            # 只在 UI 绑定会话发出且不带会话 id。
            event_name = ""
            event_payload = None
            if name == "stream_started":
                event_name, event_payload = "stream_started", {}
            elif name == "stream_finished":
                event_name = "stream_finished"
                event_payload = {"response": str(args[0]) if args else ""}
            elif name == "messages_updated":
                event_name, event_payload = "messages_updated", {}
            elif name == "error":
                event_name = "error_occurred"
                event_payload = {"error": str(args[0]) if args else ""}
            if event_payload is not None:
                try:
                    self.session_event.emit(str(session_id or ""), event_name, event_payload)
                except Exception as exc:  # noqa: BLE001 - 信号失败不得打断会话回调
                    logger.debug(f"[ChatBackend] 会话事件广播失败 {str(session_id)[:8]}: {exc}")
                if not still_bound():
                    return result
            if self._ui_session_id == session_id:
                cb = self._ui_callbacks_wrapped.get(name)
                if cb is not None:
                    return cb(*args, **kwargs)
            elif name == "error":
                self._emit_conversation_error(str(args[0]) if args else "", session_id)
            elif name == "tool_result_received":
                # 后台会话（无头）工具结果：UI 回调不执行，补发通知让 UI 层更新
                # 该会话驻留卡片上的订阅者（如更改栏）。通知失败不得影响工具主流程。
                try:
                    self.background_tool_result.emit(
                        str(session_id or ""),
                        str(args[0] if args else ""),
                        str(args[1] if len(args) > 1 else ""),
                        args[3] if len(args) > 3 else None,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug(f"[ChatBackend] 后台工具结果通知失败 {str(session_id)[:8]}: {exc}")
            return result

        return dispatched

    def _make_service_bridge(self, name: str, session_id: str, origin_id: str = "") -> Callable:
        """返回会话 runner 引擎的服务桥回调：先无头收尾，再发布到统一服务。"""

        def bridged(*args, **kwargs):
            request_id = origin_id
            if not request_id and name in ("stream_finished", "error"):
                request_id = self._service_request_id(session_id)
            if name in ("stream_finished", "error"):
                runner = self._session_runners.get(session_id)
                if runner is not None and (
                    bool(getattr(runner, "busy", False)) or self.session_snapshot(session_id).get("pending_turn_ids")
                ):
                    try:
                        self._handle_runner_event(session_id, name, args, request_id=request_id)
                    except Exception as exc:  # noqa: BLE001 - final persistence is best effort
                        logger.warning(f"[ChatBackend] 会话 runner 落盘失败 {name}: {exc}")
                    if request_id:
                        self._deferred_runner_terminal.emit(session_id, name, args, request_id)
                    return
            try:
                self._handle_runner_event(session_id, name, args, request_id=request_id)
            except Exception as exc:  # 无头收尾失败不得拦事件发布
                logger.warning(f"[ChatBackend] 会话 runner 落盘失败 {name}: {exc}")
            try:
                if name not in ("stream_finished", "error") or request_id:
                    self._publish_service_event(
                        name,
                        args,
                        session_id=session_id,
                        request_id=request_id or None,
                    )
            except Exception as exc:  # 统一服务异常绝不能影响主流程
                logger.debug(f"[ChatBackend] 统一服务事件发布失败 {name}: {exc}")

        return bridged

    def _on_deferred_runner_terminal(self, session_id: str, name: str, args, request_id: str) -> None:
        """Publish terminal events after UIEngine has cleared the completed worker."""
        if request_id and self._service_request_id(session_id) != request_id:
            return
        runner = self._session_runners.get(str(session_id or ""))
        if runner is not None and bool(getattr(runner, "busy", False)):
            dispatch.call_later(
                10,
                lambda sid=session_id, event_name=name, event_args=args: self._on_deferred_runner_terminal(
                    sid, event_name, event_args, request_id
                ),
            )
            return
        try:
            self._publish_service_event(
                name,
                tuple(args or ()),
                session_id=session_id,
                request_id=request_id,
            )
        except Exception as exc:  # noqa: BLE001 - terminal publication must not escape event callback
            logger.debug(f"[ChatBackend] 延迟发布终态失败 {str(session_id)[:8]}: {exc}")

    def _service_request_id(self, session_id: str) -> str:
        """Capture the active request identity before terminal delivery can be delayed."""
        try:
            return str((self._service_instance().snapshot(str(session_id or "")) or {}).get("request_id") or "")
        except Exception:  # noqa: BLE001 - a missing id makes the terminal event unsafe to publish
            return ""

    def _checkpoint_runner_tools(self, session_id: str, messages: list, still_pending=None) -> None:
        """在下一段流式回复写入前提交已配对的工具批次，不触发界面收尾。"""
        if session_id not in self.__dict__.get("_logged_turns", ()):
            return
        runner = self._session_runners.get(session_id)
        session = getattr(runner, "session", None)
        if session is None or session.is_temp or not messages:
            return
        from .message_merge import merge_worker_messages

        merged = merge_worker_messages(messages, session.messages)
        if still_pending is not None:
            # 仅写恢复副本，不让部分结果进入当前模型上下文、工具进度或界面收尾。
            snapshot = _runner_snapshot(session, session_id, merged, self.get_session_project(session_id))
            snapshot["_turn_write"] = self.__dict__.get("_turn_writers", {}).get(session_id)
            if still_pending():
                self._write_runner_session_snapshot(self._history_manager, snapshot)
            return
        session.set_messages(merged, preserve_compaction=False)
        # 异步排队会把下一段正文追加到旧版上，随后本次快照提交会清掉这些新片段。
        self._persist_runner_session(session)

    def _handle_runner_event(self, session_id: str, name: str, args: tuple, *, request_id: str = "") -> None:
        """会话 runner 引擎的无头收尾（后台会话不经过主窗口 UI 回调）。

        - ``messages_updated``：worker 快照与当前 session.messages 合并后写回并持久化；
        - ``stream_finished`` / ``error``：持久化最终会话（后台回复不丢）。
        """
        if name not in (
            "user_added",
            "stream_started",
            "content_received",
            "reasoning_content_received",
            "output_phase_finished",
            "messages_updated",
            "stream_finished",
            "error",
        ):
            return
        foreground = self._ui_session_id == session_id and name in self._ui_callbacks_wrapped
        history = getattr(self, "_history_manager", None)
        durable = getattr(history, "writes_message_log", False) is True
        runner = self._session_runners.get(session_id)
        if runner is None:
            return
        session = getattr(runner, "session", None)
        if session is None:
            return
        tails = self.__dict__.setdefault("_retry_tails", {})
        if name in ("user_added", "stream_finished", "error"):
            tails.pop(session_id, None)
        if name == "output_phase_finished":
            if args and args[0] == "retry":
                old = self._service_instance().output_phase_tail(session_id, request_id)
                if old and durable:
                    # 等首个替代片段再一起提交，避免中途退出时两份都丢失。
                    tails[session_id] = (request_id, old)
                elif old and session.messages and session.messages[-1].get("_partial"):
                    partial = session.messages[-1]
                    for channel, field in (("text", "content"), ("reasoning", "reasoning_content")):
                        if suffix := old.get(channel):
                            partial[field] = (partial.get(field) or "").removesuffix(suffix)
                    session.bump_messages_version()
            return
        if (
            durable
            and name in ("user_added", "messages_updated", "stream_started")
            and not session.is_temp
            and session.messages
        ):
            writers = self.__dict__.setdefault("_turn_writers", {})
            # 空闲时收到的来信已预写。执行端复用该输入，不会再发 user_added。
            last = session.messages[-1]
            prewritten = (
                request_id
                and session_id not in writers
                and isinstance(last, dict)
                and (last.get("_delivery_id") or last.get("_team_mail"))
            )
            if name == "user_added" or prewritten:
                begin = getattr(type(history), "begin_turn_write", None)
                writers[session_id] = begin(history, session_id) if callable(begin) else None
                if name == "user_added":
                    self._persist_runner_session(session, from_turn=True)
                self.__dict__.setdefault("_logged_turns", set()).add(session_id)
        if name == "user_added":
            return
        if (
            name in ("content_received", "reasoning_content_received")
            and durable
            and history is not None
            and session_id in self.__dict__.get("_logged_turns", ())
        ):
            piece = str(args[0] or "") if args else ""
            if piece and not session.is_temp:
                field = "reasoning_content" if name == "reasoning_content_received" else "content"
                model = session.metadata.get("model") or {}
                pending = tails.pop(session_id, None)
                options = {"replace_tail": pending[1]} if pending and pending[0] == request_id else {}
                part = (session_id, field, piece, model.get("model_name", ""), model.get("config_id", ""))
                writer = self.__dict__.get("_turn_writers", {}).get(session_id)
                if writer is None:
                    history.append_stream_part(*part, **options)
                else:
                    writer(history.append_stream_part, *part, **options)
            return
        if name in ("stream_finished", "error"):
            self.__dict__.setdefault("_logged_turns", set()).discard(session_id)
        if foreground and name != "messages_updated":
            return
        if name == "stream_started":
            self._stamp_runner_run_start(runner)
            return
        if name in ("content_received", "reasoning_content_received"):
            piece = str(args[0] or "") if args else ""
            if not piece:
                return
            messages = session.messages
            partial = messages[-1] if messages and messages[-1].get("_partial") else None
            if partial is None:
                from datetime import datetime

                partial = {
                    "role": "assistant",
                    "content": "",
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "ts_ms": int(time.time() * 1000),
                    "_partial": True,
                    "_partial_session_id": session_id,
                }
                messages.append(partial)
            else:
                partial["_partial_session_id"] = session_id
            key = "reasoning_content" if name == "reasoning_content_received" else "content"
            partial[key] = str(partial.get(key) or "") + piece
            partial["ts_ms"] = int(time.time() * 1000)
            session.bump_messages_version()
            session._update_timestamp()
            now = time.monotonic()
            if now - self._runner_partial_persist_at.get(session_id, 0.0) >= 2.0:
                self._runner_partial_persist_at[session_id] = now
                self._persist_runner_session(session, asynchronous=True)
            return
        if name == "messages_updated":
            messages = args[0] if args else None
            if not isinstance(messages, list) or not messages:
                return
        else:
            # 终态可能先于最后一批 messages_updated 到达，优先使用事件携带的快照。
            messages = next(
                (
                    arg for arg in args or ()
                    if isinstance(arg, list) and arg and isinstance(arg[0], dict) and "role" in arg[0]
                ),
                None,
            )

        current = getattr(session, "messages", None)
        if messages is not None:
            from .message_merge import merge_worker_messages

            merged = merge_worker_messages(messages, current)
            session.set_messages(self._stamp_runner_elapsed(runner, merged), preserve_compaction=False)
            if foreground and name == "messages_updated":
                if durable:
                    self._persist_runner_session(session, asynchronous=True, from_turn=True)
                return
        else:
            # 只有最终正文时仍需记录本轮耗时。
            current = list(current or ())
            stamped = self._stamp_runner_elapsed(runner, current)
            if stamped is not current:
                session.set_messages(stamped, preserve_compaction=False)
        terminal_event = name if name in ("stream_finished", "error") else ""
        if terminal_event:
            self._runner_partial_persist_at.pop(session_id, None)
            # 同步收尾回调可以直接启动下一轮，先结束旧计时，避免回调返回后覆盖新起点。
            try:
                runner._run_started_at = None
            except Exception:  # noqa: BLE001 - 测试替身可能不可写
                pass
        try:
            self._persist_runner_session(
                session, asynchronous=True, terminal_event=terminal_event, request_id=request_id, from_turn=True
            )
        except Exception:
            # 扩展字段的复制或导出也可能失败。沿用写入失败时的收尾规则，等待已排队的进度写完。
            if terminal_event:
                if durable:
                    self._queue_runner_session_persist(
                        history, {"session_id": session_id, "ticket": None}, (terminal_event, request_id)
                    )
                else:
                    self._runner_persistence_finished.emit(session_id, terminal_event, request_id)
            raise

    @staticmethod
    def _stamp_runner_run_start(runner) -> None:
        """无头 run 起点：SessionRunner.start 已记则不覆盖（工具迭代不重置）。"""
        if getattr(runner, "_run_started_at", None) is not None:
            return
        try:
            runner._run_started_at = time.time()
        except Exception:  # noqa: BLE001 - 测试替身可能不可写
            pass

    @staticmethod
    def _stamp_runner_elapsed(runner, messages: list):
        """给本轮最新一条 assistant 写整轮 elapsed（口径同 UI：now - run 起点）。

        切走后 UI 回调不再执行，无头收尾必须自己补 elapsed；只改副本，
        无起点或本轮尚无 assistant 时原样返回（同一列表对象）。
        """
        started = getattr(runner, "_run_started_at", None)
        if not isinstance(started, (int, float)) or isinstance(started, bool) or started <= 0:
            return messages
        from .message_content import _is_hook_message

        target_index = -1
        for index in range(len(messages) - 1, -1, -1):
            msg = messages[index]
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role == "assistant":
                target_index = index
                break
            if role == "user" and not _is_hook_message(msg):
                break  # 本轮尚无 assistant
        if target_index < 0:
            return messages
        stamped = list(messages)
        patched = dict(stamped[target_index])
        patched["elapsed"] = round(max(0.0, time.time() - float(started)), 1)
        stamped[target_index] = patched
        return stamped

    def set_session_terminal_hook(self, hook: Optional[Callable[..., None]], *, include_request_id=False) -> None:
        """登记后台会话终态回调；原有两参数接口保留，前端可选择携带请求号。"""
        self._session_terminal_hook = hook
        self._session_terminal_with_request = include_request_id

    def _persist_runner_session(
        self,
        session,
        *,
        asynchronous: bool = False,
        terminal_event: str = "",
        request_id: str = "",
        from_turn: bool = False,
    ) -> None:
        """保存 runner 会话快照，SQLite 历史由单一后台队列串行落盘。"""
        hm = self._history_manager
        sid = str(getattr(session, "session_id", "") or "") if session is not None else ""
        if not sid:
            return
        if hm is None or getattr(session, "is_temp", False):
            if terminal_event:
                self._runner_persistence_finished.emit(sid, terminal_event, request_id)
            return

        # 获取消息、用量和项目时都可能重入保存，必须在读取第一项之前确定快照顺序。
        queued = asynchronous and getattr(hm, "writes_message_log", False) is True
        staging = queued and callable(getattr(type(hm), "stage_snapshot", None))
        # 收尾消息可能晚于 stream_finished。空闲时插件主动保存则已与上一轮无关。
        writer = None
        if from_turn or sid in self.__dict__.get("_logged_turns", ()):
            writer = self.__dict__.get("_turn_writers", {}).get(sid)
        with hm.stage_snapshot(sid) if staging else nullcontext() as activate:
            messages = list(getattr(session, "messages", None) or [])
            if not messages:
                if terminal_event:
                    self._runner_persistence_finished.emit(sid, terminal_event, request_id)
                return

            snapshot = _runner_snapshot(session, sid, messages, self.get_session_project(sid))
            snapshot["_turn_write"] = writer
            if queued:
                # 不在流式回调中同步写 SQLite。复制成功后再替换之前的完整快照。
                snapshot["messages"] = _copy_message_data(messages, {})
                for field in ("compaction_state", "compaction_cache", "metadata", "team_meta", "api_usage"):
                    snapshot[field] = copy.deepcopy(snapshot[field])
                if activate is not None:
                    snapshot["_activate"] = activate
                elif callable(getattr(type(hm), "reserve_snapshot", None)):
                    snapshot["ticket"] = hm.reserve_snapshot(sid)
                terminal = (terminal_event, request_id) if terminal_event else None
                self._queue_runner_session_persist(hm, snapshot, terminal)
                return

        self._write_runner_session_snapshot(hm, snapshot)
        if terminal_event:
            self._runner_persistence_finished.emit(sid, terminal_event, request_id)

    def _queue_runner_session_persist(self, history_manager, snapshot: dict, terminal_event: tuple[str, str] | None) -> None:
        sid = snapshot["session_id"]
        start_worker = False
        save_inline = False
        with self._runner_persist_condition:
            pending = self._runner_persist_pending.get(sid)
            # 领取票据和替换同会话待写项必须有相同的顺序。被取代的快照只移交终态。
            if activate := snapshot.pop("_activate", None):
                snapshot["ticket"] = activate()
                if snapshot["ticket"] is None:
                    if not terminal_event:
                        return
                    if pending:
                        pending[1].insert(0, terminal_event)
                        return
            elif pending and "ticket" in snapshot and snapshot["ticket"] is None:
                # 当前复制失败时只追加通知，不覆盖上一次成功复制的消息。
                if terminal_event:
                    pending[1].append(terminal_event)
                return
            if self._runner_persist_closing:
                save_inline = True
            else:
                terminal_events = list(pending[1]) if pending else []
                if terminal_event:
                    terminal_events.append(terminal_event)
                self._runner_persist_pending[sid] = (snapshot, terminal_events)
                if not self._runner_persist_worker_running:
                    self._runner_persist_worker_running = True
                    start_worker = True

        if save_inline:
            self._write_runner_session_snapshot(history_manager, snapshot)
            if terminal_event:
                self._runner_persistence_finished.emit(sid, *terminal_event)
            return

        if not start_worker:
            return
        try:
            thread = threading.Thread(
                target=self._drain_runner_session_persists,
                args=(history_manager,),
                name="drifox-session-persist",
                daemon=False,
            )
            thread.start()
        except Exception as exc:  # noqa: BLE001 - thread creation failure falls back to the original path
            logger.warning(f"[ChatBackend] 后台保存线程启动失败，回退同步保存: {exc}")
            self._drain_runner_session_persists(history_manager)

    def _drain_runner_session_persists(self, history_manager) -> None:
        while True:
            with self._runner_persist_condition:
                if not self._runner_persist_pending:
                    self._runner_persist_worker_running = False
                    self._runner_persist_condition.notify_all()
                    return
                sid = next(iter(self._runner_persist_pending))
                snapshot, terminal_events = self._runner_persist_pending.pop(sid)

                self._runner_writing_sid = sid
            try:
                self._write_runner_session_snapshot(history_manager, snapshot)
            except Exception:
                # 存储适配器在接收票据时也可能抛错，不能让其它会话永远等待已退出的写线程。
                logger.exception(f"[ChatBackend] 后台会话快照提交失败 {sid[:8]}")
            finally:
                with self._runner_persist_condition:
                    self._runner_writing_sid = ""
            for terminal in terminal_events:
                try:
                    # 热更前积压的旧终态只有事件名，不能让其打断整个落盘队列。
                    event_name, request_id = (terminal, "") if isinstance(terminal, str) else terminal
                    self._runner_persistence_finished.emit(sid, event_name, request_id)
                except RuntimeError:
                    # Backend 已销毁，终态回调不再有 UI 宿主。
                    pass
                except Exception:
                    logger.exception(f"[ChatBackend] 会话终态通知失败 {sid[:8]}")

    def _write_runner_session_snapshot(self, hm, snapshot: dict) -> None:
        sid = snapshot["session_id"]
        if "ticket" in snapshot:
            ticket = snapshot.pop("ticket")
            if ticket is None:
                return

            def write():
                self._write_runner_session_snapshot(hm, snapshot)

            # 同一张票据最多领取一次。交接失败时只用原票据补交，不能重新排到较新版本之后。
            for attempt in range(2):
                try:
                    hm.commit_snapshot(sid, ticket, write)
                    return
                except Exception as exc:
                    if not callable(getattr(type(hm), "discard_snapshot", None)):
                        raise
                    if not attempt and isinstance(exc, OSError):
                        continue
                    hm.discard_snapshot(sid, ticket)
                    raise
            return
        writer = snapshot.get("_turn_write")
        if writer is None:
            self._apply_runner_session_snapshot(hm, snapshot)
        else:
            writer(self._apply_runner_session_snapshot, hm, snapshot)

    def _apply_runner_session_snapshot(self, hm, snapshot: dict) -> None:
        sid = snapshot["session_id"]
        project = snapshot["project"]
        worktree_path = snapshot["worktree_path"]
        raw_meta = snapshot["metadata"]
        team_meta = snapshot["team_meta"]
        try:
            updated = hm.update_session_by_id(
                sid,
                snapshot["messages"],
                compaction_state=snapshot["compaction_state"],
                compaction_cache=snapshot["compaction_cache"],
                system_prompt=snapshot["system_prompt"],
                project=project,
                worktree_path=worktree_path,
                team_run_id=team_meta.get("run_id") or None,
                team_name=team_meta.get("name") or None,
                agent_name=team_meta.get("agent") or None,
                metadata=raw_meta,
                **snapshot.get("api_usage", {}),
            )
            if updated:
                return

            from .message_content import _is_hook_message, counts_as_session_input

            # SessionStart 会经前台 messages_updated 或后台回补到这里。内部上下文
            # 可以更新已有记录，但不能单独创建历史；持久投递仍可创建记录。
            if all(
                (message.get("role") == "system" or _is_hook_message(message))
                and not (counts_as_session_input(message) or message.get("_delivery_id"))
                for message in snapshot["messages"]
            ):
                return

            existing = None
            try:
                existing = hm.get_session_by_session_id(sid, cache_messages=False)
            except Exception:
                pass
            if existing and existing.get("project"):
                project = str(existing["project"])
            if worktree_path is None and existing:
                worktree_path = str(existing.get("worktree_path") or "")
            elif worktree_path is None and isinstance(raw_meta, dict):
                worktree_path = str(raw_meta.get("worktree_path") or "")
            save_kwargs = {
                "title": snapshot["title"],
                "user_edited_title": snapshot.get("user_edited_title", False),
                "session_id": sid,
                "compaction_state": snapshot["compaction_state"],
                "compaction_cache": snapshot["compaction_cache"],
                "system_prompt": snapshot["system_prompt"],
                "project": project,
                "metadata": raw_meta,
                "allow_empty": True,
                **snapshot.get("api_usage", {}),
            }
            # 首问可能在切走后才由引擎写入。只在首次创建记录时设置置顶，续写尊重手动取消。
            if snapshot.get("pin_on_first_save") and not existing:
                save_kwargs["pinned"] = True
            if team_meta:
                save_kwargs.update(
                    team_run_id=team_meta.get("run_id") or "",
                    team_name=team_meta.get("name") or "",
                    agent_name=team_meta.get("agent") or "",
                )
            if worktree_path is not None:
                save_kwargs["worktree_path"] = worktree_path
            hm.save_session(snapshot["messages"], **save_kwargs)
        except Exception as exc:  # noqa: BLE001 - persist errors never break runner event delivery
            logger.warning(f"[ChatBackend] 后台会话落盘失败 {sid[:8]}: {exc}")

    def _on_runner_persistence_finished(self, session_id: str, event_name: str, request_id: str = "") -> None:
        if self._runner_persist_closing:
            return
        if delivery := self.__dict__.get("_team_delivery"):
            active = self.session_snapshot(session_id).get("request_id") if request_id else None
            if not active or active == request_id:
                delivery.terminal(session_id, event_name, self._session_by_id(session_id))
        hook = getattr(self, "_session_terminal_hook", None)
        if not callable(hook):
            return
        try:
            args = (str(session_id or ""), event_name)
            if getattr(self, "_session_terminal_with_request", False):
                hook(*args, request_id)
            else:
                hook(*args)
        except Exception as exc:  # noqa: BLE001 - host cleanup must not block event delivery
            logger.debug(f"[ChatBackend] 会话终态回调失败 {str(session_id)[:8]}: {exc}")

    @contextmanager
    def _reserve_session_send(self, sid: str):
        """覆盖创建 runner 到服务登记请求的空窗，避免与移除交错。"""
        history = self._history_manager
        begin = getattr(history, "begin_session_send", None)
        end = getattr(history, "end_session_send", None)
        if not callable(begin) or not callable(end):
            yield True
            return
        if not begin(sid):
            yield False
            return
        try:
            yield True
        finally:
            end(sid)

    @staticmethod
    def _followup_options(options):
        allowed = {"_raw_input_text", "_input_attachments", "_image_attachments", "_user_content",
                   "_session_refs", "_hook_event", "_team_mail", "_turn_prompt"}
        if options.keys() - allowed:
            raise ValueError("未知的排队消息字段")
        if "_turn_prompt" in options:
            prompt = options["_turn_prompt"]
            if options.get("_hook_event") or not isinstance(prompt, dict) or len(prompt) != 1:
                raise ValueError("无效的排队命令或技能")
            kind, fields = next(iter(prompt.items()))
            allowed_fields = {"command": {"command_name", "prompt_text", "remainder"},
                              "skill": {"name", "content", "workspace", "remainder"}}
            required_fields = {"command": {"command_name", "prompt_text"}, "skill": {"name", "content"}}
            if (kind not in allowed_fields or not isinstance(fields, dict) or
                fields.keys() - allowed_fields[kind] or required_fields[kind] - fields.keys() or
                not all(isinstance(value, str) for value in fields.values())):
                raise ValueError("无效的排队命令或技能")
        if "_team_mail" in options:
            from .message_content import team_mail_envelope

            # 任务邮件与普通用户续发共用队列，保留任务 ID 和归属，不能把它降级成普通文本。
            envelope = team_mail_envelope(options["_team_mail"])
            if options.get("_hook_event") != "TeamMail" or not envelope.get("id"):
                raise ValueError("无效的排队团队邮件")
            return dict(options, _team_mail=envelope)
        return options

    def queue_message(self, sid, request_id, text, options, *, _settled=None):
        if not request_id or not self.owns_session(sid):
            return False
        options = dict(options)
        parent = options.pop("_queue_parent", "")
        if not isinstance(parent, str):
            raise ValueError("无效的续发目标")
        return bool(self.send_to_session(
            sid, text, request_id=request_id, followup=True, parent_request_id=parent, _turn_id=request_id,
            **self._followup_options(options),
        ))

    def edit_queued(self, sid, request_id, text=None, options=None):
        if not self.owns_session(sid):
            return False
        return self._service_instance().edit_followup(
            sid, request_id, text, **self._followup_options(options or {})
        )

    def send_to_session(
        self,
        session_id: str,
        content: str,
        *,
        session=None,
        title: str = "",
        project: str = "",
        request_id: Optional[str] = None,
        **extra: Any,
    ) -> Optional[str]:
        """经统一服务向指定会话提交消息：dispatch → 该会话 runner → 独立引擎。"""
        sid = str(session_id or "")
        if not sid:
            return None
        with self._reserve_session_send(sid) as accepted:
            if not accepted:
                return None
            runner = self.ensure_session_runner(sid, session)
            if runner is None:
                return None
            svc = self._service_instance()
            if svc is None:
                return None
            allow_blank = bool(
                extra.pop("allow_blank", False)
                or extra.get("_user_content") is not None
                or extra.get("_image_attachments")
            )
            return svc.send(
                sid,
                content,
                title=title,
                project=project,
                request_id=request_id,
                allow_blank=allow_blank,
                require_runner=True,
                expected_runner=runner,
                **extra,
            )

    # 引擎回调 → 本对象同名 事件通道的转发表：{回调名: 透传给信号的参数个数}
    #
    # 背景：上面这一组信号（tool_call_started / tool_result_received /
    # stream_started / stream_finished / context_updated）历史上**没有任何 emit
    # 点**——实时事件实际走的是「回调字典」链路（conversation/adapters/ui.py
    # emit → engines/ui/engine.py 转发 → backend.set_all_callbacks →
    # main_widget._setup_engine_callbacks），只有主程序那一份消费者。
    # 插件若再注册同名回调会把主程序的顶掉（工具卡片/流式渲染全废），所以这里
    # 在注册时统一包一层：先跑原回调，再把事件原样 emit 到 事件通道供插件订阅。
    _TRACE_SIGNAL_ARITY: Dict[str, int] = {
        "stream_started": 0,
        "content_received": 1,
        "stream_finished": 1,  # (response,)
        "tool_call_started": 3,  # (tool_call_id, tool_name, arguments)；引擎第 4 参 round_id 不透传
        "tool_result_received": 4,  # (tool_call_id, name, arguments, result)
        "context_updated": 2,  # (token_count, limit)；引擎第 3 参 from_api 不透传
        "error": 1,  # (error,) → 信号名见 _TRACE_SIGNAL_ALIAS
        # messages_updated 是「消息已落盘」的唯一可订阅事件（见信号定义处注释）。
        # arity=0：消息列表本身不透传，消费者从 session 读最新状态即可。
        "messages_updated": 0,
    }

    # 「回调键名 ≠ 信号名」的映射（main_widget._setup_engine_callbacks 用的是
    # 回调语义名）。error → error_occurred 必须转发：引擎报错路径**不发射
    # stream_finished**（运行时 只 emit error_occurred，main_widget 的
    # _on_engine_error 也不走 _on_messages_updated），插件若订阅不到 error，
    # 就永远收不到"这一轮结束了"的兜底通知 —— 表现为 in-flight 计时永不停。
    _TRACE_SIGNAL_ALIAS: Dict[str, str] = {
        "error": "error_occurred",
        "content_received": "stream_chunk",
    }

    # 需要同步进统一会话服务（ConversationService：活动表 + per-session 订阅）的引擎回调名。
    _SERVICE_BRIDGE_EVENTS: frozenset = frozenset(
        {
            "user_added",
            "stream_started",
            "content_received",
            "reasoning_content_received",
            "tool_call_started",
            "tool_result_received",
            "question_asked",
            "permission_approval_requested",
            "stream_finished",
            "error",
            "messages_updated",
            "context_updated",
        }
    )

    def _service_bridge_events(self):
        # 保持已运行实例的基础事件集合不变，增量事件与处理方法一同更新。
        return self._SERVICE_BRIDGE_EVENTS.union(
            ("context_activity", "output_phase_finished", "retry_status", "retry_resolved")
        )

    def _wrap_service_bridge(self, name: str, callback: Callable, *, session_id: Optional[str] = None) -> Callable:
        """把引擎回调再包一层：事件先发布到 ConversationService，再跑原 UI 回调。"""
        if name not in self._service_bridge_events():
            return callback

        def bridged(*args, **kwargs):
            try:
                self._publish_service_event(name, args, session_id=session_id)
            except Exception as exc:  # 统一服务异常绝不能影响主流程
                logger.debug(f"[ChatBackend] 统一服务事件发布失败 {name}: {exc}")
            return callback(*args, **kwargs)

        return bridged

    def _service_session_id(self) -> str:
        session = getattr(self, "_service_session", None)
        if session is None and self._session_manager is not None:
            try:
                session = self.get_current_session()
            except Exception:
                session = None
        return str(getattr(session, "session_id", "") or "") if session is not None else ""

    def _publish_service_event(
        self,
        name: str,
        args: tuple,
        session_id: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> None:
        """把引擎回调事件投影到 ConversationService（活动表状态 + 会话订阅事件流）。

        ``session_id`` 非空时事件归属该会话（每会话 runner 引擎）；空时沿用窗口
        当前流的 ``_service_session``（旧每窗口引擎兼容路径）。
        """
        svc = self._service_instance()
        if svc is None:
            return

        def publish(target, kind, payload=None):
            if request_id:
                payload = {**(payload or {}), "request_id": request_id}
            return svc.publish(target, kind, payload)

        explicit_sid = str(session_id or "")
        if name == "stream_started":
            session = self._session_by_id(explicit_sid) if explicit_sid else self.get_current_session()
            if session is None and not explicit_sid:
                return
            if not explicit_sid:
                self._service_session = session
            publish_sid = explicit_sid or str(getattr(session, "session_id", "") or "")
            if not publish_sid:
                return
            project = ""
            if session is not None:
                meta = getattr(session, "metadata", None) or {}
                project = str(getattr(session, "originating_project", "") or "") or str(meta.get("project", "") or "")
            if not project:
                project = str(self._current_project or "")
            publish(
                publish_sid,
                ev.STREAM_STARTED,
                {
                    "title": str(getattr(session, "name", "") or "") if session is not None else "",
                    "project": project,
                },
            )
            self._publish_conversation_activity(name, args, publish_sid)
            return
        sid = explicit_sid or self._service_session_id()
        if not sid:
            return
        if name == "user_added":
            # 另一窗口可能已打开后台历史。提问实际写入后再通知，不能用启动时的旧快照建卡。
            runner = self.session_runner(sid)
            if runner is not None and (getattr(runner.session, "metadata", None) or {}).get("background_owner"):
                publish(sid, ev.MESSAGES_UPDATED, {"user_added": True})
        elif name == "output_phase_finished":
            publish(sid, ev.OUTPUT_PHASE_FINISHED, {"phase": args[0] if args else ""})
        elif name == "content_received":
            publish(sid, ev.STREAM_CHUNK, {"text": args[0] if args else ""})
        elif name == "reasoning_content_received":
            publish(sid, ev.REASONING, {"text": args[0] if args else ""})
        elif name == "tool_call_started":
            publish(
                sid,
                ev.TOOL_STARTED,
                {
                    "call_id": args[0] if len(args) > 0 else "",
                    "name": args[1] if len(args) > 1 else "",
                    "arguments": args[2] if len(args) > 2 else {},
                },
            )
        elif name == "tool_result_received":
            publish(
                sid,
                ev.TOOL_FINISHED,
                {
                    "call_id": args[0] if len(args) > 0 else "",
                    "name": args[1] if len(args) > 1 else "",
                },
            )
        elif name == "permission_approval_requested":
            publish(
                sid,
                ev.PERMISSION_REQUESTED,
                {
                    "call_id": args[0] if len(args) > 0 else "",
                    "name": args[1] if len(args) > 1 else "",
                    "arguments": args[2] if len(args) > 2 else {},
                },
            )
            self._begin_approval(sid)
        elif name == "question_asked":
            questions = args[1] if len(args) > 1 else None
            text = ""
            first = questions[0] if isinstance(questions, list) and questions else None
            if isinstance(first, dict):
                text = str(first.get("question") or first.get("text") or first.get("title") or "")
            elif first is not None:
                text = str(first)
            publish(
                sid,
                ev.QUESTION_REQUESTED,
                {
                    "question": text,
                    "call_id": str(args[0]) if args else "",
                    "questions": list(questions or []) if isinstance(questions, list) else [],
                    "extra": args[2] if len(args) > 2 else {},
                },
            )
        elif name == "stream_finished":
            if not explicit_sid:
                self._service_session = None
            rid = request_id
            if rid is None:
                rid = str((svc.snapshot(sid) or {}).get("request_id") or "")
            response = args[0] if args and isinstance(args[0], str) else ""
            event = publish(sid, ev.RUN_FINISHED, {"ok": True, "request_id": rid, "response": response})
            if explicit_sid and rid and event and event.get("type") == ev.RUN_FINISHED and not event.get("stale"):
                self.session_run_finished.emit(sid, event["seq"])
        elif name == "error":
            message = str(args[0]) if args else ""
            if not explicit_sid:
                self._service_session = None
            rid = request_id
            if rid is None:
                rid = str((svc.snapshot(sid) or {}).get("request_id") or "")
            publish(sid, ev.ERROR, {"message": message, "request_id": rid})
            publish(
                sid, ev.RUN_FINISHED, {"ok": False, "error": message, "request_id": rid}
            )
        elif name == "messages_updated":
            publish(sid, ev.MESSAGES_UPDATED)
        elif name == "context_updated":
            count = args[0] if args else 0
            limit = args[1] if len(args) > 1 else 0
            from_api = bool(args[2]) if len(args) > 2 else False
            runner = self._session_runners.get(sid)
            session = runner.session if runner else self._session_by_id(sid)
            if session is not None and count > 0:
                # 不让后到的本地预估覆盖本会话的实测值。撤回、清空和摘要换代会显式失效。
                if from_api or not session.last_api_prompt_tokens or session.last_api_prompt_from_usage is False:
                    session.record_prompt_usage(count, from_api)
            publish(sid, ev.CONTEXT_UPDATED, {"token_count": count, "limit": limit, "from_api": from_api})
        elif name == "context_activity":
            from ...dependencies import activity_api
            clean_activity = activity_api.clean_activity

            activity = clean_activity(args[0] if args else None)
            if activity:
                # 公开事件只携带状态和计量，历史交接正文继续由本地会话管理。
                activity.pop("content", None)
                publish(sid, ev.CONTEXT_ACTIVITY, activity)
        if name in ("stream_finished", "error"):
            self._end_approval(sid, request_id)
        # 活动流按会话归属发布：后台会话也进全局总线，不依赖 UI 绑定与切会话。
        self._publish_conversation_activity(name, args, sid)

    def _deliver_permission_decision(
        self, tool_call_id: str, approved: bool, deliver: Callable, session_id="", request_id=""
    ) -> bool:
        """先固定交互归属。引擎被唤醒后，当前窗口、回合和审批计时器都可能已经换代。"""
        sid = session_id or self._ui_session_id or self._service_session_id()
        snapshot = self.session_snapshot(sid)
        pending = snapshot.get("pending") or {}
        if request_id and (
            snapshot.get("request_id") != request_id or snapshot.get("session_id") != sid
            or not snapshot.get("running") or not pending
        ):
            return False
        if pending and (pending.get("type") != ev.PERMISSION_REQUESTED or pending.get("call_id") != tool_call_id):
            return False
        approval = getattr(self, "_session_approvals", {}).get(sid)
        service = self._service_instance() if pending else None
        if deliver() is False:
            return False
        try:
            if approval is not None and getattr(self, "_session_approvals", {}).get(sid) is approval:
                self._end_approval(sid)
            if service is not None:
                service.publish(
                    sid,
                    ev.PERMISSION_DECIDED,
                    {
                        "call_id": tool_call_id,
                        "approved": approved,
                        "request_id": snapshot.get("request_id") or "",
                        "interaction_seq": pending.get("seq"),
                    },
                )
        except Exception as exc:
            logger.debug(f"[ChatBackend] 权限决策事件发布失败: {exc}")
        return True

    def _wrap_trace_callback(self, name: str, callback: Callable) -> Callable:
        """把引擎回调包一层：原回调照跑，之后把事件 emit 到同名 事件通道。"""
        arity = self._TRACE_SIGNAL_ARITY.get(name)
        if arity is None:
            return callback
        # ⚠️ 用 getattr 取别名表：单测探针只复制 _TRACE_SIGNAL_ARITY（向后兼容）
        alias = getattr(self, "_TRACE_SIGNAL_ALIAS", None) or {}
        sig = getattr(self, alias.get(name, name), None)
        if sig is None or not hasattr(sig, "emit"):
            return callback

        def wrapped(*args, **kwargs):
            try:
                return callback(*args, **kwargs)
            finally:
                try:
                    sig.emit(*args[:arity])
                except Exception as e:  # 转发失败绝不能影响主流程
                    logger.debug(f"[ChatBackend] {name} 事件转发到信号失败: {e}")
                if name == "error":
                    self._emit_conversation_error(str(args[0]) if args else "")

        return wrapped

    def _emit_conversation_error(self, message: str, session_id: str = "") -> None:
        try:
            from ...dependencies import base_events, event_bus

            payload = self._build_conversation_error_payload(message, session_id)
            self.conversation_error.emit(payload)
            event_bus().publish(base_events.EV_CONVERSATION_ERROR, **payload)
        except Exception as exc:
            logger.debug(f"[ChatBackend] conversation_error 广播失败: {exc}")

    def _publish_conversation_activity(self, name: str, args: tuple, session_id: str = "") -> None:
        """把会话流事件投影到全局总线，供跨会话插件使用（按 session_id 归属，含后台会话）。"""
        if name not in ("stream_started", "tool_call_started", "tool_result_received",
                        "error", "stream_finished"):
            return
        from ...dependencies import activity_feed_api
        publish = activity_feed_api.publish

        sid = str(session_id or "")
        session = self._session_by_id(sid) if sid else self.get_current_session()
        if session is None:
            return
        kind, summary, call_id = "started", "正在回复", ""
        if name in ("tool_call_started", "tool_result_received"):
            call_id, tool_name = args[:2]
            kind = "tool_started" if name == "tool_call_started" else "tool_finished"
            from ...dependencies import activity_feed_api
            tool_summary = activity_feed_api.tool_summary

            summary = tool_summary(kind, tool_name, args)
        elif name in ("error", "stream_finished"):
            from ...dependencies import session_preview

            kind = "failed" if name == "error" else "finished"
            summary = session_preview.get_reply_preview(args[0], max_len=2000) if args else ""
            summary = summary or ("回复已完成" if kind == "finished" else "会话出错")
        publish(self._window_id, session, kind, summary, call_id)

    def capture_model_input(self, session_id: str, protocol: str, body: dict) -> None:
        """在 transport 线程取输入快照。无人订阅时跳过遍历，采集失败不影响发送。"""
        try:
            if not session_id or not self.model_input_captured.has_listeners():
                return
            # SDK 的 extra_body 可覆盖同名字段。只取模型输入，认证头和客户端配置留在传输层。
            extra = body.get("extra_body") or {}
            keys = ("model", "instructions", "system", "messages", "input", "tools")
            fields = {key: extra.get(key, body.get(key)) for key in keys if key in extra or key in body}

            def snapshot(value):
                if isinstance(value, dict):
                    if value.get("type") == "base64" and isinstance(value.get("data"), str):
                        return {**value, "data": f"（已省略 Base64 数据，{len(value['data']):,} 字符）"}
                    return {k: snapshot(v) for k, v in value.items()}
                if isinstance(value, list):
                    return [snapshot(v) for v in value]
                if isinstance(value, str) and value.startswith("data:") and ";base64," in value[:128]:
                    return f"（已省略 {value[5:value.index(';')]} 数据，{len(value):,} 字符）"
                return value

            self.model_input_captured.emit(session_id, protocol, snapshot(fields))
        except Exception as exc:
            logger.debug(f"[ChatBackend] 模型输入采集失败: {type(exc).__name__}")

    def _build_conversation_error_payload(self, message: str, session_id: str = "") -> dict:
        """组装结构化报错上下文（纯取值，不发信号）。

        后台错误按来源会话取模型，未指定时兼容当前会话。
        payload 只含非敏感字段，绝不透传完整配置（含明文 key）。
        """
        payload = {
            "window_id": str(getattr(self, "_window_id", "") or ""),
            "session_id": session_id,
            "provider": "",
            "model": "",
            "message": str(message or ""),
            "error_type": _classify_error_text(message),
            "timestamp": time.time(),
        }
        try:
            session = None if session_id else self.get_current_session()
            if session is not None:
                payload["session_id"] = str(getattr(session, "session_id", "") or "")
        except Exception:
            pass
        try:
            getter = self._session_model_config_getter(payload.get("session_id", ""))
            cfg = getter() if callable(getter) else None
            if isinstance(cfg, dict):
                payload["provider"] = str(cfg.get("display_name") or cfg.get("provider_name") or "")
                payload["model"] = str(cfg.get("模型名称") or "")
        except Exception:
            pass
        return payload

    def set_callback(self, name: str, callback: Callable):
        """设置回调（代理到 ChatEngine），并顺带把事件转发到同名 事件通道。"""
        callback = self._wrap_service_bridge(name, callback)
        callback = self._wrap_trace_callback(name, callback)
        if self._chat_engine:
            self._chat_engine.set_callback(name, callback)
        else:
            # [审查 #8r Bug C] ChatEngine 延迟创建（400ms 批）期间 main_widget 同步
            # 设置回调会静默丢弃 → 暂存，创建完成后补注册
            self._pending_engine_callbacks[name] = callback

    def set_all_callbacks(self, callbacks: Dict[str, Callable]):
        """批量设置回调（UI 绑定会话走按会话分发；否则保持旧双桥包装）"""
        self._ui_callbacks_wrapped = {
            name: self._wrap_trace_callback(name, cb) for name, cb in callbacks.items()
        }
        sid = self._ui_session_id
        runner = self._session_runners.get(sid) if sid else None
        if runner is not None and runner.engine is self._chat_engine:
            self._install_session_bridge(sid, runner.engine)
            return
        wrapped = {
            name: self._wrap_trace_callback(name, self._wrap_service_bridge(name, cb))
            for name, cb in callbacks.items()
        }
        if self._chat_engine:
            for name, callback in wrapped.items():
                self._chat_engine.set_callback(name, callback)
        else:
            # [审查 #8r Bug C] 同上：先缓存，ChatEngine 创建后统一补注册
            self._pending_engine_callbacks.update(wrapped)

    def _flush_pending_engine_callbacks(self):
        """ChatEngine 创建完成后补注册暂存的 UI 回调（审查 #8r Bug C）"""
        if self._chat_engine is None or not self._pending_engine_callbacks:
            return
        callbacks, self._pending_engine_callbacks = self._pending_engine_callbacks, {}
        for name, callback in callbacks.items():
            try:
                self._chat_engine.set_callback(name, callback)
            except Exception as e:
                logger.error(f"[ChatBackend] 补注册引擎回调失败 {name}: {e}")
        if callbacks:
            logger.debug(f"[ChatBackend] 补注册 {len(callbacks)} 个暂存引擎回调")

    def _on_hook_messages_changed(self):
        """槽：hook 消息已添加到 session，通知 UI 刷新消息列表

        通过 _hook_messages_updated 信号连接（跨线程安全），
        确保在 hook 后台线程执行完毕后，UI 能及时显示 hook 输出。

        Hook 消息注入 worker API 缓存的职责已由队列路径
        （_inject_pending_hook_messages，在 worker 线程中运行）承担，
        避免跨线程直接访问 worker 内部状态带来的竞态风险。
        """
        if not getattr(self, "_ui_valid", True):
            return

        session = self.get_current_session()
        if not session:
            return

        # 🛡️ 兜底：极少数遗留路径仍可能在 _inject_hook_to_session 之前 emit signal
        # （例如未来新增的预对话 hook 漏掉 on_hook_finished 跳过的情形）。
        # 空消息触发 messages_updated 会让 UI 进入「等不到消息」状态，且会触发
        # _session_switched 哨兵误报。直接跳过即可，调用方会在注入后再 emit 一次。
        if not session.messages:
            return

        # 通知 UI 刷新消息列表
        if self._chat_engine:
            self._chat_engine._emit("messages_updated", list(session.messages))
        elif self._ui_session_id and session.session_id == self._ui_session_id:
            # 当前会话引擎尚未就绪（延迟创建窗口）：直接调当前 UI 回调，
            # 否则 SessionStart 等 hook 注入的消息不会显示
            cb = self._ui_callbacks_wrapped.get("messages_updated")
            if cb is not None:
                try:
                    cb(list(session.messages))
                except Exception as exc:  # noqa: BLE001 - UI 回调异常不得打断 hook 链路
                    logger.debug(f"[ChatBackend] hook 消息 UI 通知失败: {exc}")

    # ========== 插件系统初始化 ==========
    def stop_streaming(self, timeout_ms: Optional[int] = None):
        """停止流式输出（同步方式，可能阻塞 UI 线程）

        Stop hook 已移至 运行时 退出循环前触发，此处不再重复触发。
        执行流程：cancel_worker() → finalize_stop(timeout_ms)（阻塞等待 worker
        线程结束，worker return 前会同步触发 Stop hook）。

        Args:
            timeout_ms: 等待 worker 退出的总预算（ms）。None = 默认 3000+1000，
                适合后台/关闭场景；**UI 主线程路径必须传 300~500**，
                避免 Stop hook（command 类型默认超时 30s）拖死界面。
        """
        return self._stop_bound_engine(lambda engine: engine.stop(timeout_ms=timeout_ms))

    def cancel_streaming(self):
        """非阻塞请求取消，稍后由 finalize_stop 领取原 worker。"""
        self._stop_bound_engine(lambda engine: engine.cancel_streaming())

    def _stop_bound_engine(self, stop):
        sid = self._ui_session_id
        if not sid:
            return stop(self._chat_engine) if self._chat_engine else None
        if not self.owns_session(sid):
            return None
        runner = self._session_runners.get(sid)
        if runner is None:
            # 旧窗口直接持有引擎，关窗也必须领取中断消息。不能回退到其他会话的执行器。
            engine = self._chat_engine
            if engine is None or any(other.engine is engine for other in self._session_runners.values()):
                return None
            if getattr(self.get_current_session(), "session_id", None) == sid:
                return stop(engine)
            return None
        svc = self._service_instance()
        with svc.stopping_runner(sid, runner) as request_id:
            if request_id is None:
                return None
            try:
                return stop(runner.engine)
            finally:
                if request_id:
                    self._end_approval(sid, request_id)
                    if delivery := self.__dict__.get("_team_delivery"):
                        delivery.terminal(sid, "stopped", runner.session)

    def finalize_stop(self, timeout_ms: Optional[int] = 400) -> List[Dict]:
        """完成停止流程（阻塞操作，获取中断消息并清理）

        在 cancel_streaming() 调用后执行。
        此方法是阻塞的，应在 UI 更新后（或在后台线程中）调用。

        Args:
            timeout_ms: 等待 worker 退出的总预算（ms），透传给 engine.finalize_stop
                → executor。**默认 400**（I10：原无参默认走 executor 3000+1000，
                切历史会话等主线程热路径曾实测阻塞可达 4s——docstring 自证）。
                后台/关闭路径请显式传 None（= executor 历史默认 3000+1000，
                不限短时语义），见 main_widget._launch_background_finalize。

        Returns:
            被中断的消息列表
        """
        if self._chat_engine:
            return self._chat_engine.finalize_stop(timeout_ms=timeout_ms)
        return []

    def cleanup_worker(self):
        """清理 worker"""
        if self._chat_engine:
            return self._chat_engine.cleanup_worker()

    def cleanup(self):
        """
        清理窗口独有资源，不影响其他窗口。

        安全规则：
        - 不清除任何单例/共享组件（AgentManager/MemoryManagerCore/HistoryManager/BuiltinTools）
        - 仅释放本窗口创建的实例和引用
        """
        self._release_team_delivery()
        self._initialized = False
        self.__dict__.get("_retained_temp_sessions", {}).clear()

        for sid in tuple(getattr(self, "_session_approvals", {})):
            self._end_approval(sid)

        # 0. 取消待执行的去抖重载（修 #2 timer：已改为 主循环定时器.singleShot，无实例可 stop，
        #    置标志位由 _do_debounced_reload 自行跳过，避免 cleanup 后回调访问已清理对象）。
        self._reload_pending = False

        # 1. 清理 ChatEngine（停止 worker + 清空回调）
        if self._chat_engine:
            try:
                self._chat_engine.clear_callbacks()
                self._chat_engine.cleanup_worker()
            except Exception as e:
                logger.warning(f"[ChatBackend] cleanup chat_engine: {e}")
            self._chat_engine = None

        # 1b. 清理会话级 runner（P2b）：forget 停 run/移出活动表，释放钩子清理引擎
        for sid in list(self._session_runners):
            try:
                if self._service is not None and self.owns_session(sid):
                    self._service.forget_session(sid)
            except Exception as e:
                logger.warning(f"[ChatBackend] cleanup session runner {str(sid)[:8]}: {e}")
        for sid, runner in list(self._session_runners.items()):
            self._session_runners.pop(sid, None)
            try:
                runner.cleanup()
            except Exception as e:
                logger.warning(f"[ChatBackend] cleanup session runner {str(sid)[:8]}: {e}")
        self._session_runners.clear()
        self.__dict__.get("_turn_writers", {}).clear()
        self._background_session_pending.clear()
        self._owned_session_ids.clear()
        with self._runner_persist_condition:
            self._runner_persist_closing = True
            deadline = time.monotonic() + 10.0
            while self._runner_persist_worker_running:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.error("[ChatBackend] 等待后台会话落盘超时，仍有保存任务在飞")
                    break
                self._runner_persist_condition.wait(remaining)
        sub = self._ui_subscription
        self._ui_subscription = None
        if sub is not None:
            try:
                sub.unsubscribe()
            except Exception:
                pass
        self._ui_session_id = ""
        getattr(self, "_last_cache_stats_by_session", {}).clear()
        self._last_cache_stats = None
        if self._service is not None:
            try:
                self._service.remove_release_hook(self._on_service_release_runtime)
            except Exception:
                pass
            try:
                self._service.remove_question_listener(self._on_service_question_event)
            except Exception:
                pass
            self._service = None

        # 2. 清理 ToolResources 窗口独有状态（共享 BuiltinTools 不碰）
        if self._tool_resources:
            try:
                # 工具插件化：AutomationTools（紧急停止）/ TerminalTools（bash/bg）已迁
                # 系统插件（模块级单例，无窗口引用），以下 getattr 容错保留为防御性清理。
                _bt = getattr(self._tool_resources, "_builtin_tools", None)
                if _bt is not None:
                    _automation = getattr(_bt, "_automation_tools", None)
                    if _automation is not None and hasattr(_automation, "cleanup"):
                        _automation.cleanup()
                    _terminal = getattr(_bt, "_terminal_tools", None)
                    if _terminal is not None and hasattr(_terminal, "cleanup"):
                        _terminal.cleanup()
            except Exception as e:
                logger.warning(f"[ChatBackend] cleanup automation_tools: {e}")
            try:
                # 泄漏修复（P1）：backend 初始化时把本窗口 ToolResources 的
                # BuiltinTools 赋给全局单例 AgentManager._builtin_tools（后创建
                # 窗口覆盖先创建者，即"最后活跃窗口"持有）。窗口关闭前必须解除，
                # 否则单例强引用窗口的 BuiltinTools → 整棵窗口对象树无法回收。
                am = getattr(self, "_agent_manager", None)
                if am is not None and getattr(am, "_builtin_tools", None) is self._tool_resources._builtin_tools:
                    am._builtin_tools = None
                self._tool_resources.cleanup()
            except Exception as e:
                logger.warning(f"[ChatBackend] cleanup tool_resources: {e}")
            self._tool_resources = None

        # 3. 清除 HookManager 回调（闭包引用了本窗口的 ChatBackend）
        if self._hook_manager:
            try:
                self._hook_manager.set_on_finished_callback(None)
                self._hook_manager.set_on_decision_callback(None)
            except Exception as e:
                logger.warning(f"[ChatBackend] cleanup hook_manager: {e}")

        # 4. 清除 SessionManager（窗口独有的会话）
        self._session_manager = None

        # 插件 watcher 已上移 PluginHostService（应用级，随 TabManagerWindow.cleanup 停止）。

        # ★ T3 修复：从活跃实例集合移除，已关闭窗口不再接收 plugin_changed 广播
        # （类级集合持有多余引用也是泄漏源；broadcast 循环遍历时 discard 安全）。
        ChatBackend._active_instances.discard(self)

        # 7. 清除 UI 有效性标志
        self._ui_valid = False

        logger.info("[ChatBackend] 窗口资源清理完成")


    def get_current_worker(self):
        """获取当前 Worker 实例"""
        if self._chat_engine:
            return self._chat_engine.get_current_worker()
        return None

    def get_last_cache_stats(self, session_id: Optional[str] = None) -> Optional[Dict]:
        """获取指定会话（缺省为当前 UI 绑定会话）最后一次的缓存统计（Worker 被清理后仍可访问）"""
        store = getattr(self, "_last_cache_stats_by_session", None)
        sid = str(session_id or getattr(self, "_ui_session_id", "") or "")
        if isinstance(store, dict) and sid and sid in store:
            return store.get(sid)
        if sid:
            return None
        return getattr(self, "_last_cache_stats", None)

    def set_last_cache_stats(self, stats: Dict, session_id: Optional[str] = None):
        """保存指定会话（缺省为当前 UI 绑定会话）的缓存统计"""
        store = getattr(self, "_last_cache_stats_by_session", None)
        if not isinstance(store, dict):
            store = {}
            self._last_cache_stats_by_session = store
        sid = str(session_id or getattr(self, "_ui_session_id", "") or "")
        store[sid] = stats
        self._last_cache_stats = stats

    def get_context_usage_snapshot(
        self,
        session,
        llm_config,
        api_prompt_tokens: int = 0,
        api_message_count: int = 0,
        from_api: Optional[bool] = None,
    ) -> Dict:
        """获取上下文使用快照

        from_api 三态：True=来自 API usage / False=本地估算 / None=未知（按 True）。
        """
        session_id = str(getattr(session, "session_id", "") or "")
        runner = self._session_runners.get(session_id)
        engine = getattr(runner, "engine", None) if runner is not None else None
        if engine is None and session_id == self._ui_session_id:
            engine = self._chat_engine
        get_usage = getattr(engine, "get_context_usage_snapshot", None)
        if not callable(get_usage):
            return {}
        snapshot = get_usage(
            session,
            llm_config,
            api_prompt_tokens=api_prompt_tokens,
            api_message_count=api_message_count,
            from_api=from_api,
        )
        # 自定义会话引擎可以不提供用量。缺少任一计量字段时交给调用方重放。
        if not isinstance(snapshot, dict) or not all(
            isinstance(snapshot.get(key), int) for key in ("used_tokens", "budget_tokens")
        ):
            return {}
        return snapshot

    def switch_agent(self, agent_name: str):
        """切换 Agent"""
        if agent_name:
            self._ui_agent = str(agent_name)
        if self._chat_engine:
            self._chat_engine.switch_agent(agent_name)
        # 同步更新团队工具上下文（使 team_send_message 的 from_agent 正确）
        if self._tool_resources and self._tool_resources._builtin_tools:
            self._tool_resources._builtin_tools.set_team_context(self._window_id, agent_name)

    def _ui_target_engine(self):
        """当前 UI 绑定会话的目标引擎（runner 优先；防 _chat_engine 与 _ui_session_id 错位）。"""
        sid = self._ui_session_id
        runner = self._session_runners.get(sid) if sid else None
        return (getattr(runner, "engine", None) if runner is not None else None) or self._chat_engine

    def approve_tool_permission(self, tool_call_id: str, auto_allow: bool = False, session_allow: bool = False):
        """批准工具调用权限（返回是否已投递：engine 未就绪时 False）"""
        engine = self._ui_target_engine()
        if not engine:
            logger.warning(f"[Permission] 决策丢弃：engine 未就绪 id={tool_call_id}")
            return False
        return self._deliver_permission_decision(
            tool_call_id, True, lambda: engine.approve_tool_permission(tool_call_id, auto_allow, session_allow)
        )

    def deny_tool_permission(self, tool_call_id: str, reason: str = ""):
        """拒绝工具调用权限（reason 非空时回填给模型）"""
        engine = self._ui_target_engine()
        if not engine:
            logger.warning(f"[Permission] 拒绝被丢弃：engine 未就绪 id={tool_call_id}")
            return False
        return self._deliver_permission_decision(
            tool_call_id, False, lambda: engine.deny_tool_permission(tool_call_id, reason)
        )

    def decide_tool_permission(
        self, tool_call_id: str, decision: str, remember: str = "", reason: str = "", *,
        session_id: str = "", request_id: str = "",
    ) -> bool:
        """结构化审批决策回传（见 ChatEngine.decide_tool_permission）

        Returns:
            True = 已投递到引擎；False = engine 未就绪，决策未送出（宿主据此提示用户）
        """
        engine = self._engine_for_session(session_id)
        if not engine:
            logger.warning(
                f"[Permission] 决策丢弃：engine 未就绪 id={tool_call_id} decision={decision}"
            )
            return False
        return self._deliver_permission_decision(
            tool_call_id,
            decision == "allow",
            lambda: engine.decide_tool_permission(tool_call_id, decision, remember, reason),
            session_id,
            request_id,
        )

    def _engine_for_session(self, session_id: str):
        """按会话取引擎：当前 UI 会话走 UI 目标引擎，其余（含后台会话）走 runner 引擎。"""
        sid = str(session_id or "")
        if not sid or sid == self._ui_session_id:
            return self._ui_target_engine()
        runner = self._session_runners.get(sid)
        return getattr(runner, "engine", None) if runner is not None else None

    def provide_question_answer(self, answer: str, session_id: str = "", *, call_id: str = "", request_id: str = ""):
        """定向回答会话提问，带问题编号的旧卡片不能回答之后的新问题。"""
        sid = str(session_id or "")
        publish_sid = sid or self._ui_session_id or self._service_session_id()
        snapshot = self.session_snapshot(publish_sid)
        pending = snapshot.get("pending") or {}
        question = pending.get("call_id") if pending.get("type") == ev.QUESTION_REQUESTED else None
        if request_id and (
            snapshot.get("request_id") != request_id or snapshot.get("session_id") != sid
            or not snapshot.get("running") or not call_id
        ):
            return False
        if call_id and question != call_id:
            return False
        if sid:
            runner = self._session_runners.get(sid)
            engine = runner.engine if runner is not None else None
        else:
            engine = self._ui_target_engine()
        if engine is None:
            logger.debug(f"[Question] 答案未送达：会话引擎未就绪 session={sid[:8] or 'ui'}")
            return False
        service = self._service_instance() if publish_sid and pending.get("type") == ev.QUESTION_REQUESTED else None
        if engine.provide_question_answer(answer) is False:
            return False
        try:
            if service is not None:
                service.publish(
                    publish_sid,
                    ev.QUESTION_ANSWERED,
                    {
                        "answer": str(answer or ""),
                        "call_id": question or "",
                        "request_id": snapshot.get("request_id") or "",
                        "interaction_seq": pending.get("seq"),
                    },
                )
        except Exception as exc:
            logger.debug(f"[ChatBackend] 问答事件发布失败: {exc}")
        return True

    def withdraw_interject(
        self, text: str, *, turn_id: str | None = None, session_id: str = "", request_id: str = ""
    ) -> int:
        """只摘除目标会话最后一条匹配的待消费插话，避免重排其他会话的消息。"""
        if not text and not turn_id:
            return 0
        q = self._hook_message_queue
        sid = session_id or str(self.__dict__.get("_ui_session_id") or "")
        with q.mutex:
            for index in range(len(q.queue) - 1, -1, -1):
                item = q.queue[index]
                if not isinstance(item, dict) or item.get("_interject") is not True:
                    continue
                target = item.get("_delivery_session_id")
                if (session_id and target != sid) or (sid and target and target != sid):
                    continue
                if request_id and item.get("_delivery_request_id") != request_id:
                    continue
                if item.get("_interject_text") != text or (turn_id is not None and item.get("_turn_id") != turn_id):
                    continue
                del q.queue[index]
                q.not_full.notify()
                break
            else:
                return 0
        _ack_hook_messages(q, 1)
        if sid and turn_id:
            from ...services.session_actions import persist_pending, remove_pending

            session = self._session_by_id(sid)
            remove_pending(session, turn_id)
            persist_pending(self, session)
        logger.info(f"[Interject] 已从队列摘除撤回插话: {text[:40]!r}")
        return 1

    def reclaim_pending_interjects(self, session_id: str = "") -> int:
        """把 hook 队列中的未消费插话全部转入回收 stash（停止链路立即调用）

        中止时 worker 可能正阻塞在工具执行（cancel 标志只在检查点生效），
        主循环因 ``while not self._is_cancelled`` 直接退出，不经过
        ``_cancel_with_stop_hook`` 的队列排空 → 插话残留，被下一个 worker 当新
        插话消费（2026-10-29 已撤回消息复活 + 双卡片）。UI 在停止瞬间主动回收，
        不依赖 worker 线程的退出时机。TeamMail 属被取消上下文直接丢弃，
        其他通知放回队列供下一对话消费。

        ``session_id`` 给定（并发会话共用队列）时只回收该会话/无归属的插话，
        别的会话的插话与通知放回队列等它自己的 worker 消费。

        Returns:
            回收的插话条数
        """
        q = self._hook_message_queue
        target_sid = str(session_id or "")
        recovered = []
        for item in _take_stopped_inputs(q, target_sid):
            if item.get("_interject") is True:
                recovered.append({**item, "_delivery_session_id": target_sid} if target_sid else item)
            else:
                self.forget_internal_delivery(item.get("_delivery_id", ""))
        if recovered:
            self.stash_recovered_interjects(recovered)
            logger.info(f"[Interject] 停止链路回收 {len(recovered)} 条未消费插话")
        return len(recovered)

    def stash_recovered_interjects(self, items: list) -> None:
        """worker 取消路径回收的未消费用户插话（线程安全）"""
        if not items:
            return
        with self._interject_lock:
            self._recovered_interjects.extend(items)

    def take_recovered_interjects(self, session_id: str = "") -> list:
        """只领取本会话的插话。未指定会话时供单引擎宿主取全部。"""
        with self._interject_lock:
            items, kept = [], []
            for item in self._recovered_interjects:
                owner = item.get("_delivery_session_id")
                (kept if session_id and owner and owner != session_id else items).append(item)
            self._recovered_interjects = kept
        # 只有领取成功的输入才由窗口回填。worker 在后台回收时不跨线程修改会话。
        from ...services.session_actions import persist_pending, remove_pending

        changed = {}
        for item in items:
            sid = item.get("_delivery_session_id") or session_id
            if sid and (turn := item.get("_turn_id")):
                session = self._session_by_id(sid)
                if remove_pending(session, turn):
                    changed[sid] = session
        for session in changed.values():
            persist_pending(self, session)
        return items

    def send_message_to_engine(self, text: str, _target_session_id: str = "", **kwargs) -> bool:
        """发送消息到引擎，支持 _user_content（multimodal list）

        UI 绑定会话的 runner 引擎存在时，经统一服务（ConversationService.send）
        派发到该会话 runner；旧共享引擎（CLI 等无 UI 绑定）保持直连。

        ``_target_session_id``：调用方（UI）实际显示的会话。与 UI 绑定错位时先对齐
        绑定再发送，绝不把消息派到别的会话的引擎。
        """
        # [PERF] 延迟组件兜底：若用户赶在 主循环定时器 错峰窗口内发送，
        # 同步补建 ToolResources/ChatEngine，避免首条消息静默失败。
        self.ensure_deferred_components()
        target = str(_target_session_id or "")
        if target and target != self._ui_session_id:
            logger.warning(
                f"[ChatBackend] 发送目标与 UI 绑定错位，对齐绑定: "
                f"target={target[:8]} bound={str(self._ui_session_id or '')[:8]}"
            )
            try:
                self.bind_ui_session(target, create=True)
            except Exception as exc:  # noqa: BLE001 - 对齐失败走下方 runner 校验兜底
                logger.warning(f"[ChatBackend] 发送前对齐 UI 绑定失败 {target[:8]}: {exc}")
        sid = self._ui_session_id
        runner = self._session_runners.get(sid) if sid else None
        if runner is not None and runner.engine is self._chat_engine:
            return self._send_to_bound_session(sid, runner, text, **kwargs)
        if sid:
            # [并发] 有 UI 会话绑定：只能走该会话自己的 runner。runner 缺失或
            # _chat_engine 错位（属别的会话）时对齐该会话引擎，绝不回退到
            # _chat_engine 直发——否则消息落进另一个会话（发出无回答、回答跑到别处）。
            runner = self.ensure_session_runner(sid)
            if runner is not None:
                self._chat_engine = runner.engine
                self._install_session_bridge(sid, runner.engine)
                return self._send_to_bound_session(sid, runner, text, **kwargs)
            logger.warning(f"[ChatBackend] 会话 {sid[:8]} 引擎缺失，拒绝发送")
            return False
        if self._chat_engine:
            kwargs.pop("_submit_request_id", None)
            return self._chat_engine.send_message(text, **kwargs)
        return False

    def _send_to_bound_session(self, sid: str, runner, text: str, **kwargs) -> bool:
        """当前绑定会话发送：svc.send → 该会话 runner；返回是否已接受（运行或排队）。"""
        with self._reserve_session_send(sid) as accepted:
            if not accepted:
                return False
            submitted_id = kwargs.pop("_submit_request_id", None)
            svc = self._service_instance()
            if svc is None:
                return bool(runner.engine.send_message(text, **kwargs))
            if getattr(runner, "busy", False):
                logger.warning(f"[ChatBackend] 会话 {sid[:8]} 引擎正忙，拒绝发送")
                return False
            # 前端在首条提交前即可为等待中的续发绑定请求，重试仍使用独立的请求 ID。
            request_id = submitted_id or uuid.uuid4().hex
            blank = not isinstance(text, str) or not text.strip()
            session = getattr(runner, "session", None) or self._session_by_id(sid)
            if session is not None:
                kwargs.setdefault("title", str(getattr(session, "name", "") or ""))
                project = str(getattr(session, "originating_project", "") or "")
            else:
                project = ""
            if not project:
                project = str(getattr(self, "_current_project", "") or "")
            kwargs.setdefault("project", project)
            try:
                svc.send(sid, text, request_id=request_id, allow_blank=blank, require_runner=True,
                         expected_runner=runner, **kwargs)
            except Exception:  # noqa: BLE001 - 异常交由 service 收口为 error/run_finished
                logger.exception(f"[ChatBackend] 当前会话发送失败 {sid[:8]}")
                return False
            is_pending = getattr(svc, "is_pending", None)
            if callable(is_pending):
                return bool(is_pending(sid, request_id))
            snap = svc.snapshot(sid)
            return bool(snap.get("running") and snap.get("request_id") == request_id) or bool(snap.get("queued"))

    # ========== ToolResources 代理方法 ==========

    def set_session_context(self, session_id: str):
        """设置 UI 会话的兼容上下文；后台工具通过 worker session_id 定向。"""
        if self._tool_resources:
            self._tool_resources.set_session_context(session_id)

    def save_messages_to_session(
        self, messages: Optional[List[Dict[str, Any]]], task_prompt: str = "", session_id: Optional[str] = None
    ) -> bool:
        """把插件生成的消息保存到指定会话，避免后台工具写入前台会话。"""
        sid = str(session_id or self._ui_session_id or "")
        session = self.get_current_session(sid or None)
        if session is None:
            return False
        values = list(messages or [])
        from .message_content import counts_as_session_input

        if task_prompt and not any(counts_as_session_input(message) for message in values):
            from datetime import datetime

            values.insert(
                0,
                {
                    "role": "user",
                    "content": str(task_prompt),
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
        session.set_messages(values, preserve_compaction=True)
        self._persist_runner_session(session, asynchronous=session.session_id != self._ui_session_id)
        if session.session_id == self._ui_session_id:
            self._hook_messages_updated.emit()
        return True

    @property
    def file_recorder(self):
        """获取文件操作记录器"""
        if self._tool_resources:
            return getattr(self._tool_resources, "file_recorder", None)
        return None

    def execute_skill(self, method: str, params: Dict):
        """执行技能"""
        if self._tool_resources:
            return self._tool_resources.execute_skill(method, params)
        return None

    # ========== AgentManager 代理方法 ==========

    def apply_agent_permissions(self, name: str) -> bool:
        agent = self.get_agent(name)
        if agent is None or self._tool_permission_controller is None:
            return False
        self._tool_permission_controller.apply_agent(
            agent_name=name,
            agent_tools=dict(agent.tools or {}),
            agent_permission=dict(agent.permission or {}),
        )
        return True

    def get_primary_agents(self) -> List:
        """获取主 Agent 列表"""
        if self._agent_manager:
            return self._agent_manager.list_primary_agents()
        return []

    def get_agent(self, name: str):
        """获取指定 Agent"""
        if self._agent_manager:
            return self._agent_manager.get_agent(name)
        return None

    # ========== 会话管理 ==========

    def reset_project_context_dedup(self, session_id: str = "") -> None:
        """清掉项目上下文注入去重指纹（会话消息被本地清空/删除/撤销后调用）。

        project_notes hook 的 PreUserMessage 去重按 (session_id, project_root)
        记上次注入的内容指纹。消息被截断后历史里那份注入已不在，指纹仍在会
        让下一次发送判「未变化」永久跳过注入（多工作区的附加工作区列表也一起
        丢失）。只清该会话的键，不影响其它会话。
        """
        state = sys.modules.get("_drifox_project_notes_dedup_state")
        if state is None:
            return
        with state.LOCK:
            if not session_id:
                state.FP.clear()
                return
            prefix = f"{session_id}\x00"
            for key in [k for k in state.FP if isinstance(k, str) and k.startswith(prefix)]:
                state.FP.pop(key, None)

    def _build_worktree_context_dict(self, session_id: str = "") -> Dict[str, Any]:
        """构建 worktree + 路径使用建议上下文（PreUserMessage 每次触发时更新）

        将原本在 SessionStart 中的动态内容（可能随分支切换变化）
        移到 PreUserMessage，确保每次消息前都注入最新状态。

        Returns:
            包含 worktree 信息和路径建议的 dict（无项目时 project_root 为空字符串，
            下游 hook 可据此跳过"项目根目录"显示而非把 os.getcwd() 误当项目根）
        """
        # 【修复】未设置项目工作目录时直接留空，不要回退到 os.getcwd()。
        # 之前用 os.getcwd() 兜底，会让 hook（如 format_memory_context）把
        # 当前进程工作目录误当成"项目根目录"显示出来，与"未配置就不显示"的设计不符。
        # get_workdir() 在用户显式设置前返回 None（初始化默认兜底不算用户设置），
        # 这里统一转为空串，避免把软件启动路径注入 project_root。
        sid = str(session_id or "")
        project_root = (
            self.get_session_workdir(sid)
            if sid
            else (self._tool_resources.get_workdir() if self._tool_resources else "")
        )
        project_root = project_root or ""
        project_name = self.get_session_project(sid) if sid else self._current_project
        ctx: Dict[str, Any] = {
            "project_root": project_root,
            "project_name": project_name or (os.path.basename(project_root) if project_root else ""),
        }

        # 临时对话不继承源项目绑定。
        if project_root and project_name and self._memory_manager:
            session = self.get_current_session(sid or None)
            if not getattr(session, "is_temp", False):
                extra = self._memory_manager.additional_workspaces(project_name, project_root)
                if extra:
                    ctx["additional_workspaces"] = extra

        # Worktree / git 分支信息
        # [PERF] 用 stale-while-revalidate 版本：本方法在 PreUserMessage 每条消息
        # 前于主线程触发，get_repo_info 在 TTL(30s) 过期后会同步跑 5+N 个 git
        # 子进程（Windows+Defender 下每个 100-300ms），直接卡 UI。改用只读缓存
        # + 过期后台刷新（与 SessionStart 路径 _build_session_context 同款语义）。
        try:
            from ...dependencies import git_worktree

            if project_root:
                # [PERF] with_counts=False：本段只用 root / current_branch /
                # worktrees[].branch / is_current，**不用 ahead-behind**。
                # 传 False 让 list_worktrees 走纯文件快速路径（零 git 子进程，
                # 原本 FULL refresh 要 8+N 个子进程 / 12.3~16.3s）。
                repo_info = git_worktree.GitWorktreeDetector.get_repo_info_stale_while_revalidate(
                    project_root, with_counts=False
                )
                if repo_info and repo_info.worktrees:
                    ctx["worktree"] = {
                        "repo_name": os.path.basename(repo_info.root),
                        "current_branch": repo_info.current_branch,
                        "workdir": project_root,
                        "is_worktree": project_root != repo_info.root,
                        "other_branches": [wt.branch for wt in repo_info.worktrees if not wt.is_current],
                    }
        except Exception:
            pass

        return ctx

    def _build_session_context(self, state: str, session_id: str = "") -> Dict[str, Any]:
        """构建 SessionStart hook 上下文 — 预取所有项目数据，hook 只做格式化

        Args:
            state: 会话状态（startup/resume/clear/compact）

        Returns:
            包含所有项目上下文数据的 dict
        """
        # 多窗口隔离：使用当前窗口的工作目录，不依赖进程级 os.getcwd()
        # get_workdir() 返回 None 表示未设置根目录，统一用 "" 表示"无"
        sid = str(session_id or "")
        project_root = (
            self.get_session_workdir(sid)
            if sid
            else (self._tool_resources.get_workdir() if self._tool_resources else "")
        )
        project_root = project_root or ""
        project_name = self.get_session_project(sid) if sid else self._current_project
        ctx: Dict[str, Any] = {
            "project_root": project_root,
            "state": state,
            "project_name": project_name or (os.path.basename(project_root) if project_root else ""),
        }
        if sid:
            ctx["session_id"] = sid

        # 团队模式：让 SessionStart hook 也能按 #team_member matcher 精确触发
        # （与 RuntimeConnection._hook 注入的 is_team_member 字段对齐）。
        # 会话化后成员身份 = session_id；无 session 上下文时回退旧窗口身份。
        team_member_id = ""
        try:
            from ...dependencies import teams

            tm = teams()
            if sid and tm.is_team_member(sid):
                team_member_id = sid
            elif not sid and tm.is_team_member(self._window_id):
                team_member_id = self._window_id
        except Exception:
            team_member_id = ""
        ctx["is_team_member"] = bool(team_member_id)
        # 团队成员身份 ID（session_id）：团队 hook 按此定位成员角色
        ctx["team_member_id"] = team_member_id

        # 当前窗口 ID（保留给其他以窗口为粒度的 hook / 插件）
        ctx["window_id"] = getattr(self, "_window_id", "") or ""

        # 项目笔记由 read_project_notes hook（BuildSystemPrompt）从本地 AGENTS.md 直接读取，
        # SessionStart 不再预取 notes 内容

        # Worktree / git 分支信息（仅从缓存读取，由 _warm_git_cache 后台线程预热）
        try:
            from ...dependencies import git_worktree

            repo_info = git_worktree.GitWorktreeDetector._cache_get(git_worktree.GitWorktreeDetector._info_cache, project_root)
            if repo_info and repo_info.worktrees:
                ctx["worktree"] = {
                    "repo_name": os.path.basename(repo_info.root),
                    "current_branch": repo_info.current_branch,
                    "workdir": project_root,
                    "is_worktree": project_root != repo_info.root,
                    "other_branches": [wt.branch for wt in repo_info.worktrees if not wt.is_current],
                }
        except Exception:
            pass

        return ctx

    def _warm_git_cache(self, project_root: str):
        """后台线程预热 git 缓存，避免 create_session 时同步执行 git 子进程（~1.1s）"""
        if not project_root:
            return
        import threading

        def _warm():
            try:
                from ...dependencies import git_worktree

                git_worktree.GitWorktreeDetector.get_repo_info(project_root)
            except Exception:
                pass

        threading.Thread(target=_warm, daemon=True).start()

    def create_session(self, trigger_hook: bool = True, *, handoff: dict | None = None) -> ChatSession:
        """创建新会话

        Args:
            trigger_hook: 是否触发 SessionStart hook。初始化时设为 False 避免重复触发。
        """
        # 交接延续同一任务，只从受管源会话继承显式选择。普通新建继续跟随全局。
        runtime = None
        if handoff and (source_id := handoff.get("source_session_id")):
            source = self._session_by_id(source_id)
            source_meta = getattr(source, "metadata", None)
            if isinstance(source_meta, dict):
                runtime = source_meta.get("agent_runtime")
        self._retain_current_temp_session()
        session = self._session_manager.create_new_session()
        if isinstance(runtime, str) and runtime:
            session.metadata["agent_runtime"] = runtime
        self._owned_session_ids.add(str(session.session_id or ""))
        if self._ui_session_id:
            # UI 窗口路径：新建会话紧跟 UI 绑定（_chat_engine 等新会话引擎就绪）
            self._track_ui_session(session)
        self.session_created.emit(session.session_id)
        self._publish_session_activity("created", session)

        # Trigger SessionStart hook — 同步执行，直接注入 session.messages
        if trigger_hook:
            if handoff:
                self.trigger_session_start_hook(session, handoff=handoff)
            else:
                self.trigger_session_start_hook(session)

        return session

    def create_detached_session(self) -> ChatSession:
        """创建并登记一个「不进 UI 当前会话槽」的会话对象（团队成员会话用）。

        - 不改变 SessionManager.current_index、不切 UI 绑定（后台成员会话）；
        - 登记归属（owned_session_ids）并挂消息重载器，后续可随时绑定/派发；
        - 持久化由调用方按团队会话写库（带 team_run_id/agent_name 等列）。
        """
        from .chat_session import ChatSession

        session = ChatSession()
        if self._session_manager is not None:
            try:
                self._session_manager._attach_loader(session)
            except Exception:  # noqa: BLE001 - 重载器挂接失败不影响会话创建
                pass
        self._owned_session_ids.add(str(session.session_id or ""))
        return session

    def submit_background_session(self, session: ChatSession, prompt: str, request_id: str) -> None:
        # 引擎的发送入口会创建 Qt worker，必须从 backend 所在线程调用。
        self._background_session_pending.add(session.session_id)
        self._background_session_start.emit(session, prompt, request_id)

    def background_session_starting(self, session_id: str) -> bool:
        return session_id in self._background_session_pending

    def _start_background_session(self, session: ChatSession, prompt: str, request_id: str) -> None:
        from ...dependencies import event_types as ev

        sid = session.session_id
        if sid not in self._background_session_pending:
            return
        service = self._service_instance()
        try:
            if not self.owns_session(sid) or not self.ensure_session_runner(sid, session):
                raise RuntimeError("会话引擎未就绪")
            self.trigger_session_start_hook(session)
            if not self.send_to_session(
                sid,
                prompt,
                session=session,
                title=session.topic_summary,
                project=session.originating_project,
                request_id=request_id,
            ):
                raise RuntimeError("首条消息未能提交")
        except Exception as exc:  # noqa: BLE001 - 队列消费者必须将派发失败反馈给调用者
            logger.warning(f"[ChatBackend] 后台会话启动失败 {sid[:8]}: {exc}")
            if self.owns_session(sid):
                service.publish(
                    sid,
                    ev.ERROR,
                    {"message": str(exc), "title": session.topic_summary, "project": session.originating_project},
                )
        finally:
            self._background_session_pending.discard(sid)

    def register_owned_session(self, session: ChatSession | dict) -> None:
        """登记当前客户端管理的会话。团队历史记录只有索引，等打开正文再挂加载器。"""
        record = isinstance(session, dict)
        sid = session.get("session_id") if record else getattr(session, "session_id", None)
        if not isinstance(sid, str) or not sid.strip():
            return
        if not record and self._session_manager is not None:
            try:
                self._session_manager._attach_loader(session)
            except Exception:  # noqa: BLE001 - 重载器挂接失败不影响归属登记
                pass
        self._owned_session_ids.add(sid)

    def trigger_session_start_hook(self, session: ChatSession, *, handoff: dict | None = None) -> None:
        """补触发 SessionStart hook 并注入 session.messages（create_session 的 hook 段独立出口）。

        供启动路径异步化（R5）：create_session(trigger_hook=False) 先建会话保
        可交互判定点不等 hook 同步段（实测 575ms），本方法在后台线程补触发。
        线程语义：_is_ui_thread()=False（后台线程）时 command/http hook 同步执行
        （阻塞发生在调用线程，不阻塞主线程）；完成后 _hook_messages_updated
        信号 queued 回主线程。
        """
        if not self._hook_manager:
            return
        context = self._build_session_context("startup", session.session_id)
        context["session_id"] = session.session_id
        if handoff:
            context["handoff"] = {**handoff, "target_session_id": session.session_id}
        # 🛡️ W1：UI 线程（新建/分支会话等 GUI 场景）→ trigger_async=True，
        # command/http 类型 hook 后台执行 + finished 回调回补注入，主线程不被
        # 外部进程/网络阻塞（PROMPT 类型仍同步顺序注入，语义不变）。
        # 非 UI 线程（CLI 等无 Qt 事件循环，异步回调无处回补）→ 保持同步。
        from ...dependencies import hook_manager_api
        _is_ui_thread = hook_manager_api.internal_is_ui_thread

        trigger_async = _is_ui_thread()
        results = self._hook_manager.trigger_event(
            "SessionStart",
            context=context,
            current_message="",
            trigger_async=trigger_async,
        )
        for r in results:
            if r.success and r.output:
                _inject_hook_to_session(session, "SessionStart", r.output, r.status_message)
                # 只有目标会话的启动钩子确实注入了交接正文才显示接收记录。
                if handoff and (body := str(handoff.get("content") or "").strip()) and body in r.output:
                    session.messages[-1]["_handoff_received"] = True
                    session.messages[-1]["_handoff_content"] = body
        # 后台会话/团队成员建会话的启动钩子注入不得把当前会话消息误广播给 UI。
        if not self._ui_session_id or self._ui_session_id == session.session_id:
            self._hook_messages_updated.emit()

    def ensure_team_start(self, sid: str) -> bool:
        """成员登记后补齐启动上下文。只在后端匹配、注入并保存，恢复旧会话也幂等。"""
        session = self.get_current_session()
        if not sid or not session or session.session_id != sid or not self._hook_manager:
            return False
        team = (getattr(session, "metadata", None) or {}).get("team") or {}
        identity = [team.get("run_id", ""), team.get("agent", "")]
        for msg in session.messages:
            if not isinstance(msg, dict) or msg.get("_hook_event") != "SessionStart":
                continue
            if msg.get("_team_start") == identity or (
                "_team_start" not in msg and "团队协作启动指引" in str(msg.get("content", ""))
            ):
                return False
        ctx = self._build_session_context("startup", sid)
        if not ctx.get("is_team_member"):
            return False
        results = self._hook_manager.trigger_event(
            "SessionStart", context=ctx, current_message="", trigger_async=False, only_matchers={"#team_member"}
        )
        if session is not self.get_current_session():
            return False
        before = len(session.messages)
        for result in results:
            if result.success and result.output:
                _inject_hook_to_session(session, "SessionStart", result.output, result.status_message)
        if len(session.messages) == before:
            return False
        for message in session.messages[before:]:
            message["_team_start"] = identity
        if not getattr(session, "is_temp", False):
            self._persist_runner_session(session)
        self._hook_messages_updated.emit()
        return True

    def trigger_session_event(
        self, state: str, extra_context: dict = None, only_matchers: Optional[set] = None
    ):
        """触发 SessionStart hook，带会话状态

        Args:
            state: 会话状态，可选 startup/resume/clear/compact
            extra_context: 额外上下文信息
            only_matchers: 非 None 时只执行 matcher 命中该集合的规则组（透传
                hook_manager.trigger_event，供中途补触发只跑指定组，如团队加入）
        """
        if not self._hook_manager:
            return
        session = self.get_current_session()
        ctx = self._build_session_context(state, session.session_id if session else "")
        if session:
            ctx["session_id"] = session.session_id  # Claude Code 兼容字段
        if extra_context:
            ctx.update(extra_context)
        # 🛡️ W1：UI 线程（clear/compact 等 GUI 场景）→ trigger_async=True 走后台
        # 异步 + 回调回补；非 UI 线程保持同步（与 create_session 同策略）。
        from ...dependencies import hook_manager_api
        _is_ui_thread = hook_manager_api.internal_is_ui_thread

        results = self._hook_manager.trigger_event(
            "SessionStart",
            context=ctx,
            current_message="",
            trigger_async=_is_ui_thread(),
            only_matchers=only_matchers,
        )
        if session:
            for r in results:
                if r.success and r.output:
                    _inject_hook_to_session(session, "SessionStart", r.output, r.status_message)
            self._hook_messages_updated.emit()

    def get_current_session(self, session_id: Optional[str] = None) -> Optional[ChatSession]:
        """获取指定会话，省略 ID 时返回当前 UI 绑定会话。"""
        if session_id:
            return self._session_by_id(str(session_id))
        return self._session_manager.get_current_session()

    def switch_session(self, index: int, *, expected_session_id: str | None = None) -> bool:
        """切换成功后才变更窗口订阅并通知活动栏。"""
        self._retain_current_temp_session()
        if not self._session_manager.switch_to_session(index, expected_session_id=expected_session_id):
            return False
        session = self.get_current_session()
        if session is None:
            return False
        self._track_ui_session(session)
        self.session_changed.emit(session.session_id)
        self._publish_session_activity("changed", session)
        return True

    def set_current_session(self, session: ChatSession):
        """设置当前会话"""
        self._retain_current_temp_session()
        session = self.resolve_session_for_runner(session)
        self._session_manager.set_current_session(session)
        if session:
            self._track_ui_session(session)
            self.session_changed.emit(session.session_id)
            self._publish_session_activity("changed", session)
        return session

    def _track_ui_session(self, session: ChatSession) -> None:
        """会话切换：UI 绑定跟随目标会话；不停止旧会话 run，也不在此建引擎。"""
        sid = str(getattr(session, "session_id", "") or "")
        if not sid:
            return
        self._owned_session_ids.add(sid)
        self._ui_session_id = sid
        runner = self._session_runners.get(sid)
        if runner is not None:
            self._chat_engine = runner.engine
            self._install_session_bridge(sid, runner.engine)
        else:
            self._chat_engine = None
        # UI 服务订阅跟随绑定（pin 新会话运行时；否则订阅停在旧会话，且随后
        # bind_ui_session 命中「同 sid + 同引擎」早退时不会补换订阅）
        self._bind_ui_subscription(sid)

    def _publish_session_activity(self, event_type: str, session: ChatSession) -> None:
        """发布会话切换/创建活动，供通知栈更新会话索引。"""
        from ...dependencies import activity_feed_api
        publish = activity_feed_api.publish

        self._service_session = None
        publish(self._window_id, session, event_type)

    def delete_session(self, index: int) -> bool:
        """删除会话"""
        # 内存泄漏修复（P1）：删除前先取 session_id，删除成功后联动
        # HistoryManager 释放内存缓存中的消息驻留（_history_sessions
        # 全量消息不再随会话删除而泄漏）。
        session_id = None
        try:
            sessions = self._session_manager.get_all_sessions() if self._session_manager else []
            if 0 <= index < len(sessions):
                session_id = sessions[index].session_id
        except Exception:
            session_id = None

        if session_id and self.session_removal_busy(session_id):
            return False
        result = self._session_manager.delete_session(index)
        if result:
            if session_id:
                self.forget_session(str(session_id))
                if self._history_manager:
                    try:
                        self._history_manager.remove_session(session_id, release_messages_only=True)
                    except Exception:
                        pass
                from ...dependencies import event_bus

                event_bus().publish("session.workspace.removed", session_id=str(session_id))
            self.session_deleted.emit(index)
        return result

    def get_all_sessions(self) -> List[ChatSession]:
        """获取所有会话"""
        return self._session_manager.get_all_sessions()

    # ========== 对话操作 ==========

    def send_message(self, text: str, agent_name: str = None, **kwargs):
        """发送消息"""
        session = self.get_current_session()
        if not session:
            session = self.create_session()

        session.add_user_message(text, params=kwargs)

        self._chat_engine.send_message(
            text,
            session=session,
            agent_name=agent_name,
        )

    # ========== 状态查询 ==========


    def set_current_agent(self, agent_name: str):
        """设置当前 Agent"""
        if agent_name:
            self._ui_agent = str(agent_name)
        if self._chat_engine:
            self._chat_engine.set_current_agent(agent_name)
        # 同步更新团队工具上下文
        if self._tool_resources and self._tool_resources._builtin_tools:
            self._tool_resources._builtin_tools.set_team_context(self._window_id, agent_name)


    def get_context_usage(self) -> tuple:
        """获取上下文使用情况"""
        if self._chat_engine:
            return self._chat_engine.get_context_usage()
        return (0, 0)

    # ========== 上下文构建方法 ==========

    def invalidate_session_prompts(self, session_id: str = "") -> int:
        """清理当前和后台会话。已移出列表的 runner 仍可能持有独立会话对象。"""
        sessions = list(self._session_manager.get_all_sessions()) if self._session_manager is not None else []
        with self._runner_lock:
            sessions.extend(getattr(runner, "session", None) for runner in self._session_runners.values())
        seen = set()
        for session in sessions:
            if session is None or id(session) in seen or (session_id and session.session_id != session_id):
                continue
            seen.add(id(session))
            session.system_prompt = ""
            if hasattr(session, "_system_prompt_agent"):
                session._system_prompt_agent = ""
        return len(seen)

    def _build_chat_cards_context(self) -> str:
        """构建卡片上下文"""
        # 如果有 get_chat_cards 回调，调用它
        if self._get_chat_cards:
            cards = self._get_chat_cards()
            if cards:
                return "\n\n# 已启用的卡片\n" + "\n".join(cards)
        return ""
