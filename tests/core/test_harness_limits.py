"""验证真实 Worker 终态、消息保留与连续无进展检测。"""

import time

import pytest

from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker


def worker():
    msgs = [{"role": "user", "content": "check"}]
    return OpenAIChatWorker(messages=msgs, session_messages=msgs.copy(), llm_config={"模型名称": "local-test"})


@pytest.mark.parametrize("reason", ["timeout", "budget_exhausted", "loop_stalled"])
def test_guard_persists_then_fails_once(reason):
    w = worker()
    trace = []
    w.finished_with_messages.connect(lambda msgs: trace.append(msgs))
    w.error_occurred.connect(trace.append)
    w.finished_with_content.connect(lambda _: pytest.fail("guard reported success"))
    w._fail_limit(w.session_messages, reason, "test")
    assert trace == [w.session_messages, f"[{reason}] test"]


def test_deadline_is_opt_in():
    w = worker()
    w._run_started_at = time.monotonic() - 10
    w.MAX_WORKER_LIFETIME_S = 0
    assert not w._lifetime_expired()
    w.MAX_WORKER_LIFETIME_S = 1
    assert w._lifetime_expired()


def test_stall_requires_same_result_for_each_call():
    from plugins.conversation_engine.core.workers.tool_progress import ToolProgress

    tracker = ToolProgress()

    def pair(a, b):
        return [
            {"name": "read", "arguments": {"path": path}, "content": text, "success": True}
            for path, text in [("a", a), ("b", b)]
        ]

    assert tracker.record(pair("aa", "bb")) == 1
    assert tracker.record(list(reversed(pair("aa", "bb")))) == 2
    assert tracker.record(pair("bb", "aa")) == 1
    changed = pair("bb", "aa")
    changed[0]["success"] = False
    assert tracker.record(changed) == 1
    assert tracker.record([]) == 0
    assert tracker.record(changed) == 1


def test_default_policy_stall_limit(monkeypatch):
    from importlib import import_module

    from plugins.conversation_engine.contracts.loop_policy import LoopDecision, LoopState

    policy = import_module("plugins.system-loop-policies.loop_policies.default").DefaultLoopPolicy()
    state = LoopState(repetitive_loop_detected=True, unchanged_tool_rounds=8)
    monkeypatch.delenv("DRIFOX_MAX_STALLED_ROUNDS", raising=False)
    assert policy.should_continue(state) is LoopDecision.STOP
    monkeypatch.setenv("DRIFOX_MAX_STALLED_ROUNDS", "0")
    assert policy.should_continue(state) is LoopDecision.CONTINUE
    monkeypatch.setenv("DRIFOX_MAX_STALLED_ROUNDS", "9")
    assert policy.should_continue(state) is LoopDecision.CONTINUE
    state.unchanged_tool_rounds = 9
    assert policy.should_continue(state) is LoopDecision.STOP


def test_stream_sink_releases_last_response_without_gc(monkeypatch):
    from types import SimpleNamespace
    from weakref import ref

    class Response:
        pass

    w = worker()
    response = Response()
    prior = ref(response)
    sink = SimpleNamespace(consume=lambda events, ctx: (False, False))
    monkeypatch.setattr(w, "_get_stream_sink", lambda transport: sink)
    w._consume_stream_via_sink(response)
    del response
    assert prior() is None


def test_post_tool_hook_uses_current_request_not_stale_ui():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from plugins.tool_runtime.execution.tool_executor import ToolExecutor

    captured = []
    hooks = SimpleNamespace(trigger_event=lambda event, **kw: captured.append(kw["context"]))
    executor = MagicMock(
        _backend=SimpleNamespace(session_manager=None, hook_manager=hooks, _window_id="source-window"),
        _resolve_session_workdir=lambda sid: "",
        _get_context_usage_info=lambda sid: (99, 100),
    )
    for usage in [(30, 100), None]:
        ToolExecutor._trigger_post_tool_use(
            executor, "read", {}, session_id="s1", current_message_text="", projected_usage=usage
        )
    assert [entry["token_ratio"] for entry in captured] == [0.30, 0.99]
    assert all(entry["window_id"] == "source-window" for entry in captured)
