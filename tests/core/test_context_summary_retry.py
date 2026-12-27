from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.context.request import collect_summary
from plugins.conversation_engine.contracts.context_policy import SummaryRequest
from tests.core.test_codex_context import CONFIG, settings as settings, summary_route as summary_route


class _Stream:
    def __init__(self, events):
        self.events = events
        self.closed = False

    def __iter__(self):
        if isinstance(self.events, Exception):
            raise self.events
        return iter(self.events)

    def close(self):
        self.closed = True


def test_summary_retries_transient_stream_failure(monkeypatch):
    from plugins.conversation_engine.core.workers.error_handler import retry_helper

    monkeypatch.setattr(retry_helper, "is_retriable_error", lambda error: isinstance(error, OSError))
    streams = iter(
        [
            _Stream(OSError("temporary disconnect")),
            _Stream(
                [
                    SimpleNamespace(type="content_delta", text="handoff"),
                    SimpleNamespace(type="finish", finish_reason="stop"),
                ]
            ),
        ]
    )

    class _Transport:
        def create_stream(self, *args, **kwargs):
            return next(streams)

    monkeypatch.setattr(retry_helper.time, "sleep", lambda _: None)
    result = collect_summary(
        SummaryRequest(messages=[{"role": "user", "content": "task"}], max_tokens=32),
        {},
        _Transport(),
        lambda: False,
    )

    assert result == "handoff"


def test_summary_returns_empty_when_cancelled_before_call():
    class _Transport:
        def create_stream(self, *args, **kwargs):
            raise AssertionError("cancelled summaries must not open a stream")

    result = collect_summary(SummaryRequest(messages=[], max_tokens=32), {}, _Transport(), lambda: True)

    assert result == ""


def test_summary_failure_reason_uses_closed_retry_categories():
    from plugins.conversation_engine.core.context.request import summary_failure_reason

    assert summary_failure_reason(OSError("read failed")) == "transport"
    assert summary_failure_reason(ValueError("bad summary event")) == "invalid_response"
    assert summary_failure_reason(RuntimeError("unknown")) == "unknown"


def test_summary_truncation_is_terminal_and_closes_only_stream(monkeypatch):
    from plugins.conversation_engine.core.workers.error_handler import retry_helper

    streams = []

    def create_stream(*args, **kwargs):
        stream = _Stream(
            [
                SimpleNamespace(type="content_delta", text="不要使用这部分"),
                SimpleNamespace(type="finish", finish_reason="length"),
            ]
        )
        streams.append(stream)
        return stream

    monkeypatch.setattr(retry_helper.time, "sleep", lambda _: None)
    transport = SimpleNamespace(create_stream=create_stream)
    assert collect_summary(SummaryRequest([], 2048), {}, transport, lambda: False) == ""
    assert len(streams) == 1 and streams[0].closed


@pytest.mark.parametrize("backup_succeeds", [True, False])
def test_truncated_summary_falls_through_once_per_model(summary_route, settings, monkeypatch, backup_succeeds):
    import httpx
    import orjson
    from openai import OpenAI

    from plugins.conversation_engine.core.context.activity import checkpoint_activity, clean_activity
    from plugins.qt_frontend.widgets.render.context_activity import render_activity

    ctx, raw, models, _ = summary_route
    settings.update(codex_summary_backup_model="备用:backup")
    primary = models["独立:small:7b"]
    primary.update(context_limit=32_000, 最大输出=10_000, 思考模式=True)
    models["备用:backup"] = {**primary, "模型名称": "backup", "display_name": "备用", "最大输出": 3000}
    calls = []

    def respond(request):
        body = orjson.loads(request.content)
        model = body["model"]
        calls.append((model, body["max_output_tokens"]))
        complete = model == "backup" and backup_succeeds
        text = "COMPLETE" if complete else "PRIVATE PARTIAL"
        status = "completed" if complete else "incomplete"
        events = [
            {"type": "response.output_text.delta", "delta": text},
            {"type": f"response.{status}", "response": {}},
        ]
        data = b"".join(b"data: " + orjson.dumps(event) + b"\n\n" for event in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=data + b"data: [DONE]\n\n")

    def build(**kwargs):
        return OpenAI(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(respond)))

    monkeypatch.setattr("plugins.foundation.utils.http_client.build_openai_client", build)
    projected = ctx.project(raw, CONFIG, [], lambda _: pytest.fail("不应调用主聊天连接"))
    assert calls == [("small:7b", 6144), ("backup", 3000)]
    event = checkpoint_activity({}, ctx.cache, True)
    assert "PRIVATE" not in str((projected, ctx.cache, event))
    assert clean_activity(orjson.loads(orjson.dumps(event))) == event
    assert event["trigger"] == "window"
    if backup_succeeds:
        assert event["kind"] == "model" and "reason" not in event
        assert "COMPLETE" in str(projected) and "summary_failure_reason" not in ctx.cache["state"]
    else:
        assert event["kind"] == "fallback" and event["reason"] == "output_limit"
        assert "摘要达到输出上限" in render_activity(event) and "本地摘录" in render_activity(event)
        assert "PRIVATE" not in render_activity({**event, "reason": "PRIVATE", "trigger": ["PRIVATE"]})


@pytest.mark.parametrize("thinking,extra,expected", [(True, 4096, 6144), (True, 0, 2048), (False, 4096, 2048)])
def test_reasoning_allowance_only_changes_generation(settings, thinking, extra, expected):
    from plugins.conversation_engine.core.context.request import RequestContext
    from plugins.foundation.infra.token_estimator import count_messages_tokens
    from tests.core.test_codex_context import reply, user

    settings.update(codex_summary_reasoning_tokens=extra, codex_auto_compact_limit=5000, codex_recent_tokens=0)
    config = dict(CONFIG, context_limit=32_000, 最大输出=10_000, 思考模式=thinking, 思考等级="max")
    raw = [user("旧任务"), reply(" foo" * 8000), user("继续")]
    requests = []
    ctx = RequestContext()
    ctx.project(raw, config, [], lambda req: requests.append(req) or " summary" * 5000)
    assert len(requests) == 1 and requests[0].max_tokens == expected
    assert count_messages_tokens([ctx.cache["summary_message"]]) <= 2048
    assert config["最大输出"] == 10_000
