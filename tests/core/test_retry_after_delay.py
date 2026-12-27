"""Retry-After response headers take precedence over local exponential backoff."""

from __future__ import annotations

import httpx
from openai import RateLimitError
from email.utils import format_datetime
from datetime import datetime, timezone

from plugins.conversation_engine.core.workers.error_handler import retry_helper
from plugins.conversation_engine.core.workers.error_handler.retry_helper import create_api_call_with_retry, get_retry_delay


def _rate_limit_error(headers: dict[str, str]) -> RateLimitError:
    request = httpx.Request("POST", "https://provider.example/v1/chat/completions")
    response = httpx.Response(429, headers=headers, request=request)
    return RateLimitError("rate limit", response=response, body={"error": "rate limit"})


def test_retry_after_seconds_override_exponential_delay() -> None:
    error = _rate_limit_error({"Retry-After": "12"})

    assert get_retry_delay(error, attempt=4, base_delay=2.0, max_delay=30.0) == 12.0


def test_api_retry_uses_provider_delay_without_jitter(monkeypatch) -> None:
    error = _rate_limit_error({"Retry-After": "12"})
    calls = 0
    waits = []
    notices = []

    def request():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise error
        return "ok"

    monkeypatch.setattr(retry_helper.time, "sleep", waits.append)
    monkeypatch.setattr(retry_helper.random, "random", lambda: 0.0)

    result = create_api_call_with_retry(
        client=None,
        create_func=request,
        max_retries=2,
        on_retry=lambda err, attempt, maximum, delay: notices.append(delay),
    )

    assert result == "ok"
    assert sum(waits) == 12.0
    assert notices == [12.0]


def test_retry_after_http_date_is_parsed_and_bounded(monkeypatch) -> None:
    retry_at = datetime(2030, 1, 1, 0, 0, 20, tzinfo=timezone.utc)
    monkeypatch.setattr(retry_helper.time, "time", lambda: retry_at.timestamp() - 8)
    error = _rate_limit_error({"Retry-After": format_datetime(retry_at, usegmt=True)})

    assert get_retry_delay(error, attempt=0, base_delay=2.0, max_delay=5.0) == 5.0
