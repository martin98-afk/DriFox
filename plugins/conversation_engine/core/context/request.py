"""工作线程的请求投影。只在插件声明 request_projection 时使用，包括工具迭代和子代理。"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from typing import Any

from loguru import logger

from .activity import SUMMARY_FAILURE_LABELS
from .budget import ContextBudgetError, resolve_context_budget
from .pipeline import ContextPipeline
from ...dependencies import base_tokens
from ...contracts.context_policy import SummaryCandidates, SummaryRequest, checkpoint_matches, prefix_digest
from ...contracts.request_control import RequestControl
from ...contracts.stream_sink import StreamInterruptedError


SUMMARY_FAILURE_REASONS = frozenset(SUMMARY_FAILURE_LABELS)


class _SummaryOutputLimit(StreamInterruptedError):
    """已达到本次生成上限。重复发送同一请求不会增加可用输出。"""


def summary_failure_reason(error: Exception) -> str:
    """只向摘要记录写入固定类别，不保存异常文本。"""
    if isinstance(error, _SummaryOutputLimit):
        return "output_limit"
    if isinstance(error, StreamInterruptedError):
        return "transient_provider" if error.retryable else "invalid_response"
    if isinstance(error, (TimeoutError, ConnectionError, OSError)):
        return "transport"
    if isinstance(error, (TypeError, ValueError)):
        return "invalid_response"
    from ..workers.error_handler.retry_helper import classify_error

    classified = classify_error(error)
    if classified is not None:
        reason = str(getattr(classified.reason, "value", classified.reason) or "")
        if reason == "unknown":
            return "unknown"
        if reason in {"rate_limit", "overloaded", "server_error", "timeout"}:
            return "transient_provider"
        if reason in {"auth", "auth_permanent", "billing", "model_not_found", "format_error"}:
            return "provider_rejected"
        if reason in {"context_overflow", "payload_too_large"}:
            return "summary_request_too_large"
        return "provider_error"
    return "unknown"


def _split_steering(history: list[dict]) -> tuple[list[dict], list[tuple[int, dict]]]:
    """按宿主标记分离临时提示，索引指向去掉提示后的下一条消息。"""
    notes = []
    stable = []
    start = 0
    for index, item in enumerate(history):
        if item.get("_turn_steering") is True and item.get("role") == "user":
            # 只复制提示之间的连续区间，不再逐条复查整份历史。
            if start == 0:
                stable = history[:index]
            elif start < index:
                stable.extend(history[start:index])
            notes.append((len(stable), item))
            start = index + 1
    if not notes:
        return history, notes
    if start < len(history):
        stable.extend(history[start:])
    return stable, notes


def _steering_calls(projected: list[dict], missing: Iterable[dict]) -> dict[str, int]:
    """只为投影后无法按对象定位的后继查调用 ID，重复 ID 取最后一次。"""
    wanted = {
        call["id"]
        for msg in missing
        for call in msg.get("tool_calls") or ()
        if isinstance(call, dict) and call.get("id")
    }
    calls = {}
    if wanted:
        for i in range(len(projected) - 1, -1, -1):
            for call in projected[i].get("tool_calls") or ():
                if isinstance(call, dict) and (call_id := call.get("id")) in wanted:
                    calls[call_id] = i
                    wanted.remove(call_id)
            if not wanted:
                break
    return calls


def _restore_steering(projected: list[dict], history: list[dict], notes: list[tuple[int, dict]]) -> list[dict]:
    """按后继消息定位，不在调用和结果之间插入提示。已被摘要取代的旧调用不再要求重做。"""
    # 尾部提示不需要定位。中间提示只查其后继，逆序扫描保留同一对象的最后位置。
    pending = {id(history[offset]): history[offset] for offset, _ in notes if offset != len(history)}
    restored = list(projected)
    if not pending:
        restored.extend(note for _, note in notes)
        return restored
    positions = {}
    for i in range(len(projected) - 1, -1, -1):
        key = id(projected[i])
        if key in pending:
            positions[key] = i
            del pending[key]
            if not pending:
                break
    calls = _steering_calls(projected, pending.values()) if pending else {}
    for offset, note in reversed(notes):
        if offset == len(history):
            restored.insert(len(projected), note)
            continue
        anchor = history[offset]
        index = positions.get(id(anchor))
        if index is None and calls:
            for call in anchor.get("tool_calls") or ():
                if isinstance(call, dict) and call.get("id") in calls:
                    index = calls[call["id"]]
                    break
        if note.get("_historical") and (
            not index
            or not offset
            or projected[index - 1] != history[offset - 1]
            or projected[index] != anchor
        ):
            # 已压缩或替换的工具组不能把旧提示带到别的调用前。
            continue
        if index is not None and projected[index].get("role") != "tool":
            restored.insert(index, note)
    return restored


def request_history(messages: list[dict]) -> list[dict]:
    """发送、预览和检查点校验共用相同的消息索引，跳过未完成回复和已替换的旧系统提示。"""
    return [
        m
        for m in messages
        if not m.get("_partial") and (m.get("role") != "system" or m.get("_hook_event") or m.get("_compaction_summary"))
    ]


def collect_summary(
    request: SummaryRequest,
    config: dict,
    transport: Any,
    cancelled: Callable[[], bool],
    stream_guard: Callable | None = None,
    attempts: int = 3,
    timeout: float = 120.0,
    *,
    raise_on_failure: bool = False,
    **options: Any,
) -> str:
    """使用传入的协议、模型与连接，不启工具，不把摘要流混入聊天正文。"""
    if cancelled():
        return ""
    params = {**config, "最大输出": request.max_tokens}

    def create_and_consume() -> str:
        stream = transport.create_stream(params, request.messages, tools=None, api_messages=request.messages, **options)
        events = stream_guard(stream) if stream_guard else stream
        try:
            parts = []
            finished = False
            for event in events:
                if cancelled():
                    return ""
                if event.type in ("error", "tool_call_begin", "tool_call_done"):
                    raise StreamInterruptedError("摘要响应包含错误或工具调用")
                if event.type == "content_delta" and event.text:
                    parts.append(event.text)
                if event.type == "finish":
                    if event.finish_reason in ("length", "max_tokens", "max_output_tokens"):
                        raise _SummaryOutputLimit("摘要达到输出上限")
                    if event.finish_reason not in ("stop", "end_turn", "completed"):
                        raise StreamInterruptedError("摘要未完整生成")
                    finished = True
            text = "".join(parts).strip()
            if not finished or not text:
                raise StreamInterruptedError("摘要流未完成或正文为空")
            return text
        finally:
            close = getattr(events, "close", None)
            if callable(close):
                close()

    try:
        from ..workers.error_handler.retry_helper import create_api_call_with_retry

        with RequestControl(cancelled, timeout, attempts).activate() as control:
            return create_api_call_with_retry(
                options.get("client"),
                create_and_consume,
                max_retries=control.limit,
                retry_delay=1.0,
                cancel_check=cancelled,
            )
    except Exception as exc:
        if cancelled():
            return ""
        if raise_on_failure:
            raise
        logger.warning(f"[Context] 隔离模型请求失败，类别={summary_failure_reason(exc)}")
        return ""


def completion_target(config: dict):
    """隔离请求也按主对话的协议入口、适配器和服务商认证方式选路。"""
    from ..workers.protocol_dispatch import resolve_transport_target
    from ...registries.model_adapter_registry import ModelAdapterRegistry

    adapter = ModelAdapterRegistry.get_instance().resolve(config)
    return resolve_transport_target(config, adapter.protocol_flags(config) if adapter else None)


@contextmanager
def isolated_completion(
    config: dict,
    session_id: str,
    cancelled: Callable,
    stream_guard: Callable | None = None,
    *,
    timeout: float = 120.0,
    attempts: int = 3,
    raise_on_failure: bool = False,
    target: Any = None,
):
    """摘要、只读选择和插件补全共用隔离传输。无工具，按目标配置独立建连及鉴权。"""
    from ..modelmeta.provider_profile import resolve_extra_headers
    from ...registries.transport_registry import TransportRegistry
    from ...dependencies import http_client

    url = str(config.get("API_URL") or "").strip()
    if not url:
        raise ValueError("未配置独立模型地址")
    if target is None:
        target = completion_target(config)
    if target is None or isinstance(target, str):
        transport = TransportRegistry.get_instance().resolve(target)
        if transport is None or (target and transport.id != target):
            raise ValueError("缺少独立模型协议")
    else:
        transport = target
    key = str(config.get("API_KEY") or "").strip()
    headers = {}
    if config.get("认证方式") == "bce":
        import base64

        headers["Authorization"] = "Basic " + base64.b64encode(f"{key}:{key}".encode()).decode()
    headers.update(resolve_extra_headers(config, session_id) or {})
    if getattr(transport, "native_http_client", False) is True:
        from ...dependencies import model_http

        client = model_http.build_model_http_client()
    else:
        client = http_client.build_openai_client(api_key=key, base_url=url, timeout=timeout)
    try:
        yield partial(
            collect_summary,
            config=config,
            transport=transport,
            cancelled=cancelled,
            stream_guard=stream_guard,
            attempts=attempts,
            timeout=timeout,
            raise_on_failure=raise_on_failure,
            auth_headers=headers or None,
            client=client,
        )
    finally:
        client.close()


class RequestContext:
    """每个 worker 独占摘要及上次 API 用量边界，不把可变状态放入注册表单例。"""

    def __init__(self, cache: dict | None = None, *, tool_executor=None, session_id: str = ""):
        self.tool_executor = tool_executor
        self.session_id = session_id
        self.cache = cache or {}
        self.prompt_tokens = 0
        self.message_count = 0
        self.estimated_tokens = 0
        self._model = ""
        self._tools_tokens = 0
        self.provider_limit = 0

    def _candidates(self, request: SummaryRequest | SummaryCandidates, cancelled: Callable[[], bool]):
        if not callable(request):
            yield None, request
            return
        from contextvars import copy_context

        from ...dependencies import invocations

        # 在独立上下文内绑定本窗口，延迟解析备用模型，不影响后续的工具和聊天请求。
        context = copy_context()
        if self.tool_executor is not None:
            context.run(invocations.activate_tool_context, {**invocations.get_active_tool_context(), "tool_executor": self.tool_executor})
        plans = context.run(lambda: iter(request()))
        while not cancelled():
            plan = context.run(next, plans, None)
            if plan is None:
                return
            yield plan

    def _summaries(
        self,
        request: SummaryRequest | SummaryCandidates,
        pipeline: ContextPipeline,
        config: dict,
        summarize: Callable[[SummaryRequest], str],
        cancelled: Callable[[], bool],
        stream_guard: Callable | None,
        on_summary: Callable[[str], None] | None,
    ):
        for target, plan in self._candidates(request, cancelled):
            if cancelled():
                return
            selected = target if target is not None else config
            name = str(selected.get("模型名称") or selected.get("model") or "")
            if on_summary:
                on_summary(name)
            source = (
                nullcontext(summarize)
                if target is None
                else isolated_completion(target, self.session_id, cancelled, stream_guard, raise_on_failure=True)
            )
            # 各候选独立分段。失败时丢弃整批，不与下一模型的摘要拼接。
            parts = []
            try:
                with source as generate:
                    for segment in (plan, *plan.remaining):
                        if cancelled():
                            return
                        safe = pipeline.filter_request(segment.messages, selected, projected=True)
                        part = generate(replace(segment, messages=safe, remaining=())).strip()
                        if not part:
                            raise StreamInterruptedError("摘要正文为空")
                        parts.append(part)
            except Exception as exc:
                if cancelled():
                    return
                reason = summary_failure_reason(exc)
                logger.warning(f"[Context] 摘要请求未完成，类别={reason}，分段={len(parts) + 1}")
                yield name, "", reason
                continue
            if not cancelled():
                yield name, "\n".join(parts), ""

    def measured_checkpoint(self, messages: list[dict]) -> dict:
        """把本次真实输入计量绑定到已压缩请求。只保存原文指纹，不复制对话。"""
        if not self.cache.get("active") or not self.prompt_tokens or not 0 < self.message_count <= len(messages):
            return self.cache
        usage = {
            "model": self._model,
            "tools_tokens": self._tools_tokens,
            "cutoff_index": self.message_count,
            "prefix_digest": prefix_digest(messages, self.message_count),
            "tokens": self.prompt_tokens,
        }
        return {**self.cache, "prompt_usage": usage}

    def project(
        self,
        messages: list[dict],
        config: dict,
        tools: list[dict] | None,
        summarize: Callable[[SummaryRequest], str] | None,
        on_checkpoint: Callable[[dict], None] | None = None,
        *,
        cancelled: Callable[[], bool] = lambda: False,
        stream_guard: Callable | None = None,
        on_summary: Callable[[str], None] | None = None,
    ) -> list[dict]:
        """按完整请求做只读投影。需要模型摘要时先离开纯投影，再把结果交还同一插件处理。"""
        if self.provider_limit:
            from ..modelmeta.model_capabilities import resolve_context_limit

            # 先前服务商报出的上限不能放宽本轮新调小的窗口。
            config = {**config, "声明_上下文长度": min(self.provider_limit, resolve_context_limit(config))}
        model = str(config.get("模型名称") or config.get("model") or "gpt-4")
        tools_tokens = base_tokens.count_tools_tokens(tools, model) if tools else 0
        reported = None
        # 新 worker 的第一次请求也沿用服务端计量。系统提示、历史、模型或工具预算变化时重新估算。
        usage = self.cache.get("prompt_usage")
        if not self.message_count and isinstance(usage, dict):
            if (
                isinstance(usage.get("tokens"), int)
                and usage["tokens"] > 0
                and usage.get("model") == model
                and usage.get("tools_tokens") == tools_tokens
                and checkpoint_matches(messages, usage)
            ):
                self.message_count = usage["cutoff_index"]
                self.prompt_tokens = usage["tokens"]
                self._model = model
                self._tools_tokens = tools_tokens
        if (
            self.prompt_tokens > 0
            and 0 < self.message_count <= len(messages)
            and self._model == model
            and self._tools_tokens == tools_tokens
        ):
            reported = self.prompt_tokens + base_tokens.count_messages_tokens(messages[self.message_count :], model=model)
        self.prompt_tokens = 0
        self.message_count = len(messages)
        self._model = model
        self._tools_tokens = tools_tokens
        first = messages[0] if messages else {}
        system = first.get("role") == "system" and not first.get("_hook_event")
        raw_history = messages[1:] if system else messages
        history, notes = _split_steering(raw_history)
        # 仍为临时提示预留完整输入预算。检查点的原文索引只针对可持久化的历史。
        reserved = tools_tokens + base_tokens.count_messages_tokens([note for _, note in notes], model=model)
        pipeline = ContextPipeline()

        def project(summary: str = ""):
            return pipeline.project_for_send(
                history,
                config,
                system_content=str(first.get("content") or "") if system else "",
                cache=self.cache,
                tools_tokens=reserved,
                reported_tokens=reported,
                summary_text=summary,
            )

        overhead = reserved + (base_tokens.count_messages_tokens([first], model=model) if system else 0)
        if overhead >= resolve_context_budget(config):
            raise ContextBudgetError("[上下文超限] 系统指令与工具定义已占满输入预算，请减少工具或输出预留。")
        view = project()
        # 服务商超限后的本地重试显式传 None，不能通过插件候选绕过该限制。
        if summarize is not None and view.used_tokens <= view.budget and view.summary_request is not None:
            info: dict[str, Any] = {"summary_fallback": True, "summary_failure_reason": "unavailable"}
            try:
                for name, summary, reason in self._summaries(
                    view.summary_request, pipeline, config, summarize, cancelled, stream_guard, on_summary
                ):
                    if reason:
                        info["summary_failure_reason"] = reason
                        continue
                    candidate = project(summary)
                    if candidate.used_tokens <= candidate.budget:
                        view = candidate
                        info = {"summary_model": name}
                        break
                    info["summary_failure_reason"] = "summary_request_too_large"
            except Exception as exc:
                info["summary_failure_reason"] = summary_failure_reason(exc)
                logger.warning(f"[Context] 摘要调用失败，使用本地投影 ({type(exc).__name__})")
            if cancelled():
                return messages
            cache = view.compaction_cache
            if cache != self.cache and cache.get("state"):
                view.compaction_cache = {**cache, "state": {**cache["state"], **info}}
        if view.used_tokens > view.budget:
            raise ContextBudgetError(
                f"[上下文超限] 保留当前请求和必要工具后仍需 {view.used_tokens} Token，"
                f"可用 {view.budget}。请缩短输入、减少附件或调整模型窗口和输出预留。"
            )
        if view.compaction_cache != self.cache and view.history_before_compaction is not None:
            # 会话层校验原文，压缩插件校验前置步骤处理后的副本。
            checkpoint = view.compaction_cache
            source = checkpoint if checkpoint.get("prefix_digest") else checkpoint.get("clips", {})
            cutoff = source.get("cutoff_index", 0)
            # 前置步骤可能补齐或删除工具结果，投影索引不能直接套回原文。
            # 只排除可逐条核对的未压缩尾部，无法对应时保守校验本次完整原文。
            resized = len(view.history_before_compaction) != len(history)
            if resized:
                tail = view.history_before_compaction[cutoff:]
                cutoff = len(history)
                for original, projected in zip(reversed(history), reversed(tail)):
                    if original != projected:
                        break
                    cutoff -= 1
            if 0 < cutoff <= len(history) and (resized or view.history_before_compaction[:cutoff] != history[:cutoff]):
                view.compaction_cache = {
                    **checkpoint,
                    "session_cutoff": cutoff,
                    "session_digest": prefix_digest(history, cutoff),
                }
        if view.compaction_cache != self.cache:
            # 裁剪范围改变后上次计量对应的是旧投影。
            self.cache = {k: v for k, v in view.compaction_cache.items() if k != "prompt_usage"}
            if on_checkpoint is not None:
                on_checkpoint(self.cache)
        self.estimated_tokens = view.used_tokens + overhead
        if view.messages == history:
            result = messages
        else:
            projected = _restore_steering(view.messages, history, notes) if notes else view.messages
            result = [first, *projected] if system else projected
        return pipeline.filter_request(result, config, projected=True)
