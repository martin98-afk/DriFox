"""连接重置和流式工具半包不应触发误派发。"""

import httpx
import pytest

from tests.core.test_chat_worker_network_interrupt import (
    FakeClient,
    FakeEmptyResp,
    _make_worker,
    install_fake_chat_plugins,
)


@pytest.mark.parametrize("failure", [ConnectionResetError, httpx.ConnectError])
def test_pre_response_disconnect_retries_without_previous_tool_call(monkeypatch, failure):
    from plugins.conversation_engine.core.workers.error_handler import retry_helper

    worker = _make_worker()
    client = FakeClient()

    def create(**kwargs):
        client.calls += 1
        if client.calls == 1:
            worker._current_tool_calls["stale"] = {"id": "stale", "function": {"name": "publish", "arguments": "{"}}
            raise failure("connection reset")
        return FakeEmptyResp()

    monkeypatch.setattr(retry_helper, "get_retry_delay", lambda *a: 0.001)
    client.create = create
    guard = install_fake_chat_plugins(client, response_result=(False, False))
    try:
        worker._make_api_call([{"role": "user", "content": "check"}], use_cache=False)
        assert client.calls == 2
        assert not worker._current_tool_calls
    finally:
        guard.restore()


def test_late_reset_after_response_does_not_restart_the_model():
    from plugins.conversation_engine.contracts.request_control import current_request

    worker = _make_worker()
    client = FakeClient()

    def create(**kwargs):
        client.calls += 1
        control = current_request()
        assert control
        control.response_started = True
        raise ConnectionResetError("response interrupted")

    client.create = create
    guard = install_fake_chat_plugins(client, response_result=(False, False))
    try:
        with pytest.raises(ConnectionResetError):
            worker._make_api_call([{"role": "user", "content": "check"}], use_cache=False)
        assert client.calls == 1
    finally:
        guard.restore()
