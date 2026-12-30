# -*- coding: utf-8 -*-
"""
Chat Worker - OpenAI 对话执行器
"""

from collections import Counter
from functools import lru_cache

import concurrent.futures
import gc
import hashlib
import math
import os
import queue
import re
import socket
import threading
import time
import json as stdjson

# 可选依赖：psutil 用于内存诊断（不强制）
try:
    import psutil as _psutil

    _HAS_PSUTIL = True
except ImportError:
    _HAS_PSUTIL = False
    _psutil = None
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import orjson as json
from loguru import logger
from ...dependencies import dispatch

from ...dependencies import constants
PARAM_SCHEMA = constants.PARAM_SCHEMA
QUOTA_EXCLUDE_KEYS = constants.provider_quota_exclude_keys
from ...dependencies import tools_results

from ...contracts.request_control import (
    MAX_SENDS,
    RequestCancelled,
    RequestControl,
    TransportHTTPError,
    UploadTimeout,
    network_cause,
)
from ...contracts.stream_sink import StreamInterruptedError  # noqa: F401  契约层定义，此处兼容 re-export
from .tool_progress import ToolProgress

# 插件编程错误类型集（G3）：transport/sink 抛出这些异常 = 插件代码 bug，
# 快速失败不重试（使用点：_make_api_call 异常分类、_handle_error 文案分支）
_PLUGIN_CODE_ERRORS = (AttributeError, NameError, TypeError, KeyError, ImportError, NotImplementedError)


# openai 异常类惰性加载（T16-B1）：模块级 from openai import 会在启动 critical 泵
# （deferred create_new_session -> import chat_worker）同步拉起 openai 包（T2 画像
# 实测 ~1.86s）。异常类仅在异常路径使用，首次需要时双检锁加载一次。
_OPENAI_ERRORS: Optional[Dict[str, type]] = None
_OPENAI_ERRORS_LOCK = threading.Lock()


def _env_float(name: str, default: float) -> float:
    """读环境变量为 float，三条语义：0=显式关闭；正数=生效；负数/nan/inf=非法回退 default 并告警。

    nan 会让守卫静默失效（elapsed > nan 恒 False），负数无自然含义，
    均比让 import 崩溃更危险，拦下并留痕。
    """
    try:
        raw = os.environ.get(name, "")
        val = float(raw) if raw else default
        if val == 0:
            return 0.0  # 显式关闭哨兵，不打扰
        if not math.isfinite(val) or val < 0:
            logger.warning(
                f"[WorkerLifetime] 环境变量 {name}={raw!r} 非法（0=关闭，正数=秒数），回退默认 {default}"
            )
            val = default
        return val
    except (TypeError, ValueError) as exc:
        logger.warning(
            f"[WorkerLifetime] 环境变量 {name} 解析失败（{exc!r}），回退默认 {default}"
        )
        return default


def _env_int(name: str, default: int) -> int:
    """读环境变量为 int，三条语义同 _env_float：0=关闭；正数=生效；负数/非法=回退 default 并告警。"""
    try:
        raw = os.environ.get(name, "")
        val = int(raw) if raw else default
        if val == 0:
            return 0  # 显式关闭哨兵
        if val < 0:
            logger.warning(
                f"[WorkerLifetime] 环境变量 {name}={raw!r} 非法（0=关闭，正数=次数），回退默认 {default}"
            )
            val = default
        return val
    except (TypeError, ValueError, OverflowError) as exc:
        logger.warning(
            f"[WorkerLifetime] 环境变量 {name} 解析失败（{exc!r}），回退默认 {default}"
        )
        return default


def _get_openai_errors() -> Dict[str, type]:
    """openai 异常类惰性加载（双检锁，进程级一次）。"""
    global _OPENAI_ERRORS
    if _OPENAI_ERRORS is None:
        with _OPENAI_ERRORS_LOCK:
            if _OPENAI_ERRORS is None:
                try:
                    from openai import (
                        APIConnectionError,
                        APIError,
                        APITimeoutError,
                        BadRequestError,
                        InternalServerError,
                        RateLimitError,
                    )
                except ImportError as import_err:
                    # [P2] 保留异常链：调用方拿到的报错含底层 import 失败上下文
                    raise ImportError(f"openai SDK 导入失败: {import_err}") from import_err

                _OPENAI_ERRORS = {
                    "bad_request": BadRequestError,
                    "rate_limit": RateLimitError,
                    "api": APIError,
                    "api_connection": APIConnectionError,
                    "internal_server": InternalServerError,
                    "timeout": APITimeoutError,
                }
    return _OPENAI_ERRORS

def _make_stream_idle_timeout(idle_limit: float) -> BaseException:
    """构造「流式空闲超时」异常，复用 httpx 超时族以走既有重试判定。

    不自定义新类型的原因：重试循环的判据是
    `isinstance(e, (httpx.TimeoutException, httpcore.TimeoutException))`
    （见 _make_api_call），自定义类需要额外改判定分支；而语义上这确实是一次
    读超时，只是阈值由我们定而非 SDK。httpx 延迟导入（T16-B1：顶层 import
    会在启动关键路径拉起 httpx 约 0.3s），本函数仅在空闲超时的异常路径调用。
    """
    import httpx

    return httpx.ReadTimeout(f"流式响应空闲超过 {idle_limit:.0f}s，连接视为失效")

from ..context.budget import ContextBudgetError, check_request_budget, resolve_context_budget
from ..conversation.config import HookPolicy, PermissionCache
from ..conversation.message_content import append_text_block, consolidate_messages

from ..modelmeta.model_capabilities import (
    ABSOLUTE_FALLBACK_CEILING,
    get_caps_max_output_tokens,
    normalize_reasoning_effort,
    resolve_model_capabilities,
)
from ..modelmeta.model_refresh_service import (
    STATUS_AUTH_FAILED,
    STATUS_OK,
    STATUS_UNREACHABLE,
)
from ..modelmeta.provider_profile import get_provider_profile, resolve_extra_headers
from ..modelmeta.selection import ContextWindow
from ...dependencies import tool_call_parser, tool_result_persister
from ...dependencies import perf_jsonl
from ...dependencies import base_tokens
from .cache_tracker import AggregatedCacheStats, CacheHitRateTracker
from .chat_worker_state import ChatWorkerState
from .worker_event_bus import WorkerEvent, WorkerEventBus

# ========== 模块级共享线程池 ==========
# 复用而非每次并行工具执行都新建 ThreadPoolExecutor，消除重复创建/销毁开销
# max_workers=8：与原始单次池上限一致，lazy 创建线程（未使用的线程不实际分配）
# thread_name_prefix 便于调试/性能分析时识别池来源
_SHARED_TOOL_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=min(8, os.cpu_count() or 4),
    thread_name_prefix="tool_parallel",
)

# 预编译正则表达式
_VALID_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_CONTEXT_OVERFLOW_RE = re.compile(
    r"(?P<actual>[\d,]+)\s*tokens?\s*(?:>|exceed(?:s|ed)?|over)\s*(?P<limit>[\d,]+)",
    re.IGNORECASE,
)


_CONTEXT_LIMIT_RE = re.compile(
    r"(?:maximum context (?:length|window|size)|max_model_len|context window)"
    r"(?:\s+is|\s+of)?[\s:=]*(?P<limit>\d[\d,]*)\b",
    re.IGNORECASE,
)


def _provider_limit(error: str) -> int:
    match = _CONTEXT_OVERFLOW_RE.search(error) or _CONTEXT_LIMIT_RE.search(error)
    return int(match["limit"].replace(",", "")) if match else 0


def _is_context_overflow_error(error_text: str) -> bool:
    text = str(error_text or "").lower()
    return any(
        marker in text
        for marker in (
            "prompt is too long",
            "prompt exceeds max length",
            "context length",
            "context window",
            "maximum context",
            "context size",
            "too many tokens",
            "exceeds the max_model_len",
            "input is too long",
        )
    ) or _CONTEXT_OVERFLOW_RE.search(text) is not None


def _is_payload_too_large_error(error_text: str) -> bool:
    """413 / 请求体过大判定（含未带状态码文本的 413 文案）。"""
    text = str(error_text or "").lower()
    return any(
        marker in text
        for marker in (
            "error code: 413",
            "request bodies must be at most",
            "request entity too large",
            "payload too large",
            "413 - request",
            "status code 413",
            "http 413",
        )
    )


def _proxy_failure_label(error: Exception) -> str:
    """仅展示代理 CONNECT 返回的状态码，避免将原始代理地址或凭据带到界面。"""
    match = re.match(r"^([45]\d{2})\b", str(error))
    return f"代理连接失败（{match[1]}）" if match else "代理连接失败"


def _accepts_per_request_client(fn) -> bool:
    """transport.create_stream 是否接受 client / cap_max_tokens 逐请求入参。

    用签名探测而非 hasattr：兼容期实现可能同时保留 set_client_factory 方法，
    hasattr 无法区分「支持新入参」与「只支持旧注入」。探测失败（C 扩展/签名不可读）
    时按不支持处理，走浅拷贝兼容路径（保守：宁可多拷贝一次，不可漏隔离）。
    """
    import inspect

    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return True
    return "client" in params


# 413 兜底重试时的图片总量目标（比发送侧默认预算更保守）
_RETRY_IMAGE_TOTAL_BUDGET_BYTES = 16 * 1024 * 1024


def _shrink_payload_images(messages: List[Dict[str, Any]], max_total_bytes: int) -> int:
    """413 兜底：从旧到新把内嵌 data:image 块替换为省略占位，直到总量不超预算。

    最新一张图始终保留（可能是当前轮刚发的）；返回被省略的图片数（0=无可收缩）。
    """
    from ...dependencies import session_files

    entries = []
    for mi, msg in enumerate(messages or []):
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for bi, block in enumerate(content):
            if not isinstance(block, dict) or block.get("type") != "image_url":
                continue
            img = block.get("image_url")
            url = img.get("url") if isinstance(img, dict) else None
            if isinstance(url, str) and url.startswith("data:image"):
                entries.append((mi, bi, url))
    if len(entries) <= 1:
        return 0
    total = sum(len(url) for _, _, url in entries)
    dropped = 0
    for mi, bi, url in entries[:-1]:
        if total <= max_total_bytes:
            break
        messages[mi]["content"][bi] = {"type": "text", "text": session_files.omitted_image_placeholder("")}
        total -= len(url)
        dropped += 1
    return dropped


def _copy_messages_with_content(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """浅拷贝消息骨架（msg dict + content list + 块 dict），供 413 重试局部改写。"""
    out = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        m2 = dict(msg)
        content = msg.get("content")
        if isinstance(content, list):
            m2["content"] = [dict(b) if isinstance(b, dict) else b for b in content]
        out.append(m2)
    return out


def _check_team_member(backend, session_id: str = "") -> bool:
    """有执行会话时只按该会话判断团队身份。"""
    from ...dependencies import tools_team_members

    return tools_team_members.check_team_member(session_id or backend)


def _check_team_leader(backend, session_id: str = "") -> bool:
    """检查当前会话/窗口是否是团队 leader（与 _check_team_member 同口径：默认团队）

    Stop hook 用它跳过「回报告」指令：leader 的职责是收成员报告并汇总，
    再要求它 team_send_message 回报告只会自己发给自己。
    """
    try:
        from ...dependencies import teams

        tm = teams()
        sid = str(session_id or "")
        if sid:
            if not tm.is_team_member(sid):
                return False
            run_id = tm.get_member_run_id(sid)
            return tm.get_leader_window_id(run_id=run_id or None) == sid
        window_id = getattr(backend, "_window_id", None)
        if not window_id:
            return False
        return bool(tm.is_team_member(window_id)) and tm.get_leader_window_id() == window_id
    except Exception:
        return False


def compress_data_uri(data_uri: str, max_bytes: int = 5 * 1024 * 1024) -> str:
    """压缩 data URI 图片，确保 base64 数据不超过 max_bytes。

    实现已抽到 ``plugins.session_storage.utils.image_utils``（store 层 revive 需要复用，避免
    store → workers 反向依赖）；此处保留同名转发，既有调用点无需改动。
    """
    from ...dependencies import image_utils

    return image_utils.compress_data_uri(data_uri, max_bytes)


class _VisionBatch:
    """按压缩后的编码长度保留最长前缀。第一张始终保留，超限后只计省略数。"""

    _IMAGE_LIMIT = 5 * 1024 * 1024
    _TOTAL_LIMIT = 8 * 1024 * 1024

    def __init__(self) -> None:
        self.uris: list[str] = []
        self.omitted = 0
        self.compressed = 0
        self._size = 0

    def _accept(self, size: int) -> bool:
        if self.omitted or (self.uris and self._size + size > self._TOTAL_LIMIT):
            self.omitted += 1
            return False
        self._size += size
        return True

    def _add_compressed(self, uri: str) -> None:
        self.compressed += 1
        if self._accept(len(uri) - uri.index(",") - 1):
            self.uris.append(uri)

    def add_encoded(self, mime: str, data: str) -> None:
        if self.omitted:
            self.omitted += 1
            return
        if type(data) is str and "," not in mime:
            if len(data) > self._IMAGE_LIMIT:
                from ...dependencies import image_utils

                compressed = image_utils.compress_image_payload(mime, data)
                if compressed is not None:
                    self._add_compressed(compressed)
                    return
            if self._accept(len(data)):
                self.uris.append(f"data:{mime};base64,{data}")
            return

        uri = f"data:{mime};base64,{data}"
        size = len(uri) - uri.index(",") - 1
        if size > self._IMAGE_LIMIT:
            compressed = compress_data_uri(uri)
            if compressed != uri:
                self._add_compressed(compressed)
                return
        if self._accept(size):
            self.uris.append(uri)

    def add_file(self, path: str, mime: str) -> None:
        import base64

        # 仍核对可读性，读失败的路径不计入省略数。一次只持有一张原图。
        with open(path, "rb") as stream:
            if self.omitted:
                while stream.read(128 * 1024):
                    pass
                self.omitted += 1
                return
            raw = stream.read()
        size = ((len(raw) + 2) // 3) * 4
        if size > self._IMAGE_LIMIT:
            from ...dependencies import image_utils

            compressed = image_utils.compress_image_bytes(raw)
            if compressed is not None:
                self._add_compressed(compressed)
                return
        if self._accept(size):
            self.uris.append(f"data:{mime};base64," + base64.b64encode(raw).decode("ascii"))


def _build_deny_message(reason: str) -> str:
    """构造工具被拒绝时的结果文案（模型侧可见）

    reason 为空 → 与改造前逐字一致；非空 → 追加用户反馈，让模型知道该怎么改。
    抽成模块级函数以便测试直测真实实现（`_check_permission` 内含串行锁 + 0.1s
    轮询等待，无法在单测中同步调用）。
    """
    msg = "Error: Permission denied by user"
    if reason:
        msg += f". User feedback: {reason}"
    return msg


def _normalize_json_whitespace(s: str) -> str:
    """标准化 tool_call arguments 的装饰性空白（模块级私有辅助）。

    注意：这里必须用标准库 json（stdjson），不能用模块级 orjson ——
    orjson.dumps 无 ensure_ascii/separators 参数，且行为与 stdjson 不同。
    """
    try:
        obj = stdjson.loads(s)
        return stdjson.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:
        # 退化：去掉所有空白（包括换行/制表）
        return re.sub(r"\s+", "", s)


@lru_cache(maxsize=256)
def _cached_tool_part(name: str, args: str, single: bool) -> str:
    # 单调用只缓存最终签名，多调用仍需按完整字符串排序。
    part = f"{name}|{_normalize_json_whitespace(args)}"
    return hashlib.sha256(part.encode("utf-8")).hexdigest() if single else part


def _build_token_usage(last_usage: Dict[str, Any], cache_stats=None) -> Dict[str, Any]:
    """API usage + 本轮缓存统计 → 落库 token_usage（Phase 7 注入形态）。

    cache 四键必须与 input 同批落库：OpenAI 的 input 已含 cached，Anthropic 的
    input 与缓存三段并列，缺 input_includes_cache 就分不清该按哪种语义算未命中，
    命中率会算错。抽成模块级便于单测双语义。
    """
    usage = {
        "input": last_usage.get("prompt_tokens", 0),
        "output": last_usage.get("completion_tokens", 0),
        "total": last_usage.get("total_tokens", 0),
    }
    if cache_stats is not None:
        usage["cache_read"] = cache_stats.cache_read_tokens
        usage["cache_reported"] = getattr(cache_stats, "cache_reported", True)
        if isinstance(prefix := getattr(cache_stats, "prefix", None), dict):
            usage["cache_prefix"] = prefix
        usage["cache_write_5m"] = cache_stats.cache_creation_5m_tokens
        usage["cache_write_1h"] = cache_stats.cache_creation_1h_tokens
        usage["input_includes_cache"] = cache_stats.input_includes_cache
        if cache_stats.input_includes_cache and (usage["cache_write_5m"] or usage["cache_write_1h"]):
            usage["input_includes_cache_write"] = True
    return usage


def _take_session_hooks(q: queue.Queue, session_id: str, *, cancelling: bool = False) -> list:
    """在队列锁内只取走本会话的条目。其他 worker 随时都能读到自己的完整队列。"""
    taken, kept = [], []
    with q.mutex:
        for item in q.queue:
            target = item.get("_delivery_session_id") if isinstance(item, dict) else None
            if target and target != session_id:
                kept.append(item)
            elif cancelling and not (
                isinstance(item, dict) and (item.get("_interject") is True or item.get("_hook_event") == "TeamMail")
            ):
                # 与取消时回收插话在同一把锁下标记，期间不会误取其他会话的信。
                if target and item.get("_subagent_mail"):
                    item["_defer_until_send"] = True
                kept.append(item)
            else:
                taken.append(item)
        if taken:
            q.queue.clear()
            q.queue.extend(kept)
            q.not_full.notify_all()
    # 保留 unfinished_tasks，消费者提交后统一确认，失败则将原件放回。
    return taken


class OpenAIChatWorker(dispatch.Worker):
    content_received = dispatch.Event()
    reasoning_content_received = dispatch.Event()  # DeepSeek thinking mode
    output_phase_finished = dispatch.Event()  # 本次模型调用输出已定型
    thinking_started = dispatch.Event()  # 新一轮思考开始（多轮工具迭代时每轮触发）
    error_occurred = dispatch.Event()
    finished_with_content = dispatch.Event()
    finished_with_messages = dispatch.Event()
    queued_user_injected = dispatch.Event()  # 本轮消费到 N 条用户插话（繁忙时插话发送）
    compaction_status_changed = dispatch.Event()
    context_checkpoint = dispatch.Event()
    context_activity = dispatch.Event()
    tool_call_started = dispatch.Event()
    tool_args_updated = dispatch.Event()  # 工具参数流式更新 (tool_call_id, tool_name, partial_args)
    tool_result_received = dispatch.Event()
    question_asked = dispatch.Event()  # id, questions, extra
    permission_approval_requested = dispatch.Event()
    retry_status = dispatch.Event()  # error_type, attempt, max_retries, wait_time
    retry_resolved = dispatch.Event()  # 重试成功，恢复正常状态
    context_updated = dispatch.Event()  # token_count, limit, from_api，每轮 API 调用后实时更新
    _DEFERRED_PREVIEW_TOOLS = {"question", "subagent", "subagent_para", "todowrite", "todoread"}

    # ========== Worker 硬性寿命守卫（防 Stop hook / hook 队列注入无限续命）==========
    # Stop hook CONTINUE 与退出前 hook 队列注入反复 continue 会让 run() 永不返回：
    # 超限时先发消息快照，再走错误终态，确保收尾且不把未完成任务当作成功。
    # 总寿命默认**关闭**（0）：墙钟不该截断正常对话，多小时的重构/编码任务是
    # 正当场景（原 3600s 默认值实测把用户的连续对话切断）。防挂死改由
    # MAX_CONTINUATIONS 独立承担——它只拦「hook 反复续命」这条异常路径，正常
    # 对话天然到不了 8 次。需要硬上限时用 DRIFOX_WORKER_MAX_LIFETIME_S=<秒> 打开。
    # 两个参数统一三条语义：0=显式关闭；正数=生效；负数 / 非数字 / nan / inf =
    # 非法，回退默认并告警。（此处的 0 只涉及寿命/续轮，与权限审批路径的 0 语义无关）
    DEFAULT_WORKER_LIFETIME_S = 0.0
    MAX_WORKER_LIFETIME_S = _env_float("DRIFOX_WORKER_MAX_LIFETIME_S", DEFAULT_WORKER_LIFETIME_S)
    MAX_CONTINUATIONS = _env_int("DRIFOX_WORKER_MAX_CONTINUATIONS", 8)

    # ========== 客户端主动循环检测（防止触发 Qwen 服务端 Repetitive tool calls 拒绝）==========
    # Qwen/DashScope 服务端会拒绝"连续多轮相同 (name, args) 的工具调用"，返回 400。
    # 同样的消息序列重试仍会被拒，必须客户端主动中断。
    # 阈值设为 3：与 AutoLoopWorker 的"连续失败 3 次"语义对齐；给模型 1-2 轮自我修正机会。
    _TOOL_LOOP_THRESHOLD = 3
    _model_adapter = None  # 懒解析缓存（首查时 resolve）
    _loop_policy_obj = None  # 懒解析缓存（激活策略）
    # 引擎级循环策略 id（ConversationConfig.loop_policy_id 透传）。
    # 类级默认值 None = 未声明 → 回落全局激活策略；声明为类属性（而非仅在
    # __init__ 赋值）让延迟初始化的任务也能读取默认策略。
    _loop_policy_id = None
    # 流式响应跨线程安全状态（同样必须是类级默认值，理由同上：__new__ 构造的
    # 测试桩不走 __init__，访问缺失的实例属性会抛 RuntimeError）。
    # _stream_lock 是类级共享 RLock：正常实例会在 __init__ 里换成自己的锁，
    # 桩对象直接共用这一把；只在取消/赋值瞬间持有，争用可忽略。
    _stream_lock = threading.RLock()
    _stream_in_read = False
    _stream_abort_pending = False
    _current_response = None

    # ========== 流式空闲看门狗（P1）==========
    # 背景：读超时固定 600s（见 _get_http_client 的 httpx.Timeout），服务端保持
    # TCP 连接但不发 chunk 时 worker 会静默卡到 600s，期间 UI 只有转圈、停止按钮
    # 也因无法 shutdown socket 而失效（P0 已修）。
    # 阈值依据（2026-12-07 实测 25551 条历史 ttft_ms 分布）：
    #   ≤15s 94.4% / 15-30s 3.9% / 30-60s 1.2% / 60-120s 0.36% /
    #   120-300s 0.04% / ≥300s 0.05%（后者几乎全是 600s 读超时的重试残留）
    # 首字前 180s：比正常长思考的 60s 档留 3 倍余量；输出开始后 90s：
    # 已经吐过字的流静默 90s 基本必是连接死亡，不必再等 600s。
    _STREAM_IDLE_TIMEOUT_FIRST = _env_float("DRIFOX_STREAM_IDLE_TIMEOUT_FIRST", 180.0)
    _STREAM_IDLE_TIMEOUT_STREAMING = _env_float("DRIFOX_STREAM_IDLE_TIMEOUT_STREAMING", 90.0)
    _STREAM_IDLE_POLL_S = 1.0  # 看门狗轮询步长，同时是「活动点」最小粒度
    # 类级默认值（同 _stream_lock 理由：__new__ 构造的测试桩不跑 __init__）
    _stream_last_chunk_ts = 0.0
    _stream_saw_output = False
    _stream_idle_aborted = False
    _stream_watchdog_stop = None
    _stream_watchdog_thread = None

    def __init__(
        self,
        messages: List[Dict],
        session_messages: List[Dict],
        llm_config: Dict,
        tools: List[Dict] = None,
        stream: bool = True,
        tool_executor=None,
        tool_start_callback=None,
        get_stage_prompt=None,
        stage_changed_callback=None,
        permission_check_callback=None,
        permission_cache: PermissionCache = None,
        initial_compaction_cache: Dict = None,
        session_id: str = "",
        hook_policy=None,
        hook_policy_id: Optional[str] = None,
        loop_policy_id: Optional[str] = None,
        *,
        agent_runtime=None,
    ):
        super().__init__()
        self.messages = messages
        self.session_messages = consolidate_messages(session_messages or [])
        self.llm_config = llm_config
        self.tools = tools or []
        self.stream = stream
        self.tool_executor = tool_executor
        self._permission_serializer = threading.Lock()
        self.tool_start_callback = tool_start_callback
        self.get_stage_prompt = get_stage_prompt
        self.stage_changed_callback = stage_changed_callback
        self.permission_check_callback = permission_check_callback
        self.session_id = session_id
        # Hook 参与级别（None = 未声明，按 ALL 兼容旧调用方）
        self._hook_policy = hook_policy if isinstance(hook_policy, HookPolicy) else HookPolicy.ALL
        # 可选：HookPolicy 插件 id（plugins/system-hook-policies/hook_policies/ 注册）。
        # 优先级高于 _hook_policy 枚举：设置后从 HookPolicyRegistry 取对应策略对象，
        # 未设置时按枚举回落（ALL→"all" / TOOL_EVENTS_ONLY→"tool_only" / NONE→"none"）。
        self._hook_policy_id = hook_policy_id
        self._hook_policy_obj = None  # 懒解析缓存（首查时从 registry 取策略对象）
        # 可选：LoopPolicy 插件 id（引擎级声明，优先级高于全局激活策略）
        self._loop_policy_id = loop_policy_id
        # 旧进程尚未导入新契约，定义热更新时不能依赖模块级新绑定。
        from ...contracts.agent_runtime import AgentRuntime, AgentTurn

        self.agent_runtime: AgentRuntime | None = agent_runtime
        self._agent_turn: AgentTurn | None = None
        if self.session_id:
            logger.debug(f"[ChatWorker] session_id={self.session_id[:12]}...")
        else:
            logger.debug("[ChatWorker] session_id=EMPTY")

        # ========== 使用 ChatWorkerState 统一管理所有可变状态 ==========
        self._state = ChatWorkerState.from_constructor_args(
            messages=messages,
            session_messages=session_messages or [],
            llm_config=llm_config,
            tools=tools,
            permission_cache=permission_cache or PermissionCache(),
            event_bus=WorkerEventBus(),
            tool_executor=tool_executor,
            initial_compaction_cache=initial_compaction_cache,
        )
        self._sync_state_from_state()  # 同步到旧属性名（向后兼容）
        # 拒绝理由（结构化审批回传）：deny_permission 写入、_check_permission 读取后随结果下发。
        # 属于单次审批的瞬时值，不进 ChatWorkerState（无需跨 sync 边界持久化）。
        self._permission_deny_reason = ""
        # 待审批调用的 AI 审核上下文（_build_approval_context 写入，宿主经
        # get_current_worker() 读取）。默认 None = 无上下文，prompt 退回原形态。
        self._approval_context: Optional[Dict[str, Any]] = None
        # [T28 L4] _response_chunks 字符总数增量计数器：原 sum(len(c) for c in ...)
        # 在 MEM_DIAG 快照（每 100 chunk）与流式调试日志里各跑一次，长响应下
        # O(chunks) × 高频 = 可观开销。所有写路径（append/clear/恢复/重置）同步维护。
        self._chunks_total_len = 0
        # 每轮 API 调用的有效输入上下文计数；API 不返回 usage 时供消息卡片回退显示。
        self._last_context_token_count = 0
        # ============================================================

        # ========== 性能优化：HTTP 客户端和参数缓存 ==========
        # 连接池归实例独占：ChatWorkerState.http.client 没有写入方，若在此从
        # state 读回（_sync_state_from_state），每次 _clear_pending_response_state
        # 都会把它清成 None → 每轮工具迭代重建连接池、旧 client 不 close 只等 gc。
        self._http_client: Optional[Any] = None
        # 构造该 client 时用的凭据与端点：401 自愈会改 llm_config["API_KEY"]，
        # 而 bearer 认证的 Authorization 头在 client 构造时就固化了（
        # _build_auth_headers 只覆盖 bce）；base_url 同理在构造时固化。
        # 缓存键必须覆盖两者，否则换 key/换端点会继续打旧配置。
        self._http_client_key: Optional[str] = None
        self._http_client_base_url: Optional[str] = None
        self._http_client_native = False
        self._http_client_proxy: int | None = None
        self._cached_api_config: Optional[Dict[str, Any]] = None  # 缓存的 API 配置
        self._max_param_retry_count = 10  # 最多重试10次（每收到一个 chunk 重试一次）
        self._cache_tracker = CacheHitRateTracker()  # 缓存命中率追踪器
        # ========== 工具结果持久化 (懒加载, 按 session_id 隔离) ==========
        self._result_persister: Optional["tool_result_persister.ToolResultPersister"] = None
        self._last_persist_stats: Optional[Dict[str, Any]] = None
        # 同步设置模型名称，用于模型感知的成本计算
        model_name = str(self.llm_config.get("模型名称", "") or "")
        self._cached_model_name = model_name  # 缓存，避免 _build_response_message_sequence 重复 get
        # 模型元数据三元组（卡片模型标签点击回溯 / 切会话恢复模型用）：
        # 旧实现只落 model_name，同名模型多供应商时无法唯一确定服务商配置
        self._cached_config_id = str(self.llm_config.get("config_id", "") or "")
        self._cached_provider_name = str(
            self.llm_config.get("display_name") or self.llm_config.get("provider_name") or ""
        )
        if model_name:
            self._cache_tracker.set_model(model_name)
        # 服务商插件缓存 usage 钩子：ProviderDef.usage_semantics / usage_normalizer
        # （非注册表服务商/无钩子 → 空钩子，tracker 走内置自动解析）
        provider_name = str(self.llm_config.get("provider_name", "") or "")
        if provider_name:
            try:
                from ...registries.provider_registry import get_registry

                pdef = get_registry().get(provider_name)
                if pdef and (pdef.usage_semantics or pdef.usage_normalizer):
                    self._cache_tracker.set_provider_hooks(pdef.usage_semantics, pdef.usage_normalizer)
            except Exception as e:
                logger.debug(f"[CacheTracker] 注入服务商 usage 钩子失败（回退内置解析）: {e}")

        # ========== 性能优化：API 消息缓存 ==========
        # 直接回调模式（API 层使用，已迁移到事件总线）
        # 保留以兼容旧的直接回调接口
        self._legacy_direct_callbacks: Dict[str, Callable] = {}

        # ========== HTTP 流式响应引用（供 cancel() 关闭连接）==========
        self._current_response: Any = None
        # 🛡️ 流式响应跨线程安全三件套（修复取消时的 Windows access violation）：
        # _stream_lock          —— 保护 _current_response 的读/写/关闭
        # _stream_in_read       —— worker 线程是否正阻塞在底层 socket 读（C 层）
        # _stream_abort_pending —— 取消发生在读期间，关闭动作需由 worker 线程补做
        self._stream_lock = threading.RLock()
        self._stream_in_read = False
        self._stream_abort_pending = False
        # 流式空闲看门狗（P1）：最后收包时间 / 是否已收到首个内容事件 / 已放弃标记
        self._stream_last_chunk_ts = 0.0
        self._stream_saw_output = False
        self._stream_idle_aborted = False

        # ========== 内存诊断 ==========
        self._mem_diag_logged = False  # 防止重复日志刷屏
        self._mem_diag_iter_count = 0  # 诊断计数器（工具迭代轮次）
        self._mem_last_rss = 0.0  # 上一步 RSS 基线（MB）
        self._mem_total_chunks_logged = 0  # 累计记录的流式 chunk 数
        # 环境变量控制：DRIFOX_MEM_DIAG=1 启用内存诊断（默认关闭）
        # env_flag 自带打包版门卫：sys.frozen/_MEIPASS 为真时恒 False，不随发布版流出。
        self._mem_diag_enabled = perf_jsonl.env_flag("DRIFOX_MEM_DIAG")
        # tracemalloc 深度追踪（DRIFOX_MEM_TRACE=1 时启用，用于定位单步大分配）
        self._mem_trace_enabled = perf_jsonl.env_flag("DRIFOX_MEM_TRACE")
        self._mem_trace_snapshot = None

        # ========== Stop hook 强制续命（Claude Code 兼容）==========
        # 状态机：
        #   False = 正常 turn 结束，Stop hook 可 block 强制续命
        #   True  = 上一轮被 Stop hook 强制续命过，当前 turn 结束时的
        #           Stop 触发后应立即放行（不再 block），避免无限循环
        # 详见 docs/stop_hook_block.md 设计说明
        self._stop_hook_active: bool = False
        # Stop hook 续命时保存上轮的完整响应文本，避免续命后第二轮覆盖丢失
        self._prev_stophook_response: Optional[str] = None

    def _get_persister(self) -> Optional["tool_result_persister.ToolResultPersister"]:
        """
        懒加载工具结果持久化器 (按 session_id 隔离)

        Returns:
            ToolResultPersister 实例, 或 None (初始化失败时)
        """
        if self._result_persister is None:
            try:
                # 优先用 worker 当前 session_id, 兜底用 "default"
                session_id = (
                    getattr(self, "_current_session_id", None) or getattr(self, "session_id", None) or "default"
                )
                self._result_persister = tool_result_persister.ToolResultPersister(session_id=str(session_id))
            except Exception as e:
                logger.exception(f"[Persist] 初始化失败: {e}")
                return None
        return self._result_persister

    def _mem_take_trace(self):
        """在 before_api_call / after_api_call 之间采集 tracemalloc 快照"""
        if not self._mem_trace_enabled:
            return
        try:
            import tracemalloc

            if not tracemalloc.is_tracing():
                tracemalloc.start(25)
            gc.collect()
            snap = tracemalloc.take_snapshot()
            if self._mem_trace_snapshot is not None:
                # 对比上一次，输出热点
                diff = snap.compare_to(self._mem_trace_snapshot, "lineno")
                large = [d for d in diff if d.size_diff > 10 * 1024 * 1024]
                if large:
                    large.sort(key=lambda d: d.size_diff, reverse=True)
                    log_path = _get_log_dir_path("mem_trace.log")
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write(f"\n{'=' * 70}\n[MEM-TRACE] 分配 >10MB 的热点:\n{'=' * 70}\n")
                        f.write(f"{'增量MB':>8} {'总计MB':>8} {'计数':>5}  位置\n")
                        f.write(f"{'-' * 70}\n")
                        for stat in large[:15]:
                            frame = stat.traceback[0]
                            loc = (
                                frame.filename.split("site-packages")[-1]
                                if "site-packages" in frame.filename
                                else frame.filename.split("python3")[-1]
                                if "python3" in frame.filename
                                else frame.filename
                            )
                            f.write(
                                f"{stat.size_diff / 1024 / 1024:>7.1f}M {stat.size / 1024 / 1024:>7.1f}M {stat.count_diff:>4}  {loc}:{frame.lineno}\n"
                            )
                            for i, fr in enumerate(stat.traceback[:4]):
                                f.write(
                                    f"   {'├─' if i < 3 else '└─'} {fr.filename.split(os.sep)[-1]}:{fr.lineno} {fr.name}\n"
                                )
                    logger.warning(f"[MEM-TRACE] 发现 {len(large)} 个大分配热点 → {log_path}")
            self._mem_trace_snapshot = snap
        except Exception as e:
            logger.debug(f"[MEM-TRACE] skip: {e}")

    def _mem_snapshot(self, step_name: str, **extra):
        """
        在关键步骤捕获实时内存快照并记录日志。

        在 `run()` 每个关键过渡点调用，定位内存异常增长发生在哪个阶段。

        Args:
            step_name: 步骤标识（如 start, before_api_call, after_streaming,
                      before_tool_exec, after_tool_exec, end_iter）
            **extra: 步骤特定的附加度量（如 msg_count=N, tool_count=N）

        日志格式（info级别，可用 ` | findstr "[MEM]"` 过滤）：
            [MEM] step=before_api_call iter=3 rss=245.6MB (Δ+2.3MB) \
                  chunks=150 msg=5 api_cache=10 tool_calls=2

        异常检测（warning级别）：
            - 单步 RSS 增长 > 50MB
            - _response_chunks 数量 > 10000 且未被清理
            - 总数据结构估算大小 > 500MB
        """
        if not self._mem_diag_enabled:
            return

        if _HAS_PSUTIL:
            try:
                rss_mb = _psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
            except Exception:
                rss_mb = 0.0
        else:
            rss_mb = 0.0

        # 计算 RSS 增量（与上次快照相比）
        if self._mem_last_rss > 0 and rss_mb > 0:
            delta = rss_mb - self._mem_last_rss
            delta_str = f"{delta:+.1f}" if abs(delta) >= 0.1 else "~0"
        else:
            delta_str = "init"

        # _response_chunks 的字符串总长度（[T28 L4] 增量计数器替代每拍 sum）
        chunks_total_len = self._chunks_total_len

        # 基础度量
        parts = [
            f"step={step_name}",
            f"iter={self._mem_diag_iter_count}",
            f"rss={rss_mb:.1f}MB",
            f"Δ={delta_str}MB",
            f"chunks#{len(self._response_chunks)}",
            f"chunks~{chunks_total_len // 1024}KB" if chunks_total_len > 1024 else f"chunks~{chunks_total_len}B",
            f"blocks#{len(self._response_content_blocks)}",
            f"calls@{len(self._current_tool_calls)}",
            f"buf@{len(self._tool_calls_buffer)}",
        ]

        if extra:
            for k, v in extra.items():
                if isinstance(v, float):
                    parts.append(f"{k}={v:.1f}")
                else:
                    parts.append(f"{k}={v}")

        logger.info(f"[MEM] {' '.join(parts)}")

        # === 异常检测 ===
        issues = []
        if rss_mb > 0 and self._mem_last_rss > 0:
            if rss_mb - self._mem_last_rss > 50:
                issues.append(f"单步RSS增长>{rss_mb - self._mem_last_rss:.0f}MB")
        if len(self._response_chunks) > 10000:
            issues.append(f"_response_chunks={len(self._response_chunks)}>10000")
        if chunks_total_len > 50 * 1024 * 1024:  # 50MB
            issues.append(f"_response_chunks累计文本>{chunks_total_len // 1024 // 1024}MB")

        if issues:
            logger.warning(f"[MEM-LEAK] step={step_name}: {'; '.join(issues)}")

        # 异常大分配时触发 tracemalloc 深度追踪（MEM_TRACE=1）
        if issues and step_name in ("after_api_call", "after_tool_exec"):
            self._mem_take_trace()
        elif step_name == "before_api_call":
            # 在每个 API 调用前采集基准快照
            self._mem_take_trace()

        self._mem_last_rss = rss_mb
        self._mem_diag_logged = True

    def _sync_state_from_state(self):
        """
        将 self._state 的值同步到旧的实例属性名（向后兼容）。
        确保写 self._is_cancelled = True 之类的旧代码仍然能读/写到正确值。
        """
        s = self._state
        self.full_response = s.response.full_response
        self._response_chunks = s.response.response_chunks
        self._is_cancelled = s.is_cancelled
        self._question_pending = s.permission.pending_question
        self._pending_answer = s.permission.pending_answer
        self._answer_event = s.permission.answer_event
        self._permission_pending = s.permission.pending_permission
        self._permission_approved = s.permission.permission_approved
        self._permission_event = s.permission.permission_event  # P5：授权等待 Event 化
        self._permission_cache = s.permission_cache
        self._previewed_tool_call_ids = s.tool_call.previewed_ids
        self._current_tool_calls = s.tool_call.current_calls
        self._tool_calls_buffer = s.tool_call.calls_buffer
        self._tool_calls_index_to_id = s.tool_call.index_to_id
        self._reasoning_content = s.response.reasoning_content
        self._reasoning_chunks = s.response.reasoning_chunks
        self._response_content_blocks = s.response.content_blocks
        self._tool_execution_cancelled = s.tool_call.execution_cancelled
        self._waiting_tool_params = s.tool_call.waiting_params
        self._last_progress_len = s.response.last_progress_len
        self._last_progress_ts = s.response.last_progress_ts
        self._last_line_est = s.response.last_line_est
        self._last_est_len = s.response.last_est_len
        # _last_compaction_state 在下方与 _accumulated_tokens 一并处理（单向同步）
        # ⚠️ 会话消息单向同步（初始化读 state，之后以实例为准）。
        # state.session.current_messages 只在构造期写入一次（run 起点快照），
        # 运行中不会随工具迭代推进；若此处反向覆盖，每轮 API 调用前的
        # _clear_pending_response_state() 会把 _current_session_messages
        # 回退到起点列表 → 强制停止时 get_interrupted_messages() 取到残缺
        # 快照（当前轮全部 assistant/tool 消息丢失），finalize 再覆盖 session，
        # 继续发送的新 worker 即以残缺历史为基线（2026-10-30 实测：
        # 插话→强停→撤回→续发 后整轮工具调用与大模型调用全部消失）。
        if self.__dict__.get("_current_session_messages", None) is None:
            self._current_session_messages = s.session.current_messages
        else:
            s.session.current_messages = self._current_session_messages
        self._last_usage = s.session.last_usage
        # ⚠️ 同类单向同步：这两项由 sink / 状态机在实例侧推进，state 无写入方。
        # 若每次 sync 都从 state 回读，_clear_pending_response_state（每轮 API 调用前）
        # 会把 _accumulated_tokens 归零（token 累计统计失效）、把 _last_compaction_state
        # 退回初始值（压缩状态去重失效，每轮重复 emit）。
        if self.__dict__.get("_accumulated_tokens", None) is None:
            self._accumulated_tokens = s.session.accumulated_tokens
        else:
            s.session.accumulated_tokens = self._accumulated_tokens
        if self.__dict__.get("_last_compaction_state", None) is None:
            self._last_compaction_state = s.compaction.last_state
        else:
            s.compaction.last_state = self._last_compaction_state
        self._compaction_cache = s.compaction.cache
        self._api_messages_cache = s.api_cache.cache
        self._api_messages_built = s.api_cache.built
        # P4：从 state 恢复的 cache 来源不可控 → 标志置未知，materialize 首次快筛收敛
        self._api_cache_has_vision_refs = None if self._api_messages_cache else False
        self._event_bus = s.event_bus
        # 工具执行分阶段计时（tool_call_id → 单调时钟打点）。
        # 权限弹窗等待原本完全不可见（用户点确认要几秒），这里把它单独拆出来，
        # 落进 tool 消息的 trace_phases 字段供轨迹面板展示。
        self._tool_phase_marks: Dict[str, Dict[str, float]] = {}
        # 单次 LLM 调用耗时（毫秒）。⚠️ 不要用 stream_started/stream_finished 测：
        # 那一对回调是**整个 worker 线程**级别的（executor.py:134 在 worker.start()
        # 之后只发一次），一轮含多次工具迭代时只能测到「整轮总时长」。
        self._last_llm_elapsed_ms = 0.0
        # 首 token 延迟（毫秒）：请求发出 → 首个有实际内容的 chunk（思考/正文/工具调用）。
        # 起点 _llm_req_t0 在 _make_api_call 每次重试前重置，随消息落盘（ttft_ms）供轨迹统计。
        self._last_ttft_ms = 0.0
        self._llm_req_t0 = 0.0

    def _mark_tool_start(self, tool_call_id: str) -> None:
        """工具进入执行流程（emit tool_call_started 时打点）。"""
        if not tool_call_id:
            return
        if len(self._tool_phase_marks) > 500:  # 长会话防膨胀
            self._tool_phase_marks.clear()
        self._tool_phase_marks[tool_call_id] = {"t0": time.monotonic()}

    def _mark_tool_phase(self, tool_call_id: str, phase: str) -> None:
        """记录阶段完成时刻：``perm``（权限检查结束）/ ``exec``（工具执行结束）。"""
        marks = self._tool_phase_marks.get(tool_call_id)
        if marks is None:
            return
        marks[phase] = time.monotonic()

    def _take_tool_phases(self, tool_call_id: str) -> Optional[Dict[str, float]]:
        """取出并消费该工具的阶段耗时（毫秒）。

        - ``perm``：进入工具 → 权限检查结束（**含用户点确认的等待**）
        - ``exec``：权限结束 → 工具返回
        - ``total``：进入工具 → 结果构建
        - ``other``：total − perm − exec（参数解析 / 结果序列化等杂项）
        """
        marks = self._tool_phase_marks.pop(tool_call_id, None)
        if not marks:
            return None
        t0 = marks.get("t0")
        if t0 is None:
            return None
        perm_end = marks.get("perm")
        exec_end = marks.get("exec")
        now = time.monotonic()
        phases: Dict[str, float] = {}
        prev = t0
        for key, end in (("perm", perm_end), ("exec", exec_end)):
            if end is None:
                continue
            phases[key] = round(max(0.0, end - prev) * 1000, 1)
            prev = end
        total = round(max(0.0, now - t0) * 1000, 1)
        phases["total"] = total
        spent = sum(v for k, v in phases.items() if k != "total")
        phases["other"] = round(max(0.0, total - spent), 1)
        return phases

    def _serialize_for_api(
        self, messages: List[Dict[str, Any]], supports_vision: bool = True, revoke_after: bool = True
    ):
        """序列化单入口：adapter flags → serializer_id → 序列化器 → SerializeResult。

        Phase 3（2026-11-07）：responses 已迁到 ``openai_responses`` transport，它
        自己从内部消息序列化 input_items；worker 侧序列化只服务 chat 形态
        （api_messages 缓存 / 自愈修正 / transport 的 api_messages 入参），故这里
        强制 chat 形态，忽略 adapter 的 responses 声明。

        [方案 A] 出口即回收（revoke_after=True 默认）：revive 产出的 data:image 块
        在返回前还原为 image_ref 引用块（image_utils.revoke_vision_blocks，幂等）。
        产物从此保持轻量形态常驻，data URI 只在 _materialize_for_send 的发送
        作用域内存在。
        """
        from dataclasses import replace

        from ...contracts.message_serializer import SerializeContext
        from ...registries.serializer_registry import SerializerRegistry

        # [方案 1] image_ref → data:image 读侧恢复（persist 的逆操作）；
        # 缺失文件降级 text 占位块，不抛错
        try:
            from ...dependencies import session_files

            messages = session_files.revive_vision_image_refs(messages)
        except Exception as e:  # noqa: BLE001 — revive 失败不阻断发送
            logger.warning(f"[chat_worker] revive image_refs 失败（按原消息发送）: {e}")

        flags = self._adapter_flags()
        if flags.use_responses_api:
            flags = replace(flags, use_responses_api=False)
        serializer = SerializerRegistry.get_instance().resolve(flags.serializer_id)
        result = serializer.serialize(messages, SerializeContext(supports_vision=supports_vision, flags=flags))
        if revoke_after:
            # [方案 A] 产出即回收：产物与入参双扫（passthrough 直通时二者同引用，
            # 幂等重复扫零害；拷贝型序列化器两份都可能持有 data URI）
            try:
                from ...dependencies import image_utils

                restored = image_utils.revoke_vision_blocks(result.messages, self.session_id or "")
                if result.messages is not messages:
                    restored += image_utils.revoke_vision_blocks(messages, self.session_id or "")
                if restored:
                    logger.debug(f"[Memory] serialize 出口回收 {restored} 张图片（data URI → image_ref）")
            except Exception as e:  # noqa: BLE001 — 回收失败保留 data URI，不阻断
                logger.warning(f"[chat_worker] vision revoke 失败（保留 data URI，下轮重试）: {e}")
        return result

    # API 消息缓存是否含 vision 引用块：None=未知（惰性快筛），False=无图可直通，
    # True=有图走拷贝路径。必须与 cache 内容严格同步（_set_api_messages_cache /
    # append 增量维护），任何拿不准的情形回退拷贝，绝不把 image_ref 发给 provider。
    _api_cache_has_vision_refs: Optional[bool] = None

    # 本轮注入落点：run() 绑定，finally 清空。responses 通道的唯一请求体来源，
    # 注入出口 _append_injected_messages 统一写（绑定前为 None，注入退化为旧行为）。
    _live_messages: Optional[List[Dict[str, Any]]] = None
    _live_session_messages: Optional[List[Dict[str, Any]]] = None

    @staticmethod
    def _scan_vision_refs(messages: List[Any]) -> bool:
        """块级快筛 cache 是否含 vision 引用块（image_ref 或未回收的 data:image）。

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
        # 同步回 state：_sync_state_from_state 会从 state 回读覆盖实例。漏同步时
        # 错误重试路径（_clear_pending_response_state）会把 cache 回退到 run 起点
        # 快照——视觉注入重建的列表（含新图）、自愈修复后的列表全丢，重试请求
        # 带着旧上下文发出。放在唯一写入口，避免各调用点各补一次又漏。
        state = self.__dict__.get("_state")
        if state is not None:
            state.api_cache.cache = msgs

    def _materialize_for_send(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """[方案 A] 发送前物化：从轻量 cache 构造可发送副本（data URI 只在本作用域存在）。

        cache 常驻 image_ref 形态（出口已回收）；发送需要 data:image 形态，
        因此浅拷贝消息骨架（msg dict + content 列表）后 revive 幂等读回，
        并传跨图总量预算（超限时较早图片降级为文本占位，防 413）。
        副本随请求结束 GC，cache 本体不被污染。

        P4 无图直通：cache 不含 vision 引用块时跳过两层拷贝与 revive 全量扫描
        （纯文字会话此前 100% 为无效功）。标志惰性快筛兜底 + 增量维护，
        miss/未知一律回退本拷贝路径。
        """
        flag = self._api_cache_has_vision_refs
        if flag is None:
            # 未知（state 同步恢复/外部改写）→ 首次快筛后固定，稳态零扫描
            flag = self._scan_vision_refs(messages)
            self._api_cache_has_vision_refs = flag
        if not flag:
            return messages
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

            return session_files.revive_vision_image_refs(out, max_total_bytes=session_files.SEND_IMAGE_TOTAL_BUDGET_BYTES)
        except Exception as e:  # noqa: BLE001 — 物化失败按原副本发送（cache 内是 image_ref 时 provider 会拒，走重试/报错链路）
            logger.warning(f"[chat_worker] materialize revive 失败（按 cache 副本发送）: {e}")
            return out

    def _build_api_messages_cache(self) -> List[Dict[str, Any]]:
        """
        构建 API 消息缓存。
        只在首次调用时处理所有消息，之后增量追加。

        Returns:
            转换后的 API 消息列表
        """
        if self._api_messages_cache is not None:
            return self._api_messages_cache

        # 首次构建：处理所有历史消息
        self._set_api_messages_cache(self._serialize_for_api(self.messages).messages)
        self._api_messages_built = True
        return self._api_messages_cache

    def _append_to_api_cache(self, new_messages: List[Dict[str, Any]]) -> None:
        """
        将新消息追加到 API 缓存。
        只转换新消息并追加，避免重新处理整个列表。

        Args:
            new_messages: 新增的消息列表
        """
        if self._api_messages_cache is None:
            self._set_api_messages_cache(self._serialize_for_api(new_messages).messages)
            return

        # 只转换新消息并追加（serialize_messages 已过滤空 user 消息）
        for api_msg in self._serialize_for_api(new_messages).messages:
            self._api_messages_cache.append(api_msg)
            # P4 增量维护 vision 标志：仅快筛新增消息（追加多为文本，O(新增) 极小）；
            # True/None 不降级（None 由 materialize 惰性快筛收敛）
            if self._api_cache_has_vision_refs is False and self._scan_vision_refs([api_msg]):
                self._api_cache_has_vision_refs = True

    def _append_injected_messages(
        self, msgs: List[Dict[str, Any]], session_messages_target: Optional[List[Dict[str, Any]]] = None
    ) -> None:
        """注入消息的唯一出口：一次写全所有消费方，杜绝调用点各传一半。

        三条消息流互相独立，缺一条的后果各不相同：
        - ``_api_messages_cache``：chat/completions 通道的请求体来源，缺则模型
          看不到（历史实现只补这里，故 responses 通道长期漏注入）。
        - ``_live_messages``：本轮 ``create_stream(messages)`` 的入参，
          openai_responses transport 忽略 api_messages、只从这里重新序列化
          input_items —— gpt-6 系全部走此通道，缺则「消息列表里有、模型没反应」。
        - ``_live_session_messages`` / ``_current_session_messages``：会话列表与
          其镜像，UI 落卡与持久化读这里。

        ``session_messages_target`` 保留调用点已有的额外目标（兼容旧签名），
        按对象身份去重：既有调用点把 API 列表当 session 目标传，不去重会双写。
        """
        if any("_delivery_session_id" in m for m in msgs):
            live_session_messages = self.__dict__.get("_live_session_messages")
            fallback_messages = self.__dict__.get("session_messages") or self.__dict__.get("messages") or []
            existing_messages = live_session_messages if isinstance(live_session_messages, list) else fallback_messages
            session_id = self.__dict__.get("session_id", "")
            existing = {
                m.get("_delivery_id")
                for m in existing_messages
                if m.get("_delivery_id")
            }
            accepted = []
            for msg in msgs:
                if "_delivery_session_id" in msg:
                    delivery_id = msg.get("_delivery_id")
                    if (
                        msg["_delivery_session_id"] != session_id
                        or not delivery_id
                        or delivery_id in existing
                    ):
                        continue
                    existing.add(delivery_id)
                    msg = {k: v for k, v in msg.items() if k != "_delivery_session_id"}
                accepted.append(msg)
            msgs = accepted
            if not msgs:
                return
        # 注入消息可能已经由生产者预写入会话（例如可靠插话）。先识别稳定
        # 身份，在动 API cache 和其它消息列表前决定是否追加，避免回滚不完整。
        targets = []
        for target in (
            self.__dict__.get("_live_messages"),
            self.__dict__.get("_live_session_messages"),
            self.__dict__.get("_current_session_messages"),
            session_messages_target,
        ):
            if isinstance(target, list) and all(id(target) != id(existing) for existing in targets):
                targets.append(target)

        def message_key(message):
            if not isinstance(message, dict):
                return None
            if message.get("_delivery_id"):
                return ("delivery", message["_delivery_id"])
            if message.get("role") == "user" and message.get("_turn_id"):
                return ("turn", message["_turn_id"])
            return None

        live_messages = self.__dict__.get("_live_messages")
        live_keys = {key for key in (message_key(item) for item in live_messages or []) if key is not None}
        accepted = []
        api_msgs = []
        batch_keys = set()
        for msg in msgs:
            key = message_key(msg)
            if key is not None and key in batch_keys:
                continue
            accepted.append(msg)
            if key is None or key not in live_keys:
                api_msgs.append(msg)
            if key is not None:
                batch_keys.add(key)
        msgs = accepted
        if not msgs:
            return
        if api_msgs:
            self._append_to_api_cache(api_msgs)

        seen = set()
        pending_to_clear = []
        for target in targets:
            # The same list is often supplied as both the live request target and
            # session target. Extend each object once.
            if id(target) in seen:
                continue
            seen.add(id(target))
            existing_keys = {message_key(item) for item in target}
            for msg in msgs:
                key = message_key(msg)
                if key is not None and key in existing_keys:
                    # 此消息可能已经在会话/镜像中。保留已有字段和位置，只清
                    # 除临时状态，避免覆盖生产者写入的附件或元数据。
                    for existing_item in target:
                        if message_key(existing_item) == key and existing_item.get("_interject_pending") is True:
                            pending_to_clear.append((existing_item, msg))
                            break
                    continue
                target.append(msg)
                if key is not None:
                    existing_keys.add(key)
        for message, injected in pending_to_clear:
            if "_session_snapshots" in injected:
                message["_session_snapshots"] = injected["_session_snapshots"]
            message.pop("_interject_pending", None)

    def _append_injected_messages_transactional(
        self, msgs: List[Dict[str, Any]], session_messages_target: Optional[List[Dict[str, Any]]] = None
    ) -> None:
        """向请求缓存和会话副本原子追加一批消息，失败时回滚已写入部分。"""
        old_cache = self.__dict__.get("_api_messages_cache")
        old_cache_len = len(old_cache) if isinstance(old_cache, list) else 0
        old_vision_flag = self.__dict__.get("_api_cache_has_vision_refs")
        targets = [
            self.__dict__.get("_live_messages"),
            self.__dict__.get("_live_session_messages"),
            self.__dict__.get("_current_session_messages"),
            session_messages_target,
        ]
        target_lengths = {}
        pending_states = []
        for target in targets:
            if isinstance(target, list):
                target_lengths.setdefault(id(target), (target, len(target)))
                pending_states.extend(
                    (item, item.get("_interject_pending"))
                    for item in target
                    if isinstance(item, dict) and "_interject_pending" in item
                )
        try:
            self._append_injected_messages(msgs, session_messages_target)
        except Exception:
            for target, length in target_lengths.values():
                del target[length:]
            current_cache = self.__dict__.get("_api_messages_cache")
            if current_cache is old_cache and isinstance(current_cache, list):
                del current_cache[old_cache_len:]
            self._api_messages_cache = old_cache
            self._api_cache_has_vision_refs = old_vision_flag
            state = self.__dict__.get("_state")
            if state is not None:
                state.api_cache.cache = old_cache
            for item, pending in pending_states:
                if pending is None:
                    item.pop("_interject_pending", None)
                else:
                    item["_interject_pending"] = pending
            raise

    def _inject_pending_hook_messages(
        self, session_messages_target: List = None, include_team_mail: bool = True
    ) -> None:
        """消费 backend 队列中的 PostToolUse 等 hook 消息并注入到 API 缓存。

        在每次 _make_api_call 前调用，确保 LLM 能感知 hook 输出。
        队列中有 tool_executor 触发的事件（PostToolUse/prompt）与用户插话
        （_interject）；预对话事件正常发送时由 engine.py 直接注入 session.messages
        不经过队列，插话则在消费时由 _trigger_interject_user_hooks 补触发用户消息
        hook 链（UserPromptSubmit/PreUserMessage/PostUserMessage）。
        不做去重——每条 PostToolUse 对应一次独立的工具调用，都应保留。

        同时主动检查 TeamManager 中的待处理团队邮件并注入（include_team_mail=True）。
        QFileSystemWatcher 信号在流式高频回调下可能被事件循环延迟派发，
        此处不依赖信号，每轮 API 调用前直接读取邮箱目录，确保及时注入。

        Args:
            session_messages_target: 若传入则同时追加到此列表，
                确保 worker 结束时随 current_session_messages 一起持久化。
            include_team_mail: 是否注入 TeamManager 待处理邮件。
                ★ 修复 T23：退出前最后一次调用（对话即将结束、不再有下一轮
                API）必须传 False——此时注入的邮件会成为孤儿（进入消息列表但
                LLM 永远不会响应），随后被收尾逻辑误标 done 导致丢失。
                邮件保持 pending，由流结束后的 _check_and_process_pending
                走非流式 _process_team_task 正常处理。
        """
        try:
            backend = getattr(self.tool_executor, "_backend", None)
            if not backend:
                return
            q = getattr(backend, "_hook_message_queue", None)
            if q is None:
                return

            queue_messages = _take_session_hooks(q, getattr(self, "session_id", ""))
            msgs = list(queue_messages)
            # 即使 PluginChanged 净零合并后不再注入，也必须确认所有已取出的
            # queue 项。这里不能用过滤后的 msgs 长度，否则 queue.join 永远
            # 等待被净零删除的条目。
            queue_count = len(queue_messages)
            committed = False

            # PluginChanged 净零合并提前判定，以原队列索引跟踪消费确认。
            try:
                from ..hooks.hook_manager import merge_plugin_diffs_net_zero

                diff_indices = [
                    i for i, msg in enumerate(msgs)
                    if msg.get("_hook_event") == "PluginChanged" and msg.get("_plugin_diff")
                ]
                if diff_indices and merge_plugin_diffs_net_zero([msgs[i]["_plugin_diff"] for i in diff_indices]):
                    for i in reversed(diff_indices):
                        del msgs[i]
            except Exception as e:
                logger.debug(f"[HookManager] 净零合并判定跳过: {e}")

            # ── 用户插话（繁忙时插话发送）：剥离传输键 + 补触发用户消息 hook 链 ──
            # 传输键仅用于进程内识别（UI 切卡 / 取消回收），注入前必须剥净，
            # 落库后是干净 user 消息。
            # 插话经 _hook_message_queue 直通车绕过了正常发送的 PreSendWorker
            # hook 链（UserPromptSubmit/PreUserMessage/PostUserMessage），长期记忆/
            # 系统时间注入与正则匹配 hook 对插话全部失效；此处对每条插话
            # 补触发：hook 输出注入插话消息之前（对齐正常路径顺序），
            # PostUserMessage 仅感知不注入。
            interject_count = 0
            injected: List[Dict] = []
            for original in msgs:
                m = dict(original)
                m.pop("_defer_until_send", None)
                is_interject = m.pop("_interject", None) is True
                m.pop("_interject_text", None)
                interject_paths = m.pop("_interject_image_paths", None)
                if is_interject:
                    interject_count += 1
                    # 插话绕过 PreSendWorker，engine 侧补标记那一步不会执行。
                    # 在注入前补回持久化字段，否则历史/动态加载重建卡片时
                    # 不建缩略图条，图片直接消失。
                    if isinstance(interject_paths, list) and interject_paths and not m.get("_image_attachments"):
                        m["_image_attachments"] = [str(p) for p in interject_paths if p]
                    try:
                        injected.extend(self._trigger_interject_user_hooks(m))
                    except Exception:
                        # 某条插话 hook 链故障不能连带吞掉用户消息，直接送入本轮。
                        logger.exception("[Interject] 用户 hook 链异常，回退直注入原始用户消息")
                        fallback = dict(original)
                        for key in ("_interject", "_interject_text", "_interject_image_paths", "_interject_pending_ctx"):
                            fallback.pop(key, None)
                        if isinstance(interject_paths, list) and interject_paths:
                            fallback.setdefault("_image_attachments", [str(p) for p in interject_paths if p])
                        injected.append(fallback)
                else:
                    injected.append(m)
            for msg in injected:
                msg.pop("_plugin_diff", None)
                msg.pop("_delivery_session_id", None)
                # pending 只是预写入插话的传输状态。真正进入 worker 消息流后清掉，
                # 收尾合并时会用同一 _turn_id 替换会话里的预写入占位。
                msg.pop("_interject_pending", None)
            if injected:
                self._append_injected_messages_transactional(injected, session_messages_target)
                logger.debug(f"[HookManager] Injected {len(injected)} hook msgs from queue")
            # API 请求缓存和会话列表已全部写入后才确认出队。净零过滤掉的
            # PluginChanged 也包含在 queue_count 中，统一完成 queue 计数。
            from ..conversation.backend import _ack_hook_messages

            _ack_hook_messages(q, queue_count)
            committed = True
            if interject_count:
                logger.info(
                    f"[Interject] 消费插话 {interject_count} 条 session={str(self.session_id)[:8]} "
                    f"backend={id(getattr(self.tool_executor, '_backend', None))}"
                )
                # 消息提交成功后再开用户卡，下一步才可能到达流式 chunk。
                self._emit_with_callback("queued_user_injected", self.queued_user_injected, interject_count)

            # 🆕 主动检查团队待处理邮件（不依赖 QFileSystemWatcher）
            if not include_team_mail:
                return
            from ...dependencies import teams
            from ..conversation.backend import _format_hook_output
            from ..conversation.message_content import team_mail_content, team_mail_envelope

            # 同一后台可并行运行多个成员，不能消费前台会话或同窗口其他成员的邮件。
            sid = str(getattr(self, "session_id", "") or "")
            member = sid or getattr(backend, "_window_id", "")
            if not member:
                return
            tm = teams()
            if sid and not tm.is_team_member(sid):
                return
            pending = tm.get_pending_tasks(member)
            if not pending:
                return
            mail = pending[0]
            text = team_mail_content(mail, injected=True)
            msg = {
                "role": "user",
                "content": _format_hook_output("TeamMail", text, wrap_system_reminder=False),
                "_hook_event": "TeamMail",
                "_team_mail": team_mail_envelope(mail),
                "_hook_injected": True,
                "_delivery_id": f"team-mail:{mail['id']}",
                "_delivery_session_id": sid,
            }
            if tm.mark_mail_running(mail["id"], member) is False:
                return
            try:
                self._append_injected_messages_transactional([msg], session_messages_target)
            except Exception:
                tm.mark_mail_pending(mail["id"], member)
                raise
            logger.info(f"[TeamMail] Worker 注入团队邮件: #{mail['id']} → {member[:8]}")
        except Exception as e:
            if 'q' in locals() and 'queue_messages' in locals() and not committed:
                from ..conversation.backend import _requeue_hook_messages

                _requeue_hook_messages(q, queue_messages)
            logger.exception(f"[HookManager] 注入待处理消息失败，未确认的消息已留队重试: {e}")

    def _trigger_interject_user_hooks(self, msg: Dict) -> List[Dict]:
        """插话消息消费时补触发用户消息 hook 链，返回最终注入的消息列表

        对齐正常发送路径（engine.py PreSendWorker）：UserPromptSubmit →
        PreUserMessage 的 add_to_context 输出作为 hook 消息注入在插话 user
        消息之前，PostUserMessage 仅感知事件（输出不注入，与正常路径语义
        一致）。异常兜底：hook 链失败时退化为直接注入插话消息，不影响消费
        主流程；skip_finished_callback=True 对齐 _trigger_worker_hook（输出
        由返回值收集注入，不走 on_hook_finished 队列通道防重复投递）。

        消息上的 ``_interject_pending_ctx``（插话入队时从 session.metadata
        pop 出的 pending_command/pending_skill）在首行剥净后并入 PreUserMessage
        ctx：插话绕开 PreSendWorker，不并入则 inject_command_prompt hook
        输出为空（`/cmd`、`/skill` 提示词不注入）。剥净同时保证降级直注入
        路径不把传输键写进会话。
        """
        if strategy := self.__dict__.get("_runtime_strategy"):
            strategy.invalidate()
        # 必须在任何降级 return 之前剥净：无 hook_manager 时消息直接原样注入。
        from ..context.session_reference import ReferencedContext, reference_ids

        pending_ctx = msg.pop("_interject_pending_ctx", None) or {}
        if refs := msg.get("_session_refs"):
            pending_ctx["pending_session_refs"] = reference_ids(refs)
            msg["_session_snapshots"] = {}
        import os

        from ..conversation.backend import _make_hook_message
        from ..conversation.message_content import content_to_text

        backend = getattr(self.tool_executor, "_backend", None)
        hook_mgr = getattr(backend, "hook_manager", None) if backend else None
        if hook_mgr is None:
            return [msg]

        content = msg.get("content", "")
        try:
            text = content if isinstance(content, str) else content_to_text(content)
        except Exception:
            text = str(content)

        def _base_ctx() -> Dict:
            session_id = str(getattr(self, "session_id", "") or "")
            session = None
            try:
                if hasattr(backend, "get_current_session"):
                    session = backend.get_current_session(session_id or None)
                    if session and not session_id:
                        session_id = session.session_id or ""
            except Exception:
                session = None
            workdir = None
            get_workdir = getattr(backend, "get_session_workdir", None)
            if session_id and callable(get_workdir):
                try:
                    workdir = get_workdir(session_id)
                except Exception:
                    workdir = None
            elif backend.tool_executor:
                workdir = backend.tool_executor.get_workdir()
            if not workdir:
                workdir = os.getcwd()
            return {
                "project_root": workdir,
                "session_id": session_id,
                "message": text,
                "current_role": "primary",
                "is_subagent_call": False,
                "is_team_member": _check_team_member(backend, session_id),
            }

        out: List[Dict] = []
        try:
            # PreUserMessage 增强 ctx：worktree 建议（对齐 engine.py）
            pre_ctx = _base_ctx()
            try:
                pre_ctx.update(backend._build_worktree_context_dict(str(getattr(self, "session_id", "") or "")) or {})
            except Exception as e:
                logger.debug(f"[Interject] PreUserMessage 增强 ctx 构建失败（降级基础 ctx）: {e}")
            if pending_ctx:
                pre_ctx.update(pending_ctx)

            for event_name, ctx in (("UserPromptSubmit", _base_ctx()), ("PreUserMessage", pre_ctx)):
                try:
                    results = hook_mgr.trigger_event(
                        event_name,
                        context=ctx,
                        current_message=text,
                        trigger_async=False,
                        skip_finished_callback=True,
                    )
                    for r in results:
                        if r.success and r.output and r.add_to_context:
                            out.append(_make_hook_message(event_name, r.output, r.status_message))
                            if refs and event_name == "PreUserMessage" and isinstance(r.output, ReferencedContext):
                                msg["_session_snapshots"].update(r.output.snapshots)
                except Exception as e:
                    logger.debug(f"[Interject] {event_name} hook 触发失败: {e}")
        except Exception as e:
            logger.debug(f"[Interject] 用户消息 hook 链触发异常（降级直注入）: {e}")

        out.append(msg)

        try:
            post_ctx = _base_ctx()
            if content != text:
                post_ctx["user_content"] = content
            hook_mgr.trigger_event(
                "PostUserMessage",
                context=post_ctx,
                current_message=text,
                trigger_async=False,
                skip_finished_callback=True,
            )
        except Exception as e:
            logger.debug(f"[Interject] PostUserMessage hook 触发失败: {e}")
        logger.info("[Interject] 已补触发用户消息 hook 链（UserPromptSubmit/PreUserMessage/PostUserMessage）")
        return out

    def _drain_pending_hooks_before_exit(self, current_session_messages: List) -> bool:
        """退出前 _hook_message_queue 收尾决策：非空则注入并续跑一轮。

        队列是所有 hook 注入的公共通道（用户繁忙插话 / TeamMail /
        SubAgentFinished 等），可能在最后一轮 API 调用期间到达。旧逻辑无条件
        消费后直接退出，消息成为孤儿——进入消息列表但永远没有下一轮 API 响应，
        且插话触发的 queued_user_injected 会让 UI 开出一张永远等不到流的新卡。

        续轮受 LoopPolicy 门控：先做 max_rounds 配额预检（不消耗计数，配额
        耗尽则拒绝续轮），再以 stop_hook_injected=True 判定——hook 队列注入与
        Stop hook 注入同构（都是给 LLM 的补充上下文），默认策略 CONTINUE 续轮，
        SingleTurn/Minimal 等恒 STOP 策略拒绝续轮维持完成路径。

        Returns:
            True  = 已注入且应续跑一轮（调用方 continue while 循环）
            False = 走完成路径（队列空，或策略拒绝续轮；此时兜底消费
                    include_team_mail=False 防止 SubAgentFinished 等消息丢失）
        """
        backend = getattr(self.tool_executor, "_backend", None)
        hook_q = getattr(backend, "_hook_message_queue", None) if backend else None
        # 🛡️ 取消路径收尾（2026-10-10 双气泡根因）：用户已点停止 = 一切中止。
        # 第一轮流式自然结束后 worker 仍停留在完成路径（Stop hook 外部调用耗时），
        # 此窗口内用户点停止 + 撤回插话时，若照旧注入续跑，已撤回的插话会被
        # 复活出回复卡，且 finished_with_messages 把已撤回消息写回 session。
        # 故已取消时不注入不续跑：_interject 条目 stash 回收（UI 停止链路
        # take_recovered_interjects 统一回填输入框 + 删幽灵卡），其余条目放回
        # 队列供下一对话消费；TeamMail 丢弃（F1 P0-2：取消上下文的邮件残留
        # 会被下一对话 _inject_pending_hook_messages 重复消费），与
        # _cancel_with_stop_hook 尾部排空同语义。
        if getattr(self, "_is_cancelled", False) and hook_q is not None and not hook_q.empty():
            self._reclaim_pending_interjects_on_exit()
            return False
        if hook_q is not None and not hook_q.empty() and self._has_consumable_hook_messages(hook_q):
            from ...contracts.loop_policy import LoopDecision, LoopState

            # 续轮配额预检（不消耗计数）：续轮回顶部还要过 _check_loop_round_limit，
            # 配额耗尽时不续——否则消息已注入却无下一轮 API（重新孤儿化），且
            # finished_with_messages 会与超限完成路径重复发射
            try:
                max_rounds = self._loop_policy().max_rounds(self.llm_config or {})
            except Exception as exc:
                logger.warning(f"[LoopPolicy] max_rounds 调用异常（退出前续轮预检），回退不限: {exc!r}")
                max_rounds = None
            quota_left = max_rounds is None or getattr(self, "_loop_round_count", 0) + 1 <= max_rounds

            decision = None
            if quota_left:
                try:
                    decision = self._loop_policy().should_continue(
                        LoopState(round_count=getattr(self, "_loop_round_count", 0), stop_hook_injected=True)
                    )
                except Exception as exc:
                    logger.warning(f"[LoopPolicy] should_continue 调用异常（退出前续轮门控），回退 CONTINUE: {exc!r}")
                    decision = LoopDecision.CONTINUE
            if decision is LoopDecision.CONTINUE:
                # include_team_mail=True：邮件随续轮进入对话流由 LLM 正常响应
                # （消费时已 mark_mail_running，流结束回调不会重复处理），替代
                # T23 的「保持 pending 走非流式」绕行路径。
                self._inject_pending_hook_messages(
                    session_messages_target=current_session_messages, include_team_mail=True
                )
                # finished_with_messages 先行（queued 保序）：插话消费触发的
                # queued_user_injected 已让 UI 开新卡承接下一轮流式；
                # TeamMail/SubAgentFinished 无专用信号，续轮流式续写当前卡
                self._emit_with_callback(
                    "finished_with_messages",
                    self.finished_with_messages,
                    list(current_session_messages),
                )
                logger.info("[LoopPolicy] 退出前检测到待注入 hook 消息，注入并续跑一轮")
                return True
            if quota_left:
                logger.warning("[LoopPolicy] 策略拒绝退出前续轮，维持完成路径")
            else:
                logger.info("[LoopPolicy] 退出前续轮将超出 max_rounds，维持完成路径")
            self._defer_unread_mail()
        # 策略拒绝续轮时保留队列，消息等到下一次真实 API 请求前再注入。
        # 否则会进入会话历史却永远没有对应模型响应，可靠收件箱投递也无法确认。
        return False

    def _inject_pending_pretool_messages(self, session_messages_target: List = None) -> None:
        """消费 backend 的 PreToolUse 消息队列，在 tool result 之前注入。

        与 _inject_pending_hook_messages 使用不同的队列，确保 PreToolUse
        在 tool result 之前、PostToolUse 在 tool result 之后出现。
        """
        try:
            backend = getattr(self.tool_executor, "_backend", None)
            if not backend:
                return
            q = getattr(backend, "_pre_tool_message_queue", None)
            if q is None:
                return

            msgs = _take_session_hooks(q, getattr(self, "session_id", ""))
            if msgs:
                # 传输字段只从副本移除，事务失败时队列仍保留原始路由。
                own = [{k: v for k, v in msg.items() if k != "_delivery_session_id"} for msg in msgs]
                self._append_injected_messages_transactional(own, session_messages_target)
                logger.debug(f"[HookManager] Injected {len(own)} pretool msgs from queue")
            from ..conversation.backend import _ack_hook_messages

            _ack_hook_messages(q, len(msgs))
        except Exception as e:
            if 'q' in locals() and 'msgs' in locals():
                from ..conversation.backend import _requeue_hook_messages

                _requeue_hook_messages(q, msgs)
            logger.exception(f"[HookManager] PreToolUse 注入失败，消息保留待重试: {e}")

    def _trigger_worker_hook(
        self,
        event_name: str,
        current_messages: List[Dict],
        current_session_messages: List[Dict],
        extra_context: Dict = None,
    ) -> Optional[str]:
        """在 worker 线程中同步触发 hook 并将输出追加到消息流（只追加不删除）

        Args:
            event_name: hook 事件名（PreAssistantMessage/PostAssistantMessage/Stop 等）
            current_messages: 正在构建的 API 消息列表（in-place 追加）
            current_session_messages: 会话消息列表（in-place 追加）
            extra_context: 注入到 hook context 的额外字段

        Returns:
            block_reason: 如果 hook 决策为 BLOCK，返回提取出的 block 内容
                （来自 hookify 风格 JSON 的 reason/stopReason 字段，或 raw output）；
                否则返回 None。Stop hook 用此实现"强制续命"机制。
        """
        from ..conversation.backend import _make_hook_message

        # Hook 参与级别拦截：消息级事件（PreAssistantMessage/PostAssistantMessage/Stop）
        # 由 hook policy 插件决定（plugins/system-hook-policies/hook_policies/）。
        # 默认 AllHookPolicy 触发所有事件（兼容原 HookPolicy.ALL）；
        # 插件自建引擎可传 hook_policy=NONE 或 hook_policy_id="none"。
        from ...contracts.hook_policy import (
            PostAssistantMessageEvent,
            PreAssistantMessageEvent,
            StopEvent,
        )

        try:
            worker_session_id = str(getattr(self, "session_id", "") or "")
        except RuntimeError:
            worker_session_id = ""
        backend_for_team = getattr(self.tool_executor, "_backend", None)

        def _team_check(checker, backend, session_id):
            try:
                return checker(backend, session_id) if session_id else checker(backend)
            except TypeError:
                # 兼容旧的测试替身和第三方 worker checker，它们只接收 backend。
                return checker(backend)

        is_team = _team_check(_check_team_member, backend_for_team, worker_session_id)

        # 提前计算 current_message_text：事件构造与后续 trigger_event 都依赖它，
        # 必须在事件构造（PreAssistantMessageEvent/PostAssistantMessageEvent）之前赋值，
        # 否则会因延迟绑定触发 UnboundLocalError。
        current_message_text = ""
        if event_name in ("PreAssistantMessage", "PostAssistantMessage"):
            for msg in reversed(current_session_messages):
                if msg.get("role") == "user":
                    from ..conversation.message_content import content_to_text

                    current_message_text = content_to_text(msg.get("content", ""))
                    break

        if event_name == "PreAssistantMessage":
            ev = PreAssistantMessageEvent(message=current_message_text or "", is_team_member=is_team)
        elif event_name == "PostAssistantMessage":
            ev = PostAssistantMessageEvent(message=current_message_text or "", is_team_member=is_team)
        elif event_name == "Stop":
            ev = StopEvent(
                reason=extra_context.get("reason", "completed") if extra_context else "completed",
                is_team_member=is_team,
            )
        else:
            ev = None
        if ev is not None and not self._should_run_hook(ev):
            return None

        try:
            backend = getattr(self.tool_executor, "_backend", None)
            if not backend or not backend.hook_manager:
                return None

            # 普通工具循环每步都会触发这两个事件。没有订阅时无需计算整份会话的用量快照。
            if event_name in ("PreAssistantMessage", "PostAssistantMessage"):
                has_rules = getattr(backend.hook_manager, "has_event_rules", None)
                if callable(has_rules) and has_rules(event_name) is False:
                    return None

            # 获取 session_id：优先本 worker 所属会话（并发下窗口当前会话可能是别的）
            _session_id = worker_session_id
            workdir = None
            get_workdir = getattr(backend, "get_session_workdir", None)
            if _session_id and callable(get_workdir):
                try:
                    workdir = get_workdir(_session_id)
                except Exception:
                    workdir = None
            if not _session_id:
                try:
                    _session = backend.get_current_session() if hasattr(backend, "get_current_session") else None
                    if _session:
                        _session_id = _session.session_id or ""
                except Exception:
                    pass
            if not workdir and not (_session_id and callable(get_workdir)) and backend.tool_executor:
                workdir = backend.tool_executor.get_workdir()
            if not workdir:
                import os as _os

                workdir = _os.getcwd()

            ctx = {
                "project_root": workdir,
                "session_id": _session_id,  # Claude Code 兼容字段
                # 本 worker 所属窗口：hook 内的 caps_for 无 ctx 时按活跃窗口解析
                # host，多窗口下会串窗（交接补写提示被发到用户正看着的那个窗口）。
                # hook 用该字段把 session.send 定向回自己。
                "window_id": str(getattr(backend, "_window_id", "") or ""),
                # 【新增】让 hook 能识别当前执行角色（与 subagent_worker._build_hook_context 对齐）
                "current_role": "primary",
                "is_subagent_call": False,
                # 团队上下文：当前会话（回退窗口）是否是团队成员
                "is_team_member": _team_check(_check_team_member, backend, _session_id),
                # 团队 leader 标记：Stop hook 据此跳过「回报告」指令（leader 只汇总）
                "is_team_leader": _team_check(_check_team_leader, backend, _session_id),
            }

            # PreAssistantMessage / PostAssistantMessage：注入上下文使用量信息
            # 让 hook（如 system-handoff 的 auto_compact_trigger）能检测当前 token 占比
            # 与圆环同源（engine 快照口径），保证 hook 触发占比与显示一致
            if event_name in ("PreAssistantMessage", "PostAssistantMessage"):
                token_count, token_limit = self._hook_context_usage(backend, _session_id)
                ctx["token_count"] = token_count
                ctx["token_limit"] = token_limit
                if token_count > 0 and token_limit > 0:
                    ctx["token_ratio"] = token_count / token_limit
                else:
                    ctx["token_ratio"] = 0.0

            if extra_context:
                ctx.update(extra_context)

            # 🛡️ skip_finished_callback=True：本函数的 hook 输出已由下方 results
            # 循环直接注入消息列表（current_messages / current_session_messages），
            # 完成回调再经 backend.on_hook_finished 入队属于重复投递。
            # 旧实现改为事后按「队列长度差 + FIFO 头取」排出，无法区分 hook 自身
            # 入队与同期到达的外部消息：用户插话（_interject_entry）、TeamMail 等
            # 排在 hook 消息之前时被 get_nowait() 当作 hook 输出丢弃 → 消息进了 UI
            # 但 AI 永不响应（"stophook 执行期间发消息无反应"的根因）。
            # 现在从源头不再入队，无需任何事后排出。
            before_hook_count = len(current_messages)
            results = backend.hook_manager.trigger_event(
                event_name,
                context=ctx,
                current_message=current_message_text,
                trigger_async=False,
                skip_finished_callback=True,
            )

            # 收集所有 hook 结果中的 block reason（按 hook 顺序，最后一个覆盖前面的）
            block_reason: Optional[str] = None
            for r in results:
                # 只有标记为 add_to_context 的 hook 输出才注入消息列表
                # Stop 事件也使用正常的 hook 消息注入（不再依赖 block 决策来决定续命），
                # 通过检测是否有消息被注入到消息列表来决定是否继续工具迭代。
                if r.success and r.output and r.add_to_context:
                    msg = _make_hook_message(event_name, r.output, r.status_message)
                    current_messages.append(msg)
                    current_session_messages.append(msg)
                    self._current_session_messages.append(msg)
                    # 追加到 API 缓存
                    self._append_to_api_cache([msg])

                    logger.debug(
                        f"[HookManager] Worker hook injected: {event_name}, message: {msg.get('content', '')[:100]}..."
                    )

                # 检查 BLOCK 决策（Claude Code Stop hook 强制续命机制）
                # HookDecision.BLOCK 来自 hook_manager.py，对应：
                #   - command hook exit code 2
                #   - JSON 输出 {"decision": "block", ...}
                # 仅 Stop 事件实际消费该决策；其他事件也透传，由调用方决定
                try:
                    from ..hooks.hook_manager import HookDecision

                    if r.decision == HookDecision.BLOCK:
                        reason = self._extract_block_reason(r.output)
                        if reason:
                            block_reason = reason
                            logger.info(f"[HookManager] Worker hook BLOCK: {event_name} reason_len={len(reason)}")
                except ImportError:
                    pass

            if event_name == "Stop":
                logger.debug(
                    f"[HookManager] Stop session={_session_id[:8]} reason={ctx.get('reason', 'completed')} "
                    f"results={len(results)} injected={len(current_messages) - before_hook_count}"
                )
            return block_reason

        except Exception as e:
            logger.error(f"[HookManager] Worker hook exception: {event_name} - {e}")
            return None

    def _hook_context_usage(self, backend, session_id: str = "") -> tuple:
        """按 worker 会话计算 hook 用量（与圆环同源）。"""
        from ..context.usage import snapshot_usage_for_hooks

        session = backend.get_current_session(session_id or None) if backend else None
        return snapshot_usage_for_hooks(
            backend,
            session=session,
            llm_config=getattr(self, "llm_config", None),
        )

    @staticmethod
    def _extract_block_reason(output: str) -> Optional[str]:
        """从 hook 输出中提取 block reason（用于 Stop hook 强制续命）

        优先级（hookify 实际用法 → Claude Code 官方规范 → 兜底）：
        1. JSON `reason` 字段（hookify 默认）
        2. JSON `stopReason` 字段（Claude Code 官方）
        3. JSON `additionalContext` 字段
        4. raw output 兜底

        Args:
            output: hook 原始输出字符串

        Returns:
            提取出的 block reason，None 表示无可用内容
        """
        if not output or not output.strip():
            return None

        # 尝试解析 JSON
        try:
            data = json.loads(output)
            if isinstance(data, dict):
                # 优先级 1: hookify 风格
                if data.get("reason"):
                    return str(data["reason"])
                # 优先级 2: Claude Code 官方
                if data.get("stopReason"):
                    return str(data["stopReason"])
                # 优先级 3: additionalContext
                if data.get("additionalContext"):
                    return str(data["additionalContext"])
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

        # 优先级 4: raw output 兜底
        return output

    def _cancel_with_stop_hook(self, current_messages: List[Dict], current_session_messages: List[Dict]) -> None:
        """取消时保存 partial 响应并触发 Stop hook 后发射 finished 信号

        统一处理 3 处取消路径的重复逻辑：
        保存 partial → 触发 Stop hook → 发射 finished_with_messages

        注意：取消路径**不消费 Stop hook 注入的消息**。理由：
        - 用户主动取消时不应被 hook 强制续命
        - 但仍触发 Stop hook，让 hook 知道 assistant 被取消了
        - 重置 _stop_hook_active 状态，避免影响下一轮对话
        """
        partial_sequence = self._build_response_message_sequence()
        if partial_sequence:
            current_messages.extend(partial_sequence)
            current_session_messages.extend(partial_sequence)
            # 🛡️ 清理 orphaned tool_calls：取消时 partial assistant 消息含 tool_calls
            # 但无对应 tool 结果，在持久化前清理，避免下次 API 调用触发 2013 错误
            # 和重复的自动修复开销
            current_messages, _ = self._fix_tool_result_order(current_messages)
            if current_session_messages is not current_messages:
                current_session_messages, _ = self._fix_tool_result_order(current_session_messages)
            self._current_session_messages = list(current_session_messages)
            self.full_response = "".join(self._response_chunks)
            # ====== Stop hook：取消退出前触发 ======
            # 取消时传递 reason="cancelled"，让 hook 能感知取消场景
            self._trigger_worker_hook(
                "Stop",
                current_messages,
                current_session_messages,
                extra_context={
                    "stop_hook_active": self._stop_hook_active,
                    "last_assistant_message": self.full_response,
                    "reason": "cancelled",
                },
            )
            # 取消路径：丢弃 block_reason，不强制续命
            self._stop_hook_active = False
            # 虽然信号可能已被断开，但事件总线仍可能接收
            self._emit_with_callback("finished_with_messages", self.finished_with_messages, current_session_messages)

        # 🛡️ 取消路径排空 _hook_message_queue 中的 TeamMail 残留（F1 P0-2）：
        # _inject_team_mail_as_hook 推送的邮件 hook 若在取消前未被 worker 消费
        # （worker 正阻塞在 API 调用中），会残留到下一个对话被 _inject_pending_hook_messages
        # 重复消费 → "停止后立即触发相同对话"的次链路。取消 = 用户主动中止，
        # 残留的 TeamMail hook 属于被取消的上下文，直接丢弃；非 TeamMail 条目
        # （SubAgentFinished 等通知）保留放回，供下一对话正常消费（通知语义不变）。
        self._reclaim_pending_interjects_on_exit()

    def _defer_unread_mail(self) -> None:
        """停止或超限后，收件箱重试不得把同一批未读通知当作新一轮输入。"""
        backend = getattr(getattr(self, "tool_executor", None), "_backend", None)
        q = getattr(backend, "_hook_message_queue", None)
        sid = getattr(self, "session_id", None)
        if q is None or not sid:
            return
        with q.mutex:
            for item in q.queue:
                if isinstance(item, dict) and item.get("_delivery_session_id") == sid and item.get("_subagent_mail"):
                    item["_defer_until_send"] = True

    def _reclaim_pending_interjects_on_exit(self) -> int:
        """退出前把 hook 队列中的未消费插话回收进 backend stash

        取消 = 用户主动中止：残留插话回收供 UI 停止链路回填输入框，既不丢也不
        复活。TeamMail 属被取消上下文直接丢弃；非 TeamMail 条目
        （SubAgentFinished 等通知）放回队列供下一对话正常消费。

        两条调用路径：
        - _cancel_with_stop_hook（取消检查点命中）
        - run() 的 finally（主循环 `while not self._is_cancelled` 直接退出、
          question 等待中取消 return 等，从不经过检查点）

        Returns:
            回收的插话条数
        """
        backend = getattr(self.tool_executor, "_backend", None)
        q = getattr(backend, "_hook_message_queue", None) if backend is not None else None
        if q is None:
            return 0
        from ..conversation.backend import _ack_hook_messages

        sid = str(getattr(self, "session_id", "") or "")
        leftover = _take_session_hooks(q, sid, cancelling=True)
        recovered = []
        for item in leftover:
            if item.get("_interject") is True:
                if sid and not item.get("_delivery_session_id"):
                    item = {**item, "_delivery_session_id": sid}
                recovered.append(item)
            elif callable(forget := getattr(backend, "forget_internal_delivery", None)):
                forget(item.get("_delivery_id", ""))
        _ack_hook_messages(q, len(leftover))
        if recovered:
            try:
                backend.stash_recovered_interjects(recovered)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[HookManager] 退出兜底回收插话失败: {e}")
            logger.info(f"[Interject] 取消退出兜底回收 {len(recovered)} 条未消费插话")
        return len(recovered)

    @property
    def event_bus(self) -> WorkerEventBus:
        """获取事件总线实例"""
        return self._event_bus

    def _emit_via_event_bus(self, event: WorkerEvent, *args, **kwargs) -> None:
        """通过事件总线发射事件

        推荐使用此方法替代 _emit_with_callback。
        事件总线会自动将事件分发给所有订阅者。

        Args:
            event: 事件类型
            *args, **kwargs: 事件数据
        """
        # 修复：cleanup() 会把 self._event_bus 置为 None 以断开闭包引用，
        # 而 ThreadPoolExecutor 子线程仍可能在并行工具执行结束后调用本方法，
        # 此处需做 None 保护，避免 'NoneType' object has no attribute 'emit'。
        bus = self._event_bus
        if bus is None:
            return
        bus.emit(event, *args, **kwargs)

    def _report_health(self, status: str) -> None:
        """把本次请求结果回写服务商健康状态（静默失败，绝不影响主流程）。

        config_id 用 (API_URL, API_KEY) 现算（与 compute_provider_config_id
        同算法）；条目不存在或凭据为占位（OAuth 插件类）时服务侧静默忽略。
        """
        try:
            from ..modelmeta.model_refresh_service import get_model_refresh_service
            from ..modelmeta.provider_profile import compute_provider_config_id

            config_id = compute_provider_config_id(self.llm_config or {})
            get_model_refresh_service().report_result(config_id, status)
        except Exception as e:
            logger.debug(f"[API] 健康状态回写失败: {e}")

    @staticmethod
    def _classify_error_for_health(error) -> Optional[str]:
        """异常 → 健康状态；None = 跳过回写（瞬态/与服务商无关/本地故障）。"""
        try:
            _OE = _get_openai_errors()
            if isinstance(error, (StreamInterruptedError, ContextBudgetError)):
                return None  # 流中断或本地预算不足，不影响鉴权状态
            if isinstance(error, _PLUGIN_CODE_ERRORS):
                return None  # 插件代码故障，与服务商无关
            code = getattr(error, "status_code", None)
            if code is not None:
                if code in (401, 403, 402):
                    return STATUS_AUTH_FAILED
                if code == 429:
                    return None  # 限流 = 端点通，瞬态
                if code == 413:
                    return None  # 请求体过大 = 本地负载问题，端点正常
                return STATUS_UNREACHABLE
            if isinstance(error, (_OE["timeout"], _OE["api_connection"])):
                return STATUS_UNREACHABLE
            return None
        except Exception:
            return None

    @property
    def pending_delivery_chars(self) -> int:
        """只报告等待交付核验的正文字数，不对外提供候选稿或思考过程。"""
        return self._chunks_total_len if self.__dict__.get("_hold_delivery") else 0

    def _emit_with_callback(self, signal_name: str, signal, *args) -> None:
        """发射信号并尝试直接回调（已废弃，推荐使用 _emit_via_event_bus）

        兼容旧接口，内部使用事件总线分发事件。

        Args:
            signal_name: 信号名（用于查找直接回调）
            signal: 任务的事件通道
            *args: 传递给回调/信号的参数
        """
        try:
            # 待核验时复用本轮已有文本缓冲，避免不实完成声明提前流向界面和网关。
            if signal_name == "content_received" and self.__dict__.get("_hold_delivery"):
                return
            if signal_name in ("finished_with_content", "error_occurred"):
                self._finish_turn_snapshot()
                events = self.__dict__.get("_session_events")
                if events and not getattr(self, "_is_cancelled", False):
                    events.emit(
                        "finish", error=str(args[0]) if args and signal_name == "error_occurred" else None,
                        empty=not (args and str(args[0] or "").strip()) and not events.had_tools,
                    )
            # 映射 signal_name 到 WorkerEvent
            event = self._signal_name_to_event(signal_name)
            if event:
                # 高频流式事件跳过 bus 空跑：全仓无生产订阅者，bus.emit 零订阅
                # 也要获取 threading.Lock，content/reasoning/tool_args 每 chunk
                # 一次纯属开销。生命周期类事件保持双路径不变。
                if event not in self._BUS_SKIP_EVENTS:
                    self._emit_via_event_bus(event, *args)
                if event in (WorkerEvent.FINISHED_WITH_CONTENT, WorkerEvent.FINISHED_WITH_MESSAGES):
                    self._report_health(STATUS_OK)

            # 通知订阅这个任务的客户端。
            if signal is not None:
                try:
                    signal.emit(*args)
                except (AttributeError, RuntimeError, TypeError) as e:
                    logger.debug(f"[Signal] 任务事件发送失败 {signal_name}: {e}")
        except Exception as e:
            # 兜底：cleanup() 后子线程调用本方法可能命中各类 None 资源，
            # 这里吞掉而非向上抛，避免阻断并行工具结果的处理路径。
            logger.debug(f"[Signal] _emit_with_callback 兜底 {signal_name}: {e}")

    # 信号名 → WorkerEvent 映射（类变量，避免每次调用重建 dict）
    _SIGNAL_NAME_MAP: dict = {
        "content_received": WorkerEvent.CONTENT_RECEIVED,
        "reasoning_content_received": WorkerEvent.REASONING_RECEIVED,
        "finished_with_content": WorkerEvent.FINISHED_WITH_CONTENT,
        "finished_with_messages": WorkerEvent.FINISHED_WITH_MESSAGES,
        "compaction_status_changed": WorkerEvent.COMPACTION_STATUS,
        "tool_call_started": WorkerEvent.TOOL_CALL_STARTED,
        "tool_args_updated": WorkerEvent.TOOL_CALL_STREAM,
        "tool_result_received": WorkerEvent.TOOL_RESULT_RECEIVED,
        "question_asked": WorkerEvent.QUESTION_ASKED,
        "permission_approval_requested": WorkerEvent.PERMISSION_REQUESTED,
        "error_occurred": WorkerEvent.ERROR,
    }

    # 高频流式事件集合：每 chunk 触发，跳过 event_bus 空跑（见 _emit_with_callback）
    _BUS_SKIP_EVENTS: frozenset = frozenset(
        {WorkerEvent.CONTENT_RECEIVED, WorkerEvent.REASONING_RECEIVED, WorkerEvent.TOOL_CALL_STREAM}
    )

    def _signal_name_to_event(self, signal_name: str) -> Optional[WorkerEvent]:
        """将 signal name 映射到 WorkerEvent（使用类变量缓存）"""
        return self._SIGNAL_NAME_MAP.get(signal_name)

    def cancel(self):
        self._state.is_cancelled = True
        self._state.tool_call.execution_cancelled = True
        self._is_cancelled = True
        self._tool_execution_cancelled = True
        self._answer_event.set()
        # 注意：不清除 _question_pending，由 cleanup() 统一清理。
        # cancel() 已设置 _is_cancelled=True，worker 线程会在 wait 循环后
        # 通过 if self._is_cancelled: return 提前返回，不访问 _question_pending。
        # 若此处清除 _question_pending，可能和 cleanup() 重置 _is_cancelled
        # 形成竞态：worker 读到 _is_cancelled=False 但 _question_pending=None 导致崩溃。
        if self._permission_pending:
            self._permission_pending = None
            self._state.permission.pending_permission = None
            self._permission_event.set()  # P5：取消时唤醒授权等待循环

        # 🛡️ 请求后台任务协作式中断
        # 设置 isInterruptionRequested() 标志供 run() 检查，
        # 线程在安全的检查点自行退出，避免 OS 级强杀。
        self.requestInterruption()

        # 🛡️ 中断流式响应：绝不在 worker 正阻塞于底层 read 时释放响应对象
        self._abort_current_stream()

    # ========== 流式响应安全中断（跨线程 close 修复）==========

    # socket 挖掘的属性表。顺序无关，广度优先的等价效果由递归保证。
    # ⚠️ 这张表必须与 SDK 实际属性名对齐，漏一个就整条链断掉（见下方实测记录）：
    #   transport._EventStream._response → openai.Stream
    #   openai.Stream.response          → httpx.Response
    #   httpx.Response.stream           → BoundSyncStream
    #   BoundSyncStream._stream         → ResponseStream
    #   ResponseStream._httpcore_stream → PoolByteStream
    #   PoolByteStream._stream          → HTTP11ConnectionByteStream
    #   HTTP11ConnectionByteStream._connection → HTTP11Connection
    #   HTTP11Connection._network_stream → SyncStream.get_extra_info("socket")
    # 2026-12-07 实测（openai 2.44.0 + httpx 0.28.1）：旧表只有 _sock/_socket/
    # _connection/_stream/stream/_raw_stream 且 depth>5 截断，跨越 _httpcore_stream 的
    # 三层全部够不到 → 恒返回 None → 取消时无法 shutdown，停止按钮对阻塞读完全无效
    # （日志：Interject 停止后 worker 仍「已 656s 无活动」）。
    _SOCKET_ATTRS = (
        "_sock", "_socket", "_connection", "_stream", "stream", "_raw_stream",
        "_response", "response", "_httpcore_stream", "_network_stream",
    )
    _SOCKET_MAX_DEPTH = 12  # 实测链路需 8 层，留 4 层余量给 SDK 版本演进
    _SOCKET_MAX_NODES = 200  # 节点预算：属性链可能成环（A→B→A），visited + 上限双保险

    @staticmethod
    def _find_stream_socket(obj: Any, depth: int = 0) -> Any:
        """从 openai/httpx/httpcore 响应对象里尽力挖出底层 socket。

        用途仅限于「唤醒正阻塞在 read 的读线程」，不持有也不释放任何对象。
        挖不到就返回 None，调用方降级为等待 worker 线程自行退出。

        实现为显式栈 + id() visited：调用方是 UI 线程（停止按钮），属性图成环时
        纯递归会指数级重复访问，把点停止的代价变成冻结主线程。
        """
        stack: list[tuple[Any, int]] = [(obj, depth)]
        seen: set[int] = set()
        budget = OpenAIChatWorker._SOCKET_MAX_NODES
        while stack and budget > 0:
            node, node_depth = stack.pop()
            if node is None or node_depth > OpenAIChatWorker._SOCKET_MAX_DEPTH:
                continue
            marker = id(node)
            if marker in seen:
                continue
            seen.add(marker)
            budget -= 1
            if isinstance(node, socket.socket):
                return node
            getter = getattr(node, "get_extra_info", None)
            if callable(getter):
                try:
                    found = getter("socket")
                except Exception:
                    found = None
                if isinstance(found, socket.socket):
                    return found
            for attr in OpenAIChatWorker._SOCKET_ATTRS:
                try:
                    nxt = getattr(node, attr, None)
                except Exception:
                    continue  # 属性惰性求值可能抛（sip 包装体/SDK 属性代理）
                if nxt is None or nxt is node:
                    continue
                stack.append((nxt, node_depth + 1))
        return None

    @staticmethod
    def _shutdown_stream_socket(response: Any) -> bool:
        """半关闭底层 socket 唤醒阻塞的读线程，但不释放 httpx/httpcore 对象。

        与 response.close() 的区别：close() 会释放 httpcore 连接与 SSL 对象，
        若读线程正处在 ssl.read() 内部即构成 use-after-free（Windows 上表现为
        openai/_streaming.py 的 access violation）；shutdown 只让阻塞的 recv
        立刻返回错误，对象释放仍交给读线程自己完成。
        """
        try:
            sock = OpenAIChatWorker._find_stream_socket(getattr(response, "response", response))
            if sock is None:
                return False
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                # 禁止 sock.close() 兜底：closesocket 与读线程的 recv 并发在
                # Windows 上是未定义行为（fd 复用后可能操作无关 socket），
                # 与本函数要消除的 use-after-free 同族。失败就降级：
                # worker 等下一个 chunk 或读超时自行退出。
                return False
            return True
        except Exception:
            return False

    def _abort_current_stream(self) -> None:
        """取消路径：中断当前流式响应（跨线程安全）。

        - worker 不在底层 read → 调用线程直接 close（安全点，无竞争）
        - worker 正在底层 read → 只 shutdown socket 唤醒它，并把关闭动作留给
          worker 线程在 _guarded_stream_iter / _finish_stream_response 里完成
        """
        with self._stream_lock:
            resp = self._current_response
            self._current_response = None
            in_read = self._stream_in_read
        if resp is None:
            return
        if in_read:
            self._stream_abort_pending = True
            if not self._shutdown_stream_socket(resp):
                logger.debug("[Stream] 未定位到底层 socket，取消将等待下一个 chunk 或读超时")
            return
        try:
            resp.close()
        except Exception:
            pass

    def _stream_idle_seconds(self) -> float:
        """当前生效的空闲秒数：首字前用宽档，已输出后用窄档。0 = 看门狗关闭。"""
        first = self._STREAM_IDLE_TIMEOUT_FIRST
        streaming = self._STREAM_IDLE_TIMEOUT_STREAMING
        if first <= 0 or streaming <= 0:
            return 0.0
        return streaming if self._stream_saw_output else first

    def _start_stream_idle_watchdog(self) -> None:
        """起守护线程监听「多久没收到 chunk」，超限则 shutdown socket 唤醒阻塞读。

        为何不用 socket.settimeout 或 SDK 的 read timeout：
        httpcore 每次 read 都会自己 `self._sock.settimeout(timeout)`（见
        httpcore/_backends/sync.py:82/127），外部设置的 socket 超时立刻被覆盖；
        SDK 的 timeout 是整次 read 的上限（600s），不表达「空闲」。
        故只能在外侧计时，到点复用 P0 修好的 socket 通道做唤醒。
        """
        if self._stream_idle_seconds() <= 0 and not self.MAX_WORKER_LIFETIME_S:
            return
        stop_event = threading.Event()
        self._stream_watchdog_stop = stop_event
        worker = self

        def _watch() -> None:
            last_seen = worker._stream_last_chunk_ts
            while not stop_event.wait(worker._STREAM_IDLE_POLL_S):
                if worker._is_cancelled or worker._stream_abort_pending:
                    return
                if worker._lifetime_expired():
                    with worker._stream_lock:
                        if stop_event.is_set():
                            return
                        response = worker._current_response
                    if response is not None:
                        worker._shutdown_stream_socket(response)
                    return
                limit = worker._stream_idle_seconds()
                if limit <= 0:
                    continue
                # 仍在收包：刷新基线，不算空闲
                current = worker._stream_last_chunk_ts
                if current != last_seen:
                    last_seen = current
                    continue
                idle = time.monotonic() - current
                if idle < limit:
                    continue
                # 到点：标记为「空闲中断」，再唤醒阻塞读。顺序不可颠倒——
                # 读线程醒来要看这个标记决定是抛可重试异常还是当正常结束。
                worker._stream_idle_aborted = True
                with worker._stream_lock:
                    resp = worker._current_response
                logger.warning(
                    f"[Stream] 空闲 {idle:.0f}s 超过阈值 {limit:.0f}s（"
                    f"{'已输出' if worker._stream_saw_output else '首字前'}），主动断开连接"
                )
                if resp is None or not worker._shutdown_stream_socket(resp):
                    logger.warning("[Stream] 空闲断开未定位到底层 socket，等读超时兜底")

        thread = threading.Thread(target=_watch, name="stream-idle-watchdog", daemon=True)
        self._stream_watchdog_thread = thread
        thread.start()

    def _stop_stream_idle_watchdog(self) -> None:
        """停看门狗（不清断状态位）。

        状态位（_stream_saw_output / _stream_last_chunk_ts / _stream_idle_aborted）
        不在这里重置：_guarded_stream_iter 的 except 分支还要用它们判断「这次中断
        是不是看门狗干的」以及该报哪个阈值。重置发生在下一轮流式开始时。
        """
        stop_event = getattr(self, "_stream_watchdog_stop", None)
        if stop_event is not None:
            stop_event.set()
        self._stream_watchdog_stop = None
        self._stream_watchdog_thread = None

    def _finish_stream_response(self, response: Any) -> None:
        """在 worker 线程内收尾流式响应（同线程关闭，杜绝跨线程释放）。

        覆盖正常结束 / 取消 / 异常 / 重试前丢弃四条路径，同时消除旧代码
        「流式响应从不 close」导致的 httpx 连接池泄漏。
        """
        with self._stream_lock:
            if self._current_response is response:
                self._current_response = None
            self._stream_abort_pending = False
        self._stop_stream_idle_watchdog()
        try:
            response.close()
        except Exception:
            pass

    def _guard_summary_stream(self, response: Any):
        """独占摘要流直到关闭。取消和超时必须能唤醒与主请求相同的底层阻塞读。"""
        with self._stream_lock:
            self._current_response = response
        try:
            yield from self._guarded_stream_iter(response)
        finally:
            self._finish_stream_response(response)

    def _guarded_stream_iter(self, response: Any):
        """包裹流式迭代：暴露「是否处在底层 read」状态，并吸收取消引发的读异常。"""
        # 取证用：崩溃 dump 里的线程名常与代码直觉不符（见 crash_handler），
        # 记录真实执行线程便于核对「哪个线程在做流式读取」。每次请求都会打，
        # 正常路径无诊断价值，降到 TRACE（崩溃 dump 自带线程名）。
        logger.trace(f"[Stream] 开始流式读取 thread={threading.current_thread().name} cancelled={self._is_cancelled}")
        # 看门狗需要能从 response 里挖出底层 socket；这里重置每轮计时基准。
        self._stream_last_chunk_ts = time.monotonic()
        self._stream_idle_aborted = False
        self._stream_saw_output = False
        self._start_stream_idle_watchdog()
        try:
            it = iter(response)
            while True:
                if self._stream_abort_pending or self._lifetime_expired():
                    return
                self._stream_in_read = True
                try:
                    item = next(it)
                except StopIteration:
                    return
                except Exception:
                    # 看门狗主动 shutdown 引发的中断：与用户取消同路径处理，
                    # 但要在 worker 线程内改成可重试的网络异常（上抛给重试循环），
                    # 否则会被当成「流正常结束」→ 空响应，白白丢掉半截回复。
                    if self._stream_idle_aborted and not (self._stream_abort_pending or self._is_cancelled):
                        raise _make_stream_idle_timeout(self._stream_idle_seconds()) from None
                    # 取消时 shutdown 了底层 socket，读会抛各类底层异常
                    # （httpx.ReadError / ssl.SSLEOFError / OSError ...）。
                    # 这里当作流结束处理，避免用户主动停止被误判成网络故障弹窗。
                    if self._stream_abort_pending or self._is_cancelled:
                        return
                    raise
                finally:
                    self._stream_in_read = False
                # 收到任意事件（含 usage / finish / 工具参数 delta）即视为链路存活
                self._stream_last_chunk_ts = time.monotonic()
                if not self._stream_saw_output:
                    # 「输出已开始」以内容类事件为准：仅 usage/finish 不算（有些网关先发 usage）
                    etype = getattr(item, "type", "")
                    if etype in ("content_delta", "reasoning_delta", "tool_call_begin", "tool_args_delta"):
                        self._stream_saw_output = True
                self.mark_active()  # 流式期间持续打点，避免被 ThreadGuard 误报卡死
                yield item
        finally:
            self._stop_stream_idle_watchdog()

    def get_interrupted_messages(self) -> List[Dict]:
        """
        获取被中断时的消息快照。

        仅保存 worker 本次新增的消息（助理回复 + 工具结果 + 局部流式响应）。
        原有会话消息（含用户输入）已在外部 session 中持久化，不需要重复保存。

        策略：
        1. 以 _current_session_messages 为基线（含原始会话消息 + 已完成的工具迭代消息）
        2. 叠加当前流式生成的局部响应（_build_response_message_sequence）

        Returns:
            整合后的消息列表
        """
        snapshot = list(self._current_session_messages or self.session_messages or [])
        partial_sequence = self._build_response_message_sequence()
        if partial_sequence:
            for msg in partial_sequence:
                if msg not in snapshot:
                    snapshot.append(msg)
        return consolidate_messages(snapshot)

    def _clear_pending_response_state(self):
        """
        清理单轮对话结束后的中间状态。
        在每次 API 调用前和工具执行完成后调用，释放内存。
        """
        # 使用 ChatWorkerState 清理
        self._state.reset_pending_response_state()
        self._sync_state_from_state()
        # [T28 L4] deque 已被换成新空 deque（见 ChatWorkerState.reset_pending_response_state）
        self._chunks_total_len = 0

    def _restore_partial_content_backup(self):
        """
        恢复协议错误重试时备份的流式内容。

        当 is_retryable_protocol 清空了 _response_content_blocks 但重试全部失败后，
        恢复备份让 run() 的 except 块能构建包含已接收内容的 partial 消息，避免内容丢失。
        """
        backup = getattr(self, "_partial_content_backup", None)
        if not backup:
            return
        # 只有在当前 _response_content_blocks 为空时才恢复（避免覆盖重试成功后的新内容）
        if not self._response_content_blocks:
            self._response_content_blocks = backup.get("content_blocks", []) or []
        if not self._response_chunks:
            self._response_chunks = list(backup.get("response_chunks", []) or [])
            # [T28 L4] 恢复路径重建了 chunks，重算计数（低频一次性）
            self._chunks_total_len = sum(len(c) for c in self._response_chunks)
        self._partial_content_backup = None

    def _hook_message_for_other_session(self, msg: Dict) -> bool:
        """该 hook 队列消息是否定向给别的会话（带 _delivery_session_id 且不是本会话）。"""
        if not isinstance(msg, dict):
            return False
        sid = msg.get("_delivery_session_id")
        if not sid:
            return False
        return str(sid) != str(getattr(self, "session_id", "") or "")

    def _has_consumable_hook_messages(self, hook_q) -> bool:
        """队列中是否有本会话可消费的消息（别的会话的定向消息不算）。

        并行会话共用 backend._hook_message_queue：退出前续轮只能由本会话
        自己的消息触发，否则会把别的会话的消息 requeue 后空跑一轮 API。
        """
        try:
            with hook_q.mutex:
                items = list(hook_q.queue)
        except Exception:  # noqa: BLE001 - 探测失败按无消息处理
            return False
        return any(not self._hook_message_for_other_session(m) for m in items)

    def _has_pending_interject(self) -> bool:
        """探测 hook 队列中是否有用户插话（繁忙时插话发送）

        只探测不消费：插话仍由循环顶部的 _inject_pending_hook_messages 正常注入
        对话流。取出的条目按原顺序放回，不改变后续注入顺序。

        Returns:
            True = 队列中至少有一条 _interject 标记的插话消息。
        """
        q = None
        try:
            backend = getattr(self.tool_executor, "_backend", None)
            q = getattr(backend, "_hook_message_queue", None) if backend is not None else None
        except Exception as exc:  # noqa: BLE001
            # worker 未持有 tool_executor（单测最小实例/已清理对象）时属性访问即抛错
            logger.debug(f"[Interject] 取 hook 队列失败: {exc}")
            return False
        if q is None:
            return False
        try:
            with q.mutex:
                for m in q.queue:
                    if not (isinstance(m, dict) and m.get("_interject") is True):
                        continue
                    if not self._hook_message_for_other_session(m):
                        return True
                return False
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[Interject] 探测 hook 队列失败: {exc}")
            return False

    def _abort_retry_for_interject(self):
        """放弃剩余重试，让插话尽快进入对话流

        返回 (None, None) 与取消路径同形：主循环走到 ``if not tool_calls_found`` 的
        完成路径，已接收内容由 _build_response_message_sequence 落库，随后
        _drain_pending_hooks_before_exit 注入插话并续跑一轮。
        """
        # 🛡️ 恢复备份：协议错误重试清空过 _response_content_blocks
        self._restore_partial_content_backup()
        # 通知 UI：重试状态结束，收掉重试动画（续轮开始后自行重新进入流式态）
        self._retry_snapshot = None
        try:
            self.retry_resolved.emit()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[Interject] retry_resolved 发射失败: {exc}")
        return None, None

    @staticmethod
    def _detect_repetitive_tool_loop(messages: List[Dict]) -> Optional[Dict]:
        """
        检测消息列表中最近 N 轮的 assistant tool_calls 是否完全一致（即陷入循环）。

        Qwen/DashScope 服务端会拒绝"连续多轮相同 (name, arguments) 的工具调用"。
        同样的请求序列重试仍会被拒，所以必须在客户端主动检测并终止。

        判断标准（与 qwen 服务端语义对齐）：
        - 比较**内容**：`tool_name` + `arguments`（注意：不是 tool_call_id，id 每轮新生成）
        - 比较**轮次**：连续 N 轮 assistant 消息中，如果 tool_calls 签名（按 name+args 排序后
          拼接的 sha256）完全相同 → 触发循环
        - 中间插入任何**不同的** tool_call → 重置计数（不要求与上一轮完全相同才算重复）

        Args:
            messages: 即将发给 API 的完整消息列表（已 consolidate）

        Returns:
            None 表示未检测到循环；
            Dict 表示检测到循环，含 {"rounds": int, "signature": str,
                                       "tool_calls": List[Dict]} 用于构造友好提示。
        """
        threshold = OpenAIChatWorker._TOOL_LOOP_THRESHOLD

        # 从后往前扫，收集最近的 assistant 消息（含 tool_calls 的）
        recent_assistants: List[Dict] = []
        for msg in reversed(messages):
            if msg.get("role") != "assistant":
                continue
            tool_calls = msg.get("tool_calls")
            if not tool_calls:
                # 普通文本消息不算轮次，跳过（继续往前找）
                continue
            recent_assistants.append(msg)
            if len(recent_assistants) >= threshold:
                break

        if len(recent_assistants) < threshold:
            return None

        # 保留轮数不足时零计算的路径，出现不同签名即可排除循环。
        tool_calls = recent_assistants[0]["tool_calls"]
        signature = OpenAIChatWorker._compute_tool_call_signature(tool_calls)
        for msg in recent_assistants[1:]:
            if OpenAIChatWorker._compute_tool_call_signature(msg["tool_calls"]) != signature:
                return None
        return {"rounds": threshold, "signature": signature, "tool_calls": tool_calls}

    @staticmethod
    def _compute_tool_call_signature(tool_calls: List[Dict]) -> str:
        """
        计算一轮 tool_calls 的稳定签名。

        排序后再 hash，避免 list 顺序差异导致误判。
        arguments 是字符串，标准化空白后再用：
        - 去除 JSON token（`{}` `,` `:` `"`）周围的装饰性空格
        - 但保留字符串 value 内部的空格（如 "hello world"）

        短参数按最近使用顺序淘汰，长参数不进入全局缓存。
        """
        parts = []
        single = len(tool_calls) == 1
        for tc in tool_calls:
            func = tc.get("function") or {}
            name = (func.get("name") or "").strip()
            raw = func.get("arguments") or ""
            args = raw.strip() if isinstance(raw, str) else stdjson.dumps(raw, sort_keys=True, default=str)
            if len(args) <= 8192 and len(name) <= 256:
                part = _cached_tool_part(name, args, single)
                if single:
                    return part
            else:
                part = f"{name}|{_normalize_json_whitespace(args)}"
            parts.append(part)
        parts.sort()
        # 逐项编码，避免同时持有整批拼接文本及其 UTF-8 副本。
        digest = hashlib.sha256()
        for i, part in enumerate(parts):
            if i:
                digest.update(b"\n")
            digest.update(part.encode("utf-8"))
        return digest.hexdigest()

    # [A34] _truncate_repetitive_tool_calls 已拆除：用户裁决「主程序不对上下文
    # 做任何操作」，重复轮次自动裁剪（含插入终止提示）随静默清理路径一并退场；
    # 循环终止由 LoopPolicy STOP 路径承担（_detect_repetitive_tool_loop 保留）。

    def _get_reasoning_content(self) -> str:
        """获取当前的 reasoning_content（从累积的 chunks 合成）"""
        if self._reasoning_chunks:
            return "".join(self._reasoning_chunks)
        return self._reasoning_content

    def cleanup(self):
        """
        彻底清理 worker 的所有缓存数据，防止内存泄漏。
        应该在对话结束后调用。
        """
        # worker 退出后不再复用压缩检查点和投影副本。
        self.__dict__.pop("_request_context", None)
        self._partial_content_backup = None
        # 清理消息引用（非 state 管理的）
        self.messages = []
        self.session_messages = []
        self._current_api_messages = []
        self._current_system_prompt = ""

        # 使用 ChatWorkerState 清理所有状态
        self._state.full_cleanup()
        self._sync_state_from_state()
        # [T28 L4] 与 full_cleanup 换新 deque 对齐
        self._chunks_total_len = 0

        # 清理问题/回答状态
        self._pending_answer = None
        self._question_pending = None
        self._permission_deny_reason = ""

        # 清理会话缓存
        self._current_session_messages = []

        # 清理 HTTP 客户端和流式响应引用
        with self._stream_lock:
            self._http_client = None
            self._cached_api_config = None
            self._current_response = None

        # 🔧 修复：清空 EventBus 订阅者，防止 handler 闭包引用残留
        # 如果不清理，EventBus 的 _handlers 字典中保留所有订阅的 lambda 闭包，
        # 这些闭包捕获了 worker 自身的引用，形成循环引用阻止 GC。
        try:
            if hasattr(self, "_event_bus") and self._event_bus is not None:
                self._event_bus.clear()
                self._event_bus = None
        except Exception:
            pass
        if hasattr(self, "_state") and self._state is not None:
            self._state.event_bus = None

        # 🔧 修复：主动压缩进程堆，让 Python 分配器归还空闲 arena 给 OS
        # 防止 RSS 在多次对话间持续增长不下降
        _compact_process_heap()

    def _close_http_client(self) -> None:
        """在 worker 线程内关闭复用的 HTTP 客户端。

        openai SDK 的 ``SyncHttpxClientWrapper.__del__`` 会同步 ``close()``
        连接池。若 client 引用留到主线程 gc 才析构（cleanup → full_cleanup →
        堆回收），连接关闭就整个跑在主线程上——2026-10-31 运行日志里
        MainThreadWatchdog 抓到的阻塞栈正是这种形状（gc → openai __del__
        → httpx close，最长 695ms）。

        在 run() 的 finally 里调用，把释放留给本 worker 线程；cleanup() 只
        置空引用，不再持有可析构的 client。"""
        with self._stream_lock:
            client = self._http_client
            self._http_client = None
        if client is None:
            return
        try:
            client.close()
        except Exception as e:  # noqa: BLE001 — 关闭失败不影响收尾
            logger.debug(f"[ChatWorker] 关闭 HTTP 客户端失败: {e}")

    # ========== 缓存追踪方法 ==========

    def get_cache_stats(self) -> "AggregatedCacheStats":
        """获取缓存追踪统计"""
        return self._cache_tracker.get_session_stats()

    def get_cache_hit_rate(self) -> float:
        """获取当前缓存命中率"""
        return self._cache_tracker.get_current_hit_rate()

    def get_cache_hit_rate_display(self) -> str:
        """获取格式化的命中率显示"""
        return self._cache_tracker.get_hit_rate_display()

    def reset_cache_stats(self):
        """重置缓存统计"""
        self._cache_tracker.start_session()

    def get_cache_stats_summary(self) -> str:
        """获取缓存统计摘要"""
        return self._cache_tracker.summary()

    def _get_http_client(self, *, native: bool = False) -> Any:
        """
        获取或创建复用的 HTTP 客户端。
        避免每次 API 调用都创建新的客户端。
        """
        # [T22-B1] httpx 延迟化：顶层 import 在启动 critical 泵同步拉起 httpx
        # （~0.3s），仅本函数与异常路径使用，函数内按需加载
        import httpx

        from ...contracts.request_control import proxy_fingerprint

        api_key = str(self.llm_config.get("API_KEY", "") or "")
        base_url = str(self.llm_config.get("API_URL", "") or "")
        # httpx 只在构造时读取系统代理，工具执行期间用户也可能切换代理。
        proxy = proxy_fingerprint()
        # 凭据/端点变更（401 自愈换 token、插件改配置）必须换 client：
        # Authorization 与 base_url 都在构造时固化，沿用旧 client 等于拿旧配置重试。
        # _http_client_key is None = client 非本方法创建（测试/外部注入），不校验直接复用。
        if (
            self._http_client is not None
            and self._http_client_key is not None
            and (
                self._http_client_key != api_key
                or self._http_client_base_url != base_url
                or self._http_client_native != native
                or getattr(self, "_http_client_proxy", None) != proxy
            )
        ):
            self._close_http_client()

        if self._http_client is None:
            # 无 API key 时剥离 Authorization 头（免 key 匿名调用）：
            # - 本地免认证端点（auth=none，如 Ollama）服务端不校验 key
            # - OpenCode 免费模型支持匿名调用，传占位 key 反而 401
            # - 云端认证端点无 key 时服务端返回 401，走现有错误处理
            if native:
                from ...dependencies import model_http

                self._http_client = model_http.build_model_http_client()
            else:
                from ...dependencies import http_client

                self._http_client = http_client.build_openai_client(
                    api_key=api_key,
                    base_url=base_url or None,
                    timeout=httpx.Timeout(600.0, connect=60.0),
                )
            self._http_client_native = native
            self._http_client_proxy = proxy
            self._http_client_key = api_key
            self._http_client_base_url = base_url
        return self._http_client


    # ========== 协议传输器 / 流式接收器（插件化通道）==========

    def _build_auth_headers(self) -> Optional[Dict[str, str]]:
        """认证头唯一组装点（bce Basic 认证 + 服务商伪装头）。

        原散落在 _build_api_request_kwargs（chat）与 _build_responses_kwargs（responses）
        各一份，现收敛至此，供两条通道与 transport 插件共用（transport 不重复实现）。
        """
        headers: Dict[str, str] = {}
        api_key = str(self.llm_config.get("API_KEY", "") or "")
        if str(self.llm_config.get("认证方式", "bearer") or "bearer") == "bce":
            import base64

            b64_auth = base64.b64encode(f"{api_key}:{api_key}".encode()).decode()
            headers["Authorization"] = f"Basic {b64_auth}"
        provider_headers = self._provider_extra_headers()
        if provider_headers:
            headers.update(provider_headers)
        return headers or None

    def _get_chat_transport(self, transport_id: Optional[str] = None):
        """解析 chat/completions 使用的 transport（TransportRegistry 按 id 解析，缺省默认）。

        transport_id：协议入口手选值（transport:<id> 去前缀后的 id）。None = 自动
        （adapter flags / 注册表默认 openai_chat）。每次调用现取注册表并做每 worker 包装，不缓存插件实例：
        1) 注册表单例会被热重载整体替换（注销旧→注册新），缓存会跨周期持有
           已注销实例——旧实例上的 client_factory 指向本 worker 连接池，热重载后
           继续使用等于把两个周期的连接池混用，新标签页建池会让其他窗口飞行中的
           流式连接被抽池（ReadError → 对话概率性中断）。
        2) 注册表 resolve 是锁内字典查询，每轮现取零成本。
        注入用轻量 wrapper 承载（闭包捕获 self），不写回插件单例——单例被多
        worker 共享时逐实例注入会互相覆盖 client_factory。
        """
        from ...registries.transport_registry import TransportRegistry

        # 测试注入点：与 _stream_sink_override 同模式。a6946c9f5 插件化搬迁时
        # 该读取点曾丢失，retry 组测试挂载的 FakeChatTransport 因此失效（2026-11-07 恢复）。
        injected = self.__dict__.get("_chat_transport")
        if injected is not None:
            return injected

        transport = TransportRegistry.get_instance().resolve(transport_id)
        if transport is None:
            raise RuntimeError("未注册 chat/completions 传输器（system-transports 插件未启用），无法发起对话请求")

        class _WorkerBoundTransport:
            """每 worker 独享视图：client/cap 逐请求传入，不写共享插件实例。

            注册表返回的 transport 是**进程级共享实例**。历史上 worker 把本 worker 的
            client_factory 写进该实例（set_client_factory）后再调用 create_stream，
            并发 worker 会互相覆盖：A 写完 B 写，A 的请求随即用上 B 的连接池
            （base_url 指向 B 的服务商），表现为「模型名与端点错配」的 400
            （实测 MiniMax 端点收到 glm-5.3-flash、智谱端点收到 MiniMax-M3）。
            现改为经 create_stream(client=..., cap_max_tokens=...) 传递——与实例无关，
            无竞态窗口。
            """

            def __init__(self, impl, worker):
                self._impl = impl
                self._worker = worker
                self.id = getattr(impl, "id", "openai_chat")
                self.supports_streaming = getattr(impl, "supports_streaming", True)
                sink_id = getattr(impl, "sink_id", None)
                if sink_id is not None:
                    self.sink_id = sink_id

            def supports_streaming_for(self, llm_config):
                probe = getattr(self._impl, "supports_streaming_for", None)
                if callable(probe):
                    return bool(probe(llm_config))
                return self.supports_streaming

            def create_stream(self, llm_config, messages, tools=None, auth_headers=None, api_messages=None):
                impl = self._impl
                if _accepts_per_request_client(impl.create_stream):
                    # 首选路径：资源逐请求传入，与共享实例无关，零竞态窗口
                    options = {}
                    backend = getattr(getattr(self._worker, "tool_executor", None), "_backend", None)
                    observe = getattr(backend, "capture_model_input", None)
                    if getattr(impl, "supports_input_capture", False):
                        sid = getattr(self._worker, "session_id", "")
                        tracker = getattr(self._worker, "_cache_tracker", None)

                        def capture(body):
                            if isinstance(tracker, CacheHitRateTracker):
                                tracker.observe_request(sid, self.id, llm_config, body)
                            if callable(observe):
                                observe(sid, self.id, body)

                        options["request_observer"] = capture
                    return impl.create_stream(
                        llm_config,
                        messages,
                        tools=tools,
                        auth_headers=auth_headers,
                        api_messages=api_messages,
                        client=(
                            self._worker._get_http_client(native=True)
                            if getattr(impl, "native_http_client", False) is True
                            else self._worker._get_http_client()
                        ),
                        cap_max_tokens=self._worker._cap_max_output_tokens,
                        **options,
                    )
                # 兼容路径：仅支持 set_* 注入的旧实现。浅拷贝出本请求私有实例再注入，
                # 写入不外溢到共享单例（浅拷贝安全：transport 只持有标量回调属性）。
                import copy as _copy

                impl = _copy.copy(impl)
                if hasattr(impl, "set_client_factory"):
                    impl.set_client_factory(self._worker._get_http_client)
                if hasattr(impl, "set_cap_max_tokens"):
                    # 必需：上游 max_tokens 硬限定各不相同（如 MiniMax [1,131072]），
                    # 不钳制时用户配置的极值直接透传会被 400 拒（错误码 1210）
                    impl.set_cap_max_tokens(self._worker._cap_max_output_tokens)
                return impl.create_stream(
                    llm_config, messages, tools=tools, auth_headers=auth_headers, api_messages=api_messages
                )

            def classify_error(self, error_str):
                probe = getattr(self._impl, "classify_error", None)
                return probe(error_str) if callable(probe) else None

        return _WorkerBoundTransport(transport, self)

    def _transport_supports_streaming(self, transport) -> bool:
        """读 transport 的流式能力声明（不再按模型名硬编码）。

        优先调用 supports_streaming_for(llm_config)（模型级判定，可选能力），
        回退类属性 supports_streaming；都缺失时默认 True（保守：SDK 默认流式）。
        """
        if transport is None:
            return True
        probe = getattr(transport, "supports_streaming_for", None)
        if callable(probe):
            try:
                return bool(probe(self.llm_config))
            except Exception as exc:
                logger.warning(f"[Transport] supports_streaming_for 异常，按流式处理: {exc!r}")
                return True
        return bool(getattr(transport, "supports_streaming", True))

    def _verify_sink_pairing(self, transport) -> None:
        """校验 transport 声明的 sink_id 已注册（④：防静默用错 sink 解析响应）。

        transport 声明了 sink_id 却未注册对应 sink 时，resolve 会静默回退默认 sink
        （openai_chat）——若该协议响应形态不同，解析会错得很隐蔽。此处提前告警。
        未声明 sink_id 时正常（走默认配对），不告警。
        """
        if transport is None:
            return
        sink_id = getattr(transport, "sink_id", None)
        if not sink_id:
            return
        try:
            from ...registries.stream_sink_registry import StreamSinkRegistry

            registered = StreamSinkRegistry.get_instance().sinks()
            if sink_id not in registered:
                logger.warning(
                    f"[Transport] transport {getattr(transport, 'id', '?')!r} 声明的 sink_id={sink_id!r} 未注册，"
                    f"将回退默认 sink 解析响应——若协议形态不同会解析错误，请确认配套 sink 插件已启用"
                )
        except Exception as exc:
            logger.debug(f"[Transport] sink 配对校验跳过: {exc!r}")

    def _get_stream_sink(self, transport=None):
        """解析流式接收器：transport 可声明 sink_id，缺省走注册表默认实现。"""
        override = self.__dict__.get("_stream_sink_override")
        if override is not None:
            return override  # 测试注入点（不经注册表，避免 session 级 warmup 顺序干扰）
        sink_id = getattr(transport, "sink_id", None) if transport is not None else None
        from ...registries.stream_sink_registry import StreamSinkRegistry

        sink = StreamSinkRegistry.get_instance().resolve(sink_id)
        if sink is None:
            raise RuntimeError("未注册流式接收器（system-stream-sinks 插件未启用），无法解析响应流")
        return sink

    def _consume_stream_via_sink(self, response, transport=None, token_update_callback=None):
        """消费 transport 产出的 StreamEvent 流（sink 插件驱动状态机）。

        与旧 _process_response 的职责边界一致：本方法只做「准备 ctx → 调 sink → 异常透传」，
        流式状态机（含全部历史修复）在 sink 内。
        """
        from .stream_sink_context import StreamSinkContext

        sink = self._get_stream_sink(transport)
        # 每次请求独立持有，避免 worker → ctx → worker/末次响应环留住连接池和历史。
        ctx = StreamSinkContext(self)
        ctx.bind(
            response=response,
            stream=bool(self.__dict__.get("stream", True)),
            token_update_callback=token_update_callback,
        )
        return sink.consume(self._guarded_stream_iter(response), ctx)


    def provide_answer(self, answer: str):
        self._pending_answer = answer
        self._answer_event.set()

    def set_session_permission_cache(self, tool_name: str, allowed: bool = True):
        """设置会话级权限缓存（本次会话允许）"""
        if allowed:
            self._permission_cache.allow_session(tool_name)
        else:
            self._permission_cache.deny(tool_name)

    def approve_permission(self, tool_call_id: str, auto_allow: bool = False, session_allow: bool = False):
        if self._permission_pending and self._permission_pending.get("tool_call_id") == tool_call_id:
            tool_name = self._permission_pending.get("tool_name", "")
            if auto_allow:
                self._permission_cache.allow_round(tool_name)
            if session_allow:
                self._permission_cache.allow_session(tool_name)
            self._permission_approved = True
            self._permission_pending = None
            self._permission_event.set()  # P5：唤醒等待循环
        else:
            # id 不匹配时原实现静默不改状态 → 与等待循环组合成"永久阻塞"，
            # 且日志无任何证据。显式告警让该失败模式可观测（S2）
            logger.warning(
                f"[Permission] approve 决策被丢弃：id 不匹配 got={tool_call_id} "
                f"expected={(self._permission_pending or {}).get('tool_call_id')}"
            )

    def deny_permission(self, tool_call_id: str, reason: str = ""):
        if self._permission_pending and self._permission_pending.get("tool_call_id") == tool_call_id:
            self._permission_approved = False
            self._permission_deny_reason = reason or ""
            self._permission_pending = None
            self._permission_event.set()  # P5：唤醒等待循环
        else:
            logger.warning(
                f"[Permission] deny 决策被丢弃：id 不匹配 got={tool_call_id} "
                f"expected={(self._permission_pending or {}).get('tool_call_id')}"
            )

    def _agent_step(self, has_tools: bool, context_tokens: int):
        """只投影调用标识和用量数字，避免把可变的供应商详情或原始工具参数交给插件。"""
        from ...contracts.agent_runtime import AgentStep

        usage = {k: v for k, v in (self._last_usage or {}).items() if isinstance(v, (int, float))}
        if not has_tools:
            return AgentStep("answer", usage=usage, context_tokens=context_tokens)
        calls = tuple(
            (str(call.get("id") or key), str((call.get("function") or {}).get("name") or ""))
            for key, call in (self._current_tool_calls or {}).items()
        )
        return AgentStep("tools", calls, usage, context_tokens)

    def _drive_agent_runtime(self, turn) -> None:
        """插件只拥有本轮驱动权。中途异常交给 run 保存部分回复，绝不重试整个回合。"""
        from ...registries.agent_runtime_registry import BUILTIN

        if getattr(self, "_agent_turn", None) is not None:
            raise RuntimeError("同一工作线程已有运行中的主对话")
        runtime = getattr(self, "agent_runtime", None) or BUILTIN
        self._agent_turn = turn
        self._runtime_strategy = None
        from .runtime_audit import active_turn

        token = active_turn.set(turn) if runtime is not BUILTIN else None
        try:
            runtime.run(turn)
            if not turn.done and not turn.cancelled:
                raise RuntimeError(f"运行时 {runtime.id} 在回合结束前退出")
        except Exception:
            if not turn.done:
                raise
            # 完成回调已发出。插件退出时的错误不能再次落库或触发第二个终态。
            logger.exception(f"[AgentRuntime] {runtime.id} 在回合结算后退出异常")
        finally:
            if token is not None:
                active_turn.reset(token)
            self._agent_turn = None
            self._runtime_strategy = None
            turn.close()

    def run(self):
        from ...contracts.agent_runtime import AgentStep, AgentTurn
        from ..context.activity import handoff_content_from_message
        from ...dependencies import turn_snapshot
        from ...session_events import TurnEvents

        ticket = getattr(self, "_session_ticket", None)
        self._session_events = TurnEvents(getattr(self, "session_id", None), ticket=ticket)
        get_workdir = getattr(getattr(self, "tool_executor", None), "get_workdir", None)
        self._turn_snapshot = turn_snapshot.TurnSnapshots.start(get_workdir()) if callable(get_workdir) else None
        try:
            if self._session_events.rejected:
                self._emit_with_callback("finished_with_content", self.finished_with_content, "")
                return
            current_messages = self.messages.copy()
            current_session_messages = list(self.session_messages)
            self._current_session_messages = list(current_session_messages)
            self._emit_compaction_status(self._last_compaction_state)
            for msg in reversed(current_session_messages):
                if msg.get("role") == "assistant":
                    break
                if msg.get("_handoff_received") and msg.get("_hook_event") == "SessionStart":
                    event = {"kind": "handoff"}
                    handoff_content = handoff_content_from_message(msg)
                    if handoff_content:
                        event["content"] = handoff_content
                    self._publish_context_activity(event)
                    break
            self.full_response = ""
            self._prev_stophook_response = None
            self._reasoning_content = ""
            # 工具的「本轮收尾」请求（update_handoff switch=true 的 handoff_switch 标记）
            self._end_turn_requested = False
            # 开始新对话时，清理所有中间状态
            self._clear_pending_response_state()
            # 🛡️ 防御性清理：移除可能来自上次取消/中断的 orphaned tool_calls
            # （assistant 有 tool_calls 但无对应 tool result）。整次请求投影的插件在副本上自行配对。
            from ...registries.context_policy_registry import ContextPolicyRegistry

            if not ContextPolicyRegistry.get_instance().projects_requests():
                current_messages, _ = self._fix_tool_result_order(current_messages)
                if current_session_messages is not current_messages:
                    current_session_messages, _ = self._fix_tool_result_order(current_session_messages)
            self._current_session_messages = list(current_session_messages)
            # 🔗 注入落点绑定：注入必须写进本轮真正送 API 的列表（responses 通道
            # 只用 messages 重新序列化，不读 chat 形态 api cache），而各注入调用点
            # 手里的列表各不相同，靠调用点自己传必漏。在此绑定一次，注入出口统一写。
            from .prompt_feedback import remember_feedback, restore_feedback

            try:
                current_messages = restore_feedback(self, current_messages)
            except Exception as exc:
                logger.debug(f"[PromptCache] 跳过历史工具反馈: {type(exc).__name__}")
            self._live_messages = current_messages
            self._live_session_messages = current_session_messages

            # 用当前消息初始化 API 缓存（使 _inject_pending_hook_messages 能正确追加）
            # state 同步由 _set_api_messages_cache 统一负责（唯一写入口）
            self._set_api_messages_cache(self._serialize_for_api(current_messages).messages)
            self._api_messages_built = False
            self._accumulated_tokens = 0  # 重置 token 累加，每个新的对话从零开始

            # 开始新对话时，清理 round 缓存，但保留 session 缓存
            self._permission_cache.clear_round()
            window = ContextWindow(self.llm_config)

            # [MEM] 启动快照
            self._mem_snapshot("start", msg_count=len(current_messages), session_count=len(current_session_messages))

            # LoopPolicy：每轮循环计数（默认策略不限轮数 → 零行为变化）
            self._loop_round_count = 0
            # [WorkerLifetime] 总寿命起点与续轮计数（守卫见 _worker_lifetime_reason）
            self._run_started_at = time.monotonic()
            self._continuation_count = 0
            progress = ToolProgress()
            blocked_signature = None
            blocked_replays = 0

            # 仅闭包持有会话、原始参数和已审批目标。运行时只决定下一步，不能替换待执行的调用。
            phase = ""
            interject_tool_results = review = evidence = events = None

            def infer() -> AgentStep | None:
                nonlocal phase, interject_tool_results, review, evidence, events, blocked_signature
                # [ThreadGuard] 每轮开头打活动点：主循环推进 = 线程在干活（不是卡死），
                # 不能拿 WorkerLifetime 的 `_run_started_at` 当活动判据（它只在起点写一次）。
                self.mark_active()
                if self._is_cancelled:
                    return
                if self.isInterruptionRequested():
                    return

                # LoopPolicy：轮数上限（默认策略不限 → 零行为变化）
                if self._check_loop_round_limit():
                    self._fail_limit(current_session_messages, "budget_exhausted", "已达到最大循环轮数")
                    return

                if self._stop_if_over_limit(current_session_messages):
                    return

                # 每次 API 调用前：1. 清理中间状态  2. 检查压缩
                self._clear_pending_response_state()

                # [MEM] API 调用前
                self._mem_snapshot(
                    "before_api_call",
                    msg_count=len(current_messages),
                    api_cache=len(self._api_messages_cache) if self._api_messages_cache else 0,
                    session_count=len(current_session_messages),
                )

                # 保留完整历史；只在当前请求提示模型。显式 STOP 仍立即生效。
                loop_hint = ""
                loop_detected = OpenAIChatWorker._detect_repetitive_tool_loop(current_messages)
                if loop_detected:
                    from ...contracts.loop_policy import LoopDecision, LoopState

                    try:
                        _lp_decision = self._loop_policy().should_continue(
                            LoopState(
                                round_count=self._loop_round_count,
                                repetitive_loop_detected=True,
                                unchanged_tool_rounds=progress.rounds,
                            )
                        )
                    except Exception as exc:
                        # 异常安全：策略 should_continue 拖异常时回退 CONTINUE 维持现状
                        logger.warning(f"[LoopPolicy] should_continue 调用异常（重复循环门控），回退 CONTINUE: {exc!r}")
                        _lp_decision = LoopDecision.CONTINUE
                    if _lp_decision is LoopDecision.STOP:
                        self._fail_limit(current_session_messages, "loop_stalled", "循环策略已停止重复工具调用")
                        return
                    if _lp_decision is LoopDecision.WARN:
                        advice = "请检查上次结果，避免原样重试。" if progress.rounds == 3 else "请分析原因，改用其他参数或方法。"
                        loop_hint = f"连续 {progress.rounds} 轮工具调用和结果相同。{advice}"
                    elif _lp_decision is LoopDecision.REDIRECT and not blocked_signature:
                        blocked_signature = loop_detected["signature"]
                        loop_hint = (
                            f"连续 {progress.rounds} 轮工具调用和结果相同，原样重试将被拦截。"
                            "请换方案继续；若无法推进，说明已完成的工作和阻碍。"
                        )

                # 消费队列中的 PostToolUse 等 hook 消息（来自 tool_executor）
                boundary = len(current_session_messages)
                self._inject_pending_hook_messages(session_messages_target=current_session_messages)
                if any(
                    m.get("_subagent_mail") or m.get("_hook_event") == "TeamMail"
                    for m in current_session_messages[boundary:]
                ):
                    # 先提交工具之后、下一段输出之前的准确位置。跨线程回调不能引用后续仍在增长的列表。
                    self._emit_with_callback(
                        "finished_with_messages", self.finished_with_messages, list(current_session_messages)
                    )

                # 工具返回时设置可能已变动。投影和发送前校验共用新窗口。
                self.llm_config = window.refresh(self.llm_config)
                # ====== PreAssistantMessage hook：每次 API 调用前触发 ======
                self._trigger_worker_hook(
                    "PreAssistantMessage",
                    current_messages,
                    current_session_messages,
                )

                # 使用 API 消息缓存（首次会重建，后续复用）
                # usage 必须按 API 调用隔离，避免当前轮缺失 usage 时误用上一轮结果。
                if self._session_events.before_request(self, current_messages):
                    self._emit_with_callback("finished_with_content", self.finished_with_content, self.full_response)
                    return
                if loop_hint:
                    from ...session_events import context_messages

                    notes = [dict(m, _turn_steering=True) for m in context_messages("loop-policy", loop_hint)]
                    current_messages.extend(notes)
                    self._append_to_api_cache(notes)
                self._last_usage = None
                self._state.session.last_usage = None
                self._last_context_token_count = 0
                self._projected_usage = None
                # 单次 LLM 调用计时（含重试与流式处理）。先清零：若本次未走
                # API 调用就构建消息，不会误用上一轮的耗时。
                self._last_llm_elapsed_ms = 0.0
                self._last_ttft_ms = 0.0
                # 明确的文本读取或符号查找可直接进入工具循环。只省去模型选工具的一次往返，
                # 仍走权限、插话、Hook、结果投影和持久化。该轮没有模型用量或首字计时。
                self._read_batch = None
                if (
                    self._loop_round_count == 1
                    and not self._stop_hook_active
                    and resolve_context_budget(self.llm_config) >= 16384
                ):
                    from ...dependencies import explicit_reads

                    self._read_batch = explicit_reads.queue_reads(self, current_messages)
                strategy = self._runtime_strategy
                # 插件自建请求只使用执行驱动、租约与本轮审计，不从历史提示推导补写或额外请求。
                if (
                    strategy is None
                    and not getattr(self, "runtime_isolated", False)
                    and hasattr(self._runtime_audit(), "plan")
                ):
                    from .runtime_strategy import Strategy

                    strategy = self._runtime_strategy = Strategy(self._runtime_audit())
                    strategy.restore_batches(current_messages)
                    eligible = (
                        not self._read_batch and self._loop_round_count == 1 and not self._stop_hook_active
                        and resolve_context_budget(self.llm_config) >= 16384
                    )
                    if strategy.begin(self, eligible=eligible) and eligible:
                        from ...dependencies import explicit_reads

                        self._read_batch = explicit_reads.queue_reads(self, current_messages, compound=True)
                        if not self._read_batch:
                            strategy.fallback()
                if strategy and (self._has_pending_interject() or self._stop_hook_active):
                    strategy.invalidate()
                review = getattr(self._session_events, "review", None)
                evidence = getattr(self._session_events, "evidence", None)
                if self._read_batch:
                    held = False
                    tool_calls_found, tool_args_pending = True, False
                else:
                    _llm_t0 = time.monotonic()
                    held = not self._stop_hook_active and bool(
                        (strategy and strategy.needs_check())
                        or (review and review.needs_proof(self._session_events))
                        or (evidence and evidence.needs_check(self._session_events, self))
                    )
                    self._hold_delivery = held
                    try:
                        tool_calls_found, tool_args_pending = self._make_api_call(current_messages, use_cache=True)
                    finally:
                        self._hold_delivery = False
                    self._last_llm_elapsed_ms = round((time.monotonic() - _llm_t0) * 1000, 1)
                if self._is_cancelled:
                    self._cancel_with_stop_hook(current_messages, current_session_messages)
                    return
                # 请求返回时再次核对预算，过期后不再启动有副作用的工具。
                if self._stop_if_over_limit(current_session_messages):
                    return
                # 请求进行期间用户可能插话。当前响应即便返回了工具调用，也不再
                # 启动新一轮工具执行，而是补齐取消结果后由下一轮请求响应插话。
                interject_tool_results = None
                events = self._session_events
                events.had_tools |= bool(tool_calls_found)
                reason = ""
                if events.state and not self._read_batch:
                    reason = events.emit("usage", usage=self._last_usage, stats=self._cache_tracker.get_last_stats(),
                                         has_tools=bool(tool_calls_found))
                if tool_calls_found and evidence and evidence.readback and not self._stop_hook_active:
                    from ...dependencies import explicit_reads

                    self._read_batch = explicit_reads.verified_readback(self, evidence.readback)
                    evidence.readback = ""
                if (
                    tool_calls_found and not self._stop_hook_active and not self._has_pending_interject()
                    and (
                        (evidence and evidence.repair and not self._read_batch)
                        or (review and (review.rewrite or (review.resume and review.unsafe_retry)))
                    )
                ):
                    # 抄录纠正或补步受阻后只允许改答复，模型再次发起调用也不能重放操作。
                    self._skip_tool_calls_for_interject("仅核对已有结果，跳过重复调用")
                    self._clear_pending_response_state()
                    notice = (evidence and evidence.repair) or (
                        "补步受阻，无法确认任务完成，已停止后续调用。"
                        if review and review.resume else "未能核实指定字段的原值，本次没有重复执行操作。"
                    )
                    self._response_chunks.append(notice)
                    self._response_content_blocks.append({"type": "text", "text": notice})
                    tool_calls_found = tool_args_pending = False
                if tool_calls_found and events.allowed_tools is not None and not events.steering:
                    if all(tc["function"]["name"] in events.allowed_tools for tc in self._current_tool_calls.values()):
                        reason = ""
                    else:
                        reason = "会话扩展已限制可用工具"
                if tool_calls_found and events.steering:
                    interject_tool_results = self._skip_tool_calls_for_interject("会话上下文已更新")
                    tool_args_pending = False
                elif tool_calls_found and reason:
                    interject_tool_results = self._skip_tool_calls_for_interject(reason)
                    self._end_turn_requested = True
                    tool_args_pending = False
                elif tool_calls_found and self._has_pending_interject():
                    logger.info("[Interject] 收到用户插话，跳过当前响应请求的工具执行")
                    if strategy:
                        strategy.invalidate()
                    interject_tool_results = self._skip_tool_calls_for_interject()
                    tool_args_pending = False
                # ====== 实时上下文占用更新（每轮 API 调用后）======
                # 优先用 API 返回的精确 prompt_tokens，没有则估算
                from_api = False
                if self._last_usage and self._last_usage.get("prompt_tokens", 0) > 0:
                    ctx_count = self._last_usage["prompt_tokens"]
                    from_api = True
                    if request_context := self.__dict__.get("_request_context"):
                        request_context.prompt_tokens = ctx_count
                        # 工具循环内由 RequestContext 自身续算，收尾才为下一轮保存计量边界。
                        if not tool_calls_found and request_context.cache.get("active"):
                            self.context_checkpoint.emit(request_context.measured_checkpoint(current_messages))
                elif request_context := self.__dict__.get("_request_context"):
                    ctx_count = request_context.estimated_tokens
                    if not tool_calls_found and "prompt_usage" in request_context.cache:
                        # 本轮服务商未返回计量，下一轮不能误用更早请求的计量边界。
                        checkpoint = {k: v for k, v in request_context.cache.items() if k != "prompt_usage"}
                        self.context_checkpoint.emit(checkpoint)
                else:
                    try:
                        model_name = str(self.llm_config.get("model", "") or "gpt-4")
                        # 传入 tools=self.tools，与上下文圆环快照的口径一致
                        # （快照走 count_messages_tokens(..., tools=available_tools)，会含工具定义 tokens；
                        #  这里漏传 tools 会让卡片底部的 fallback 估值缺掉工具定义，与圆环对不上）
                        # ratio：本地估算校正系数（服务商能力 > app.config 覆盖 > 模型名兜底），
                        # 修正 MiniMax 等不返 usage 厂商的本地估算比真实值高约 2 倍的问题。
                        from ..modelmeta.provider_profile import resolve_token_ratio

                        ctx_count = base_tokens.count_messages_tokens(
                            current_messages,
                            model=model_name,
                            tools=self.tools,
                            ratio=resolve_token_ratio(self.llm_config, model_name),
                        )
                    except (ValueError, TypeError, RuntimeError):
                        ctx_count = 0
                # 请求发出后用户也可能调整窗口，避免旧分母覆盖界面并传给本轮工具。
                self.llm_config = window.refresh(self.llm_config)
                budget = resolve_context_budget(self.llm_config)
                self._last_context_token_count = ctx_count
                self._projected_usage = (ctx_count, budget) if ctx_count > 0 and budget > 0 else None
                if ctx_count > 0 and budget > 0:
                    self.context_updated.emit(ctx_count, budget, from_api)
                # ==============================================
                if tool_calls_found and tool_args_pending:
                    # 🛡️ continue 之前检查取消状态，否则 while 循环直接退出绕过保存
                    if self._is_cancelled:
                        self._cancel_with_stop_hook(current_messages, current_session_messages)
                        return
                    return AgentStep("retry")
                if self._is_cancelled:
                    self._cancel_with_stop_hook(current_messages, current_session_messages)
                    return

                # [MEM] API 返回后
                self._mem_snapshot(
                    "after_api_call",
                    tool_calls_found=tool_calls_found,
                    tool_args_pending=tool_args_pending,
                    resp_chunks=len(self._response_chunks),
                    resp_blocks=len(self._response_content_blocks),
                    msg_count=len(current_messages),
                )

                if held:
                    draft = "".join(self._response_chunks)
                    answer = draft
                    if (
                        not tool_calls_found
                        and not self._has_pending_interject()
                        and not events.steering
                        and events.allowed_tools is None
                        and not reason
                        and not events.closed
                    ):
                        if evidence:
                            answer = evidence.check(events, self, draft)
                        elif review:
                            answer = review.check(events, draft)
                        if strategy and answer is not None and answer == draft and not events.steering:
                            answer = strategy.check(events, answer)
                        if self._is_cancelled:
                            self._cancel_with_stop_hook(current_messages, current_session_messages)
                            return
                        if self._stop_if_over_limit(current_session_messages):
                            return
                        if answer is None:
                            # 不把被拒草稿拼入 API 缓存、会话或 Stop hook。下轮仍走正常预算和审批。
                            self._continuation_count = getattr(self, "_continuation_count", 0) + 1
                            return AgentStep("retry")
                        if evidence and evidence.activity:
                            self._publish_context_activity(evidence.activity)
                        if answer != draft:
                            self._response_chunks.clear()
                            self._response_chunks.append(answer)
                            self._response_content_blocks.clear()
                            self._response_content_blocks.append({"type": "text", "text": answer})
                            self._chunks_total_len = len(answer)
                    if answer:
                        self._emit_with_callback("content_received", self.content_received, answer)

                phase = "process" if tool_calls_found else "final"
                if self._stop_hook_active:
                    phase = "stop_continuation"
                self.output_phase_finished.emit(phase)

                return self._agent_step(tool_calls_found, ctx_count)

            def finish() -> bool | None:
                nonlocal blocked_signature, blocked_replays
                blocked_signature, blocked_replays = None, 0
                progress.record([])
                response_sequence = self._build_response_message_sequence()
                current_messages.extend(response_sequence)
                current_session_messages.extend(self._context_display_sequence(response_sequence, phase))
                self._current_session_messages = list(current_session_messages)
                # 更新 API 消息缓存：追加响应消息
                self._append_to_api_cache(response_sequence)
                # 性能优化：在发送前才合成完整响应字符串
                self.full_response = "".join(self._response_chunks)
                # 🔧 Stop hook 续命恢复：prepend 上次保存的响应文本
                # 当 Stop hook 注入消息导致续命时（_stop_hook_active=True），
                # _prev_stophook_response 保存了上一轮（续命前）的完整响应文本。
                # 在此 prepend 到本轮新生成的响应之前，避免内容丢失。
                if self._stop_hook_active:
                    prev_resp = getattr(self, "_prev_stophook_response", None)
                    if prev_resp:
                        self.full_response = prev_resp + self.full_response
                        self._prev_stophook_response = None

                # ====== PostAssistantMessage hook：assistant 响应后触发 ======
                self._trigger_worker_hook(
                    "PostAssistantMessage",
                    current_messages,
                    current_session_messages,
                    extra_context={"assistant_response": self.full_response},
                )

                # ====== Stop hook：正常完成退出循环前触发 ======
                # Stop hook 通过正常的 hook 消息注入（add_to_context=True）来决定
                # 是否继续工具迭代，不再依赖 block 决策：
                #   - 第一次 Stop 触发时 _stop_hook_active=False
                #   - 如果 Stop hook 向消息列表注入了内容，_stop_hook_active 翻转为 True，
                #     继续一轮让 LLM 看到注入的消息并响应
                #   - 重跑出来的 Stop 时 _stop_hook_active=True，直接跳过 hook 执行、
                #     放行退出，避免重复注入消息
                # 这限制了续命最多 1 次，避免无限循环。
                if not self._stop_hook_active:
                    # 第一次 Stop：正常触发 hook
                    stop_extra_ctx = {
                        "stop_hook_active": self._stop_hook_active,
                        "last_assistant_message": self.full_response,
                        "reason": "completed",
                    }
                    # 记录 Stop hook 触发前的消息数，用于检测是否有 hook 消息注入
                    before_stop_count = len(current_messages)
                    self._trigger_worker_hook(
                        "Stop",
                        current_messages,
                        current_session_messages,
                        extra_context=stop_extra_ctx,
                    )

                    # 检查 Stop hook 是否有消息注入到消息列表（通过正常的 add_to_context 机制）
                    # 如果有注入且未触发过续命（_stop_hook_active=False），则继续一轮工具迭代
                    stop_injected = len(current_messages) - before_stop_count
                    if stop_injected > 0:
                        # LoopPolicy 门控：策略拒绝续命则直接走完成路径（默认策略恒 CONTINUE → 零行为变化）
                        from ...contracts.loop_policy import LoopDecision, LoopState

                        try:
                            _lp_decision = self._loop_policy().should_continue(
                                LoopState(round_count=self._loop_round_count, stop_hook_injected=True)
                            )
                        except Exception as exc:
                            # 异常安全：策略 should_continue 拖异常时回退 CONTINUE 维持现状
                            logger.warning(
                                f"[LoopPolicy] should_continue 调用异常（Stop hook 门控），回退 CONTINUE: {exc!r}"
                            )
                            _lp_decision = LoopDecision.CONTINUE
                        if _lp_decision is LoopDecision.STOP:
                            # 策略拒绝续命 → 直接走完成路径（默认策略恒 CONTINUE → 不进入）
                            # 对齐正常完成路径（约 :1850-1857）的四行式信号序列
                            logger.warning("[LoopPolicy] 策略拒绝 Stop hook 续命，走完成路径")
                            self._emit_with_callback(
                                "finished_with_messages",
                                self.finished_with_messages,
                                current_session_messages,
                            )
                            final_response = self.full_response
                            self._clear_pending_response_state()
                            self._emit_with_callback(
                                "finished_with_content",
                                self.finished_with_content,
                                final_response,
                            )
                            return
                        if _lp_decision is LoopDecision.CONTINUE:
                            self._continuation_count = getattr(self, "_continuation_count", 0) + 1
                            # 1. 翻转 _stop_hook_active：下一轮 Stop 时直接跳过 hook 执行
                            self._stop_hook_active = True
                            # 2. 发射 finished_with_messages 让 UI 看到注入的消息（可选）
                            self._emit_with_callback(
                                "finished_with_messages",
                                self.finished_with_messages,
                                current_session_messages,
                            )
                            logger.info(
                                f"[Stop hook] {stop_injected} message(s) injected via hook, force continuation."
                            )
                            # 🔧 修复：保存本轮 full_response，避免 next round 被覆盖
                            # _clear_pending_response_state 会清空 _response_chunks，
                            # 下一轮 API 调用后 full_response 仅保留新文本，上一轮文本丢失。
                            self._prev_stophook_response = self.full_response
                            # 3. 清理 pending state 后回到 while 顶部重跑 API
                            self._clear_pending_response_state()
                            return True

                # 真正结束：重置状态
                self._stop_hook_active = False

                # ★ 退出前 hook 队列收尾：非空则注入并续跑一轮，防止用户插话 /
                # TeamMail / SubAgentFinished 等消息孤儿化（详见方法 docstring）。
                # 返回 False（队列空或策略拒绝续轮）时方法内部已按 T23 以
                # include_team_mail=False 兜底消费，TeamMail 保持 pending。
                if self._drain_pending_hooks_before_exit(current_session_messages):
                    self._continuation_count = getattr(self, "_continuation_count", 0) + 1
                    if self._stop_if_over_limit(current_session_messages):
                        return
                    self._clear_pending_response_state()
                    return True

                if not self._is_cancelled and (
                    getattr(self._session_events, "_quality_latest", None)
                    or getattr(self._session_events, "_task_path", None)
                ):
                    from ...dependencies import capability_quality

                    capability_quality.deliver(self._session_events, current_session_messages, self.full_response)
                self._emit_with_callback(
                    "finished_with_messages", self.finished_with_messages, current_session_messages
                )
                # 🔧 修复：先保存 full_response，再清理状态（_clear_pending_response_state
                # 内部的 _sync_state_from_state 会用 state 中的旧值覆盖 self.full_response）
                final_response = self.full_response
                if audit := self._runtime_audit():
                    from .runtime_audit import fingerprint

                    audit.answer(fingerprint(final_response))
                self._clear_pending_response_state()
                self._emit_with_callback("finished_with_content", self.finished_with_content, final_response)
                return

            def execute_tools() -> bool | None:
                nonlocal blocked_signature, blocked_replays, interject_tool_results
                # 合成结果不能算作进展，也不能送去执行或消耗工具自身的失败额度。
                if blocked_signature:
                    calls = list(self._current_tool_calls.values())
                    if interject_tool_results is None and self._compute_tool_call_signature(calls) == blocked_signature:
                        blocked_replays += 1
                        interject_tool_results = self._skip_tool_calls_for_interject(
                            "重复调用未执行。请改用不同参数或其他方法；若无法继续，请说明阻碍。"
                        )
                    else:
                        blocked_signature, blocked_replays = None, 0
                # [MEM] 执行工具前
                tool_count = len(self._current_tool_calls) if self._current_tool_calls else 0
                self._mem_snapshot("before_tool_exec", tool_count=tool_count, msg_count=len(current_messages))

                # [ThreadGuard] 工具组执行可能持续几十秒：前后各打一次活动点，
                # 覆盖「工具内部长跑」与「执行完回归主循环」两端
                self.mark_active()
                tool_results = (
                    interject_tool_results
                    if interject_tool_results is not None
                    else self._execute_all_tools()
                )
                self.mark_active()

                # ★ 消费 PreToolUse 队列（独立于 PostToolUse 队列）
                # PreToolUse 由 tool_executor 同步触发后入 pre_tool 队列，
                # 此处消费确保出现在 tool result 之前，且不会误消费 PostToolUse。
                self._inject_pending_pretool_messages(session_messages_target=current_session_messages)

                if tool_results is None:
                    progress.record([])
                    if self._stop_if_over_limit(current_session_messages):
                        return
                    # 提前捕获 _question_pending，避免 cancel+cleanup 竞态导致丢失引用
                    q = self._question_pending
                    self._answer_event.clear()
                    # [ThreadGuard] 等用户回答期间无活动是预期行为：置豁免，
                    # 不在此打点（打了会把「人在思考」当活成），等完立即复位。
                    _guard_exempt_prev = getattr(self, "_guard_exempt", False)
                    self._guard_exempt = True
                    try:
                        while self._pending_answer is None and not self._is_cancelled:
                            if self._lifetime_expired():
                                self._question_pending = None
                                self._stop_if_over_limit(current_session_messages)
                                return
                            if self._answer_event.wait(timeout=1.0):
                                break
                    finally:
                        self._guard_exempt = _guard_exempt_prev

                    if self._is_cancelled:
                        return

                    # 先构造 question_result，再传入 _build_response_message_sequence，
                    # 避免 tool_results=None 被误判为"取消中断"场景而清空 tool_calls
                    # ⚠️ arguments 必须保留原始 questions，否则渲染时折叠预览/展开表格都看不到参数
                    question_questions = q.get("questions", [])
                    question_args = {"questions": question_questions}
                    question_result = {
                        "role": "tool",
                        "tool_call_id": q["tool_call_id"],
                        "name": "question",
                        "arguments": question_args,
                        "content": self._pending_answer,
                        "success": True,
                    }
                    # 发射 tool_result_received，让 UI 在助理卡片中渲染可折叠工具块
                    result_obj = {"success": True, "content": self._pending_answer}
                    self._emit_with_callback(
                        "tool_result_received",
                        self.tool_result_received,
                        q["tool_call_id"],
                        "question",
                        question_args,
                        result_obj,
                    )
                    if audit := self._runtime_audit():
                        from . import runtime_audit

                        runtime_audit.result(audit, question_result["tool_call_id"], "question", True, self._pending_answer)
                        runtime_audit.project(audit, "ingest", [question_result], [question_result], policy="question")
                    response_sequence = self._build_response_message_sequence([question_result])
                    current_messages.extend(response_sequence)
                    current_session_messages.extend(self._context_display_sequence(response_sequence, phase))
                    self._current_session_messages = list(current_session_messages)
                    # 更新 API 消息缓存
                    self._append_to_api_cache(response_sequence)
                    self._emit_with_callback(
                        "finished_with_messages", self.finished_with_messages, current_session_messages
                    )
                    self._question_pending = None
                    self._pending_answer = None
                    self._answer_event.clear()
                    return True

                progress.record(tool_results if interject_tool_results is None else [])
                # [MEM] 工具执行完成
                result_count = len(tool_results) if tool_results else 0
                tool_names = [r.get("name", "?") for r in (tool_results or [])[:3]]
                tool_result_sizes = sum(len(str(r.get("content", ""))) for r in (tool_results or []))
                self._mem_snapshot(
                    "after_tool_exec",
                    result_count=result_count,
                    tool_names=",".join(tool_names),
                    result_sizes=f"{tool_result_sizes // 1024}KB"
                    if tool_result_sizes > 1024
                    else f"{tool_result_sizes}B",
                    msg_count=len(current_messages),
                )

                # ========== 工具结果持久化 (入口管控) ==========
                # 借鉴 Claude Code: 单结果 > 50K 字符 / 消息级 > 200K 字符 -> 落盘
                # 在 ToolExecutor 之后、消息拼接之前执行, 保护 Prompt Cache 前缀稳定
                # 完全无 LLM API 调用, 失败时回退保留原结果
                #
                # 现经 ContextPipeline 的 ingest stage 执行：落盘逻辑已迁移为
                # tool_offload tier（order 15，先于截断层：可回读优于有损截断）。
                # ingest stage 允许副作用（写盘），send/ui 两个投影入口不会触发本层。
                if tool_results and interject_tool_results is None:
                    if evidence:
                        evidence.observe(tool_results)
                    if review:
                        review.observe(tool_results)
                selection = getattr(self._session_events, "selection", None)
                if selection and tool_results and interject_tool_results is None:
                    selection.observe(tool_results)
                self._last_persist_stats = None
                try:
                    if tool_results:
                        from ..context.pipeline import ContextPipeline

                        def _stats_chars(results: list) -> int:
                            # P3：统计只取长度。content 为 str 时直接 len（此前
                            # str(dict/list) 会把数百 KB～MB 级工具结果完整序列化，
                            # before/after 各一次 = 每轮两次纯浪费的全量拷贝）；
                            # 非 str 情形罕见，用 str() 长度兜底，观测语义不变。
                            _total = 0
                            for _r in results:
                                _c = _r.get("content", "") if isinstance(_r, dict) else ""
                                if isinstance(_c, str):
                                    _total += len(_c)
                                elif _c:
                                    _total += len(str(_c))
                            return _total

                        original_results = tool_results
                        _before_chars = _stats_chars(tool_results)
                        tool_results = ContextPipeline().ingest_tool_results(
                            tool_results, self.llm_config or {}, session_id=self.session_id or ""
                        )
                        if audit := self._runtime_audit():
                            from . import runtime_audit

                            for row in original_results:
                                if not isinstance(row, dict):
                                    continue
                                runtime_audit.result(
                                    audit, row.get("tool_call_id", ""), row.get("name", ""), row.get("success", True),
                                    row.get("content", ""), row.get("raw_content"), row.get("artifacts"),
                                )
                            runtime_audit.project(audit, "ingest", original_results, tool_results, policy="context.ingest")
                        _after_chars = _stats_chars(tool_results)
                        if _after_chars < _before_chars:
                            self._last_persist_stats = {
                                "persisted_count": sum(
                                    1 for r in tool_results if "<persisted-output>" in str(r.get("content", ""))
                                ),
                                "saved_chars": _before_chars - _after_chars,
                            }
                except Exception as e:
                    logger.exception(f"[Persist] ingest 失败, 保留原结果: {e}")

                response_sequence = self._build_response_message_sequence(tool_results)
                if strategy := self.__dict__.get("_runtime_strategy"):
                    parallel = not self._read_batch and interject_tool_results is None
                    strategy.record_response(response_sequence, self._current_tool_calls if parallel else None)
                # 🔧 修复：消息序列构建完成后立即释放 _response_chunks
                # 流式文本 chunk 已全部合并到 response_sequence 和 full_response 中，
                # _response_chunks deque 不再需要，提前释放避免在整个工具执行期间
                # （_execute_all_tools 可能耗时较长）持有几十 MB 的文本 chunk。
                self._response_chunks.clear()
                # [T28 L4] 与上方 clear 对齐（chunks 已合入 response_sequence）
                self._chunks_total_len = 0
                current_messages.extend(response_sequence)
                current_session_messages.extend(self._context_display_sequence(response_sequence, phase))
                self._current_session_messages = list(current_session_messages)
                # 工具结果先显示，精简记录落在它之后、下一次模型回复之前。
                if self._last_persist_stats:
                    self._publish_context_activity({"kind": "tools", "chars": self._last_persist_stats["saved_chars"]})

                # ====== PostAssistantMessage hook：assistant 响应后触发 ======
                # 从 response_sequence 提取完整 assistant 文本作为上下文
                _asst_text = ""
                for _m in response_sequence:
                    if _m.get("role") == "assistant" and _m.get("content"):
                        _c = _m["content"]
                        if isinstance(_c, list):
                            # content blocks: 提取所有 text 块
                            texts = [b.get("text", "") for b in _c if isinstance(b, dict) and b.get("type") == "text"]
                            _asst_text = "\n".join(texts)
                        else:
                            _asst_text = str(_c)
                        break
                self._trigger_worker_hook(
                    "PostAssistantMessage",
                    current_messages,
                    current_session_messages,
                    extra_context={"assistant_response": _asst_text},
                )

                # ====== 工具要求本轮立即收尾（交接写完即换会话）======
                # 对齐轮数上限分支的四行式信号序列自然结束本轮（不走 cancel 路径，
                # 动作队列的 new 才能通过 worker 已停的检查）。工具结果已并入
                # current_session_messages，落库与渲染都不受影响。
                # 有意不触发 Stop hook：hook 注入消息会再续命一轮，与「写完即切走」相反。
                if getattr(self, "_end_turn_requested", False):
                    logger.info("[Handoff] 工具要求本轮收尾（交接已登记），不再发起下一轮 API 调用")
                    self._emit_with_callback(
                        "finished_with_messages", self.finished_with_messages, current_session_messages
                    )
                    final_response = self.full_response
                    if audit := self._runtime_audit():
                        from .runtime_audit import fingerprint

                        audit.answer(fingerprint(final_response))
                    self._clear_pending_response_state()
                    self._emit_with_callback("finished_with_content", self.finished_with_content, final_response)
                    return

                # 已给过一次明确的拦截反馈，仍原样重放才结束。先持久化每个调用的配对结果。
                if blocked_replays >= 2:
                    self._fail_limit(current_session_messages, "loop_stalled", "已连续拦截两次相同调用，请换方案后继续")
                    return

                # 工具结果已配对并保留。失败走错误终态，不放行待切换的会话动作。
                if interject_tool_results is None and (reason := progress.failure_limit(tool_results)):
                    self._fail_limit(current_session_messages, "tool_retry_exhausted", reason)
                    return

                # ========== 视觉模型注入：截图/read图片 → base64 图片 ==========
                vision_injected = self._try_inject_vision_content(
                    tool_results,
                    current_messages,
                    session_messages=current_session_messages,
                )
                # =====================================================

                # [MEM] 消息构建后
                self._mem_snapshot(
                    "after_build_msg",
                    msg_count=len(current_messages),
                    session_count=len(current_session_messages),
                    api_cache=len(self._api_messages_cache) if self._api_messages_cache else 0,
                )

                # 更新 API 消息缓存
                # 注意：如果 _try_inject_vision_content 已重建完整缓存，跳过追加避免重复
                if not vision_injected:
                    self._append_to_api_cache(response_sequence)
                    if (
                        tool_results
                        and interject_tool_results is None
                        and not self._stop_hook_active
                        and not events.steering
                        and events.allowed_tools is None
                        and not self._has_pending_interject()
                        and current_messages[-1].get("role") == "tool"
                    ):
                        from ...dependencies import capability_delivery
                        from ...session_events import context_messages, fixed_feedback

                        if note := capability_delivery.tool_feedback(tool_results, self._read_batch):
                            # 仅追加在整批结果之后，不改变工具签名、会话历史、审批或插件回调。
                            successful = self._read_batch and all(r.get("success") is True for r in tool_results)
                            hints = (fixed_feedback if successful else context_messages)("tool-feedback", note)
                            for hint in hints:
                                hint["_turn_steering"] = True
                            current_messages.extend(hints)
                            self._append_to_api_cache(hints)
                self._emit_with_callback(
                    "finished_with_messages", self.finished_with_messages, current_session_messages
                )

                # ========== 迭代结束：内存快照 ==========
                self._mem_diag_iter_count += 1
                self._mem_snapshot(
                    "end_iter",
                    msg_count=len(current_messages),
                    session_count=len(current_session_messages),
                    api_cache=len(self._api_messages_cache) if self._api_messages_cache else 0,
                )
                # 每 3 轮触发一次 GC，帮助回收循环引用
                # 🔧 修复：仅在 MEM_DIAG 启用时才执行 gc.collect()，避免 stop-the-world GC 阻塞 UI
                if self._mem_diag_enabled and self._mem_diag_iter_count % 3 == 0:
                    before_gc = len(gc.get_objects())
                    gc.collect()
                    after_gc = len(gc.get_objects())
                    freed = before_gc - after_gc
                    if freed > 1000:
                        logger.debug(f"[MEM] GC后释放 {freed} 个对象")
                return True

            self._drive_agent_runtime(
                AgentTurn(
                    self.session_id, infer, execute_tools, finish, lambda: self._is_cancelled,
                    temporary=getattr(self, "runtime_temporary", False),
                    turn_id=next((str(m["_turn_id"]) for m in reversed(current_session_messages)
                                  if m.get("role") == "user" and m.get("_turn_id")), ""),
                )
            )
            if not self._is_cancelled and self._session_events.allowed_tools is None:
                try:
                    remember_feedback(self, current_messages)
                except Exception as exc:
                    logger.debug(f"[PromptCache] 跳过本轮工具反馈记录: {type(exc).__name__}")

        except Exception as e:
            logger.exception("请求失败!")
            # 🔧 异常时保存已生成的部分消息到会话
            try:
                # ====== Stop hook：异常退出前触发 ======
                # 异常路径：消费 block_reason 但不强制续命（与 cancel 路径一致）
                # 理由：API 已异常，继续调用大概率再次失败，无意义
                _cur_msgs = current_messages if "current_messages" in locals() else self.messages
                _cur_session = (
                    current_session_messages if "current_session_messages" in locals() else list(self.session_messages)
                )
                self._trigger_worker_hook(
                    "Stop",
                    _cur_msgs,
                    _cur_session,
                    extra_context={
                        "stop_hook_active": self._stop_hook_active,
                        "last_assistant_message": self.full_response,
                        "reason": "error",
                    },
                )
                # 异常路径：重置状态，不强制续命
                self._stop_hook_active = False

                # 🛡️ 兜底恢复协议错误重试的备份内容（如果 _make_api_call 的 raise 前恢复未生效）
                # 确保 _build_response_message_sequence 能使用已接收的流式内容构建 partial 消息
                self._restore_partial_content_backup()

                partial_sequence = self._build_response_message_sequence()
                if partial_sequence:
                    current_session_messages.extend(partial_sequence)
                self._current_session_messages = list(current_session_messages)
                # 只发射 finished_with_messages（保存消息到会话），不发射 finished_with_content
                # （避免 UI 将其视为正常完成）
                self._emit_with_callback(
                    "finished_with_messages", self.finished_with_messages, current_session_messages
                )
            except Exception as save_err:
                logger.warning(f"[ChatWorker] Failed to save partial messages on error: {save_err}")
            self._handle_error(e)
        finally:
            # HTTP 客户端在本线程关闭（放最前：后面步骤若抛异常，finally 中断
            # 就再没有机会把连接池交给本线程释放，只能等主线程 gc 析构）
            self._session_events.emit("abort", reason="interrupted" if self._is_cancelled else "replaced")
            self._close_http_client()
            self._finish_turn_snapshot()
            # 工具执行完成后，清理 round 缓存（为下一轮 API 调用做准备）
            self._permission_cache.clear_round()
            # 🛡️ 取消退出兜底：主循环 `while not self._is_cancelled` 直接退出时
            # 不经过循环内的 _cancel_with_stop_hook → hook 队列里的插话残留，
            # 被下一个 worker 当新插话消费（2026-10-29 已撤回插话复活 + 双卡片）
            if self._is_cancelled:
                self._reclaim_pending_interjects_on_exit()
            # 注入落点只在本轮有效：清空防跨轮悬挂已失效的列表对象
            self._live_messages = None
            self._live_session_messages = None

    def _finish_turn_snapshot(self):
        snapshot = self.__dict__.get("_turn_snapshot")
        if snapshot:
            self._turn_snapshot = None
            store, before = snapshot
            try:
                store.finish(before, self.session_id)
            except Exception as exc:
                logger.warning(f"回合快照保存失败：{exc}")

    def _attach_model_meta(self, msg):
        """给 assistant 消息补全模型元数据（model_name / config_id / provider_name）。"""
        if self._cached_model_name and not msg.get("model_name"):
            msg["model_name"] = self._cached_model_name
        if self._cached_config_id:
            msg["config_id"] = self._cached_config_id
        if self._cached_provider_name:
            msg["provider_name"] = self._cached_provider_name
        return msg

    def _make_assistant_msg(self, content, model_name, reasoning_content, timestamp):
        """构建 assistant 消息 dict（消除 3 处重复构造）"""
        # ts_ms：毫秒级时间戳。timestamp 只有秒级精度，同轮内连发的多条
        # assistant/tool 消息排不出先后（轨迹分析需要顺序与间隔）。
        msg = {"role": "assistant", "timestamp": timestamp, "ts_ms": int(time.time() * 1000)}
        # 本次 LLM 调用耗时（毫秒，来自 _make_api_call 前后打点）。落盘 →
        # 重新加载会话后仍然看得到（实时信号测出来的耗时重启即丢）。
        elapsed_ms = getattr(self, "_last_llm_elapsed_ms", 0.0) or 0.0
        if elapsed_ms > 0:
            msg["elapsed_ms"] = round(float(elapsed_ms), 1)
        # 首 token 延迟（毫秒）随消息落盘，历史会话轨迹统计用
        ttft_ms = getattr(self, "_last_ttft_ms", 0.0) or 0.0
        if ttft_ms > 0:
            msg["ttft_ms"] = round(float(ttft_ms), 1)
        if content:
            msg["content"] = content
        if reasoning_content:
            msg["reasoning_content"] = reasoning_content
        if model_name:
            msg["model_name"] = model_name
        self._attach_model_meta(msg)
        return msg

    def _publish_context_activity(self, event: dict) -> None:
        if self._is_cancelled:
            return
        if event["kind"] != "running":
            self.__dict__.setdefault("_pending_context_activity", []).append(event)
        try:
            self.context_activity.emit(dict(event))
        except RuntimeError:
            # 展示通道被销毁不能阻断请求。
            pass

    def _context_display_sequence(self, sequence, phase):
        display = self._display_sequence(sequence, phase)
        if self.__dict__.get("_pending_context_activity"):
            for msg in display:
                if msg.get("role") == "assistant":
                    msg["_context_activity"] = self.__dict__.pop("_pending_context_activity")[-8:]
                    break
        if audit := self._runtime_audit():
            from . import runtime_audit

            runtime_audit.project(audit, "ui", sequence, display, policy=phase)
        return display

    @staticmethod
    def _display_sequence(sequence, phase):
        """阶段只写入会话副本，API 缓存使用原始响应序列。"""
        return [dict(msg, _output_phase=phase) if msg.get("role") == "assistant" else msg for msg in sequence]

    def _build_response_message_sequence(self, tool_results=None) -> List[Dict]:
        """构建响应消息序列（性能优化版）"""
        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 预缓存：避免循环内重复调用
        model_name = self._cached_model_name
        reasoning_content = self._get_reasoning_content()
        has_reasoning = bool(reasoning_content)
        has_model_name = bool(model_name)

        # ---- Phase 1: 构建 tool_call_map（三合一） ----
        tool_call_map = {}
        # 来源1: _current_tool_calls
        for tc in (self._current_tool_calls or {}).values():
            if not isinstance(tc, dict):
                continue
            tc_id = tc.get("id")
            if not tc_id:
                continue
            func = tc.get("function") or {}
            tool_call_map[tc_id] = {
                "id": tc_id,
                "type": tc.get("type", "function"),
                "function": {
                    "name": func.get("name"),
                    "arguments": func.get("arguments", "{}"),
                },
                # 🔧 透传 Gemini thought_signature，供下一轮回传避免 400
                "thought_signature": tc.get("thought_signature"),
            }

        # 来源2: _tool_calls_buffer（补充缺失项）
        for tc_id, buf in (self._tool_calls_buffer or {}).items():
            if tc_id in tool_call_map:
                continue
            func = buf.get("function") or {}
            tool_call_map[tc_id] = {
                "id": tc_id,
                "type": buf.get("type", "function"),
                "function": {
                    "name": func.get("name", ""),
                    "arguments": func.get("arguments", "{}"),
                },
                "thought_signature": buf.get("thought_signature"),
            }

        # 来源3: tool_results 中未记录的回填
        for item in tool_results or []:
            if not isinstance(item, dict):
                continue
            tc_id = item.get("tool_call_id")
            if tc_id and tc_id not in tool_call_map:
                tool_call_map[tc_id] = {
                    "id": tc_id,
                    "type": "function",
                    "function": {
                        "name": item.get("name", ""),
                        "arguments": item.get("arguments", "{}"),
                    },
                }

        # ---- Phase 2: 构建 tool_result_map ----
        tool_result_map = {}
        if tool_results:
            for item in tool_results:
                if not isinstance(item, dict):
                    continue
                tc_id = item.get("tool_call_id")
                if not tc_id:
                    continue
                tool_result_map[tc_id] = {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "name": item.get("name", "tool"),
                    "arguments": item.get("arguments", {}),
                    "content": item.get("content", ""),
                    "success": item.get("success", True),
                    "round_id": item.get("round_id"),
                    "timestamp": item.get("timestamp", now_ts),
                    "diff": item.get("diff"),
                    "anchors": item.get("anchors"),
                    "echarts": item.get("echarts"),
                    "lsp_diagnostic": item.get("lsp_diagnostic"),
                }
                if item.get("_context_ingested"):
                    tool_result_map[tc_id]["_context_ingested"] = True
                # 成果条目：与 ts_ms 同理，重建 dict 时漏掉 → 重开会话成果栏丢失
                if item.get("artifacts"):
                    tool_result_map[tc_id]["artifacts"] = item["artifacts"]
                # ⚠️ 轨迹计时字段必须透传：ts_ms / trace_phases 由执行层
                # _build_result_dict 写入，是 agent_trace 在**重载会话后**恢复
                # 真实耗时的唯一数据源（运行时 timing 表只存在于内存）。
                # 这里重建 dict 时漏掉 → 重载后所有工具条目耗时退化成
                # 「下一条起点 − 本条起点」并封顶显示 ≥3.00 s。
                _ts_ms = item.get("ts_ms")
                if isinstance(_ts_ms, (int, float)) and not isinstance(_ts_ms, bool) and _ts_ms > 0:
                    tool_result_map[tc_id]["ts_ms"] = int(_ts_ms)
                _phases = item.get("trace_phases")
                if isinstance(_phases, dict) and _phases:
                    tool_result_map[tc_id]["trace_phases"] = dict(_phases)
                _ptc = item.get("ptc_trace")
                if isinstance(_ptc, dict):
                    tool_result_map[tc_id]["ptc_trace"] = dict(_ptc)

        # ---- Phase 3: 过滤无结果的 tool_call（原地 del，避免重建 dict） ----
        if tool_result_map:
            orphan_ids = [tc_id for tc_id in tool_call_map if tc_id not in tool_result_map]
            for tc_id in orphan_ids:
                logger.warning(f"[ToolCall预防] 过滤了无结果的 tool_call: {tc_id[:20]}...")
                del tool_call_map[tc_id]

        # ---- Phase 4: 构建 sequence + 用 set 跟踪已添加的 tool_result ----
        sequence = []
        added_tool_ids = set()
        pending_text_blocks = []

        response_blocks = self._response_content_blocks
        if response_blocks:
            for block in response_blocks:
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")

                if block_type == "text":
                    text = str(block.get("text", ""))
                    if text:
                        pending_text_blocks = append_text_block(pending_text_blocks, text)
                    continue

                if block_type != "tool_call_marker":
                    continue

                tc_id = str(block.get("tool_call_id") or "")
                tool_call = tool_call_map.get(tc_id)

                # assistant 消息
                asst_msg = {"role": "assistant", "timestamp": now_ts}
                if pending_text_blocks:
                    asst_msg["content"] = pending_text_blocks[0].get("text")
                if tool_call:
                    asst_msg["tool_calls"] = [tool_call]
                if has_reasoning:
                    asst_msg["reasoning_content"] = reasoning_content
                if has_model_name:
                    asst_msg["model_name"] = model_name
                self._attach_model_meta(asst_msg)
                # ⚠️ tool_calls assistant 也要落盘本次 API 调用耗时（含 thinking）：
                # 纯文本回复走 _make_assistant_msg 已带 elapsed_ms，这里漏了
                # 会导致「思考+决定调工具」的条目在轨迹里耗时为 0 / 拿整轮顶替。
                _llm_ms = getattr(self, "_last_llm_elapsed_ms", 0.0) or 0.0
                if _llm_ms > 0:
                    asst_msg["elapsed_ms"] = round(float(_llm_ms), 1)
                _ttft = getattr(self, "_last_ttft_ms", 0.0) or 0.0
                if _ttft > 0:
                    asst_msg["ttft_ms"] = round(float(_ttft), 1)
                if asst_msg.get("content") or asst_msg.get("tool_calls"):
                    sequence.append(asst_msg)

                pending_text_blocks = []

                tool_result = tool_result_map.get(tc_id)
                if tool_result:
                    sequence.append(tool_result)
                    added_tool_ids.add(tc_id)

        # ---- Phase 5: Orphan tool_result（用集合查找替代 O(n*m) 循环） ----
        for tc_id, tool_result in tool_result_map.items():
            if tc_id in added_tool_ids:
                continue
            # ⚠️ 必须从 tool_call_map 取声明结构（含 id/function.name/arguments）。
            # 修复前误取 tool_result_map：tool 结果 dict 无 id/function 键，
            # 塞进 tool_calls 后序列化出 {id:"", function:{name:null}} 的畸形声明，
            # 后续 tool result 的真实 id 在服务端找不到声明 → MiniMax 2013 错误。
            tool_call = tool_call_map.get(tc_id)
            asst_msg = {"role": "assistant", "timestamp": now_ts}
            if has_reasoning:
                asst_msg["reasoning_content"] = reasoning_content
            if has_model_name:
                asst_msg["model_name"] = model_name
            self._attach_model_meta(asst_msg)
            if tool_call:
                asst_msg["tool_calls"] = [tool_call]
            _llm_ms = getattr(self, "_last_llm_elapsed_ms", 0.0) or 0.0
            if _llm_ms > 0:
                asst_msg["elapsed_ms"] = round(float(_llm_ms), 1)
            _ttft = getattr(self, "_last_ttft_ms", 0.0) or 0.0
            if _ttft > 0:
                asst_msg["ttft_ms"] = round(float(_ttft), 1)
            if asst_msg.get("tool_calls"):
                sequence.append(asst_msg)
            sequence.append(tool_result)

        # ---- Phase 6: 尾部文本 / 兜底 ----
        if pending_text_blocks:
            sequence.append(
                self._make_assistant_msg(
                    pending_text_blocks[0].get("text"), model_name, reasoning_content if has_reasoning else None, now_ts
                )
            )
        elif not sequence and self.full_response:
            text = append_text_block([], self.full_response)[0].get("text")
            sequence.append(
                self._make_assistant_msg(text, model_name, reasoning_content if has_reasoning else None, now_ts)
            )
        elif not sequence:
            empty = {"role": "assistant", "content": [], "timestamp": now_ts}
            if has_model_name:
                empty["model_name"] = model_name
            self._attach_model_meta(empty)
            sequence.append(empty)

        # ---- Phase 7: token_usage 注入 ----
        usage = None
        if self._last_usage:
            usage = _build_token_usage(self._last_usage, self._cache_tracker.get_last_stats())
        elif self._last_context_token_count > 0:
            # API 未返回 usage：按用户可见口径，仅回退显示本地估算的输入上下文。
            usage = {
                "input": self._last_context_token_count,
                "output": 0,
                "total": self._last_context_token_count,
                "estimated": True,
            }

        if usage:
            for msg in sequence:
                if msg.get("role") == "assistant":
                    msg["token_usage"] = usage
                    break

        return sequence

    def _emit_compaction_status(self, state: Dict):
        # 性能优化：减少重复的 dict.get 调用
        state = state or {}
        normalized = {
            "active": bool(state.get("active", False)),
            "source": state.get("source", "worker"),
            "kind": state.get("kind", ""),
            "original_count": int(state.get("original_count", 0) or 0),
            "summarized_count": int(state.get("summarized_count", 0) or 0),
            "kept_count": int(state.get("kept_count", 0) or 0),
            "summary_count": int(state.get("summary_count", 0) or 0),
            "note": str(state.get("note", "") or ""),
        }
        if normalized == self._last_compaction_state:
            return
        self._last_compaction_state = normalized
        self._emit_with_callback("compaction_status_changed", self.compaction_status_changed, dict(normalized))

    # ========== 视觉模型图片注入 ==========

    def _try_inject_vision_content(
        self, tool_results, current_messages, session_messages: Optional[List[Dict]] = None
    ) -> bool:
        """
        截图/read 图片工具结果在视觉模型 → 将图片以 base64 注入到最后一个用户消息。

        触发条件：
        1. 本轮工具执行结果中有成功的 screenshot 工具，或
        2. 有成功的 read 工具且读取的是图片文件（返回了 image_data）
        3. 当前模型支持视觉（supports_vision=True）

        注入方式：
        在最后一条 user 消息的 content 中追加 image_url 块（multimodal list 格式）。
        这样 LLM 在下一轮 API 调用时就能看到图片内容。
        支持同轮注入多张图片（如同时截图 + 读取图片）。

        同时也会注入到 session_messages（如果传入），确保注入的图片在会话历史中持久化，
        跨多轮对话不会丢失。

        Returns:
            bool: True 表示成功注入了图片（调用方应跳过后续的 _append_to_api_cache）
        """
        if not tool_results or not current_messages:
            return False

        # T11-2：视觉工具集合由 registry 声明驱动（metadata["provides_image"]=True，
        # 替代硬编码 screenshot/read 判断；双协议自动适配：image_data 协议 B / 路径协议 A）
        try:
            from ...dependencies import tools_registry

            _provides_image = tools_registry().provides_image_tools()
        except Exception:
            # T4d：registry 异常时保守回退（与 T21 _interactive_set 同风格），
            # 保持旧工具名兜底，视觉判断不静默失效
            _provides_image = frozenset({"screenshot", "read"})

        # 检查模型是否支持视觉（effective：声明_支持图像非空时以声明为准，P1-9 批 d）
        model_name = str(self.llm_config.get("模型名称", "") or "")
        caps = resolve_model_capabilities(self.llm_config)
        if not caps.get("supports_vision"):
            # 不支持视觉的模型：在已构建的 tool 消息 content 追加提示，防止模型幻觉
            _non_vision_tools = set()
            for r in tool_results:
                if not isinstance(r, dict) or not r.get("success"):
                    continue
                tn = r.get("name", "")
                _has_b = bool(tools_results.as_image_list(r.get("image_data")))
                _has_a = tn in _provides_image and self._result_has_image(
                    r.get("content"), r.get("raw_content")
                )
                if _has_b or _has_a:
                    _non_vision_tools.add(tn)
            if _non_vision_tools:
                _nv_hint = (
                    "\n\n<system-reminder>\n"
                    "Tool executed successfully, but this model does not support vision. "
                    "You cannot see images. Only describe what you know from the text.\n"
                    "</system-reminder>"
                )
                for msg in current_messages:
                    if msg.get("role") == "tool" and msg.get("name") in _non_vision_tools:
                        existing = msg.get("content", "")
                        if isinstance(existing, str) and _nv_hint not in existing:
                            msg["content"] = existing + _nv_hint
                if session_messages is not None:
                    for msg in session_messages:
                        if msg.get("role") == "tool" and msg.get("name") in _non_vision_tools:
                            existing = msg.get("content", "")
                            if isinstance(existing, str) and _nv_hint not in existing:
                                msg["content"] = existing + _nv_hint
            return False

        batch = _VisionBatch()

        for r in tool_results:
            if not isinstance(r, dict) or not r.get("success"):
                continue
            tool_name = r.get("name", "")

            # 协议 B：结果自带图片载荷（含 MCP ImageContent），不依赖工具名白名单
            images = tools_results.as_image_list(r.get("image_data"))
            if images:
                for img in images:
                    batch.add_encoded(str(img.get("mime") or "image/png"), img["data"])
                logger.debug(f"[Vision] {tool_name} 图片注入(协议B): {len(images)} 张")
                continue

            # 协议 A：本地路径提取仍限白名单，避免普通文本里的路径被误读
            if tool_name not in _provides_image:
                continue

            # 协议 A：从 raw_content/content 提取本地图片路径（screenshot 等）
            raw = r.get("raw_content")
            img_path = None
            if isinstance(raw, dict):
                img_path = raw.get("absolute_path") or raw.get("path")
            if not img_path:
                content = r.get("content", "")
                if isinstance(content, dict):
                    img_path = content.get("absolute_path") or content.get("path")
                elif isinstance(content, str):
                    if content.startswith("{") and "absolute_path" in content:
                        import ast

                        try:
                            d = ast.literal_eval(content)
                            if isinstance(d, dict):
                                img_path = d.get("absolute_path") or d.get("path")
                        except (ValueError, SyntaxError):
                            pass
                    if not img_path:
                        m = re.search(r"路径[：:]\s*(\S+\.\w+)", content)
                        if m:
                            img_path = m.group(1)
            if img_path and os.path.isfile(img_path):
                try:
                    ext = os.path.splitext(img_path)[1].lower()
                    mime_map = {
                        ".png": "image/png",
                        ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg",
                        ".gif": "image/gif",
                        ".webp": "image/webp",
                        ".bmp": "image/bmp",
                    }
                    mime = mime_map.get(ext, "image/png")
                    batch.add_file(img_path, mime)
                except Exception as e:
                    logger.warning(f"[Vision] Failed to read screenshot {img_path}: {e}")

        data_uris = batch.uris
        if not data_uris:
            return False
        omitted = batch.omitted
        if batch.compressed:
            logger.info(f"[Vision] 已压缩 {batch.compressed}/{len(data_uris) + omitted} 张图片以避免 API 大小限制")
        if omitted:
            logger.info(f"[Vision] 总量超预算，已省略末尾 {omitted} 张图片")

        # ---- 用 hook 注入模式插入一条 user 消息承载图片 ----
        # 根因：之前将图片注入到旧 user message，LLM 无法将图片与工具调用关联。
        # LLM 调用 read/screenshot 后看到工具结果是文本描述，认为"任务未完成"，
        # 继续循环调用工具。即使图片已注入旧消息，LLM 也不把它视为工具调用结果。
        # 修复方案：新建一条 user 消息用标准 image_url 格式承载图片，采用与 hook
        # 相同的注入模式（仅加入 API 缓存和 session_messages，不加 current_messages），
        # 避免被 UI 渲染为多余卡片，同时让 LLM 以常规方式看到图片。
        tool_names_str = ", ".join(r.get("name", "") for r in tool_results if isinstance(r, dict) and r.get("success"))
        omission_hint = f" 已省略 {omitted} 张图片（总量超预算）。" if omitted else ""
        vision_content: List[Dict] = [
            {
                "type": "text",
                "text": (
                    f"<system-reminder>\n"
                    f"The following image(s) were obtained via {tool_names_str}. "
                    "Please analyze the visual content directly.\n"
                    f"{omission_hint}"
                    f"</system-reminder>"
                ),
            },
        ]
        from ...dependencies import session_files
        from ...dependencies import base_paths  # 对齐 T4 纯路径模块拆分

        persist_ok = 0
        persist_fallback = 0
        # 对齐 L448-451 persister 取法：优先 worker 当前 session_id，兜底 "default"
        sid = str(getattr(self, "_current_session_id", None) or getattr(self, "session_id", None) or "default")
        for du in data_uris:
            block = {"type": "image_url", "image_url": {"url": du}}
            try:
                # 复用 main_widget 持久化先例（persist 单块路径）：先落盘 screenshots，
                # 内存/API 缓存副本只留 image_ref 引用，消除 data URI 在缓存副本的滞留
                holder = [{"role": "user", "content": [block]}]
                session_files.persist_vision_image_blocks_impl(holder, sid, base_paths.get_app_data_dir())
                block = holder[0]["content"][0]
            except Exception as e:  # noqa: BLE001 — persist 失败降级保留原 image_url 块（行为同旧版）
                logger.debug(f"[Vision] persist 失败，降级保留 data URI: {e}")
            if isinstance(block, dict) and block.get("type") == "image_ref":
                persist_ok += 1
            else:
                persist_fallback += 1
            vision_content.append(block)

        vision_msg: Dict = {
            "role": "user",
            "content": vision_content,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "_hook_event": "vision_inject",
        }

        # hook 注入模式：与 _inject_pending_hook_messages 一致的流程
        # 1) API 缓存（LLM 可见） 2) _current_session_messages（持久化）
        # 3) session_messages（UI 回调） 4) current_messages（后续轮次可见）
        self._append_to_api_cache([vision_msg])
        self._current_session_messages.append(vision_msg)
        if session_messages is not None:
            session_messages.append(dict(vision_msg))
        current_messages.append(vision_msg)

        logger.info(
            f"[Vision] Injected {len(data_uris)} image(s) via hook pattern for {model_name} (tools: {tool_names_str}) "
            f"persist 成功 {persist_ok} / 降级 {persist_fallback}"
        )

        # 重建 API 缓存：current_messages 已被修改（含 image_url），
        # 但 _api_messages_cache 仍是旧版本（无图片）。
        # 此处立即重建完整缓存，确保后续 append 操作在正确基线上增量更新。
        try:
            self._set_api_messages_cache(self._serialize_for_api(current_messages).messages)
            self._api_messages_built = True
        except Exception as cache_e:
            logger.warning(f"[Vision] Failed to rebuild API cache: {cache_e}")
            self._api_messages_cache = None
            # state 同步置空（与实例一致）：否则 _sync_state_from_state 回读旧列表，
            # 「置空让下轮全量重建」的意图失效，重试请求继续用缺图旧 cache
            _state = self.__dict__.get("_state")
            if _state is not None:
                _state.api_cache.cache = None
            self._api_messages_built = False
            self._api_cache_has_vision_refs = None  # cache 置空 → 标志同步回到未知
        return True  # 重建了完整缓存，调用方应跳过 _append_to_api_cache

    def _fix_tool_result_order(self, messages: List[Dict]) -> tuple[List[Dict], bool]:
        """
        修复消息列表中 tool result 顺序问题。

        处理 API 格式消息（tool 消息只有 role, tool_call_id, name, content）。
        规则：每个 tool 消息的 tool_call_id 必须与之前的 assistant 消息的 tool_calls 中的 id 匹配。

        主要问题：
        1. 用户中断时：assistant 消息已包含 tool_calls，但对应的 tool 结果还没有被追加
        2. 重复的 tool_call_id：之前的修复尝试可能累积了重复的 tool_call_id

        修复策略：
        1. 收集所有 tool 消息的 tool_call_id（这些是"有效的"）
        2. 对每个 assistant 消息，只保留那些在 tool 消息中存在对应结果的 tool_call
        3. 如果所有 tool_call 都没有对应结果（用户中断场景），移除 tool_calls 字段
        4. 如果有重复的 tool_call_id，只保留第一个

        Returns:
            (修复后的消息列表, 是否进行了修复)
        """
        fixed_messages: List[Dict] = []
        modified = False

        # 第一步：收集所有 tool 消息中的 tool_call_id（这些是"有效的"），
        # 顺带记录是否存在 assistant 带 tool_calls（中断/orphan 候选判定用）
        valid_tool_call_ids: set = set()
        has_pending_tool_calls = False
        for msg in messages:
            if msg.get("role") == "tool":
                tc_id = msg.get("tool_call_id", "")
                if tc_id:
                    valid_tool_call_ids.add(tc_id)
            elif msg.get("role") == "assistant" and msg.get("tool_calls"):
                has_pending_tool_calls = True

        # 正常路径每轮都会走到这里，warning 会在健康会话里刷屏；细节降 debug，
        # 异常场景（中断/重复/孤儿）的 warning 保留在下方各分支
        logger.debug(f"[ToolCall修复] 有效 tool_call_ids: {len(valid_tool_call_ids)} 个")

        # 前置短路：无有效 tool 结果、也无任何 assistant 带 tool_calls →
        # 纯聊天视图不可能有 orphan，原样返回（免去中断场景二次全扫）
        if not valid_tool_call_ids and not has_pending_tool_calls:
            return messages, False

        # 如果没有任何 tool 消息，说明是用户中断场景（能走到这里说明
        # has_pending_tool_calls 为 True）：剥离所有 assistant 的 tool_calls
        if not valid_tool_call_ids:
            logger.warning("[ToolCall修复] 检测到用户中断场景：assistant 有 tool_calls 但无任何 tool 结果")
            for msg in messages:
                if msg.get("role") == "assistant":
                    if msg.get("tool_calls"):
                        msg.pop("tool_calls", None)
                        # 确保 content 不为 None，避免 API 报 "content or tool_calls must be set"
                        if msg.get("content") is None:
                            msg["content"] = ""
                        modified = True
                        logger.info("[ToolCall修复] 已移除中断时的 tool_calls")
            return messages, modified

        # 第二步：遍历每个 assistant 消息，修复 tool_calls
        for msg in messages:
            if msg.get("role") != "assistant":
                fixed_messages.append(msg)
                continue

            # 深拷贝，避免修改原消息
            fixed_msg = dict(msg)
            tool_calls = fixed_msg.get("tool_calls") or []

            if not tool_calls:
                fixed_messages.append(fixed_msg)
                continue

            # 去重并过滤：只保留有对应 tool 结果的 tool_call
            seen_ids: set = set()
            new_tool_calls: List[Dict] = []
            removed_count = 0

            for tc in tool_calls:
                tc_id = tc.get("id", "")

                # 检查重复
                if tc_id in seen_ids:
                    logger.warning(f"[ToolCall修复] 发现重复 tool_call_id: {tc_id[:20]}...，已移除")
                    modified = True
                    removed_count += 1
                    continue

                # 检查是否有对应的 tool 结果
                if tc_id and tc_id not in valid_tool_call_ids:
                    logger.warning(f"[ToolCall修复] tool_call {tc_id[:20]}... 无对应 tool 结果，已移除")
                    modified = True
                    removed_count += 1
                    continue

                seen_ids.add(tc_id)
                new_tool_calls.append(tc)

            if new_tool_calls:
                fixed_msg["tool_calls"] = new_tool_calls
            else:
                # 所有 tool_call 都没有对应结果，移除 tool_calls 字段
                fixed_msg.pop("tool_calls", None)
                # 确保 content 不为 None，避免 API 报 "content or tool_calls must be set"
                if fixed_msg.get("content") is None:
                    fixed_msg["content"] = ""
                logger.info("[ToolCall修复] 所有 tool_call 均无对应结果，已移除 tool_calls 字段")

            fixed_messages.append(fixed_msg)

        # 第三步：反向清理孤儿 tool 消息（tool 结果存在，但之前的 assistant 均未声明该 id）。
        # 修复前只处理 assistant 方向的孤儿，方向反了就漏：MiniMax 2013
        # （tool result's tool id not found）重试时 was_fixed=False，错误直达用户。
        final_messages: List[Dict] = []
        declared_ids: set = set()
        removed_orphans = 0
        for msg in fixed_messages:
            role = msg.get("role")
            if role == "assistant":
                for tc in msg.get("tool_calls") or []:
                    tc_id = tc.get("id", "")
                    if tc_id:
                        declared_ids.add(tc_id)
                final_messages.append(msg)
            elif role == "tool":
                tc_id = msg.get("tool_call_id", "")
                if tc_id and tc_id not in declared_ids:
                    removed_orphans += 1
                    modified = True
                    continue
                final_messages.append(msg)
            else:
                final_messages.append(msg)

        if removed_orphans:
            logger.warning(f"[ToolCall修复] 移除 {removed_orphans} 条无 assistant 声明的孤儿 tool 结果")

        return final_messages, modified

    def _trim_messages_for_context(self, messages: List[Dict], error_text: str) -> list[dict] | None:
        """内置策略只按完整用户轮次退让，绝不删除当前任务或切进工具组。"""
        limit = _provider_limit(error_text)
        if not limit:
            return None
        config = {**self.llm_config, "声明_上下文长度": limit}
        target = min(resolve_context_budget(config), int(limit * 0.92))
        model = str(config.get("模型名称") or config.get("model") or "gpt-4")
        starts = [
            i for i, m in enumerate(messages)
            if m.get("role") == "user" and not m.get("_hook_event") and not m.get("_compaction_summary")
        ]
        for start in starts:
            while start and messages[start - 1].get("_hook_event"):
                start -= 1
            fixed = [m for m in messages[:start] if m.get("role") in ("system", "developer")]
            candidate = fixed + messages[start:]
            if len(candidate) < len(messages) and base_tokens.count_messages_tokens(candidate, model=model, tools=self.tools) <= target:
                return candidate
        return None

    def _try_recover_tool_arguments(self, messages: List[Dict]) -> Optional[List[Dict]]:
        """
        尝试从历史消息中恢复 tool_calls 的参数。

        当检测到 "Missing required arguments" 错误时调用。
        检查是否有 tool 结果被错误处理导致参数丢失。

        Returns:
            修复后的消息列表，如果无法修复则返回 None
        """
        try:
            # 查找所有 assistant 消息中的 tool_calls
            tool_calls_by_content_hash: Dict[str, Dict] = {}

            for msg in messages:
                if msg.get("role") == "assistant":
                    tool_calls = msg.get("tool_calls") or []
                    for tc in tool_calls:
                        function = tc.get("function", {}) or {}
                        arguments = function.get("arguments", "{}")
                        # 使用 arguments 的 hash 作为键（用于匹配）
                        args_hash = str(arguments)[:100]
                        if args_hash:
                            tool_calls_by_content_hash[args_hash] = tc

            # 检查是否有 tool 消息缺少必要的参数信息
            # 如果有对应的 assistant 消息中有完整的 tool_calls，说明参数可能被错误处理了
            if not tool_calls_by_content_hash:
                logger.warning("[ToolCall恢复] 未找到任何 tool_calls，无法恢复参数")
                return None

            # 返回 None 表示无法自动恢复，但记录了尝试
            logger.info(f"[ToolCall恢复] 找到 {len(tool_calls_by_content_hash)} 个 tool_calls 用于参数匹配")
            return None

        except Exception as e:
            logger.warning(f"[ToolCall恢复] 尝试恢复工具参数时出错: {e}")
            return None

    def _retry_after_auth_error(self) -> bool:
        """401 自愈：回调服务商插件声明的 auth_error_hook，成功返回 True。

        只有显式声明钩子的服务商（OAuth 类）才可能自愈；无钩子或刷新失败返回
        False，由调用方按原 401 抛出，避免把填错的 key 反复重试。
        """
        try:
            from ..modelmeta.provider_profile import resolve_auth_error_hook

            hook = resolve_auth_error_hook(self.llm_config or {})
            if hook is None:
                return False
            return bool(hook(self.llm_config or {}))
        except Exception as e:
            logger.warning(f"[API] 401 自愈钩子执行失败: {e}")
            return False

    def _provider_extra_headers(self) -> Optional[Dict[str, str]]:
        """服务商插件声明的能力头（capabilities）——通用解析见
        ``provider_profile.resolve_extra_headers``（chat_worker / subagent_worker
        等所有发 LLM 请求的执行层共用，避免多份实现漂移）。

        两通道合并：静态伪装头（extra_headers）+ 网关会话头（session_header，
        值=当前会话 ID，OpenCode Zen/Go 等网关缺失时报 400 MissingSessionID）。

        头解析失败不得拖垮请求构建（注册表未就绪 / 插件抛错）→ 降级为无头。
        """
        try:
            headers = resolve_extra_headers(self.llm_config or {}, self.session_id)
        except Exception as e:
            logger.debug(f"[ChatWorker] 能力头解析失败: {e}")
            return None
        return headers or None

    def _adapter_flags(self):
        """经 ModelAdapterRegistry 解析协议开关（系统插件 openai 兜底，可覆盖）

        冷启动防御：worker 可能在 backend warmup 之前被构造（测试/延迟初始化路径），
        resolve 为空时先幂等触发一次系统插件扫描再重试；仍为空才是真实配置错误。
        """
        if self._model_adapter is None:
            from ...registries.model_adapter_registry import ModelAdapterRegistry

            registry = ModelAdapterRegistry.get_instance()
            adapter = registry.resolve(self.llm_config or {})
            if adapter is None:
                adapter = self._resolve_with_cold_start_warmup(registry)
            if adapter is None:
                raise RuntimeError(
                    "未注册任何 ModelAdapter 插件（含系统插件 openai），请确认 plugins/system-model-adapters/ 已启用"
                )
            self._model_adapter = adapter
        return self._model_adapter.protocol_flags(self.llm_config or {})

    def _resolve_with_cold_start_warmup(self, registry) -> Optional[Any]:
        """冷启动兜底：注册表为空时幂等加载系统插件（scan_roots 幂等持锁），再 resolve。

        仅当注册表确实为空才触发扫描，避免热重载后 resolve 短暂为空时重复全量重扫；
        多线程并发构造 worker 时 scan_roots 内部 _scan_lock 串行化，结果一致。
        """
        try:
            if registry.adapters():
                return None
            # [PERF 2026-10-24] 只补扫 model_adapters（原 warmup 全量 11 类，本处仅需适配器）
            from ...dependencies import extensions_components

            extensions_components.persistent_loader("model_adapters").scan_roots()
        except Exception as e:
            logger.warning(f"[ChatWorker] 冷启动 ModelAdapter 加载失败: {e}")
            return None
        return registry.resolve(self.llm_config or {})

    def _loop_policy(self):
        """当前生效的循环策略：引擎显式 loop_policy_id > 全局激活策略

        loop_policy_id 由 ConversationConfig 声明（插件自建引擎），按 id 直接从
        registry.policies() 取对象 —— 不调用 set_active，因此不会污染主对话的
        全局激活槽。未设置或 id 不存在时回落 get_active()，零行为变化。
        """
        if self._loop_policy_obj is None:
            from ...registries.loop_policy_registry import LoopPolicyRegistry

            registry = LoopPolicyRegistry.get_instance()
            policy = None
            policy_id = self._loop_policy_id
            if policy_id:
                # 指定 id（如 "minimal"）：按 id 直接定位策略对象
                policy = registry.policies().get(policy_id)
                if policy is None:
                    logger.warning(f"[LoopPolicy] 未找到 id={policy_id!r}，回落全局激活策略")
            self._loop_policy_obj = policy if policy is not None else registry.get_active()
        return self._loop_policy_obj

    def _hook_policy_obj_resolve(self):
        """当前激活的 hook 触发策略对象（按 _hook_policy_id / _hook_policy 枚举解析）

        优先级：_hook_policy_id 显式 id > _hook_policy 枚举回落（ALL→"all" /
        TOOL_EVENTS_ONLY→"tool_only" / NONE→"none"）。Registry 未加载时回退到
        内置 AllHookPolicy（保持主对话 UI 行为零变化）。
        """
        if self._hook_policy_obj is not None:
            return self._hook_policy_obj
        try:
            from ...registries.hook_policy_registry import HookPolicyRegistry
            from ...contracts.hook_policy import (
                SCOPE_MAIN,
                HookDecision,
                HookEvent,
            )

            registry = HookPolicyRegistry.get_instance()
            policy_id = self._hook_policy_id
            if policy_id is None:
                # 未指定 id：尊重当前主域激活（向后兼容用户切换策略）
                self._hook_policy_obj = registry.get_active(SCOPE_MAIN)
                return self._hook_policy_obj
            # 指定 id（如团队成员窗口 "team_member"）：按 id 直接定位策略对象，
            # 不调用 set_active —— 避免污染其他 scope（main）的激活状态。
            item = registry.policies().get(policy_id)
            self._hook_policy_obj = item if item is not None else registry.get_active(SCOPE_MAIN)
        except Exception as exc:
            logger.warning(f"[HookPolicy] resolve 异常，回退 AllHookPolicy: {exc!r}")
            from ...contracts.hook_policy import HookDecision, HookEvent

            class _FallbackAll:
                id = "all"
                scope = "main"

                def should_trigger(self, event: HookEvent) -> HookDecision:
                    return HookDecision.TRIGGER

            self._hook_policy_obj = _FallbackAll()
        return self._hook_policy_obj

    def _should_run_hook(self, event) -> bool:
        """按 _hook_policy_obj 判定给定事件是否触发"""
        try:
            policy = self._hook_policy_obj_resolve()
            return policy.should_trigger(event).value == "trigger"
        except Exception:
            return True  # 异常保守放行

    def _check_loop_round_limit(self) -> bool:
        """轮数上限检查（返回 True=超限应结束）。默认策略 None=不限，零行为变化。

        异常安全：策略 max_rounds 拖异常时回退 None（不限），与 _adapter_flags 防御风格一致。
        """
        self._loop_round_count = getattr(self, "_loop_round_count", 0) + 1
        try:
            max_rounds = self._loop_policy().max_rounds(self.llm_config or {})
        except Exception as exc:
            logger.warning(f"[LoopPolicy] max_rounds 调用异常，回退默认（不限）: {exc!r}")
            max_rounds = None
        if max_rounds is not None and self._loop_round_count > max_rounds:
            logger.warning(f"[LoopPolicy] 达到最大轮数 {max_rounds}（{self._loop_policy().id}），主动结束本轮对话")
            return True
        return False

    def _fail_limit(self, messages: list, code: str, reason: str) -> None:
        """保留已完成的工具结果，错误终态同时驱动引擎收尾与 CLI 非零退出。"""
        self._defer_unread_mail()
        if turn := getattr(self, "_agent_turn", None):
            turn.failure = code
        logger.warning(f"[WorkerLimit] {code} {reason}")
        self._emit_with_callback("finished_with_messages", self.finished_with_messages, messages)
        self._clear_pending_response_state()
        self._emit_with_callback("error_occurred", self.error_occurred, f"[{code}] {reason}")

    def _lifetime_limit(self) -> float:
        default_lifetime = self.DEFAULT_WORKER_LIFETIME_S
        try:
            lifetime_s = float(self.MAX_WORKER_LIFETIME_S)
        except Exception as exc:
            logger.warning(
                f"[WorkerLifetime] MAX_WORKER_LIFETIME_S 读取异常（{exc!r}），回退默认 {default_lifetime}"
            )
            lifetime_s = default_lifetime
        if not math.isfinite(lifetime_s) or lifetime_s < 0:
            logger.warning(
                f"[WorkerLifetime] MAX_WORKER_LIFETIME_S={lifetime_s!r} 非法（0=关闭，正数=秒数），"
                f"回退默认 {default_lifetime}"
            )
            lifetime_s = default_lifetime
        return lifetime_s

    def _lifetime_expired(self) -> bool:
        started = self.__dict__.get("_run_started_at")
        limit = self._lifetime_limit()
        return started is not None and limit > 0 and time.monotonic() - started > limit

    def _stop_if_over_limit(self, messages: list) -> bool:
        reason = self._worker_lifetime_reason()
        if not reason:
            return False
        code = "timeout" if self._lifetime_expired() else "budget_exhausted"
        self._fail_limit(messages, code, reason)
        return True

    def _worker_lifetime_reason(self) -> str:
        """[WorkerLifetime] 返回超限原因（空串=未超限），调用方须保存快照并报告失败。

        总寿命：run() 起点起算的 monotonic 时长 > MAX_WORKER_LIFETIME_S；
        续轮：Stop hook / hook 队列注入导致的 continue 次数 > MAX_CONTINUATIONS。
        **两个开关互不干扰、各自独立判定**：阈值 0 = 关闭该限制；负数 = 非法回退默认。
        属性缺失（__new__ 测试桩未跑 run）视为未超限。
        """
        lifetime_s = self._lifetime_limit()
        if lifetime_s == 0:
            lifetime_s = None  # 0（含回退到默认 0）= 显式关闭寿命检查，None 与「关闭」区分开便于条件包裹
        started = getattr(self, "_run_started_at", None)
        if started is None:
            # run() 里初始化紧邻 while 之前，正常不可达；真出现说明守卫输入缺失
            logger.debug("[WorkerLifetime] _run_started_at 缺失（对象未跑 run），寿命守卫跳过")
        elif lifetime_s is not None:
            elapsed = time.monotonic() - started
            if elapsed > lifetime_s:
                return f"总寿命 {elapsed:.2f}s 超过上限 {lifetime_s:g}s"
        # 续轮检查独立执行：寿命设 0 关闭不得连带关闭续轮守卫（P0 单边耦合回归）
        try:
            max_cont = int(self.MAX_CONTINUATIONS)
        except Exception as exc:
            logger.warning(f"[WorkerLifetime] MAX_CONTINUATIONS 读取异常（{exc!r}），回退 8")
            max_cont = 8
        if max_cont < 0:
            logger.warning(
                f"[WorkerLifetime] MAX_CONTINUATIONS={max_cont!r} 非法（0=关闭，正数=次数），回退 8"
            )
            max_cont = 8
        if max_cont != 0:
            cont = getattr(self, "_continuation_count", 0)
            if cont > max_cont:
                return f"hook 续命 {cont} 次超过上限 {max_cont} 次"
        return ""

    def _requires_reasoning_content(self) -> bool:
        """thinking 模式下，兼容要求 tool-call assistant 保留 reasoning_content 字段的 provider。

        实现已迁入系统插件 plugins/system-model-adapters/model_adapters/openai.py（可被插件覆盖）。
        """
        return self._adapter_flags().requires_reasoning_content

    def _is_gemini_model(self) -> bool:
        """当前 worker 是否为 Gemini 模型（需特殊处理 thought_signature）。

        实现已迁入系统插件 plugins/system-model-adapters/model_adapters/openai.py（可被插件覆盖）。
        """
        return self._adapter_flags().is_gemini

    def _use_responses_api(self) -> bool:
        """当前模型是否走 Responses API（/v1/responses）。

        实现已迁入系统插件 plugins/system-model-adapters/model_adapters/openai.py（可被插件覆盖）。
        仅保留为兼容读取：分派以 ``_resolve_transport_id`` 为准。
        """
        return self._adapter_flags().use_responses_api

    def _resolve_transport_id(self, llm_config: Dict) -> Optional[str]:
        """协议单点裁决：旧键显式 > 协议入口 > adapter 声明 > 注册表默认。

        返回 transport id（None = 默认 openai_chat）。映射规则与子智能体共用
        ``plugins.conversation_engine.core.workers.protocol_dispatch.resolve_transport_target``。
        """
        from .protocol_dispatch import resolve_transport_target

        target = resolve_transport_target(llm_config, self._adapter_flags())
        return target if isinstance(target, str) else None

    def _resolve_use_responses(self, llm_config: Dict) -> bool:
        """是否走 responses 协议（``_resolve_transport_id`` 的布尔投影）。"""
        return self._resolve_transport_id(llm_config) == "openai_responses"

    def _make_api_call(self, messages: List[Dict], use_cache: bool = True) -> (bool, bool):
        control = RequestControl(lambda: self._is_cancelled or self._lifetime_expired())
        with control.activate():
            try:
                result = self._request_with_retries(messages, use_cache, control)
                if self._is_cancelled or self._lifetime_expired():
                    return None, None
                control.remaining()
                return result
            except Exception:
                if self._is_cancelled or self._lifetime_expired():
                    self._restore_partial_content_backup()
                    return None, None
                control.remaining()
                raise
            finally:
                self._retry_snapshot = None

    def _request_with_retries(self, messages: List[Dict], use_cache: bool, control: RequestControl):
        """
        发起 API 调用。

        性能优化：
        1. 使用缓存的 API 消息，避免每次都重新处理所有消息
        2. 使用缓存的 HTTP 客户端，避免每次都创建新客户端
        3. 预构建 API 参数，避免每次都重复处理
        """
        # [T22-B1] httpx/httpcore 延迟化：重试分类与 ReadError 捕获所需，
        # 函数内按需加载（本函数是唯一消费点；首次调用时 openai 已由
        # build_openai_client 拉起 httpx，此处零额外成本）
        import httpcore
        import httpx
        # 🛡️ 清除旧响应引用，确保 cancel() 不关闭过期连接
        with self._stream_lock:
            self._current_response = None

        if self._is_cancelled:
            return None, None

        # 在重试前保存部分接收到的内容备份，用于协议错误重试失败后恢复
        # 协议错误（如 RemoteProtocolError）重试前会清空 _response_chunks 等中间状态，
        # 但如果所有重试都失败，这些内容需要用于异常路径的 _build_response_message_sequence 构建 partial 消息。
        self._partial_content_backup = None

        # 在工具、动态 hook 和本轮输入全部就绪后，投影本次请求的副本。保留会话原文及追加缓存。
        from ...registries.context_policy_registry import ContextPolicyRegistry

        ctx = None

        summary_started = None
        previous = {}

        def install(checkpoint):
            nonlocal summary_started, previous
            if not self._is_cancelled:
                from ..context.activity import checkpoint_activity

                self.context_checkpoint.emit(checkpoint)
                self._emit_compaction_status(checkpoint.get("state", {}))
                event = checkpoint_activity(previous, checkpoint, summary_started is not None)
                previous = checkpoint
                if summary_started is not None:
                    event = event or {"kind": "interrupted"}
                    event["seconds"] = int(time.monotonic() - summary_started)
                    summary_started = None
                if event:
                    self._publish_context_activity(event)

        source_messages = messages
        project_request = ContextPolicyRegistry.get_instance().projects_requests()
        if project_request:
            from ..context.request import RequestContext, collect_summary

            ctx = self.__dict__.get("_request_context")
            if ctx is None:
                ctx = self._request_context = RequestContext(
                    self.__dict__.get("_compaction_cache"),
                    tool_executor=getattr(self, "tool_executor", None),
                    session_id=getattr(self, "session_id", ""),
                )

            previous = ctx.cache

            def on_summary(name):
                nonlocal summary_started
                from ..context.activity import clean_activity

                if summary_started is None:
                    summary_started = time.monotonic()
                self._publish_context_activity(clean_activity({"kind": "running", "model": name}))

            def cancelled():
                return self._is_cancelled or self._lifetime_expired()

            def summarize(request):
                transport = self._get_chat_transport(self._resolve_transport_id(self.llm_config))
                return collect_summary(
                    request,
                    self.llm_config,
                    transport,
                    cancelled,
                    stream_guard=self._guard_summary_stream,
                    raise_on_failure=True,
                    auth_headers=self._build_auth_headers(),
                )

            try:
                projected = ctx.project(
                    messages,
                    self.llm_config,
                    self.tools,
                    summarize,
                    install,
                    cancelled=cancelled,
                    stream_guard=self._guard_summary_stream,
                    on_summary=on_summary,
                )
            finally:
                if summary_started is not None:
                    self._publish_context_activity({"kind": "interrupted"})
            if self._is_cancelled or self._lifetime_expired():
                return None, None
            if projected is not messages:
                messages = projected
                use_cache = False
        else:
            self.__dict__.pop("_request_context", None)
            from ..context.pipeline import ContextPipeline

            messages = ContextPipeline().filter_request(messages, self.llm_config)
            if messages is not source_messages:
                use_cache = False

        # 性能优化：使用缓存的 API 消息。cache 常驻轻量 image_ref 形态（出口已
        # 回收），发送前 _materialize_for_send 物化出 data URI 副本（请求作用域）
        # [T-C] responses 模式跳过 chat 形态序列化：transport 只消费内部 messages
        # （自己序列化 input_items），chat 形态 api_messages 对它无效——白付
        # revive/revoke 双扫 + 全量序列化 + 缓存物化，每轮工具迭代 O(N) 纯开销。
        # 判据必须用原始 flags（_serialize_for_api 内部强制 False 后不可判）。
        # 安全性：2013/missing_args 自愈带 not _is_responses_transport 守卫，不受
        # api_messages=None 影响；hook 注入基座 run() 的 cache 初始化保留不动。
        _responses_mode = False
        try:
            _responses_mode = bool(self._adapter_flags().use_responses_api)
        except Exception:
            _responses_mode = False

        if _responses_mode:
            api_messages = None
        elif use_cache and self._api_messages_cache is not None:
            api_messages = self._materialize_for_send(self._api_messages_cache)
        else:
            fresh = self._serialize_for_api(messages).messages
            if use_cache:
                # cache 常驻轻量 image_ref 形态；materialize 副本只进发送作用域
                self._set_api_messages_cache(fresh)
                self._api_messages_built = True
            api_messages = self._materialize_for_send(fresh)
        model = str(self.llm_config.get("模型名称", "gpt-4o") or "gpt-4o")
        check_request_budget(
            api_messages if api_messages is not None else messages, self.tools, self.llm_config, strict=project_request
        )
        # 认证头（bce / 服务商伪装头）：由 worker 统一算出后交给 transport/原生通道
        auth_headers = self._build_auth_headers()

        max_retries = MAX_SENDS
        # 协议分派（Phase 3：responses 也是 transport 插件，worker 只认 id）：
        # 1) 手选 transport:<id> / 旧键 responses / 协议入口 responses
        # 2) adapter 声明（flags.protocol / extra["transport"]）
        # 3) 注册表默认（openai_chat）
        transport_id = self._resolve_transport_id(self.llm_config)
        active_transport = self._get_chat_transport(transport_id)
        # 自愈（tool_order / missing_args）修的是 chat 形态 api_messages；
        # responses 由 transport 自己从内部消息序列化，chat 形态修复对它无效
        _is_responses_transport = getattr(active_transport, "id", "") == "openai_responses"
        if active_transport is not None and not self._transport_supports_streaming(active_transport):
            self.stream = False
        # sink 配对校验：transport 声明的 sink_id 缺失时提前报错（否则静默用错 sink 解析响应）
        self._verify_sink_pairing(active_transport)
        logger.trace(
            f"[Transport] model={model} transport={getattr(active_transport, 'id', None) or 'default'}"
        )

        retry_delay = 5
        retries = 0

        # 401 自愈只做一次：刷新后仍 401 说明凭据本身不可用，继续重试无意义
        auth_retried = False
        context_overflow_retried = False
        payload_too_large_retried = False

        for attempt in range(max_retries):
            # 用户取消或运行预算耗尽时立即退出重试循环
            if self._is_cancelled or self._lifetime_expired():
                logger.info("[API] 重试被用户取消")
                return None, None
            control.remaining()
            # 用户插话在循环顶部消费后，可能恰好在请求发出前到达。
            # 每次 attempt 都复核，避免已排队的用户消息被旧上下文请求抢先发送。
            if self._has_pending_interject():
                logger.info(f"[API] 检测到用户插话，放弃剩余重试（attempt={attempt}）")
                return self._abort_retry_for_interject()
            try:
                # 请求发出与响应归一全在 transport 内，产出 StreamEvent 流由 sink 消费。
                # stream 已由 _transport_supports_streaming 决定，此处不再硬设。
                # TTFT 与请求起点同源重置：重试后 elapsed_ms 只算最后一次请求，
                # 沿用上一次的 ttft 会出现 ttft>elapsed（生成秒为负）。
                self._llm_req_t0 = time.monotonic()
                self._last_ttft_ms = 0.0
                # 新一次请求 = 新连接：空闲计时与「已输出」判定都要从零开始，
                # 否则上一次已产出内容会让本轮首字前就用窄档阈值（90s 而非 180s）。
                self._stream_saw_output = False
                self._stream_idle_aborted = False
                self._stream_last_chunk_ts = time.monotonic()
                send_messages = api_messages
                if getattr(active_transport, "id", "") == "openai_chat" and (
                    strategy := self.__dict__.get("_runtime_strategy")
                ):
                    send_messages = strategy.request_messages(api_messages)
                if audit := self._runtime_audit():
                    from . import runtime_audit

                    runtime_audit.project(
                        audit, "send", source_messages, send_messages if send_messages is not None else messages,
                        self.tools, policy="context.request" if project_request else "context.filter", attempt=attempt,
                    )
                response = active_transport.create_stream(
                    self.llm_config,
                    messages,
                    tools=self.tools,
                    auth_headers=auth_headers,
                    api_messages=send_messages,
                )
                if attempt > 0:
                    self._retry_snapshot = None
                    self.retry_resolved.emit()
                # 🛡️ 流式响应处理移入重试循环，流式协议错误可完整重试
                try:
                    return self._consume_stream_via_sink(
                        response,
                        transport=active_transport,
                        token_update_callback=self.__dict__.get("_token_update_callback"),
                    )
                except (httpx.ReadError, httpcore.ReadError):
                    # ⚠️ ReadError 不一定是用户取消：
                    # - cancel() 关闭 HTTP 连接 → 抛 ReadError（用户取消，静默返回）
                    # - 真实网络断流（服务端/代理断开、网络抖动）→ 同样抛 ReadError
                    # 修复前把所有 ReadError 都当用户取消静默返回 (False, False)，
                    # 主循环 `if not tool_calls_found:` 会误走「正常完成」路径，
                    # 工具迭代静默中断且无报错弹窗、无重试。
                    if self._is_cancelled:
                        return None, None
                    # 真实网络错误：备份已接收内容并清除中间状态，
                    # 交给外层通用网络重试逻辑（is_retryable_network=True）接管。
                    # 不清除的话，重试成功后 _response_chunks 会累积两段内容（重复文本）。
                    self._partial_content_backup = {
                        "content_blocks": list(getattr(self, "_response_content_blocks", []) or []),
                        "response_chunks": list(getattr(self, "_response_chunks", []) or []),
                    }
                    self._clear_pending_response_state()
                    raise
                finally:
                    # 🛡️ 同线程收尾：任何路径（正常/取消/异常/重试前丢弃）都关闭响应
                    self._finish_stream_response(response)
            except Exception as e:
                if self._is_cancelled or self._lifetime_expired():
                    self._restore_partial_content_backup()
                    return None, None
                control.remaining()
                may_resend = attempt < max_retries - 1 and control.can_retry(e)
                # [T16-B1] 原 except BadRequestError 独立子句合并至此：BadRequestError
                # 是 APIError 子类，原结构从不流入 Exception 子句，守卫后语义等价。
                # 2013 顺序修复 / Missing required arguments 恢复命中即 continue 重试，
                # 不可修复走到块尾保持原 raise。
                _OE = _get_openai_errors()
                if isinstance(e, _OE["bad_request"]):
                    error_str = str(e)
                    if may_resend and not context_overflow_retried and _is_context_overflow_error(error_str):
                        try:
                            limit = _provider_limit(error_str)
                            retry_config = self.llm_config
                            if ctx is not None and limit:
                                # 使用完整历史与较小的窗口重新投影，不把短副本写入追加缓存。
                                from ..modelmeta.model_capabilities import resolve_context_limit

                                ctx.provider_limit = min(limit, resolve_context_limit(self.llm_config))
                                retry_config = {**self.llm_config, "声明_上下文长度": ctx.provider_limit}
                                retry = ctx.project(source_messages, retry_config, self.tools, None, install)
                            elif not project_request:
                                retry = self._trim_messages_for_context(messages, error_str)
                                retry_config = {**self.llm_config, "声明_上下文长度": limit}
                            else:
                                retry = None
                            if retry and retry != messages:
                                fresh = None if _is_responses_transport else self._serialize_for_api(retry).messages
                                payload = self._materialize_for_send(fresh) if fresh is not None else None
                                check_request_budget(
                                    payload if payload is not None else retry, self.tools, retry_config, strict=True
                                )
                                messages, api_messages = retry, payload
                                use_cache = False
                                context_overflow_retried = True
                                continue
                        except ContextBudgetError:
                            raise
                        except Exception as trim_error:
                            logger.warning(f"[Context] provider 超限后的自动收缩失败: {trim_error}")
                    # 检测 tool call result 错误码 2013
                    is_tool_call_order_error = (
                        "2013" in error_str
                        or "tool call result does not follow tool call" in error_str.lower()
                        or "tool_calls" in error_str.lower()
                    )

                    if is_tool_call_order_error and may_resend and not _is_responses_transport:
                        # 自动修复 tool result 顺序问题
                        logger.warning("[API] 检测到 tool call result 顺序错误 (2013)，尝试自动修复...")
                        # 🛡️ 仅调用一次修复：api_messages 与 messages 的 tool_call_id 集合等价
                        # （messages_to_api 是保结构转换），结果直接复用，杜绝重复扫描同一份数据
                        # P4 直通下 api_messages 可能与 cache 同引用；本修复的中断分支会
                        # 原地 pop tool_calls，先做骨架拷贝防 cache 污染（拷贝路径下本为副本）
                        _repair_target = [dict(m) if isinstance(m, dict) else m for m in api_messages]
                        fixed_messages, was_fixed = self._fix_tool_result_order(_repair_target)

                        if was_fixed:
                            fixed_sanitized = self._serialize_for_api(fixed_messages).messages
                            # cache 存轻量形态；重试发送用物化副本（data URI 只在本作用域）
                            if use_cache:
                                self._set_api_messages_cache(fixed_sanitized)
                            api_messages = self._materialize_for_send(fixed_sanitized)
                            # 同步修复源头 current_messages：fixed_messages 与 messages 同型（都是内部格式），
                            # 直接 slice 赋值即可固化源头，避免再次调用 _fix_tool_result_order
                            if fixed_messages is not messages:
                                messages[:] = fixed_messages
                            logger.warning(f"[API] 已修复消息顺序，已同步源头，重试 (attempt {attempt + 1}/{max_retries})")
                            continue
                        else:
                            logger.error("[API] 无法自动修复 tool call result 顺序问题 - 可能需要查看上面的消息结构")

                    # 检测 Missing required arguments 错误（工具参数丢失）
                    is_missing_args_error = (
                        "Missing required arguments" in error_str or "missing a required argument" in error_str.lower()
                    )

                    if is_missing_args_error and may_resend and not _is_responses_transport:
                        logger.warning("[API] 检测到工具参数丢失错误，尝试从历史消息中恢复...")

                        # 尝试从历史消息中恢复 tool_calls 的参数
                        fixed_messages = self._try_recover_tool_arguments(api_messages)

                        if fixed_messages is not None:
                            from ..context.pipeline import ContextPipeline

                            fixed_messages = ContextPipeline().filter_request(fixed_messages, self.llm_config, projected=True)
                            fixed_sanitized = self._serialize_for_api(fixed_messages).messages
                            if use_cache:
                                self._set_api_messages_cache(fixed_sanitized)
                            api_messages = self._materialize_for_send(fixed_sanitized)
                            logger.warning(f"[API] 已恢复工具参数，已更新缓存，重试 (attempt {attempt + 1}/{max_retries})")
                            continue
                        else:
                            logger.warning("[API] 无法恢复工具参数，保持现有消息")

                    # 其他 BadRequestError 继续抛出
                    if hasattr(e, "response") and e.response is not None:
                        resp_body = getattr(e.response, "text", "") or ""
                        logger.error(f"[API] Error response body: {resp_body[:500]}")
                    raise
                error_str = str(e)
                error_type = type(e).__name__

                # 插件编程错误快速失败：transport/sink 的 NameError/AttributeError 等
                # 是代码 bug，重试永远不会自愈（每次都同炸）；立即终止并归因，
                # 避免与网络类错误混在一起让用户看不到真正原因
                if isinstance(e, _PLUGIN_CODE_ERRORS):
                    logger.error(
                        f"[API] 协议插件代码异常，终止重试: {error_type}: {error_str[:200]}"
                    )
                    self._restore_partial_content_backup()
                    raise

                # 401 自愈：OAuth access_token 可能在本地过期时间之前被服务端吊销
                # （OpenCode 实测：expires_in 报 30 天，链却被提前作废），换新凭据
                # 后重试一次。无钩子 / 刷新失败按原错误抛出，避免把填错的 key 也
                # 反复重试。
                if may_resend and not auth_retried and getattr(e, "status_code", None) == 401:
                    auth_retried = True
                    if self._retry_after_auth_error():
                        auth_headers = self._build_auth_headers()
                        logger.warning(
                            f"[API] 401 鉴权失败，已刷新凭据并重试 (attempt {attempt + 1}/{max_retries})"
                        )
                        continue

                # 413 兜底：发送侧图片总量预算之外仍超限时，自动把较早图片降级为
                # 文本占位后重试一次（最新一张保留），不直接报错。
                if (
                    not payload_too_large_retried
                    and may_resend
                    and (getattr(e, "status_code", None) == 413 or _is_payload_too_large_error(error_str))
                ):
                    payload_too_large_retried = True
                    dropped = 0
                    if api_messages is not None:
                        retry_api = _copy_messages_with_content(api_messages)
                        dropped = _shrink_payload_images(retry_api, _RETRY_IMAGE_TOTAL_BUDGET_BYTES)
                        if dropped:
                            api_messages = retry_api
                    if not dropped:
                        retry_messages = _copy_messages_with_content(messages)
                        dropped = _shrink_payload_images(retry_messages, _RETRY_IMAGE_TOTAL_BUDGET_BYTES)
                        if dropped:
                            messages = retry_messages
                    if dropped:
                        logger.warning(
                            f"[API] 413 请求体过大，已省略 {dropped} 张较早图片后重试 "
                            f"(attempt {attempt + 1}/{max_retries})"
                        )
                        continue

                # 判断是否应该重试 - 使用异常继承关系系统性覆盖
                # httpx/httpcore 的异常体系：
                # - NetworkError: 连接失败、协议错误等
                # - TimeoutException: 所有超时（Read/Write/Connect）
                # - ProtocolError: 协议层错误（RemoteProtocolError, LocalProtocolError）
                is_retryable_network = isinstance(e, (httpx.NetworkError, httpcore.NetworkError, httpx.ProxyError))
                # 第三方传输可能直接冒泡套接字异常。只在响应开始前重试，仍受请求预算约束。
                if isinstance(e, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
                    is_retryable_network = not control.response_started
                is_retryable_timeout = isinstance(
                    e, (httpx.TimeoutException, httpcore.TimeoutException, _OE["timeout"], UploadTimeout)
                )
                is_retryable_protocol = isinstance(e, (httpx.ProtocolError, httpcore.ProtocolError))
                status = getattr(e, "status_code", None)
                is_rate_limit = isinstance(e, _OE["rate_limit"]) or status == 429
                # 服务端过载/繁忙（如 MiniMax 的 2064、OpenAI 的 503）应重试。
                # 除标准 "2064"/"overload" 信号外，还兜底识别两类透传消息：
                # 1) SSE 流内错误事件：openai SDK 将其包装为通用 APIError（无 status_code
                #    属性），但服务端文本含 5xx 状态码（如 "[503]"）
                # 2) 队列已满等过载信号（如 MiniMax 的 "The request queue is full"）
                _err_lower = error_str.lower()
                is_server_overload = isinstance(e, _OE["api"]) and (
                    "2064" in error_str
                    or "overload" in _err_lower
                    or re.search(r"\b(5\d{2})\b", error_str) is not None
                    or "request queue is full" in _err_lower
                    or "queue is full" in _err_lower
                    or "streaming response failed" in _err_lower
                )
                is_conn_error = isinstance(e, _OE["api_connection"])
                # 通用 5xx：服务端临时故障（如 MiniMax 的 999/1000、OpenAI 500）应重试
                is_internal_server_error = isinstance(e, _OE["internal_server"]) or (
                    isinstance(status, int) and 500 <= status < 600
                )
                # 流内瞬态错误：transport/sink 插件在 StreamInterruptedError 上声明
                # retryable（HTTP 200 + SSE error 事件，SDK 不抛 APIError，如网关的
                # upstream_error / server_error）。截断/过滤/空响应默认 False。
                is_stream_transient = isinstance(e, StreamInterruptedError) and bool(
                    getattr(e, "retryable", False)
                )

                should_retry = (
                    is_rate_limit
                    or is_server_overload
                    or is_stream_transient
                    or is_conn_error
                    or is_retryable_network
                    or is_retryable_timeout
                    or is_retryable_protocol
                    or is_internal_server_error
                )
                # 额度耗尽（如 Anthropic/Kimi 的 429 exceeded_current_quota_error）不是
                # 瞬时限速：反复等待重试不会恢复，还会让报错卡片长时间不出现。交回
                # _handle_error 立即以报错卡片呈现。
                if should_retry:
                    try:
                        from .error_handler.error_classifier import (
                            FailoverReason,
                            classify_error,
                        )

                        _classified = classify_error(e)
                        if _classified is not None and _classified.reason == FailoverReason.billing:
                            should_retry = False
                    except Exception:
                        pass

                if should_retry and may_resend:
                    # 🛡️ 已取消则不再 emit 信号也不重试
                    if self._is_cancelled:
                        logger.info("[API] 检测到取消，放弃重试")
                        return None, None

                    # 🛡️ 重试前清理已接收的半截内容（否则重试成功的文本会拼到旧内容
                    # 后头，用户看到重复段落）。需要清理的场景：
                    # - 协议错误：流在中途解析失败，已有部分内容
                    # - 空闲超时 / 读超时（P1）：连接死了但服务端此前已吐过内容
                    # 判据用「是否已收到过内容」而非异常类型：只要有半截内容，
                    # 重试就会重复；没有内容时清理是空操作，无副作用。
                    _has_partial = bool(
                        self.__dict__.get("_response_content_blocks") or self.__dict__.get("_response_chunks")
                    )
                    if is_retryable_protocol or _has_partial:
                        # ⚠️ 备份已接收的流式内容，防止重试全部失败后内容丢失
                        # 见 _make_api_call 方法顶部的说明
                        self._partial_content_backup = {
                            "content_blocks": list(getattr(self, "_response_content_blocks", []) or []),
                            "response_chunks": list(getattr(self, "_response_chunks", []) or []),
                        }
                        self._clear_pending_response_state()

                    elif self._current_tool_calls:
                        # 工具参数可能先于正文抵达。丢弃断线请求的半包，不能拼进下一次派发。
                        self._clear_pending_response_state()

                    from .error_handler.retry_helper import get_retry_delay

                    wait_time = get_retry_delay(e, attempt, retry_delay)
                    if wait_time >= control.remaining():
                        self._restore_partial_content_backup()
                        raise
                    cause = network_cause(e)
                    if isinstance(cause, httpx.ProxyError):
                        retry_reason = _proxy_failure_label(cause)
                    elif is_rate_limit:
                        retry_reason = "RateLimit"
                    elif is_server_overload:
                        retry_reason = "ServerOverload"
                    elif is_stream_transient:
                        retry_reason = "ServerOverload"
                    elif is_internal_server_error:
                        retry_reason = "InternalServerError"
                    elif is_retryable_timeout:
                        retry_reason = "Timeout"
                    elif is_retryable_protocol:
                        retry_reason = "ProtocolError"
                    else:
                        retry_reason = "ConnectionError"
                    retry_limit = retries + control.remaining_retries(e, max_retries - attempt - 1)
                    retries += 1
                    _cause = repr(getattr(e, "__cause__", None))
                    _base_url = str((self.llm_config or {}).get("API_URL") or "") or "<empty>"
                    _client = self.__dict__.get("_http_client")
                    logger.warning(
                        f"[API] {retry_reason} ({error_type}): {error_str[:120]}, "
                        f"cause={_cause[:200]}, base_url={_base_url}, "
                        f"client={'none' if _client is None else id(_client)}, "
                        f"retrying in {wait_time}s (retry {retries}/{retry_limit})"
                    )
                    # 同端口换节点也可能留下旧隧道。只释放 worker 自建的连接池，退避结束后再读代理。
                    control.reconnecting = (
                        is_conn_error or is_retryable_network or is_retryable_protocol or is_retryable_timeout
                    )
                    if control.reconnecting and self._http_client_key is not None:
                        self._close_http_client()
                    # 后台会话切回时按同一截止点恢复，不能重新等待整个退避周期。
                    status_args = (retry_reason, retries, retry_limit, wait_time)
                    self._retry_snapshot = (*status_args, time.monotonic() + wait_time)
                    self.retry_status.emit(*status_args)
                    # 可取消的睡眠：每0.5秒检查一次取消标志
                    elapsed = 0.0
                    step = 0.5
                    while elapsed < wait_time:
                        # 用户插话：立即中止退避等待，不等剩余重试
                        if self._has_pending_interject():
                            logger.info(f"[API] 重试等待被用户插话打断（attempt={attempt + 1}）")
                            return self._abort_retry_for_interject()
                        if self._is_cancelled or self._lifetime_expired():
                            logger.info("[API] 重试等待已终止")
                            # 🛡️ 恢复备份：协议错误重试清空了 _response_content_blocks，
                            # 取消路径后续会通过 _cancel_with_stop_hook 调用
                            # _build_response_message_sequence 构建 partial 消息，
                            # 必须在此恢复备份让内容能被保存到会话。
                            self._restore_partial_content_backup()
                            return None, None
                        time.sleep(min(step, wait_time - elapsed, control.remaining()))
                        elapsed += step
                        # [ThreadGuard] 退避等待每 0.5s 推进一次算活动；
                        # 不预支 wait_time（审阅已确认它只用于 UI 展示）。
                        self.mark_active()
                    continue

                if not isinstance(e, TransportHTTPError) and (response := getattr(e, "response", None)) is not None:
                    resp_body = getattr(response, "text", "") or ""
                    logger.error(f"[API] Error response body: {resp_body[:500]}")
                _final_cause = repr(getattr(e, "__cause__", None))
                _final_base_url = str((self.llm_config or {}).get("API_URL") or "") or "<empty>"
                logger.error(
                    f"[API] 请求失败 {error_type}: {error_str[:120]}, "
                    f"cause={_final_cause[:300]}, base_url={_final_base_url}"
                )
                # 🛡️ 恢复备份：协议错误重试清空了 _response_content_blocks 但重试失败，
                # 在 raise 前恢复备份，让 run() 的 except 块能通过 _build_response_message_sequence
                # 构建包含已接收内容的 partial 消息，避免内容丢失。
                self._restore_partial_content_backup()
                raise

    def _cap_max_output_tokens(self, model: str, requested: int) -> int:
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

        Returns:
            合理的 max_tokens 值
        """
        try:
            requested_int = int(requested)
        except Exception:
            return requested

        # 0. 模型真实输出上限优先（models.dev per-model，带 provider 走分区精确查）：
        #    命中即用 min(用户值, caps 上限)；用户未设（<=0）则直接用 caps 上限。
        #    这一层接通了此前被 family 级 8192/65536 覆盖掉的 per-model 真实上限。
        caps_max = get_caps_max_output_tokens(model, self.llm_config)
        if caps_max is not None:
            return caps_max if requested_int <= 0 else min(requested_int, caps_max)

        profile = get_provider_profile(self.llm_config)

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
            # o1/o3 系列支持高输出
            # 其他 openai 模型一般 16384，但用户明确设更高就尊重
        elif family == "anthropic":
            # Claude 系列上限一般为 8192
            pass
        elif family == "minimax":
            pass  # MiniMax 支持高输出

        # 4. 只做绝对上限保护（避免明显错误的极值）
        return min(requested_int, absolute_limit)

    @staticmethod
    def _extract_thought_signature(tc) -> Optional[str]:
        """从 OpenAI 兼容的 tool_call delta/对象中提取 Gemini thought_signature。

        Gemini OpenAI 兼容端点在 tool_call 上返回 extra_content.google.thought_signature。
        由于 openai SDK 的 BaseModel 配置了 extra='allow'，该字段会被保留在 model_extra，
        可通过 getattr 直接读取。无则返回 None。
        """
        ec = getattr(tc, "extra_content", None)
        if not ec or not isinstance(ec, dict):
            return None
        google = ec.get("google")
        if not isinstance(google, dict):
            return None
        sig = google.get("thought_signature")
        return sig if sig else None

    # ========== 并行工具执行 ==========
    # 用户交互类工具的串行化锁：确保同一时间只有一个工具等待用户响应（权限审批、提问）
    # 取消哨兵：与普通 None 返回值区分
    _TOOL_CANCELLED = object()

    def _execute_all_tools(self):
        """
        调度工具执行：根据调用情况选择串行或并行路径。

        - 如果所有工具都是非交互式的（无 question 工具），⏩ 并行执行
        - 如果包含 question 工具，需要用户交互，回退到串行执行
        """
        if not self._current_tool_calls or not self.tool_executor:
            return []

        # 重置工具执行取消标志，开始新的执行周期
        self._tool_execution_cancelled = False

        tool_calls = list(self._current_tool_calls.values())

        # 快速取消检查
        if self._is_cancelled or self._tool_execution_cancelled:
            for tc in tool_calls:
                self._emit_cancelled_tool_result(tc)
            return []

        # 检查是否有交互式工具（需要用户交互，不能并行）
        # T11-3a：registry.is_interactive() 驱动（插件注册 metadata["interactive"] 声明，
        # 如 question），主程序不写死工具名
        from ...dependencies import tools_registry

        registry = tools_registry()
        approved_calls = []
        denied = []
        review = getattr(getattr(self, "_session_events", None), "review", None)
        resuming = review and review.resume and not self._stop_hook_active
        readback = getattr(review, "readback", False) and not self._stop_hook_active
        for call in tool_calls:
            resolved = registry.resolve_forwarded_call(call)
            strategy = self.__dict__.get("_runtime_strategy")
            if strategy and strategy.active and strategy.audit.corrected:
                fn = resolved["function"]
                params = fn.get("arguments", {})
                if isinstance(params, str):
                    try:
                        params = json.loads(params)
                    except ValueError:
                        params = None
                if not isinstance(params, dict) or not strategy.correction_allowed(
                    fn["name"], params, registry.get(fn["name"])
                ):
                    return self._skip_tool_calls_for_interject("验收阶段只允许补齐未执行的目标，已跳过额外操作。")
            if resolved is not call or resuming or readback:
                from ...dependencies import tool_loading
                from ...dependencies import tool_names as _tool_names_service

                target = _tool_names_service.ToolNameMapper.to_native(resolved["function"]["name"])
                # 单项回读不能沿用历史写入授权。展开中转后、任何实际派发前检查整批。
                if readback:
                    entry = registry.get(target)
                    if not entry or entry.danger != "safe" or entry.metadata.get("nested_tools"):
                        return self._skip_tool_calls_for_interject("本轮只读，已跳过额外操作。请按当前要求核对已有结果。")
                # 限定补步目标后，仍走原有的角色、可见性检查和审批。
                if resuming and (len(tool_calls) != 1 or not review.allow_resume(target, registry)):
                    return self._skip_tool_calls_for_interject("补步仅允许查询定义或按顺序调用尚未执行的目标。")
                sid = getattr(self, "session_id", "")
                blocked = self.tool_executor._denied_tools_for_call(None, sid)
                if not tool_loading.can_discover(target, sid, blocked):
                    denied.append({
                        "role": "tool", "tool_call_id": call["id"], "name": target, "success": False,
                        "content": "当前角色或助手档位不允许调用该工具。", "round_id": f"round_{id(call)}",
                    })
                    continue
            if resolved is not call:
                fn = call["function"]
                args = fn["arguments"]
                if isinstance(args, str):
                    args = json.loads(args)
                if not self._check_permission(fn["name"], args, call["id"], f"round_{id(call)}", denied):
                    return None
                if denied and denied[-1].get("tool_call_id") == call["id"]:
                    continue
            approved_calls.append(resolved)
        if not approved_calls:
            return denied
        order = {call["id"]: i for i, call in enumerate(tool_calls)} if denied else {}
        tool_calls = approved_calls
        names = [tc["function"]["name"] for tc in tool_calls]
        try:
            # 单个普通工具没有并发收益，直接走串行路径，避免线程池提交、
            # Future 等待和跨线程信号调度。多个独立工具仍走并行路径。
            serial = len(tool_calls) == 1 or any(
                registry.is_interactive(name)
                or (
                    (reg := registry.get(name)) is not None
                    and (reg.metadata.get("nested_tools") or (count > 1 and reg.metadata.get("ordered_calls")))
                )
                for name, count in Counter(names).items()
            )
        except Exception:
            serial = len(tool_calls) == 1 or "question" in names
        results = self._execute_tools_sequential(tool_calls) if serial else self._execute_tools_parallel(tool_calls)
        if not denied or results is None:
            return results
        # 中转被拒和已执行的结果交错时，仍与模型原始请求逐项对齐。
        return sorted(denied + results, key=lambda row: order[row["tool_call_id"]])

    def _skip_tool_calls_for_interject(self, reason="用户插话，已跳过本次工具调用") -> List[Dict]:
        """为插话到达后尚未执行的工具调用生成配对结果，保证 API 轨迹合法。"""
        results = []
        for tool_call in (self._current_tool_calls or {}).values():
            tool_call_id = tool_call.get("id")
            function = tool_call.get("function") or {}
            tool_name = function.get("name") or "tool"
            raw_arguments = function.get("arguments", "{}")
            try:
                arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
            except (json.JSONDecodeError, TypeError):
                arguments = {}
            if not tool_call_id:
                continue
            round_id = f"round_{id(tool_call)}"
            result_obj = type("ToolResult", (), {"success": False, "content": reason, "error": reason})()
            self._emit_with_callback(
                "tool_result_received",
                self.tool_result_received,
                tool_call_id,
                tool_name,
                arguments if isinstance(arguments, dict) else {},
                result_obj,
            )
            results.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "name": tool_name,
                    "arguments": arguments if isinstance(arguments, dict) else {},
                    "content": reason,
                    "success": False,
                    "round_id": round_id,
                    "ts_ms": int(time.time() * 1000),
                }
            )
        return results

    def _emit_cancelled_tool_result(self, tc):
        """发射单个工具被取消的结果信号"""
        tool_name = tc["function"]["name"]
        tool_call_id = tc["id"]
        try:
            args = json.loads(tc["function"]["arguments"])
        except Exception:
            args = {}
        self._emit_with_callback(
            "tool_result_received",
            self.tool_result_received,
            tool_call_id,
            tool_name,
            args,
            type("ToolResult", (), {"success": False, "content": None, "error": "用户中止"})(),
        )

    def _execute_tools_sequential(self, tool_calls):
        """
        串行执行工具调用（保留原有逻辑，用于包含 question 的场景）

        当工具列表中有 question 工具时使用此路径，
        因为 question 需要阻塞等待用户输入。
        """
        results = []
        for tc in tool_calls:
            if self._is_cancelled or self._tool_execution_cancelled:
                self._emit_cancelled_tool_result(tc)
                return []

            tool_name = tc["function"]["name"]
            tool_call_id = tc["id"]
            round_id = f"round_{id(tc)}"
            arguments, result = self._prepare_tool_arguments(tc, round_id)
            if result is not None:
                results.append(result)
                continue

            # ====== 发射 tool_call_started ======
            self._emit_tool_started(tool_call_id, tool_name, arguments, round_id)

            # ====== 权限检查（统一检查所有工具，包括 question）======
            should_continue = self._check_permission(tool_name, arguments, tool_call_id, round_id, results)
            self._mark_tool_phase(tool_call_id, "perm")
            if not should_continue:
                return None  # 取消
            if results and results[-1] and results[-1].get("tool_call_id") == tool_call_id:
                continue  # 权限拒绝，跳过执行

            # ====== 处理 question 工具 ======
            if tool_name == "question":
                return self._handle_question_tool(tool_call_id, arguments)

            # ====== 执行工具 ======
            result_obj, result_content, success = self._execute_tool(tool_name, arguments, tool_call_id)
            self._mark_tool_phase(tool_call_id, "exec")
            if result_obj is self._TOOL_CANCELLED:
                return None

            # ====== 发射结果 ======
            self._emit_with_callback(
                "tool_result_received", self.tool_result_received, tool_call_id, tool_name, arguments, result_obj
            )
            results.append(
                self._build_result_dict(
                    tool_call_id, tool_name, arguments, result_content, success, round_id, result_obj
                )
            )

        return results

    def _execute_tools_parallel(self, tool_calls):
        """
        ⏩ 并行执行所有工具调用（使用线程池）

        分两阶段：
        1. 预处理：JSON 解析 + 参数校验（串行执行，快速失败）
        2. 执行：将有效工具提交到 ThreadPoolExecutor 并行执行
        """
        # ====== Phase 1: 预处理（串行） ======
        tasks = []  # [(index, tool_name, call_id, args, round_id), ...]
        # 原始下标就是结果槽位，参数错误、拒绝及乱序完成的任务使用同一顺序。
        slots = [None] * len(tool_calls)

        for idx, tc in enumerate(tool_calls):
            if self._is_cancelled or self._tool_execution_cancelled:
                self._emit_cancelled_tool_result(tc)
                return [row for row in slots if row is not None]

            tool_name = tc["function"]["name"]
            tool_call_id = tc["id"]
            round_id = f"round_{id(tc)}"
            arguments, result = self._prepare_tool_arguments(tc, round_id)
            if result is not None:
                slots[idx] = result
                continue

            tasks.append((idx, tool_name, tool_call_id, arguments, round_id))

        if not tasks:
            return slots

        # ====== Phase 2: 并行执行 ======
        # 使用模块级共享线程池 —— 避免每次调用都创建/销毁 ThreadPoolExecutor 的开销
        # 共享池 max_workers=8（上限），lazy 创建线程，空闲时不消耗 OS 线程资源
        executor = _SHARED_TOOL_POOL

        from contextvars import copy_context

        future_map = {}
        for idx, tool_name, tool_call_id, arguments, round_id in tasks:
            future = executor.submit(
                copy_context().run, self._execute_one_tool_parallel,
                tool_name,
                tool_call_id,
                arguments,
                round_id,
                idx,
            )
            future_map[future] = idx

        # 🛡️ 支持取消：用 wait() 循环替代 as_completed()，每 0.5s 检测取消标志
        # 避免 as_completed() 在工具线程完成前无限阻塞，导致 cancel() 无法生效
        pending = set(future_map.keys())
        while pending:
            if self._is_cancelled or self._tool_execution_cancelled:
                for f in pending:
                    f.cancel()  # 取消尚未启动的任务
                break
            done, pending = concurrent.futures.wait(
                pending,
                timeout=0.5,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for future in done:
                original_idx = future_map[future]
                try:
                    slots[original_idx] = future.result()
                except concurrent.futures.CancelledError:
                    pass  # 被取消的任务，忽略
                except Exception as e:
                    logger.error(f"[ToolCall] 并行工具执行异常: {e}")
                    tc = tool_calls[original_idx]
                    slots[original_idx] = {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": tc["function"]["name"],
                        "success": False,
                        "content": "工具执行状态未知，请核对实际结果，勿直接重复操作。",
                        "round_id": f"round_{id(tc)}",
                    }

        return [row for row in slots if row is not None]

    def _prepare_tool_arguments(self, tc, round_id):
        """串行、并行共用。非对象和无法完整解析的调用也必须按原 ID 返回失败。"""
        fn = tc["function"]
        tool_name, tool_call_id = fn["name"], tc["id"]
        raw = arguments = fn["arguments"]
        reason = "参数必须是 JSON 对象"
        if isinstance(raw, str):
            try:
                arguments = json.loads(raw)
            except json.JSONDecodeError as exc:
                arguments = tool_call_parser.smart_parse_arguments(raw, tool_name)
                if arguments is not None:
                    # 历史序列化只接受标准 JSON，保留实际执行参数，避免下一轮看到空对象。
                    fn["arguments"] = json.dumps(arguments).decode()
                reason = f"{exc}。请重新提交完整参数"
        if not isinstance(arguments, dict):
            preview = raw if isinstance(raw, str) else type(raw).__name__
            return None, self._build_json_parse_error(tool_name, preview, tool_call_id, round_id, reason)
        return arguments, self._check_required_args(tool_name, arguments, tool_call_id, round_id)

    def _build_json_parse_error(self, tool_name, raw_args, tool_call_id, round_id, error_msg):
        """构建 JSON 解析失败的错误结果并发射信号"""
        logger.warning(f"[ToolCall] 参数解析失败，tool={tool_name}, error={error_msg}")
        preview_args = {"_raw_args": raw_args[:500], "_status": "parse_failed"}
        self._emit_tool_started(tool_call_id, tool_name, preview_args, round_id)
        from ...dependencies import usage_hint

        message = f"[参数错误] {tool_name} 未执行。{error_msg}"
        hint = usage_hint.build_usage_hint(tool_name)
        if hint:
            message = f"{message}\n\n{hint}"
        error_result = {
            "success": False,
            "content": None,
            "error": message,
        }
        self._emit_with_callback(
            "tool_result_received", self.tool_result_received, tool_call_id, tool_name, preview_args, error_result
        )
        return {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": tool_name,
            "arguments": {"_raw_args": raw_args[:500]},
            "trace_phases": self._take_tool_phases(tool_call_id),
            "content": error_result["error"],
            "success": False,
            "round_id": round_id,
        }

    def _check_required_args(self, tool_name, arguments, tool_call_id, round_id):
        """检查必需参数，缺失则返回错误结果，否则返回 None"""
        required_for_call: Callable[[str, dict], list] | None = getattr(self.tool_executor, "required_for_call", None)
        required_args = (
            required_for_call(tool_name, arguments) if callable(required_for_call)
            else self.tool_executor._get_required_args(tool_name) or []
        )
        missing_args = [p for p in required_args if p not in arguments]
        if missing_args:
            logger.warning(f"[ToolCall] ⚠️ 缺少必需参数: tool={tool_name}, missing={missing_args}")
            from ...dependencies import usage_hint

            hint = usage_hint.build_usage_hint(tool_name, missing_args)
            content = f"Error: Missing required arguments: {missing_args}"
            if hint:
                content = f"{content}\n\n{hint}"
            error_result = {
                "success": False,
                "content": None,
                "error": content,
            }
            self._emit_tool_started(tool_call_id, tool_name, arguments, round_id)
            self._emit_with_callback(
                "tool_result_received", self.tool_result_received, tool_call_id, tool_name, arguments, error_result
            )
            return {
                "role": "tool",
                "tool_call_id": tool_call_id,
                "name": tool_name,
                "arguments": arguments,
                "trace_phases": self._take_tool_phases(tool_call_id),
                "success": False,
                "content": content,
                "round_id": round_id,
            }
        return None

    def _emit_tool_started(self, tool_call_id, tool_name, arguments, round_id):
        """发射 tool_call_started 信号

        ⚠️ 这是顺序 / 并行两条执行路径的公共起点，分阶段计时的 t0 打在这里。
        """
        self._mark_tool_start(tool_call_id)
        if self.tool_start_callback:
            self.tool_start_callback(tool_call_id, tool_name, arguments, round_id)
        else:
            self._emit_with_callback(
                "tool_call_started", self.tool_call_started, tool_call_id, tool_name, arguments, round_id
            )

    def _handle_question_tool(self, tool_call_id, arguments):
        """处理 question 工具调用（阻塞等待用户回答）"""
        if audit := self._runtime_audit():
            from .runtime_audit import scope

            audit.consume(tool_call_id, "question", scope(self, arguments, "question"))
        questions = arguments.get("questions", [])
        if not questions and "question" in arguments:
            questions = [
                {
                    "question": arguments["question"],
                    "options": arguments.get("options", []),
                    "multiple": arguments.get("multiple", False),
                }
            ]
        # 规范化选项格式
        for q in questions:
            opts = q.get("options", [])
            normalized = []
            for opt in opts:
                if isinstance(opt, str):
                    normalized.append({"label": opt, "description": ""})
                elif isinstance(opt, dict):
                    desc = opt.get("description", "")
                    label = opt.get("label")
                    if not label:
                        for key in ("name", "text", "value", "title"):
                            label = opt.get(key)
                            if label:
                                break
                    if not label:
                        if desc and len(opt) <= 1:
                            label = desc
                            desc = ""
                        else:
                            for v in opt.values():
                                if isinstance(v, str):
                                    label = v
                                    break
                            if not label:
                                label = str(opt)
                    normalized.append({"label": label, "description": desc})
                else:
                    normalized.append({"label": str(opt), "description": ""})
            q["options"] = normalized
        extra = {"tool_call_id": tool_call_id}
        # 同步订阅者可以在收到事件的调用栈内立即作答。
        self._question_pending = {"tool_call_id": tool_call_id, "questions": questions}
        self._emit_with_callback("question_asked", self.question_asked, tool_call_id, questions, extra)
        return None  # 通知 run() 等待用户回答

    # 审核上下文字段上限（字符）：审批是阻塞链，prompt 越长 worker 等待越久
    _APPROVAL_CTX_USER_LIMIT = 1000
    _APPROVAL_CTX_ARGS_LIMIT = 200

    def _build_approval_context(self, tool_name: str, tool_call_id: str) -> Optional[Dict[str, Any]]:
        """构造 AI 审核用的任务上下文（B 档：用户目标 + 本轮轨迹摘要）

        背景：审核 prompt 原先只有 tool_name/arguments/workdir，模型无从判断
        操作与本次任务目标的关系，只能按操作类型清单枚举对照（见
        approval_review._PROMPT_TEMPLATE）。这里补齐两样它缺的信息：
        最近一条用户消息（目标）+ 本轮已发起的工具调用（轨迹，不含结果体）。

        - 数据全部取自 worker 线程本地（_current_session_messages /
          _current_tool_calls），不跨线程取，避免与主线程竞态。
        - 排除当前 tool_call_id：并行路径下 _current_tool_calls 含全部待执行
          工具，不排除会把「正在审的这个工具自己」写进轨迹，纯噪声。
        - 取不到任何一项时返回 None，prompt 退回无上下文形态（新增信息而非
          新增依赖，缺失不得阻断审核链）。
        """
        from ..conversation.message_content import content_to_text

        user_goal = ""
        try:
            for msg in reversed(self._current_session_messages or []):
                if isinstance(msg, dict) and msg.get("role") == "user":
                    # 占位符关闭：user_goal 是「用户目标文本」，[图片] 占位属于
                    # 导出视图语义，混进目标串污染审批弹窗与测试断言（C2-3）
                    user_goal = content_to_text(
                        msg.get("content", ""), include_image_placeholder=False
                    )
                    break
        except Exception as e:  # noqa: BLE001 - 上下文是增强项，失败不得阻断
            logger.debug(f"[Permission] 审核上下文用户目标提取失败: {e}")
            user_goal = ""

        steps = []
        try:
            for tc in (self._current_tool_calls or {}).values():
                if not isinstance(tc, dict):
                    continue
                if tc.get("id") == tool_call_id:
                    continue
                func = tc.get("function") or {}
                name = str(func.get("name") or "")
                if not name:
                    continue
                raw_args = func.get("arguments", "{}")
                if not isinstance(raw_args, str):
                    try:
                        # orjson 无 ensure_ascii 参数（输出恒为 UTF-8 原文）
                        raw_args = json.dumps(raw_args).decode("utf-8")
                    except Exception:  # noqa: BLE001
                        raw_args = str(raw_args)
                if len(raw_args) > self._APPROVAL_CTX_ARGS_LIMIT:
                    raw_args = raw_args[: self._APPROVAL_CTX_ARGS_LIMIT] + "…"
                steps.append({"tool": name, "args": raw_args})
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Permission] 审核上下文轨迹提取失败: {e}")
            steps = []

        if not user_goal and not steps:
            return None
        ctx: Dict[str, Any] = {"current_tool": tool_name}
        if user_goal:
            ctx["user_goal"] = user_goal[: self._APPROVAL_CTX_USER_LIMIT]
        if steps:
            ctx["round_steps"] = steps
        return ctx

    def _runtime_audit(self):
        return getattr(self.__dict__.get("_agent_turn"), "audit", None)

    def _check_permission(self, tool_name, arguments, tool_call_id, round_id, results, *, nested=False, deadline=None):
        audit = self._runtime_audit()
        target = ""
        if audit:
            from .runtime_audit import scope, targets

            target = scope(self, arguments, tool_name)
            audit.request(tool_call_id, tool_name, target, parent=round_id if nested else "", resources=targets(arguments))
        previous = len(results)
        allowed = self._host_permission(
            tool_name, arguments, tool_call_id, round_id, results, nested=nested, deadline=deadline
        )
        if audit:
            state = "cancelled" if not allowed else "denied" if len(results) != previous else "approved"
            audit.decide(tool_call_id, tool_name, target, state, deadline=deadline)
        return allowed

    def _reuse_human_approval(self, tool_name):
        if not self._permission_cache.is_allowed(tool_name):
            return False
        session = str(getattr(self, "session_id", "") or "")
        if not session:
            return True
        from ...dependencies import teams

        try:
            return teams().permissions.allows_cached_approval(session)
        except Exception:
            # 查不到归属时仍须重新走策略判定。
            return False

    def _host_permission(self, tool_name, arguments, tool_call_id, round_id, results, *, nested=False, deadline=None):
        """
        权限检查。返回 False 表示取消/已处理（调用方应 return None），
        True 表示继续执行。
        当权限被拒绝时，自动追加错误结果到 results。
        """
        # 团队工具：无条件放行（schema 层已按团队成员身份过滤，执行层不再拦截）
        from ...dependencies import tools_registry

        if tool_name in tools_registry().team_only_tools():
            return True

        # 沙箱检查（L1）：deny 直接拒；confirm 强制走本次审批（绕过工具名缓存）
        sandbox_verdict = self._sandbox_verdict(tool_name, arguments)
        if sandbox_verdict == "deny":
            logger.info(f"[Sandbox] tool={tool_name} 被沙箱拦截")
            self._emit_with_callback(
                "tool_result_received",
                self.tool_result_received,
                tool_call_id,
                tool_name,
                arguments,
                type("ToolResult", (), {"success": False, "error": f"命令被安全中心拦截: {arguments}"})(),
            )
            results.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "name": tool_name,
                    "success": False,
                    "content": f"Error: blocked by security center (sandbox): {arguments}",
                    "round_id": round_id,
                }
            )
            return True

        if (nested or sandbox_verdict == "confirm") and self.permission_check_callback:
            # 沙箱要求确认也不能绕过工具本身的显式拒绝。
            permission_result = self.permission_check_callback(tool_name, arguments)
            if permission_result not in ("allow", "ask"):
                permission_result = "deny"
            elif sandbox_verdict == "confirm":
                permission_result = "ask"
        elif sandbox_verdict == "confirm":
            permission_result = "ask"
        elif not self.permission_check_callback:
            return True
        elif self._reuse_human_approval(tool_name):
            logger.info(f"[Permission] 使用缓存: tool={tool_name}")
            return True
        else:
            permission_result = self.permission_check_callback(tool_name, arguments)

        if permission_result == "deny":
            # 🛡️ 工具被关闭/禁用：直接拒绝执行，追加错误结果，通知 UI
            logger.info(f"[Permission] tool={tool_name} 被拒绝（工具开关关闭）")
            self._emit_with_callback(
                "tool_result_received",
                self.tool_result_received,
                tool_call_id,
                tool_name,
                arguments,
                type("ToolResult", (), {"success": False, "error": f"Tool '{tool_name}' is disabled by tool toggle"})(),
            )
            results.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "name": tool_name,
                    "success": False,
                    "content": f"Error: Tool '{tool_name}' is disabled (set tool_toggles to enable)",
                    "round_id": round_id,
                }
            )
            return True  # 已处理，继续对话（工具不会真正执行）

        if permission_result == "ask":
            # 同一会话串行请求审批，避免并发调用覆盖审批上下文
            with self._permission_serializer:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("等待子工具审批超时")
                # 再次检查缓存（可能已被其他线程处理）
                if not nested and sandbox_verdict != "confirm" and self._reuse_human_approval(tool_name):
                    return True
                # 审核上下文（供 AI 审批 prompt 使用）：构造放在 emit 前、锁内，
                # 保证宿主读到的上下文与本次请求匹配；失败不阻断（返回 None）
                self._approval_context = self._build_approval_context(tool_name, tool_call_id)
                from .team_review import review_member_tool

                _guard_exempt_prev = getattr(self, "_guard_exempt", False)
                self._guard_exempt = True
                try:
                    review = review_member_tool(
                        self.tool_executor,
                        str(getattr(self, "session_id", "") or ""),
                        tool_name,
                        arguments,
                        cancelled=lambda: self._is_cancelled or self._tool_execution_cancelled or self._lifetime_expired(),
                        deadline=deadline,
                        context=self._approval_context,
                    )
                    if review is None:
                        if not self._wait_frontend_permission(tool_call_id, tool_name, arguments, deadline):
                            return False
                    elif self._lifetime_expired():
                        return False
                    elif deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError(f"等待子工具 {tool_name} 审批超时")
                finally:
                    self._guard_exempt = _guard_exempt_prev

                if self._is_cancelled or self._tool_execution_cancelled:
                    self._emit_cancelled_tool_result(
                        {"id": tool_call_id, "function": {"name": tool_name, "arguments": "{}"}}
                    )
                    return False

                approved, deny_reason = review if review is not None else (
                    self._permission_approved, self._permission_deny_reason
                )
                self._permission_deny_reason = ""
                if not approved:
                    deny_msg = (
                        f"Error: Team Leader 未批准本次工具调用。{deny_reason}"
                        if review is not None else _build_deny_message(deny_reason)
                    )
                    self._emit_with_callback(
                        "tool_result_received",
                        self.tool_result_received,
                        tool_call_id,
                        tool_name,
                        arguments,
                        type("ToolResult", (), {"success": False, "error": deny_msg})(),
                    )
                    results.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call_id,
                            "name": tool_name,
                            "success": False,
                            "content": deny_msg,
                            "round_id": round_id,
                        }
                    )
                    return True  # 已处理，继续（但不会执行工具）

        return True  # 允许执行

    def _wait_frontend_permission(self, tool_call_id, tool_name, arguments, deadline):
        """普通会话和 Leader 走已有的人工/AI 审核，保留会话授权和取消语义。"""
        self._permission_pending = {
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "arguments": arguments,
        }
        self._permission_approved = False
        self._permission_deny_reason = ""
        self._permission_event.clear()
        self._emit_with_callback(
            "permission_approval_requested",
            self.permission_approval_requested,
            tool_call_id,
            tool_name,
            arguments,
        )
        while (
            self._permission_pending is not None and not self._is_cancelled and not self._tool_execution_cancelled
        ):
            wait_s = 1.0 if deadline is None else min(1.0, deadline - time.monotonic())
            if self._lifetime_expired():
                self._permission_pending = None
                return False
            if wait_s <= 0:
                self._permission_pending = None
                raise TimeoutError(f"等待子工具 {tool_name} 审批超时")
            if self._permission_event.wait(timeout=wait_s):
                break
            self._permission_event.clear()
        return True

    def _sandbox_verdict(self, tool_name, arguments):
        """沙箱判定；检查异常时拒绝本次调用。

        显式传本执行器的 workdir：`_current_workdir()` 回退源是全局单例，
        多窗口并发时会拿到"最后一次调用者"的 workdir（串味）。
        """
        try:
            from ...dependencies import sandbox

            return sandbox.executor_sandbox_verdict(self.tool_executor, tool_name, arguments)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Sandbox] 检查失败，已拒绝工具 {tool_name}: {e}")
            return "deny"

    def _backup_delete_targets(self, arguments):
        """删除类命令执行前，垃圾桶开启时把目标移入垃圾箱（软删除，可找回）

        保留与否只由垃圾桶开关（delete.trash_enabled）控制：
        开 → 目标 move 进垃圾箱目录，原命令不再实际删除；关 → 不保留，删除即真删。
        与沙箱/删除审批开关无关（2026-10-21 修复：原为审批通过后钩子，且被
        sandbox_enabled && delete_protection 双门绑死——垃圾桶开了但删除保护
        没开时永不生效，即「垃圾箱不工作」的根因）。

        挂在 `_execute_tool`：只有真正会执行的命令才会到这里（deny 已拒、
        审批被拒均不进），不会对未执行的命令产生垃圾箱残留。
        显式传 workdir（同 `_sandbox_verdict`）：相对路径目标按工作目录解析，
        否则按进程 cwd 解析会静默漏移（2026-10-13 同款问题）。
        """
        try:
            command = str(dict(arguments or {}).get("command") or "")
            if not command:
                return
            from pathlib import Path

            from ...dependencies import sandbox_config, sandbox

            # 用严格判据（垃圾桶口径）而非审批宽松判据：宽松判据把
            # find -delete / git clean -fdx / 解释器删除 都算作删除命令，
            # 但那些命令的目标无法静态定位，进垃圾桶只会搬错东西。
            if not sandbox.is_trash_delete_command(command):
                return
            cfg = sandbox_config()
            if not cfg.get("delete.trash_enabled") or sandbox.os_sandbox_requested(cfg):
                # 受限命令由沙箱内的进程操作文件，宿主不能预先移动目标。
                return
            wd = None
            try:
                backend = getattr(self.tool_executor, "_backend", None)
                session_id = str(getattr(self, "session_id", "") or "")
                get_workdir = getattr(backend, "get_session_workdir", None)
                if session_id and callable(get_workdir):
                    wd = get_workdir(session_id)
                else:
                    wd = self.tool_executor.get_workdir()
            except Exception:  # noqa: BLE001 - 取不到基准时回退内部默认
                wd = None
            workdir = Path(wd) if wd else None
            # 删除豁免路径内的目标不保留（豁免语义 = 完全不干预，与审批口径一致）
            if sandbox.delete_exempt(command, cfg, workdir=workdir):
                return
            from ...dependencies import base_paths

            trash_root = base_paths.get_app_data_dir() / "backups" / "deletes"
            sandbox.stash_delete_targets_to_trash(command, trash_root, workdir=workdir)
        except Exception as e:  # noqa: BLE001 - 垃圾箱失败不阻断执行
            logger.warning(f"[Sandbox] 删除垃圾箱异常: {e}")

    def _nested_question(self, call_id, args, deadline):
        """主会话按原生提问信号等待，只把答案交回调用方。"""
        if self._question_pending or not args.get("questions"):
            raise ValueError("有待答问题或问题列表为空")
        self._answer_event.clear()
        self._pending_answer = None
        previous = getattr(self, "_guard_exempt", False)
        self._guard_exempt = True
        try:
            self._handle_question_tool(call_id, args)
            while self._pending_answer is None:
                if self._is_cancelled or self._tool_execution_cancelled:
                    raise InterruptedError("提问已取消")
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待用户回答超时")
                self._answer_event.wait(0.25)
            if audit := self._runtime_audit():
                from . import runtime_audit

                runtime_audit.result(audit, call_id, "question", True, self._pending_answer)
            return self._pending_answer
        finally:
            self._question_pending = self._pending_answer = None
            self._answer_event.clear()
            self._guard_exempt = previous

    def _execute_tool(self, tool_name, arguments, tool_call_id, *, expected=None, deadline=None):
        """执行单个工具调用。"""
        audit = self._runtime_audit()
        extra = {}
        if audit:
            from .runtime_audit import scope

            granted = audit.consume(tool_call_id, tool_name, scope(self, arguments, tool_name))

            # PreToolUse 返回后、真正执行前再次核验。仅在当前调用栈中持有许可。
            def valid_target(target_name, params):
                return audit.validate(granted, tool_name, scope(self, params, target_name))

            extra["_runtime_target"] = valid_target
            if (strategy := self.__dict__.get("_runtime_strategy")) and expected is None:
                extra["_runtime_strategy"] = strategy
        # 删除类命令执行前一律备份（独立于沙箱/删除保护开关，见方法 docstring）
        self._backup_delete_targets(arguments)

        from ...contracts.hook_policy import PreToolUseEvent

        is_team = _check_team_member(
            getattr(self.tool_executor, "_backend", None), str(getattr(self, "session_id", "") or "")
        )
        # Hook 参与级别：按 hook policy 插件判定 PreToolUse / PostToolUse 是否触发。
        # 默认 AllHookPolicy 触发全部（兼容原 HookPolicy.ALL）；
        # NONE / tool_only 插件可声明更精细的过滤。
        pre_ev = PreToolUseEvent(
            tool_name=tool_name,
            tool_args=arguments if isinstance(arguments, dict) else {},
            tool_call_id=tool_call_id,
            current_role="primary",
            is_subagent_call=False,
            is_team_member=is_team,
        )
        trigger_hooks = self._should_run_hook(pre_ev)
        from ...dependencies import tools_registry

        batch = self.__dict__.get("_read_batch")
        if batch and tool_call_id in batch.calls:
            extra["_explicit_read"] = batch
        if expected is not None:
            extra["_expected_entry"] = expected
            extra["_nested_deadline"] = deadline
        elif (entry := tools_registry().get(tool_name)) and entry.metadata.get("nested_tools"):
            extra["_expected_entry"] = entry
            from ...dependencies import nested_calls

            extra["_nested_dispatch"] = nested_calls.NestedCalls(self, tool_call_id, entry)
        try:
            result = self.tool_executor.execute(
                tool_name,
                arguments,
                call_id=tool_call_id,
                # Hook 参与级别（hook policy 插件）：判定 PreToolUse/PostToolUse 是否触发
                trigger_hooks=trigger_hooks,
                hook_context={
                    **extra,
                    "_projected_usage": self.__dict__.get("_projected_usage"),
                    "_session_events": getattr(self, "_session_events", None),
                    "_cancelled": lambda: self._is_cancelled or self._tool_execution_cancelled,
                    "current_role": "primary",
                    "is_subagent_call": False,
                    "is_team_member": is_team,
                    # [并发] 调用方会话归属：共享 ToolExecutor 的实例级 _session_id 由
                    # UI 切会话驱动，并发会话下会指向窗口当前会话（文件记录/hook 串台）。
                    "session_id": str(getattr(self, "session_id", "") or ""),
                },
            )
        except Exception as e:
            logger.exception(f"[Tool] Tool '{tool_name}' execution failed: {e}")
            return None, f"Tool execution error: {str(e)}", False

        if self._is_cancelled or self._tool_execution_cancelled:
            self._emit_with_callback(
                "tool_result_received",
                self.tool_result_received,
                tool_call_id,
                tool_name,
                arguments,
                {"success": False, "content": None, "error": "用户中止"},
            )
            return self._TOOL_CANCELLED, None, None

        result_content = str(result) if result else ""
        success = bool(getattr(result, "success", True)) if result else False
        if audit and expected is not None:
            from . import runtime_audit

            runtime_audit.result(
                audit, tool_call_id, tool_name, success, result_content, getattr(result, "content", None),
                getattr(result, "artifacts", None),
            )
        events = getattr(self, "_session_events", None)
        if events:
            events.emit("tool", name=tool_name, success=success,
                        handler_failed=result is None)
        # 工具显式要求本轮收尾（插件通用契约 ToolResult.end_turn）：模型常会在此类
        # 工具返回后继续调工具/继续输出，本轮不结束 → 需要本轮结束才生效的后续动作
        # （交接的动作队列：停流→新建→发继续指令）永远等不到 drain。
        try:
            if getattr(result, "end_turn", False):
                self._end_turn_requested = True
        except Exception:
            pass
        return result, result_content, success

    @staticmethod
    def _result_has_image(content, raw_content=None, image_data=None) -> bool:
        """工具结果本次是否实际产出图像（协议 B image_data / 协议 A 图片路径 dict）。

        read 声明 provides_image 但读普通文件时无图像载荷，不能只按工具名判定，
        否则 read 文本结果也会被追加视觉提示。
        """
        if tools_results.as_image_list(image_data):
            return True
        for c in (content, raw_content):
            if isinstance(c, dict) and (c.get("absolute_path") or c.get("path")):
                return True
        return False

    def _build_result_dict(self, tool_call_id, tool_name, arguments, result_content, success, round_id, result_obj):
        """构建标准的结果字典

        content: 字符串形式（兼容下游 consumers）
        raw_content: ToolResult.content 原始值（dict/list 等），
                     供 _try_inject_vision_content 等需要结构化数据的场景使用
        """
        raw_content = getattr(result_obj, "content", None) if result_obj else None

        # ---- 根据模型能力为视觉工具结果追加提示 ----
        # 目的：防止 LLM 反复截图/读图。程序侧知道模型是否支持视觉，而 LLM 不知道。
        # - 视觉模型：告知图片已自动以图片形式注入上下文，无需重复截图
        # - 非视觉模型：告知本模型无法看到图像内容，只能获得文件路径
        # T11-2：工具集合由 registry 声明驱动（metadata["provides_image"]）
        try:
            from ...dependencies import tools_registry

            _provides_image = tools_registry().provides_image_tools()
        except Exception:
            # T4d：registry 异常时保守回退，保持旧工具名兜底
            _provides_image = frozenset({"screenshot", "read"})
        _has_b = bool(tools_results.as_image_list(getattr(result_obj, "image_data", None) if result_obj else None))
        _has_a = tool_name in _provides_image and self._result_has_image(
            getattr(result_obj, "content", None) if result_obj else None,
        )
        if success and (_has_b or _has_a):
            try:
                from ..modelmeta.model_capabilities import resolve_model_capabilities

                # effective：声明_支持图像非空时以声明为准（P1-9 批 d）
                _caps = resolve_model_capabilities(self.llm_config)
                if _caps.get("supports_vision"):
                    result_content = str(result_content) + (
                        "\n\n[Vision Notice] 截图已自动以图片形式注入你的视觉上下文，"
                        "你现在已经能看到屏幕内容了，不需要再次截图。"
                    )
                else:
                    result_content = str(result_content) + (
                        "\n\n[Notice] 本模型不支持视觉识别，你无法从截图中看到图像内容，只能获得文件路径。"
                    )
            except Exception:
                pass  # 降级：不加额外提示

        result = {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": tool_name,
            "arguments": arguments or {},
            "content": result_content,
            "success": success,
            "round_id": round_id,
            # 毫秒级时间戳（工具结果返回时刻）—— 与 ts_ms(assistant/user/hook)
            # 配套，供轨迹面板排序与计算间隔。
            "ts_ms": int(time.time() * 1000),
            # 分阶段耗时 {perm, exec, other, total}（毫秒）。perm 含权限弹窗里
            # 用户点确认的等待 —— 这段原本完全不可见。消费方：agent_trace 插件。
            "trace_phases": self._take_tool_phases(tool_call_id),
            "ptc_trace": (
                dict(result_obj.data)
                if tool_name == "programmatic" and result_obj and isinstance(getattr(result_obj, "data", None), dict)
                else None
            ),
            "diff": getattr(result_obj, "diff", None) if result_obj else None,
            "anchors": getattr(result_obj, "anchors", None) if result_obj else None,
            "echarts": getattr(result_obj, "echarts", None) if result_obj else None,
            "image_data": getattr(result_obj, "image_data", None) if result_obj else None,
            # LSP 诊断文本：to_api_message 会拼接到 content 末尾供 LLM 当前轮次查看，
            # normalize_message 不保留此字段，session 历史消息不含诊断文本
            "lsp_diagnostic": getattr(result_obj, "lsp_diagnostic", None) if result_obj else None,
        }
        artifacts = (
            result_obj.get("artifacts") if isinstance(result_obj, dict) else getattr(result_obj, "artifacts", None)
        )
        if artifacts:
            # 成果条目随 tool 消息一起落库：重开会话时卡片成果栏据此重建
            # （旧行为只在内存里挂栏，切会话/重启后成果不可追溯）
            from ..conversation.message_content import normalize_artifact_items

            clean_artifacts = normalize_artifact_items(artifacts)
            if clean_artifacts:
                result["artifacts"] = clean_artifacts
        if raw_content is not None:
            result["raw_content"] = raw_content
        return result

    def _execute_one_tool_parallel(self, tool_name, tool_call_id, arguments, round_id, idx):
        """
        在 ThreadPoolExecutor 线程中执行单个工具调用（并行路径）。

        Args:
            tool_name: 工具名称
            tool_call_id: 工具调用 ID
            arguments: 已解析的参数 dict
            round_id: 轮次 ID
            idx: 原始索引（用于排序）

        Returns:
            dict: 工具结果，或 None（取消）
        """
        try:
            # ====== 发射 tool_call_started（非关键，失败不阻断） ======
            try:
                self._emit_tool_started(tool_call_id, tool_name, arguments, round_id)
            except Exception as e:
                logger.warning(f"[ToolCall] 发射 tool_call_started 失败: {e}")

            # ====== 权限检查 ======
            results_placeholder = []
            try:
                should_continue = self._check_permission(
                    tool_name, arguments, tool_call_id, round_id, results_placeholder
                )
            except Exception as e:
                logger.warning(f"[ToolCall] 权限检查失败: {e}")
                return {
                    "role": "tool", "tool_call_id": tool_call_id, "name": tool_name, "success": False,
                    "content": "权限检查失败，本次调用已停止", "round_id": round_id,
                }
            finally:
                # ⚠️ finally：权限检查抛异常也要记下这一段的耗时
                self._mark_tool_phase(tool_call_id, "perm")

            if not should_continue:
                return None  # 取消
            if results_placeholder:
                return results_placeholder[0]  # 权限拒绝的结果

            # ====== 执行工具 ======
            result_obj, result_content, success = self._execute_tool(tool_name, arguments, tool_call_id)
            self._mark_tool_phase(tool_call_id, "exec")
            if result_obj is self._TOOL_CANCELLED:
                return None

            # ====== 发射结果信号（非关键，失败不阻断） ======
            try:
                self._emit_with_callback(
                    "tool_result_received", self.tool_result_received, tool_call_id, tool_name, arguments, result_obj
                )
            except Exception as e:
                logger.warning(f"[ToolCall] 发射 tool_result_received 失败: {e}")

            return self._build_result_dict(
                tool_call_id, tool_name, arguments, result_content, success, round_id, result_obj
            )

        except Exception as e:
            logger.error(f"[ToolCall] 并行工具执行异常: tool={tool_name}, error={e}")
            return self._build_result_dict(
                tool_call_id, tool_name, arguments, f"Tool execution error: {str(e)}", False, round_id, None
            )

    def _handle_error(self, error):
        # SDK 本身可能在构建类型时失败。此时不能依赖它分派异常，否则独立会话会等到超时。
        try:
            _OE = _get_openai_errors()
        except Exception as exc:
            logger.warning(f"[ChatWorker] 模型客户端异常类型加载失败: {type(exc).__name__}")
            self._emit_with_callback(
                "error_occurred",
                self.error_occurred,
                "模型客户端初始化失败，请完整退出并重新打开 DriFox 后重试。",
            )
            return

        fail_status = self._classify_error_for_health(error)
        if fail_status:
            self._report_health(fail_status)

        error_msg = str(error)

        # 插件编程错误：与网络类错误明确区分，归因到协议插件代码而非网络
        if isinstance(error, _PLUGIN_CODE_ERRORS):
            self._emit_with_callback(
                "error_occurred",
                self.error_occurred,
                f"[协议插件代码异常] {type(error).__name__}: {error_msg[:200]}——已终止重试，"
                "请检查或临时禁用对应协议插件（故障不在网络或供应商）。",
            )
            return

        # 🛡️ 流式截断/过滤/空响应：已带完整中文提示，直接透传
        if isinstance(error, (StreamInterruptedError, ContextBudgetError)):
            self._emit_with_callback("error_occurred", self.error_occurred, str(error))
            return

        # SDK 把各阶段超时包装成 APIConnectionError 子类，必须先识别内层原因。
        import httpx

        cause = network_cause(error)
        status = getattr(error, "status_code", None)
        message = None
        if isinstance(error, RequestCancelled):
            return
        if isinstance(error, TimeoutError):
            message = f"[超时] {error_msg}"
        elif isinstance(cause, httpx.WriteTimeout):
            message = "[上传超时] 请求体写入超时，请检查网络或代理连接。"
        elif isinstance(cause, httpx.ConnectTimeout):
            message = "[连接超时] 连接 API 服务器超时，请检查网络或代理连接。"
        elif isinstance(cause, httpx.ReadTimeout):
            message = "[读取超时] 等待模型响应超时，服务端可能已收到请求。"
        elif isinstance(error, (_OE["timeout"], httpx.TimeoutException)):
            message = "[超时] 请求超时，请检查网络或模型负载。"
        elif isinstance(cause, httpx.ProxyError):
            message = f"[{_proxy_failure_label(cause)}] 代理未能建立到模型服务的连接，请检查节点或切换线路后重试。"
        elif isinstance(cause, (httpx.NetworkError, httpx.ProtocolError)):
            message = "[连接中断] 无法建立或维持模型连接，请检查网络或代理。"
        elif status in (401, 403):
            message = f"[认证失败] 服务商拒绝访问（HTTP {status}），请检查凭据及模型权限。"
        elif status == 402:
            message = "[余额不足] 服务商要求付费（HTTP 402），请检查账户余额。"
        elif isinstance(status, int) and 500 <= status < 600:
            message = f"[服务繁忙] 模型服务暂时不可用（HTTP {status}），请稍后再试。"
        elif status == 429:
            from .error_handler.error_classifier import is_billing_message

            if is_billing_message(error_msg):
                message = "[配额不足] 模型用量已达上限（HTTP 429），请稍后再试或切换模型。"
            elif isinstance(error, TransportHTTPError):
                message = "[速率限制] 服务商请求过于频繁（HTTP 429），请稍后再试。"
        elif isinstance(error, TransportHTTPError):
            if status == 413:
                message = "[请求体过大] 请求超出服务商大小限制（HTTP 413），请减少附件或缩短对话。"
            else:
                message = f"[请求错误] {error_msg[:300]}"
        if message:
            self._emit_with_callback("error_occurred", self.error_occurred, message)
            return

        if "peer closed connection" in error_msg.lower() or "incomplete chunked read" in error_msg.lower():
            self._emit_with_callback(
                "error_occurred",
                self.error_occurred,
                "[连接中断] 服务器在响应中途关闭了连接，可能是服务器过载或网络不稳定。请稍后重试。",
            )
            return
        if "ProtocolError" in error_msg or "RemoteProtocolError" in error_msg:
            self._emit_with_callback(
                "error_occurred", self.error_occurred, "[连接错误] 网络协议错误，可能是服务器关闭了连接。请稍后重试。"
            )
            return

        if isinstance(error, _OE["bad_request"]):
            # ⚠️ Qwen/DashScope 服务端拒绝"重复工具调用"错误
            # 错误码：InternalError.Algo.InvalidParameter
            # 错误消息：Repetitive tool calls detected in the conversation history...
            # 服务端会拒绝"连续多轮相同 (name, arguments) 的工具调用"，
            # 同样的请求序列重试仍会被拒，必须用户介入（修改输入/工具策略）。
            if any(
                p in error_msg
                for p in (
                    "repetitive tool calls detected",
                    "repetitive tool calls",
                    "identical name and arguments has been repeated",
                    "tool call with identical name",
                    "internalerror.algo.invalidparameter",
                )
            ):
                self._emit_with_callback(
                    "error_occurred",
                    self.error_occurred,
                    f"[工具调用循环] 模型在最近几轮反复用相同参数调用同一工具，"
                    f"Qwen/DashScope 服务端主动拒绝了请求（HTTP 400 InternalError.Algo.InvalidParameter）。\n\n"
                    f"原始错误：{error_msg[:300]}\n\n"
                    f"建议：\n"
                    f"  1. 修改输入，明确告诉模型何时该停止调用工具\n"
                    f"  2. 检查工具实现，确保每次返回结果有变化或包含终止信号\n"
                    f"  3. 重新发起任务（如开启新会话）",
                )
                return
            if _is_context_overflow_error(error_msg):
                self._emit_with_callback(
                    "error_occurred",
                    self.error_occurred,
                    f"[上下文超限] 服务商拒绝了超长请求，请减少附件、工具或输出预留。"
                    f"详情: {error_msg[:300]}",
                )
            # 服务端不认请求里的字段（Google protobuf：Unknown name "x": Cannot find field）。
            # 必须排在「参数过长」之前——其文案含 Invalid JSON payload，会被下面的
            # payload 关键词误捕成参数过大，把用户引向「拆工具参数」的错误方向。
            elif any(
                kw in error_msg.lower()
                for kw in ["unknown name", "cannot find field", "unknown field", "unrecognized field"]
            ):
                self._emit_with_callback(
                    "error_occurred",
                    self.error_occurred,
                    f"[参数不支持] 服务端不接受请求里的某个字段，整个请求被拒。\n"
                    f"通常是模型参数与所用协议不匹配（如把 OpenAI 专有的 frequency_penalty 发给 Gemini）。\n"
                    f"建议: 清空模型参数里对应的项；内置供应商应在其插件 capabilities 的 "
                    f"unsupported_params 中声明该字段。\n"
                    f"详情: {error_msg[:300]}",
                )
                return
            # 检测参数过大相关错误（不同 provider 的不同错误信息）
            elif any(
                kw in error_msg.lower()
                for kw in ["too large", "too long", "exceeds", "maximum length", "413", "payload", "request entity"]
            ):
                self._emit_with_callback(
                    "error_occurred",
                    self.error_occurred,
                    f"[参数过长] 请求参数超出 provider 限制。\n"
                    f"这可能是工具调用的参数（如 write 的 content）过长导致的。\n"
                    f"建议: 减少一次性写入的内容长度，分批写入。\n"
                    f"详情: {error_msg[:300]}",
                )
            elif "json" in error_msg.lower() or "format" in error_msg.lower():
                self._emit_with_callback(
                    "error_occurred", self.error_occurred, f"[JSON格式错误] 请确保输入有效的JSON格式: {error_msg}"
                )
            elif "tool" in error_msg.lower() and any(
                kw in error_msg.lower() for kw in ["argument", "parameter", "missing", "required"]
            ):
                self._emit_with_callback(
                    "error_occurred",
                    self.error_occurred,
                    f"[工具参数错误] 模型生成的工具参数不完整或格式错误。\n"
                    f"建议: 重新发送请求重试。\n"
                    f"详情: {error_msg[:300]}",
                )
            else:
                self._emit_with_callback("error_occurred", self.error_occurred, f"[请求错误] {error_msg}")
        elif isinstance(error, _OE["rate_limit"]):
            self._emit_with_callback(
                "error_occurred", self.error_occurred, f"[速率限制] 请求过于频繁，请稍后再试。详情: {error_msg}"
            )
        elif isinstance(error, _OE["api_connection"]):
            self._emit_with_callback(
                "error_occurred",
                self.error_occurred,
                f"[连接失败] 无法连接到 API 服务器，请检查网络或 API_URL 设置。详情: {error_msg}",
            )
        elif isinstance(error, _OE["api"]):
            _is_413 = getattr(error, "status_code", None) == 413 or _is_payload_too_large_error(error_msg)
            if _is_413:
                self._emit_with_callback(
                    "error_occurred",
                    self.error_occurred,
                    "[请求体过大] 本次请求体超过服务商大小上限（HTTP 413），"
                    "通常是会话内图片过多、base64 后体积膨胀导致。已自动尝试省略较早图片仍失败。\n"
                    "建议: 开始新对话，或减少当前会话中的图片数量后重试。\n"
                    f"详情: {error_msg[:300]}",
                )
            elif "context length" in error_msg and "overflow" in error_msg:
                self._emit_with_callback(
                    "error_occurred",
                    self.error_occurred,
                    f"[上下文超限] 输入内容过长，请缩短对话或清除历史记录。详情: {error_msg}",
                )
            elif "insufficient_quota" in error_msg:
                self._emit_with_callback(
                    "error_occurred", self.error_occurred, "[配额不足] API配额已用完，请检查账户余额或更换API Key。"
                )
            elif (
                any(
                    kw in error_msg.lower()
                    for kw in ("request queue is full", "queue is full", "streaming response failed")
                )
                or re.search(r"\b(5\d{2})\b", error_msg) is not None
            ):
                # 服务端过载/繁忙（已自动重试仍失败）：提示稍后重试，避免误以为是请求问题
                self._emit_with_callback(
                    "error_occurred",
                    self.error_occurred,
                    f"[服务繁忙] API 服务端过载或请求队列已满，已自动重试仍失败。请稍后重试。详情: {error_msg}",
                )
            else:
                self._emit_with_callback("error_occurred", self.error_occurred, f"[API错误] {error_msg}")
        elif "unrecognized_parameter" in error_msg or "extra_parameters" in error_msg:
            self._emit_with_callback(
                "error_occurred",
                self.error_occurred,
                f"[兼容性提示] 当前模型可能不支持某些高级设置（如思考模式或温度）。错误: {error_msg}",
            )
        elif "max_tokens" in error_msg.lower() or "context length" in error_msg.lower():
            self._emit_with_callback(
                "error_occurred",
                self.error_occurred,
                "[错误] 模型上下文或最大Token超出限制，请减少输入长度或调低 max_tokens",
            )
        elif "authentication" in error_msg.lower() or "api key" in error_msg.lower():
            self._emit_with_callback(
                "error_occurred", self.error_occurred, "[认证错误] API Key无效或已过期，请检查配置。"
            )
        else:
            self._emit_with_callback("error_occurred", self.error_occurred, f"[未知错误] {error_msg}")


def _compact_process_heap():
    """
    在 cleanup() 后触发一次 Python 堆回收，降低 RSS。

    [PERF] 原实现裸调 ``gc.collect(2)``（全代），而 cleanup() 跑在主线程：
    UIEngine._on_worker_finished → ConversationExecutor 收尾 → worker.cleanup。
    全代回收在对象图大时实测冻结主线程 500~700ms——2026-10-31 运行日志里
    MainThreadWatchdog 抓到 5 次，最长 695ms（且回收过程顺带析构了 httpx
    client，见 ``_close_http_client``）。

    清理时仅请求部分回收，全代回收由解释器自动调度，避免在收尾时强制扫描整个堆。

    T11：移除 Windows HeapCompact / Linux malloc_trim（T10 实测 HeapCompact
    在 Python 3.14 下必抛 access violation，纯属无效开销）。
    """
    import sys as _sys

    # 检测测试环境：跳过回收，避免拖慢测试
    if _sys.argv[0].endswith("pytest") or "PYTEST_CURRENT_TEST" in os.environ:
        return

    from ...dependencies import memory_governor

    memory_governor.compact_process_heap_after_cleanup()


def _get_log_dir_path(filename: str) -> str:
    """获取日志目录路径"""
    try:
        from ...dependencies import base_paths

        return str(base_paths.get_app_data_dir() / "logs" / filename)
    except Exception:
        return filename
