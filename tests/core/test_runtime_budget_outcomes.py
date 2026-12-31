"""用真实模型端口区分用户中止、预算耗尽与响应返回时的过期。"""

import time

import pytest

from tests.runtime_probe import model_probe


@pytest.mark.parametrize("found", [None, True, False])
def test_model_timeout_wins_over_interrupted_stream_and_late_tool_calls(found):
    model = model_probe([], [], {})
    model.MAX_WORKER_LIFETIME_S = 1
    model._read_batch = None

    def delayed_reply(*args, **kwargs):
        model._run_started_at = time.monotonic() - 2
        model._current_tool_calls["late"] = {"id": "late", "function": {"name": "read", "arguments": "{}"}}
        return found, False

    model._make_api_call = delayed_reply
    with pytest.raises(TimeoutError, match=r"^\[timeout\] .*总寿命"):
        model.complete([])


@pytest.mark.parametrize("continuation", [False, True])
def test_request_budget_identifies_the_actual_limit(continuation):
    model = model_probe([], [], {})
    model.MAX_WORKER_LIFETIME_S = 0 if continuation else 1
    model.MAX_CONTINUATIONS = 1
    model._run_started_at = time.monotonic() - 2
    model._continuation_count = 2
    code = "budget_exhausted" if continuation else "timeout"
    with pytest.raises(TimeoutError, match=rf"^\[{code}\] "):
        model.prepare([], [])


def test_user_cancellation_is_not_reported_as_timeout():
    model = model_probe([], [], {})
    model.MAX_WORKER_LIFETIME_S = 1
    model._run_started_at = time.monotonic() - 2
    model._owner.cancel()
    with pytest.raises(InterruptedError):
        model.prepare([], [])


def test_round_limit_is_reported_before_starting_a_request():
    model = model_probe([], [], {"最大循环轮数": 3})
    model._owner._loop_round_count = 3
    with pytest.raises(RuntimeError, match=r"^\[budget_exhausted\] .*最大循环轮数"):
        model._owner._complete([], [])
