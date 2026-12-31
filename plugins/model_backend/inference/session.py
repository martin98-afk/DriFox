"""单次推理能力。复用 DriFox 供应商、序列化和传输适配，不启动线程，不执行工具。"""

import time

from ..core.modelmeta.selection import ContextWindow
from .cache_tracker import request_cost_usd, request_prices
from .model_exchange import ModelExchange, _build_token_usage, resolve_context_budget


def model_info(config):
    """只公开模型标识和预算。供应商密钥和请求头由模型适配层持有。"""
    name = str(config.get("模型名称") or config.get("model") or "").strip()
    if not name:
        raise ValueError("还未选择模型")
    window = resolve_context_budget(config)
    try:
        cap = int(config.get("max_tokens") or 8192)
    except TypeError, ValueError:
        cap = 8192
    return dict(id=name, context_window=window, max_tokens=min(window, cap if cap > 0 else 8192))


class SessionModel(ModelExchange):
    def __init__(self, owner):
        self._owner = owner
        self._interjections = getattr(owner, "_interjections", None)
        self._delivery_request_id = getattr(owner, "_delivery_request_id", "")
        self._window = ContextWindow(owner._llm_config)
        self._prices = request_prices(owner._llm_config)
        super().__init__(
            messages=[],
            session_messages=owner._current_session_messages,
            llm_config=owner._llm_config,
            tool_resources=owner.tool_resources,
            session_id=owner.session_id,
            initial_compaction_cache=owner.options.get("initial_compaction_cache"),
        )
        self.runtime_temporary = owner.runtime_temporary
        self.runtime_isolated = owner.runtime_isolated
        self._session_events = owner._session_events
        self._run_started_at = time.monotonic()
        self._continuation_count = 0
        self._feedback = []
        self._steering = []
        self._live_session_messages = owner._current_session_messages
        self._current_session_messages = self._live_session_messages
        self.content_received.connect(lambda text: owner._emit(dict(type="delta", text=text)), mode="direct")
        self.reasoning_content_received.connect(lambda text: owner._emit(dict(type="reasoning", text=text)), mode="direct")
        for name in (
            "context_updated",
            "context_activity",
            "context_checkpoint",
            "queued_user_injected",
            "retry_status",
            "retry_resolved",
            "tool_args_updated",
        ):
            getattr(self, name).connect(getattr(owner, name).emit, mode="direct")

    def _runtime_audit(self):
        return self._owner._runtime_audit()

    def mark_active(self):
        self._owner.last_active = time.monotonic()

    def requestInterruption(self):
        self._is_cancelled = True

    def isInterruptionRequested(self):
        return self._owner._cancelled()

    def attach_response_metadata(self, message):
        self._attach_model_meta(message)
        # 运行时事件仅带基础用量，落库时补上同一次请求的缓存口径，避免把未上报当成零命中。
        stats = self.__dict__.pop("_last_request_cache_stats", None)
        if isinstance(usage := message.get("token_usage"), dict) and self._last_usage:
            if stats is not None:
                details = _build_token_usage(self._last_usage, stats)
                usage.update({k: v for k, v in details.items() if k not in ("input", "output", "total")})
            else:
                usage.setdefault("cache_reported", False)
        if metrics := self.__dict__.pop("_last_transport_metrics", None):
            message["_model_transport"] = metrics
        if self._last_llm_elapsed_ms > 0:
            message["elapsed_ms"] = max(0.1, round(self._last_llm_elapsed_ms, 1))
            if self._last_ttft_ms > 0:
                message["ttft_ms"] = self._last_ttft_ms
        self._last_llm_elapsed_ms = self._last_ttft_ms = 0.0

    def observe_results(self, rows):
        if any(row.get("image_data") or isinstance(row.get("raw_content"), dict) for row in rows):
            history = self._owner._current_session_messages
            if self._try_inject_vision_content(rows, history, rebuild_cache=False):
                self._feedback.append(history[-1])

    def include_interjection(self, messages, pending):
        # 运行时仍持有原始 transcript。复用会话投影，跨工具轮按原位置补入且不重复落库。
        offset = len(messages) + sum(len(rows) for _, rows in self._steering)
        self._steering.append((offset, pending))

    def request_prepared(self, estimated_input, limit, *, retry=False):
        if notify := getattr(self._owner, "request_prepared", None):
            notify(estimated_input, limit, retry=retry)

    def record_stream_usage(self, usage):
        """同一次请求的 usage 是累计值，分包送达时保留已确认的非零字段。"""
        previous = self._last_usage or {}
        current = dict(previous)
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cache_read", "cache_write_5m", "cache_write_1h"):
            if key in usage:
                value = usage[key]
                current[key] = value if type(value) is int and 0 < value < 2**53 else previous.get(key, 0)
        amount = usage.get("cost_usd")
        if type(amount) in (float, int) and 0 <= amount < 2**53:
            current["cost_usd"] = amount
            current["cost_reported"] = True
        elif not previous.get("cost_reported"):
            current.pop("cost_usd", None)
            if (cost := request_cost_usd(current, self._prices)) is not None:
                current["cost_usd"] = cost
        self._last_usage = current
        if current == previous:
            return
        if notify := getattr(self._owner, "request_usage", None):
            elapsed_ms = (time.monotonic() - self._llm_req_t0) * 1000
            notify(self._last_usage, elapsed_ms, self._last_ttft_ms)

    def _check_run_budget(self):
        if reason := self._worker_lifetime_reason():
            code = "timeout" if self._lifetime_expired() else "budget_exhausted"
            raise TimeoutError(f"[{code}] {reason}")

    def prepare(self, messages, tools, *, review=False):
        self._session_events = self._owner._session_events
        if self.isInterruptionRequested():
            raise InterruptedError("会话已结束")
        self._check_run_budget()
        # 同一轮的后续模型请求使用最新窗口，连接和服务商仍固定为本轮选项。
        self.llm_config = self._window.refresh(self.llm_config)
        self._clear_pending_response_state()
        messages = [
            dict(self._owner.tool_messages.get(m.get("tool_call_id"), m)) if m.get("role") == "tool" else m
            for m in messages
        ]
        self.messages = self._live_messages = messages
        self.tools = [{"type": "function", "function": fn} if "function" not in fn else fn for fn in tools]
        self._last_usage = None
        self._last_transport_metrics = None
        self._last_request_cache_stats = None
        self._last_llm_elapsed_ms = self._last_ttft_ms = 0.0
        if self._feedback:
            self._steering.append(
                (
                    len(messages) + sum(len(n) for _, n in self._steering),
                    [dict(n, _turn_steering=True) for n in self._feedback],
                )
            )
            self._feedback = []
        self._read_batch = None
        for offset, notes in self._steering:
            messages[offset:offset] = notes
        boundary = len(messages)
        # 运行时每次都交回完整历史。等钩子放行、上下文投影完成后才序列化，
        # 避免为 Responses、预读或已被裁剪的历史提前构造整份 Chat 请求。
        self._set_api_messages_cache(None)
        self._api_messages_built = False
        if self._session_events.before_request(self, messages, review=review):
            raise InterruptedError("请求已中止")
        self.prime_transport()
        if boundary < len(messages):
            self._steering.append((boundary, messages[boundary:]))
        return messages

    def _abort_retry_for_interject(self):
        # 旧模型接口用相同的空值表示让出请求和停止。保留原因，撤回与出队不能改变这个决定。
        if self.__dict__.get("_yield_to_interjection"):
            return None, None
        self._yield_to_interjection = True
        return super()._abort_retry_for_interject()

    def complete(self, messages, *, hold=False):
        self._yield_to_interjection = False
        self._hold_delivery = hold
        try:
            if self._read_batch:
                found = True
            else:
                self._llm_req_t0 = time.monotonic()
                # 此时注入队列可能只向空缓存追加了新增条目，实际请求以完整 messages 为准。
                found, _ = self._make_api_call(messages, use_cache=False)
                # 传输重试会重设请求起点，首字耗时与总耗时始终来自同一次推理。
                self._last_llm_elapsed_ms = (time.monotonic() - self._llm_req_t0) * 1000
        except Exception as exc:
            # 强制断流时，最后一批短正文可能还没达到 sink 的推送阈值。
            # 仅补交可见的网络断流片段；待验收的候选回复不能经异常路径泄出。
            import httpx

            if not hold and isinstance(exc, (httpx.ReadError, httpx.RemoteProtocolError)) and self._response_chunks:
                self._owner._emit(dict(type="partial", text="".join(self._response_chunks)))
            raise
        finally:
            self._hold_delivery = False
        if self.isInterruptionRequested():
            raise InterruptedError("模型调用中止")
        # 请求到期可能返回空结果，也可能刚好拿到工具调用。两种情况都必须先结算预算。
        self._check_run_budget()
        if found is None:
            if self._yield_to_interjection:
                return dict(retry=True, interjected=True, partial="".join(self._response_chunks))
            raise InterruptedError("模型调用中止")
        usage = self._last_usage or {}
        measured = int(usage.get("prompt_tokens") or 0)
        if ctx := self.__dict__.get("_request_context"):
            if measured:
                ctx.prompt_tokens = measured
                if not found and ctx.cache.get("active"):
                    self.context_checkpoint.emit(ctx.measured_checkpoint(messages))
            elif not found and "prompt_usage" in ctx.cache:
                self.context_checkpoint.emit({k: v for k, v in ctx.cache.items() if k != "prompt_usage"})
        budget = resolve_context_budget(self.llm_config)
        self._projected_usage = (measured, budget) if measured and budget else None
        calls = []
        for call in self._current_tool_calls.values():
            fn = call["function"]
            from ..dependencies import tool_call_parser

            args = fn.get("arguments", "{}")
            if isinstance(args, str):
                args = tool_call_parser.smart_parse_arguments(args, fn["name"])
            if not isinstance(args, dict):
                self._owner._invalid[call["id"]] = "工具参数不是有效对象，未执行"
                self._owner._blocked.add(call["id"])
                args = {}
            calls.append(dict(id=call["id"], name=fn["name"], arguments=args))
        answer = "".join(self._response_chunks)
        activity = self.__dict__.pop("_pending_context_activity", [])
        return dict(
            text=answer,
            activity=activity,
            calls=calls,
            usage=usage,
            elapsed_ms=self._last_llm_elapsed_ms,
            ttft_ms=self._last_ttft_ms,
            limit=budget,
            reasoning=self._get_reasoning_content(),
        )
