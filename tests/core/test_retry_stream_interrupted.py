# -*- coding: utf-8 -*-
"""回归测试：流内瞬态错误接入自动重试（StreamInterruptedError.retryable）

背景：
- Responses 通道在 SSE 流内收到 response.failed / error 事件（如网关的
  upstream_error）时抛 StreamInterruptedError。HTTP 层是 200，SDK 不会抛
  APIError，worker 的 isinstance 判据全部不命中。
- 修复前：该异常是 RuntimeError 子类，直接 raise，UI 显示「模型响应失败」。
- 修复后：插件在异常上声明 retryable=True，worker 按 ServerOverload 退避重试；
  截断/过滤/空响应保持 retryable=False，行为不变。
"""

import pytest

from plugins.conversation_engine.core.workers.model_exchange import ModelExchange
from plugins.conversation_engine.contracts.stream_sink import StreamInterruptedError
from tests.core.protocol_test_helpers import FakeStreamSink

class _SignalStub:
    """替代 PyQt 信号的轻量桩，仅记录 emit 调用。"""

    def __init__(self):
        self.emitted = []

    def emit(self, *args, **kwargs):
        self.emitted.append(args)

class _InterruptingTransport:
    """前 N 次 create_stream 抛指定异常，之后返回空流。"""

    id = "openai_chat"
    supports_streaming = True

    def __init__(self, error, fail_times=1):
        self._error = error
        self._fail_times = fail_times
        self.calls = 0

    def create_stream(self, llm_config, messages, tools=None, auth_headers=None, api_messages=None):
        self.calls += 1
        if self.calls <= self._fail_times:
            raise self._error
        return iter(())

    def classify_error(self, error_str):
        return None


def _make_worker(transport, monkeypatch):
    """构造最小可用 worker，驱动 _make_api_call 重试路径。"""
    cfg = {
        "API_KEY": "test-key",
        "API_URL": "https://api.openai.com/v1",
        "模型名称": "gpt-4o",
    }
    worker = ModelExchange(messages=[], session_messages=[], llm_config=cfg)
    worker.retry_resolved = _SignalStub()
    worker.retry_status = _SignalStub()
    worker._http_client = None
    worker._chat_transport = transport
    worker._stream_sink_override = FakeStreamSink(result=(True, True))
    # 加速：重试等待不真睡（真实逻辑中每 0.5s 检查一次取消标志）
    monkeypatch.setattr("plugins.conversation_engine.core.workers.model_exchange.time.sleep", lambda s: None)
    return worker


def test_retries_transient_stream_error(monkeypatch):
    """upstream_error（retryable=True）→ 自动重试并成功，原因上报 ServerOverload。"""
    transport = _InterruptingTransport(
        StreamInterruptedError(
            "模型响应失败: The service is temporarily unavailable. Please retry later. (upstream_error)",
            retryable=True,
        )
    )
    worker = _make_worker(transport, monkeypatch)

    result = worker._make_api_call([{"role": "user", "content": "hi"}])

    assert transport.calls == 2, f"应重试 1 次后成功，实际调用 {transport.calls} 次"
    assert result == (True, True)
    retry_statuses = worker.retry_status.emitted
    assert retry_statuses and retry_statuses[0][0] == "ServerOverload", (
        f"重试原因应为 ServerOverload，实际 {retry_statuses}"
    )

def test_worker_snapshot_tracks_retry_until_connection_recovers(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.conversation_engine.services.clients import _worker_state

    transport = _InterruptingTransport(StreamInterruptedError("temporary error", retryable=True))
    worker = _make_worker(transport, monkeypatch)
    backend = Mock()
    backend.get_current_session.return_value = None
    backend._engine_for_session.side_effect = {
        "retrying": SimpleNamespace(get_current_worker=lambda: worker),
        "other": SimpleNamespace(get_current_worker=lambda: SimpleNamespace(messages=[])),
    }.get
    snapshots = []
    now = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])

    def capture(*_):
        snapshots.append((
            _worker_state(backend, "retrying", details="retry"),
            _worker_state(backend, "other", details="retry"),
        ))

    def on_retry(*_):
        capture()
        now[0] += 3
        capture()
        now[0] += 4
        capture()

    worker.retry_status.emit = on_retry
    worker.retry_resolved.emit = capture
    assert worker._make_api_call([{"role": "user", "content": "hi"}]) == (True, True)
    assert snapshots == [
        (("ServerOverload", 1, 2, 5), None),
        (("ServerOverload", 1, 2, 2), None),
        (("ServerOverload", 1, 2, -2), None),
        (None, None),
    ]


def test_does_not_retry_non_retryable_stream_error(monkeypatch):
    """截断/过滤等 retryable=False 的流中断 → 不重试，原样抛出。"""
    transport = _InterruptingTransport(
        StreamInterruptedError("[输出截断] 模型回复被 max_tokens 上限截断", retryable=False)
    )
    worker = _make_worker(transport, monkeypatch)

    with pytest.raises(StreamInterruptedError):
        worker._make_api_call([{"role": "user", "content": "hi"}])

    assert transport.calls == 1, "不可重试的流中断不应重试"

def test_default_stream_interrupted_is_not_retryable():
    """契约默认值：未显式声明 retryable 的流中断保持不可重试。"""
    assert StreamInterruptedError("boom").retryable is False
