"""模拟网关确认后进程退出、换绑及平台回执不确定。"""

import asyncio
from concurrent.futures import Future
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from drifox_zero.sdk import MessageEvent, SendResult
from im_services.core.commands import _delivery_status, resolve
from im_services.core.delivery import deliver
from im_services.core.group_history import GroupHistoryStore
from im_services.core.manager import PlatformManager
from im_services.core.message_handler import MessageHandler, active_source
from im_services.core.session_manager import GatewaySessionManager
from im_services.gateway import GatewayService


def incoming(text="一条待处理的用户消息", account="bot1", mid="id"):
    return MessageEvent(
        text=text,
        user_id="user",
        chat_id="room",
        platform="demo",
        message_id=mid,
        metadata={"account_key": account},
    )


def test_restore_only_unsubmitted_for_original_account(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        route = manager.get_or_create_session(incoming())
        manager.bind(route, "host", "project")
        queued = incoming()
        queued.media_urls = ["local.pdf"]
        queued.media_types = ["file"]
        _, receipt = manager.accept(queued)
        path = manager.receipts.inbox.path(receipt.key)
        assert path.is_file()
        assert queued.text.encode() not in (tmp_path / "routes.sqlite3-wal").read_bytes()
        _, submitted = manager.accept(incoming(mid="submitted"))
        assert submitted.dispatch(route)
        submitted.begin("host")
        manager.accept(incoming("/clear", mid="command"))
        assert not list(manager.recover("demo", "bot1"))

    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert not list(manager.recover("demo", "other"))
        assert not list(manager.recover("other", "bot1"))
        ((event, route, restored),) = manager.recover("demo", "bot1")
        assert restored.key == receipt.key and route.metadata["chat_session_id"] == "host"
        assert event.text == queued.text and event.media_urls == ["local.pdf"] and event.media_types == ["file"]
        assert manager.accept(queued)[0] is None
        assert route.message_count == 4
        assert restored.dispatch(route) and not restored.dispatch(route)
        assert not path.exists()
    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert not list(manager.recover("demo", "bot1"))


@pytest.mark.parametrize("reason", ["switch", "corrupt", "missing", "question", "delete"])
def test_unsafe_inbox_replay_is_suppressed(tmp_path, reason):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        route = manager.get_or_create_session(incoming())
        if reason == "question":
            _, asking = manager.accept(incoming(mid="asking"))
            asking.begin("host")
            asking.question(True)
        _, receipt = manager.accept(incoming())
        path = manager.receipts.inbox.path(receipt.key)
        if reason == "switch":
            manager.bind(route, "other", "project")
        if reason == "corrupt":
            path.write_bytes(b"bad")
        if reason == "missing":
            path.unlink()
        if reason == "delete":
            manager.delete_session(route.session_id)
    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert not list(manager.recover("demo", "bot1"))
        assert not path.exists()


async def test_failed_flush_rolls_back_before_ack(tmp_path, monkeypatch):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        ack = Mock()
        event = incoming()
        event.metadata["on_accepted"] = ack
        callback = AsyncMock()
        handler = MessageHandler(manager, callback, AsyncMock(return_value=SendResult(True)))
        with monkeypatch.context() as patch:
            patch.setattr("im_services.core.inbox.os.fsync", Mock(side_effect=OSError("disk full")))
            await handler.handle(event)
        ack.assert_called_once_with(False)
        callback.assert_not_called()
        assert not manager.session_count and not list((tmp_path / "inbox").iterdir())
        assert manager.accept(event)[0]


def test_account_isolation_across_restart_and_group_archive(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        for bot in ("", "bot1", "bot2"):
            route, _ = manager.accept(incoming(account=bot))
            manager.bind(route, "sid-" + bot, "project")
    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert manager.session_count == 3
        for bot in ("", "bot1", "bot2"):
            route = manager.get_or_create_session(incoming(account=bot))
            assert route.metadata["chat_session_id"] == "sid-" + bot
            assert manager.accept(incoming(account=bot))[0] is None
        assert manager.delete_session(route.session_id)
        assert len(manager.list_sessions("demo")) == 2

    store = GroupHistoryStore(tmp_path / "groups")
    for bot in ("", "bot1", "bot2"):
        assert store.capture("demo", "room", text="text-" + bot, message_id="id", account_key=bot)
    for bot in ("", "bot1", "bot2"):
        assert [x["text"] for x in store.recent("demo", "room", account_key=bot)] == ["text-" + bot]


async def test_replacement_adapter_cannot_send_old_reply(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        manager = PlatformManager.__new__(PlatformManager)
        manager._session_manager = sessions
        old = SimpleNamespace(account_key="old", set_message_handler=Mock())
        new = SimpleNamespace(account_key="new", send=AsyncMock())
        manager._adapters = {"demo": old}
        manager._last_received = {}
        manager._closing = False
        service = GatewayService.__new__(GatewayService)
        service._manager = manager

        async def change_account(**data):
            assert manager.get_adapter("demo") is old
            manager._adapters["demo"] = new
            return "sensitive"

        manager._message_handler = MessageHandler(sessions, change_account, service._send_message)
        manager._bind_receiver("demo", old)
        await old.set_message_handler.call_args.args[0](incoming(account="spoofed"))
        new.send.assert_not_called()
        assert manager.get_adapter("demo") is new
        assert sessions.list_sessions()[0].account_key == "old"
        assert not manager.get_sessions()


async def stream_reply(manager, response, finish):
    adapter = SimpleNamespace(
        supports_streaming=lambda _: True,
        start_stream=AsyncMock(return_value="card"),
        finish_stream=finish,
        send_file=AsyncMock(return_value=SendResult(False)),
        send=AsyncMock(return_value=SendResult(True)),
    )
    service = GatewayService.__new__(GatewayService)
    service._manager = SimpleNamespace(get_adapter=lambda _: adapter)
    route, receipt = manager.accept(incoming())
    receipt.begin("sid")
    queue, future = asyncio.Queue(), Future()
    queue.put_nowait({"type": "run_started"})
    queue.put_nowait(None)
    future.set_result({"type": "run_finished", "ok": True, "response": response})
    output = await deliver(service, "demo", "room", queue, future, receipt)
    return route.session_id, adapter, output


@pytest.mark.parametrize("result", [TimeoutError(), SendResult(False, error="Request timed out."), None])
async def test_lost_final_ack_does_not_repeat_body(tmp_path, result):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        finish = AsyncMock(side_effect=result) if isinstance(result, Exception) else AsyncMock(return_value=result)
        rid, adapter, output = await stream_reply(manager, "answer", finish)
        assert output == "" and not adapter.send.called
        pending = manager.receipts.pending(rid, "sid")
        assert len(pending) == 1 and pending[0]["state"] == "unknown"
        assert "可能已收到" in "".join(_delivery_status(manager.receipts, rid, "sid", False))


async def test_explicit_rejection_allows_plain_message(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        finish = AsyncMock(return_value=SendResult(False, error="rejected"))
        _, _, output = await stream_reply(manager, "answer", finish)
        assert output == "answer"


async def test_failed_attachment_never_reports_success(tmp_path, monkeypatch):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        monkeypatch.setattr("im_services.core.delivery.split_reply", lambda _: ("", [], ["demo.pdf"]))
        finish = AsyncMock(return_value=SendResult(True))
        rid, adapter, output = await stream_reply(manager, "file", finish)
        assert output == "" and "未发送成功" in adapter.send.await_args.args[1]
        assert "0/1" in finish.await_args.args[1]
        assert "附件已确认 0/1" in "".join(_delivery_status(manager.receipts, rid, "sid", False))


def test_recovery_initial_binding_and_clear(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        for i in range(3):
            manager.accept(incoming(mid=str(i)))
    with closing(GatewaySessionManager(tmp_path)) as manager:
        queue = manager.recover("demo", "bot1")
        _, route, first = next(queue)
        assert first.dispatch(route)
        manager.bind(route, "host", "project", receipt=first)
        first.begin("host")
        event, route, second = next(queue)
        assert event.message_id == "1" and second.expected_sid == "host"
        assert second.dispatch(route)
        second.begin("host")
        manager.receipts.clear(route.session_id, "host")
        assert not list(queue)
        assert not list((tmp_path / "inbox").iterdir())


async def test_live_diagnostics_follow_current_connection(tmp_path, monkeypatch):
    from im_services.core.manager import catalog

    adapter = SimpleNamespace(account_key="demo-bot", set_message_handler=Mock(), last_error=None, is_connected=True)
    platform = SimpleNamespace(platform_id="demo", is_enabled=lambda: True, validate=lambda: (False, "请扫码登录"))
    monkeypatch.setattr(catalog, "get", lambda pid: platform)
    monkeypatch.setattr(catalog, "list_platforms", lambda: [platform])
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        manager = PlatformManager.__new__(PlatformManager)
        manager._session_manager = sessions
        manager._adapters = {"demo": adapter}
        manager._last_received = {}
        manager._running = True
        manager._closing = False
        manager._connecting = {}
        manager._message_handler = MessageHandler(sessions, AsyncMock(return_value=""), AsyncMock())
        manager._bind_receiver("demo", adapter)
        status = manager.get_status()
        assert status["data_dir"] == str(tmp_path.resolve())
        info = status["platforms"]["demo"]
        assert info["config_valid"] is False and info["config_error"] == "请扫码登录"
        assert not info["last_received"] and info["account_scoped"]
        platform.validate = lambda: (True, "")
        await adapter.set_message_handler.call_args.args[0](incoming())
        info = manager.get_status()["platforms"]["demo"]
        assert info["config_valid"] and info["last_received"]
        assert "demo-bot" not in repr(info)
        adapter.account_key = "another"
        assert not manager.get_status()["platforms"]["demo"]["last_received"]


async def test_cursor_failure_after_commit_does_not_drop_message(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        msg = incoming()
        msg.metadata["on_accepted"] = Mock(side_effect=OSError("disk full"))
        process = AsyncMock(return_value="answer")
        send = AsyncMock(return_value=SendResult(True))
        handler = MessageHandler(sessions, process, send)
        await handler.handle(msg)
        await handler.handle(msg)
        process.assert_awaited_once()
        send.assert_awaited_once_with(platform="demo", chat_id="room", content="answer")
        assert not list((tmp_path / "inbox").iterdir())


async def test_disconnect_before_replay_leaves_event_for_reconnect(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        manager.accept(incoming())
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        manager = PlatformManager.__new__(PlatformManager)
        manager._session_manager = sessions
        adapter = SimpleNamespace(account_key="bot1", is_connected=False)
        manager._adapters = {"demo": adapter}
        manager._closing = False
        process = AsyncMock(return_value="")
        manager._message_handler = MessageHandler(sessions, process, AsyncMock())
        await manager._recover("demo", adapter)
        process.assert_not_called()
        adapter.is_connected = True
        await manager._recover("demo", adapter)
        process.assert_awaited_once()
        assert not sessions.receipts.backlog

@pytest.mark.parametrize("begin", [False, True])
def test_live_first_binding_is_atomic_with_pending_inbox(tmp_path, begin):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        route, first = manager.accept(incoming(mid="first"))
        _, second = manager.accept(incoming(mid="second"))
        # 实时消息仍可作为当前提问的答案。
        assert first.expected_sid is None and second.expected_sid is None
        assert first.dispatch(route)
        pool = {"session.background": lambda *a, **k: {"info": lambda: {"session_id": "host"}}}
        api, reply = resolve(pool, manager, route, "normal", receipt=first)
        assert api and reply is None and route.metadata["chat_session_id"] == "host"
        if begin:
            first.begin("host")
        # 故障可发生在 bind 返回后、begin 之前或之后。
    with closing(GatewaySessionManager(tmp_path)) as manager:
        ((event, route, recovered),) = manager.recover("demo", "bot1")
        assert event.message_id == "second" and recovered.key == second.key
        assert recovered.expected_sid == "host" and recovered.dispatch(route)
        assert manager.accept(incoming(mid="second"))[0] is None
        assert not list(manager.recover("demo", "bot1"))


def test_first_binding_does_not_adopt_an_explicit_session_switch(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        route, first = manager.accept(incoming(mid="first"))
        manager.accept(incoming(mid="second"))
        assert first.dispatch(route)
        # 手动创建会话是选择变化，不能把早于选择的收件挪到新会话。
        manager.bind(route, "explicit", "project")
        first.begin("explicit")
    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert not list(manager.recover("demo", "bot1"))
        assert not list((tmp_path / "inbox").iterdir())


@pytest.mark.parametrize("replace", [False, True])
@pytest.mark.parametrize("before_start", [False, True])
async def test_stream_rechecks_connection_before_every_direct_send(tmp_path, replace, before_start):
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        route, receipt = sessions.accept(incoming())
        receipt.begin("sid")
        opened = asyncio.Event()

        async def start(chat_id):
            opened.set()
            return "card"

        old = SimpleNamespace(
            account_key="bot1", supports_streaming=lambda _: True,
            start_stream=AsyncMock(side_effect=start), update_stream=AsyncMock(return_value=True),
            finish_stream=AsyncMock(return_value=SendResult(True)), send=AsyncMock(return_value=SendResult(True)),
        )
        new = SimpleNamespace(account_key="bot2", send=AsyncMock(), update_stream=AsyncMock(), finish_stream=AsyncMock())
        manager = PlatformManager.__new__(PlatformManager)
        manager._adapters = {"demo": old}
        service = GatewayService.__new__(GatewayService)
        service._manager = manager
        token = active_source.set((old, "bot1"))
        queue, future = asyncio.Queue(), Future()
        try:
            task = asyncio.create_task(deliver(service, "demo", "room", queue, future, receipt))
            # 先给 deliver 捕获原连接的机会，再切换账号。
            await asyncio.sleep(0)
            if not before_start:
                queue.put_nowait({"type": "run_started"})
                await asyncio.wait_for(opened.wait(), 1)
            if replace:
                manager._adapters["demo"] = new
            else:
                old.account_key = "bot2"
            assert manager.get_adapter("demo") is None
            if before_start:
                queue.put_nowait({"type": "run_started"})
            queue.put_nowait({"type": "stream_chunk", "text": "synthetic private"})
            future.set_result({"type": "run_finished", "ok": True, "response": "synthetic final"})
            queue.put_nowait(None)
            assert await asyncio.wait_for(task, 1) == ""
        finally:
            active_source.reset(token)
        assert old.start_stream.await_count == int(not before_start)
        old.update_stream.assert_not_called()
        old.finish_stream.assert_not_called()
        old.send.assert_not_called()
        new.send.assert_not_called()
        new.update_stream.assert_not_called()
        new.finish_stream.assert_not_called()
        expected = "failed" if before_start else "unknown"
        assert sessions.receipts.pending(route.session_id, "sid")[0]["state"] == expected


@pytest.mark.parametrize("replace", [False, True])
@pytest.mark.parametrize("success", [False, True])
async def test_attachments_recheck_after_each_await(replace, success):
    manager = PlatformManager.__new__(PlatformManager)
    old = SimpleNamespace(account_key="bot1", send=AsyncMock(), send_file=AsyncMock())
    new = SimpleNamespace(account_key="bot2", send=AsyncMock(), send_file=AsyncMock())

    async def first(*args):
        if replace:
            manager._adapters["demo"] = new
        else:
            old.account_key = "bot2"
        return SendResult(success)

    old.send_image = AsyncMock(side_effect=first)
    manager._adapters = {"demo": old}
    service = GatewayService.__new__(GatewayService)
    service._manager = manager
    token = active_source.set((old, "bot1"))
    try:
        assert await service._deliver_attachments("demo", "room", ["a.png", "b.png"], ["s.pdf"]) == int(success)
    finally:
        active_source.reset(token)
    old.send_image.assert_awaited_once()
    old.send_file.assert_not_called()
    old.send.assert_not_called()
    new.send_file.assert_not_called()
    new.send.assert_not_called()


@pytest.mark.parametrize("replace", [False, True])
async def test_question_fallback_never_sends_to_changed_connection(replace):
    manager = PlatformManager.__new__(PlatformManager)
    old = SimpleNamespace(account_key="bot1", send=AsyncMock())
    new = SimpleNamespace(account_key="bot1", send=AsyncMock(), send_question=AsyncMock())

    async def send_question(*args):
        if replace:
            manager._adapters["demo"] = new
        else:
            old.account_key = "bot2"
        return SendResult(False)

    old.send_question = AsyncMock(side_effect=send_question)
    manager._adapters = {"demo": old}
    service = GatewayService.__new__(GatewayService)
    service._manager = manager
    await service._present_question_async("demo", "room", {}, 0, 1, "secret question", "bot1", source=old)
    old.send_question.assert_awaited_once()
    old.send.assert_not_called()
    new.send.assert_not_called()
    new.send_question.assert_not_called()


async def test_cancelled_replay_restores_unclaimed_inbox(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        manager.accept(incoming())
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        manager = PlatformManager.__new__(PlatformManager)
        manager._session_manager = sessions
        adapter = SimpleNamespace(account_key="bot1", is_connected=True)
        manager._adapters = {"demo": adapter}
        manager._closing = False
        entered = asyncio.Event()

        async def process(**data):
            entered.set()
            await asyncio.Event().wait()

        handler = manager._message_handler = MessageHandler(sessions, process, AsyncMock())
        task = asyncio.create_task(manager._recover("demo", adapter))
        await asyncio.wait_for(entered.wait(), 1)
        assert not sessions.receipts.backlog
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(sessions.receipts.backlog) == 1
        replay = handler._process_message = AsyncMock(return_value="")
        await manager._recover("demo", adapter)
        replay.assert_awaited_once()
        assert not sessions.receipts.backlog

async def test_progress_does_not_switch_account_after_initial_notice(tmp_path, monkeypatch):
    from im_services.core import delivery

    monkeypatch.setattr(delivery, "_FIRST_PROGRESS", 0.01)
    monkeypatch.setattr(delivery, "_PROGRESS_INTERVAL", 0.01)
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        route, receipt = sessions.accept(incoming())
        receipt.begin("sid")
        first_notice = asyncio.Event()
        adapter = SimpleNamespace(account_key="bot1", supports_streaming=lambda _: False)

        async def send(*args):
            adapter.account_key = "bot2"
            first_notice.set()
            return SendResult(True)

        adapter.send = AsyncMock(side_effect=send)
        manager = PlatformManager.__new__(PlatformManager)
        manager._adapters = {"demo": adapter}
        service = GatewayService.__new__(GatewayService)
        service._manager = manager
        queue, future = asyncio.Queue(), Future()
        token = active_source.set((adapter, "bot1"))
        try:
            queue.put_nowait({"type": "run_started"})
            task = asyncio.create_task(deliver(service, "demo", "room", queue, future, receipt))
            await asyncio.wait_for(first_notice.wait(), 1)
            await asyncio.sleep(0.05)
            future.set_result({"type": "run_finished", "ok": True, "response": "synthetic final"})
            queue.put_nowait(None)
            assert await asyncio.wait_for(task, 1) == ""
        finally:
            active_source.reset(token)
        adapter.send.assert_awaited_once()
        assert sessions.receipts.pending(route.session_id, "sid")[0]["state"] == "failed"


@pytest.mark.parametrize("claim", [False, True])
async def test_live_cancellation_recovers_only_unclaimed_receipts(tmp_path, claim):
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        entered = asyncio.Event()
        adapter = SimpleNamespace(account_key="bot1")

        async def process(**data):
            if claim:
                route = sessions.get_session(data["session_id"])
                assert data["receipt"].dispatch(route)
            entered.set()
            await asyncio.Event().wait()

        handler = MessageHandler(sessions, process, AsyncMock())
        task = asyncio.create_task(handler.handle(incoming(), source=adapter))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        recovered = list(sessions.recover("demo", "bot1"))
        assert len(recovered) == int(not claim)
        if not claim:
            event, route, receipt = recovered[0]
            assert event.message_id == "id" and receipt.dispatch(route)
        assert sessions.accept(incoming())[0] is None

async def test_cancel_before_main_dispatch_cannot_claim_queued_message(tmp_path, monkeypatch):
    # 真正的 _process_message 将主线程回调延迟到平台任务取消之后。
    callbacks = []
    monkeypatch.setattr("im_services.gateway.post_to_main", callbacks.append)
    with closing(GatewaySessionManager(tmp_path)) as sessions:
        manager = PlatformManager.__new__(PlatformManager)
        manager._session_manager = sessions
        adapter = SimpleNamespace(account_key="bot1")
        manager._adapters = {"demo": adapter}
        service = GatewayService.__new__(GatewayService)
        service._manager = manager
        unfinished = Mock(side_effect=AssertionError("cancelled callback must not create session"))
        service._capabilities = {"session.background": unfinished}
        handler = MessageHandler(sessions, service._process_message, AsyncMock())
        task = asyncio.create_task(handler.handle(incoming(), source=adapter))
        for _ in range(100):
            if callbacks:
                break
            await asyncio.sleep(0.001)
        assert len(callbacks) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        callbacks.pop()()
        unfinished.assert_not_called()
        ((event, route, receipt),) = sessions.recover("demo", "bot1")
        assert event.message_id == "id" and receipt.dispatch(route)
