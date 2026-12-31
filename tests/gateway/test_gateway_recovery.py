"""模拟网关确认后进程退出、换绑及平台回执不确定。"""

import asyncio
from concurrent.futures import Future
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from drifox_zero.sdk import MessageEvent, SendResult
from im_services.core.commands import _delivery_status
from im_services.core.delivery import deliver
from im_services.core.group_history import GroupHistoryStore
from im_services.core.manager import PlatformManager
from im_services.core.message_handler import MessageHandler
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
        manager.bind(route, "host", "project")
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
