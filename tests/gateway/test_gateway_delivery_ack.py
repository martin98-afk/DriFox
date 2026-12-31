"""入站确认与部分投递不能依赖平台对整轮任务的误判。"""

import asyncio
from concurrent.futures import Future
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from drifox_zero.sdk import MessageEvent, SendResult
from im_services.core.delivery import deliver
from im_services.core.message_handler import MessageHandler
from im_services.core.session_manager import GatewaySessionManager, RouteStorageError


async def test_ack_after_commit_before_generation_including_replay_and_storage_error(tmp_path, monkeypatch):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        started, release = asyncio.Event(), asyncio.Event()

        async def process(**kwargs):
            started.set()
            await release.wait()
            return ""

        sent = AsyncMock(return_value=SendResult(success=True))
        handler = MessageHandler(manager, process, sent)
        ack = Mock()

        def event():
            return MessageEvent(
                text="test",
                user_id="test",
                platform="test",
                chat_id="chat",
                message_id="id",
                metadata={"on_accepted": ack},
            )

        task = asyncio.create_task(handler.handle(event()))
        await asyncio.wait_for(started.wait(), 2)
        ack.assert_called_once_with(True)
        assert not task.done()
        await handler.handle(event())
        assert ack.call_count == 2 and manager.list_sessions()[0].message_count == 1
        release.set()
        await task
        monkeypatch.setattr(manager, "accept", Mock(side_effect=RouteStorageError("error")))
        await handler.handle(event())
        ack.assert_called_with(False)


async def test_partial_stream_failure_records_pending_without_replaying_first_chunk(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        route, receipt = manager.accept(MessageEvent(user_id="me", platform="test", chat_id="chat"))
        receipt.begin("sid")
        stream = SimpleNamespace(
            supports_streaming=lambda _: True,
            start_stream=AsyncMock(return_value="card"),
            finish_stream=AsyncMock(return_value=SendResult(success=False, message_id="part1")),
        )
        service = SimpleNamespace(_manager=SimpleNamespace(get_adapter=lambda _: stream))
        queue, future = asyncio.Queue(), Future()
        queue.put_nowait({"type": "run_started"})
        queue.put_nowait(None)
        future.set_result({"type": "run_finished", "ok": True, "response": "full answer"})
        assert await deliver(service, "test", "chat", queue, future, receipt) == ""
        assert manager.receipts.pending(route.session_id, "sid")[0]["state"] == "failed"
