"""将单次推理与可选的运行时决策连接。只向策略传递本轮数据和受限操作。"""

from types import SimpleNamespace

from ..contracts.loop_policy import LoopState
from ..dependencies import budget_api, tool_call_parser
from . import explicit_reads


def complete(owner, client, messages, tools, policy):
    # 预算约束所有驱动，在准备请求（包括可能触发的摘要）前检查。
    if owner._check_loop_round_limit():
        raise RuntimeError("[budget_exhausted] 已达到会话运行预算（最大循环轮数）")
    prepared = client.prepare(messages, tools, review=policy is not None)
    if policy is None:
        return client.complete(prepared)

    events = client._session_events
    history = client.session_messages
    cfg = client.llm_config or {}
    owner._read_batch = None

    def decision():
        rule = owner._loop_policy()
        if not hasattr(rule, "should_continue"):
            return "continue"
        return rule.should_continue(
            LoopState(
                round_count=owner._loop_round_count,
                tool_calls_found=True,
                repetitive_loop_detected=True,
                unchanged_tool_rounds=owner._progress.rounds,
            )
        ).value

    def prefetch(*, compound=False):
        client._read_batch = owner._read_batch = explicit_reads.queue_reads(client, prepared, compound=compound)
        return bool(client._read_batch)

    def read_target():
        target = getattr(owner.tool_resources, "runtime_target", None)
        if callable(target):
            role, root, _ = target(owner.session_id, "read")
            return role, root
        return None

    def verify(text):
        if events.evidence:
            return events.evidence.check(events, text)
        return events.review.check(text) if events.review else text

    facts = SimpleNamespace(
        isolated=client.runtime_isolated,
        round_count=owner._loop_round_count,
        repeated=owner._progress.rounds,
        decision=decision,
        window=budget_api.resolve_context_budget(cfg),
        audit=owner._runtime_audit(),
        last_message=history[-1] if history else {},
        read_target=read_target,
        model={
            k: cfg[k]
            for k in ("模型名称", "model", "provider_id", "provider_name", "provider", "config_id")
            if isinstance(cfg.get(k), (str, int))
        },
        reads=SimpleNamespace(
            compound_paths=explicit_reads.compound_paths, test_invocation=explicit_reads.test_invocation
        ),
        prefetch=prefetch,
        needs_review=bool(
            (events.review and events.review.needs_proof()) or (events.evidence and events.evidence.needs_check())
        ),
    )
    hold = policy.prepare(facts, prepared)
    owner._runtime_strategy = client._runtime_strategy = getattr(policy, "strategy", None)
    result = client.complete(prepared, hold=hold)
    if result.get("interjected"):
        # 没有完整模型结果，不能交给验收策略或当作空回复完成。
        return result
    feedback = SimpleNamespace(
        repair=getattr(events.evidence, "repair", None),
        verify=verify,
        can_verify=events.allowed_tools is None and not events.closed,
        parse=tool_call_parser.smart_parse_arguments,
    )
    outcome = policy.finish(feedback, prepared, result["text"], result["calls"])
    if outcome is None:
        client._continuation_count += 1
        return dict(retry=True)
    if hold and not result["calls"] and feedback.can_verify and events.evidence and events.evidence.activity:
        result["activity"].append(events.evidence.activity)
        client.context_activity.emit(events.evidence.activity)
    answer, calls, extra = outcome
    return dict(result, text=answer, calls=calls, **extra)
