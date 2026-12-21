from types import SimpleNamespace

from app.core.context.request import collect_summary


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
    from app.core.workers.error_handler import retry_helper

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
        SimpleNamespace(messages=[{"role": "user", "content": "task"}], max_tokens=32),
        {},
        _Transport(),
        lambda: False,
    )

    assert result == "handoff"


def test_summary_returns_empty_when_cancelled_before_call():
    class _Transport:
        def create_stream(self, *args, **kwargs):
            raise AssertionError("cancelled summaries must not open a stream")

    result = collect_summary(SimpleNamespace(messages=[], max_tokens=32), {}, _Transport(), lambda: True)

    assert result == ""


def test_summary_failure_reason_uses_closed_retry_categories():
    from app.core.context.request import summary_failure_reason

    assert summary_failure_reason(OSError("read failed")) == "transport"
    assert summary_failure_reason(ValueError("bad summary event")) == "invalid_response"
    assert summary_failure_reason(RuntimeError("unknown")) == "unknown"
