"""慢速平台不应积压完整工具结果或为每个 token 单独唤醒一次循环。"""

import asyncio
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from drifox_zero.sdk import SendResult
from im_services import gateway
from im_services.core import delivery


def _service(monkeypatch, receive, start):
    adapter = SimpleNamespace(
        supports_streaming=lambda _: True,
        start_stream=AsyncMock(side_effect=start),
        update_stream=AsyncMock(return_value=True),
        finish_stream=AsyncMock(return_value=SendResult(True)),
    )
    monkeypatch.setattr(gateway, "post_to_main", lambda fn: fn())
    service = SimpleNamespace(_on_gateway_input=receive, _manager=SimpleNamespace(get_adapter=lambda _: adapter))
    return adapter, gateway.GatewayService._process_message(service, "sid", "test", "demo", "room", "user")


async def test_burst_preserves_tool_boundaries_and_fallback_text(monkeypatch):
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(delivery, "monotonic", lambda: 100.0)
    schedule = loop.call_soon_threadsafe
    wakeups = 0

    def counted(*args, **kwargs):
        nonlocal wakeups
        wakeups += 1
        return schedule(*args, **kwargs)

    def publish(payload):
        post = payload["progress"]
        post({"type": "run_started"})
        for _ in range(500):
            post({"type": "stream_chunk", "text": "你"})
        post({"type": "tool_started", "name": "demo"})
        post({"type": "stream_chunk", "text": "好"})
        post({"type": "tool_finished", "name": "demo"})
        post({"type": "stream_chunk", "text": "！"})
        payload["future"].set_result({"type": "run_finished", "ok": True})

    adapter, request = _service(monkeypatch, publish, lambda _: "card")
    monkeypatch.setattr(loop, "call_soon_threadsafe", counted)
    assert await request == ""
    first = "你" * 500
    assert adapter.update_stream.await_args.args == ("card", first + "\n\n🔧 demo…好\n\n✅ demo 完成")
    adapter.finish_stream.assert_awaited_once_with("card", first + "好！")
    assert wakeups <= 2


async def test_cancellation_releases_queued_payload_and_discards_late_events(monkeypatch):
    request = {}
    entered = asyncio.Event()

    class Payload:
        pass

    async def stall(_):
        entered.set()
        await asyncio.Event().wait()

    def publish(payload):
        request.update(payload)
        payload["progress"]({"type": "run_started"})

    adapter, turn = _service(monkeypatch, publish, stall)
    task = asyncio.create_task(turn)
    await asyncio.wait_for(entered.wait(), 2)
    result = Payload()
    reference = weakref.ref(result)
    request["progress"]({"type": "tool_finished", "name": "wait", "result": result})
    del result
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert request["future"].cancelled()
    assert reference() is None
    request["progress"]({"type": "stream_chunk", "text": "迟到"})
    adapter.update_stream.assert_not_awaited()
    adapter.finish_stream.assert_not_awaited()


async def test_host_thread_can_wake_consumer_repeatedly(monkeypatch):
    request = {}
    started, updated = asyncio.Event(), asyncio.Event()

    def publish(payload):
        request.update(payload)
        started.set()

    adapter, turn = _service(monkeypatch, publish, lambda _: "card")
    adapter.update_stream.side_effect = lambda *_: updated.set() or True
    task = asyncio.create_task(turn)
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.to_thread(request["progress"], {"type": "run_started"})
    await asyncio.to_thread(request["progress"], {"type": "stream_chunk", "text": "上"})
    await asyncio.wait_for(updated.wait(), 2)
    await asyncio.to_thread(request["progress"], {"type": "stream_chunk", "text": "下"})
    await asyncio.to_thread(request["future"].set_result, {"type": "run_finished", "ok": True})
    assert await asyncio.wait_for(task, 2) == ""
    adapter.finish_stream.assert_awaited_once_with("card", "上下")


async def test_delivery_setup_error_closes_host_feed(monkeypatch):
    payload = {}

    def failing_adapter(_):
        raise RuntimeError("adapter unavailable")

    monkeypatch.setattr(gateway, "post_to_main", lambda fn: fn())
    service = SimpleNamespace(_on_gateway_input=payload.update, _manager=SimpleNamespace(get_adapter=failing_adapter))
    with pytest.raises(RuntimeError, match="adapter unavailable"):
        await gateway.GatewayService._process_message(service, "sid", "test", "demo", "room", "user")
    assert payload["future"].cancelled()


@pytest.mark.parametrize("streaming", [True, False])
async def test_duplicate_run_started_opens_only_one_stream_or_notice(monkeypatch, streaming):
    def publish(payload):
        payload["progress"]({"type": "run_started"})
        payload["progress"]({"type": "run_started"})
        payload["future"].set_result({"type": "run_finished", "ok": True, "response": "完成"})

    adapter = SimpleNamespace(
        supports_streaming=lambda _: streaming,
        start_stream=AsyncMock(return_value="card"),
        finish_stream=AsyncMock(return_value=SendResult(True)),
    )
    monkeypatch.setattr(gateway, "post_to_main", lambda fn: fn())
    service = SimpleNamespace(
        _on_gateway_input=publish,
        _manager=SimpleNamespace(get_adapter=lambda _: adapter),
        _send_message=AsyncMock(return_value=SendResult(True)),
    )
    result = await gateway.GatewayService._process_message(service, "sid", "test", "demo", "room", "user")
    assert result == ("" if streaming else "完成")
    assert adapter.start_stream.await_count == int(streaming)
    assert service._send_message.await_count == int(not streaming)
