"""单次推理能力。复用 DriFox 供应商、序列化和传输适配，不启动线程，不执行工具。"""

import time

from ..workers.model_exchange import ModelExchange, resolve_context_budget


class SessionModel(ModelExchange):
    def __init__(self, owner):
        self._owner = owner
        super().__init__(
            messages=[],
            session_messages=owner._current_session_messages,
            llm_config=owner._llm_config,
            tool_executor=owner.tool_executor,
            session_id=owner.session_id,
            initial_compaction_cache=owner.options.get("initial_compaction_cache"),
            permission_check_callback=owner.permission_check_callback,
            hook_policy=owner.options.get("hook_policy"),
            hook_policy_id=owner.options.get("hook_policy_id"),
            loop_policy_id=owner.options.get("loop_policy_id"),
        )
        self.runtime_temporary = owner.runtime_temporary
        self.runtime_isolated = owner.runtime_isolated
        self._session_events = owner._session_events
        self._run_started_at = time.monotonic()
        self._loop_round_count = 0
        self._continuation_count = 0
        from ..workers.tool_progress import ToolProgress

        self._progress = ToolProgress()
        self._feedback = []
        self._steering = []
        self._live_session_messages = owner._current_session_messages
        self._current_session_messages = self._live_session_messages
        self.content_received.connect(lambda text: owner._emit(dict(type="delta", text=text)), mode="direct")
        for name in (
            "reasoning_content_received",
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

    def pending(self):
        messages = self._owner._current_session_messages
        boundary = len(messages)
        self._live_messages = []
        self._inject_pending_hook_messages(session_messages_target=messages)
        if len(messages) > boundary:
            self._owner.finished_with_messages.emit(list(messages))
        return messages[boundary:]

    def observe_results(self, rows):
        from ...dependencies import capability_delivery
        from ...session_events import fixed_feedback

        self._progress.record(rows)
        if note := capability_delivery.tool_feedback(rows, self._read_batch):
            self._feedback.extend(fixed_feedback("tool-feedback", note))
        if any(row.get("image_data") or isinstance(row.get("raw_content"), dict) for row in rows):
            history = self._owner._current_session_messages
            injected = list(history)
            if self._try_inject_vision_content(rows, injected, history):
                self._feedback.append(injected[-1])

    def complete(self, messages, tools):
        self._session_events = self._owner._session_events
        if self.isInterruptionRequested():
            raise InterruptedError("会话已结束")
        if self._check_loop_round_limit() or self._worker_lifetime_reason():
            raise TimeoutError("已达到会话运行预算")
        self._clear_pending_response_state()
        from ..workers.prompt_feedback import restore_feedback

        messages = restore_feedback(
            self,
            [
                dict(self._owner.tool_messages.get(m.get("tool_call_id"), m)) if m.get("role") == "tool" else m
                for m in messages
            ],
        )
        self.messages = self._live_messages = messages
        self.tools = [{"type": "function", "function": fn} if "function" not in fn else fn for fn in tools]
        self._last_usage = None
        from ...contracts.loop_policy import LoopDecision, LoopState
        from ...session_events import fixed_feedback

        policy = self._loop_policy()
        redirect = False
        if self._progress.rounds >= 3 and hasattr(policy, "should_continue"):
            state = LoopState(
                round_count=self._loop_round_count,
                tool_calls_found=True,
                repetitive_loop_detected=True,
                unchanged_tool_rounds=self._progress.rounds,
            )
            decision = policy.should_continue(state)
            if decision == LoopDecision.STOP:
                raise RuntimeError("[loop_stalled] 循环策略已停止重复工具调用")
            if decision in (LoopDecision.REDIRECT, LoopDecision.WARN):
                redirect = decision == LoopDecision.REDIRECT
                self._feedback.extend(fixed_feedback("loop-policy", "工具连续多轮返回相同结果，请调整方案，避免重放。"))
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
        self._set_api_messages_cache(self._serialize_for_api(messages).messages)
        self._api_messages_built = False
        if self._session_events.before_request(self, messages):
            raise InterruptedError("请求已中止")
        if boundary < len(messages):
            self._steering.append((boundary, messages[boundary:]))
        events = self._session_events
        strategy = getattr(self._owner, "_runtime_strategy", None)
        eligible = (
            not self.runtime_isolated
            and self._loop_round_count == 1
            and resolve_context_budget(self.llm_config) >= 16384
        )
        if eligible:
            from ...dependencies import explicit_reads

            self._read_batch = explicit_reads.queue_reads(self, messages)
        if strategy is None and hasattr(self._runtime_audit(), "plan") and not self.runtime_isolated:
            from ..workers.runtime_strategy import Strategy

            strategy = self._owner._runtime_strategy = self._runtime_strategy = Strategy(self._runtime_audit())
            strategy.restore_batches(messages)
            eligible = eligible and not self._read_batch
            if strategy.begin(self, eligible=bool(eligible)) and eligible:
                self._read_batch = explicit_reads.queue_reads(self, messages, compound=True)
                if not self._read_batch:
                    strategy.fallback()
        self._owner._read_batch = self._read_batch
        review, evidence = events.review, events.evidence
        held = bool(
            (strategy and strategy.needs_check())
            or (review and review.needs_proof(events))
            or (evidence and evidence.needs_check(events, self))
        )
        self._hold_delivery = held
        try:
            if self._read_batch:
                found = True
            else:
                found, _ = self._make_api_call(messages, use_cache=True)
        finally:
            self._hold_delivery = False
        if found is None or self.isInterruptionRequested():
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
            from ...dependencies import tool_call_parser

            args = fn.get("arguments", "{}")
            if isinstance(args, str):
                args = tool_call_parser.smart_parse_arguments(args, fn["name"])
            if not isinstance(args, dict):
                self._owner._invalid[call["id"]] = "工具参数不是有效对象，未执行"
                self._owner._blocked.add(call["id"])
                args = {}
            calls.append(dict(id=call["id"], name=fn["name"], arguments=args))
        answer = draft = "".join(self._response_chunks)
        if calls and (
            (evidence and evidence.repair) or (review and (review.rewrite or (review.resume and review.unsafe_retry)))
        ):
            calls = []
            answer = (evidence and evidence.repair) or (
                "补步受阻，无法确认任务完成，已停止后续调用。"
                if review and review.resume
                else "未能核实指定字段的原值，本次没有重复执行操作。"
            )
            held = False
        activity = self.__dict__.pop("_pending_context_activity", [])
        if held and not calls and not events.steering and events.allowed_tools is None and not events.closed:
            if evidence:
                answer = evidence.check(events, self, draft)
            elif review:
                answer = review.check(events, draft)
            if strategy and answer is not None and answer == draft and not events.steering:
                answer = strategy.check(events, answer)
            if answer is None:
                self._continuation_count += 1
                return dict(retry=True)
            if evidence and evidence.activity:
                activity.append(evidence.activity)
                self.context_activity.emit(evidence.activity)
        if not calls and not events.allowed_tools:
            from ..workers.prompt_feedback import remember_feedback

            remember_feedback(self, [*messages, {"role": "assistant", "content": answer}])
        extra = {}
        if redirect:
            previous = next((msg["tool_calls"] for msg in reversed(messages) if msg.get("tool_calls")), [])
            extra = dict(
                redirect=True,
                previous_calls=[
                    (
                        tc["function"]["name"],
                        tool_call_parser.smart_parse_arguments(tc["function"]["arguments"], tc["function"]["name"]),
                    )
                    for tc in previous
                ]
                if calls
                else [],
            )
        return dict(
            **extra,
            text=answer,
            activity=activity,
            calls=calls,
            usage=usage,
            limit=budget,
            reasoning=self._get_reasoning_content(),
        )
