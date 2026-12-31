"""使用本地适配器检查重建和停用时旧轮询、重复握手的收尾顺序。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from drifox_zero.sdk import GatewayPlatformDef, SendResult
from im_services import gateway as service_module
from im_services.core import manager

_PID = "im-lifecycle-test"


def _adapter():
    return SimpleNamespace(
        is_connected=False,
        _last_error=None,
        last_error=None,
        start=AsyncMock(return_value=True),
        stop=AsyncMock(),
    )


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    platform = GatewayPlatformDef(
        _PID, _PID, Mock(return_value=_adapter()), validate=lambda: (True, ""), is_enabled=lambda: True
    )
    monkeypatch.setattr(manager, "catalog", SimpleNamespace(list_platforms=lambda: [platform], get=lambda _: platform))
    monkeypatch.setattr("im_services.core.session_manager.get_gateway_data_dir", lambda: tmp_path)
    instance = manager.PlatformManager()
    try:
        yield instance, platform
    finally:
        instance.shutdown()


@pytest.fixture
def service(gateway, monkeypatch):
    monkeypatch.setattr(service_module.GatewayService, "_instance", None)
    instance = service_module.GatewayService()
    instance._manager = gateway[0]
    instance._initialized = True
    return instance


def test_repaired_config_waits_for_previous_poll_to_finish(gateway):
    instance, platform = gateway
    old = instance.get_adapter(_PID)
    old._last_error = "poll failed"
    replacement = _adapter()
    order = []

    async def exercise():
        entered, release, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def disconnect():
            entered.set()
            await release.wait()
            order.append("stopped")
            stopped.set()

        async def connect():
            order.append("started")
            return True

        old.stop.side_effect = disconnect
        replacement.start.side_effect = connect
        platform.adapter_factory.return_value = replacement
        attempt = asyncio.create_task(instance._start_platform_async(_PID))
        await asyncio.wait_for(entered.wait(), 2)
        release.set()
        assert await asyncio.wait_for(attempt, 2)
        await asyncio.wait_for(stopped.wait(), 2)

    instance._run_coro(exercise())
    assert order == ["stopped", "started"]
    assert instance.get_adapter(_PID) is replacement
    old.stop.assert_awaited_once()


def test_disabling_mid_handshake_returns_false_to_all_waiters(gateway):
    instance, _ = gateway
    adapter = instance.get_adapter(_PID)

    async def exercise():
        entered = asyncio.Event()

        async def connect():
            entered.set()
            await asyncio.Event().wait()

        adapter.start.side_effect = connect
        first = asyncio.create_task(instance._start_platform_async(_PID))
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(instance._start_platform_async(_PID))
        await asyncio.sleep(0)
        await instance._stop_platform_async(_PID)
        return await asyncio.gather(first, second, return_exceptions=True)

    assert instance._run_coro(exercise()) == [False, False]
    adapter.start.assert_awaited_once()
    adapter.stop.assert_awaited_once()
    assert not instance._connecting


def test_status_only_queries_current_definition_once(gateway):
    instance, platform = gateway
    manager.catalog.get = Mock(return_value=platform)
    assert instance.get_status()["platforms"][_PID]["config_valid"]
    manager.catalog.get.assert_not_called()


def test_other_plugin_changes_do_not_validate_platforms(gateway, service, monkeypatch):
    instance, _ = gateway
    instance._running = True
    monkeypatch.setattr(service_module, "catalog", manager.catalog)
    status = Mock(wraps=instance.get_status)
    monkeypatch.setattr(instance, "get_status", status)
    service.on_config_changed({"plugin_name": "other", "key": "theme"})
    status.assert_not_called()


def test_platform_loop_cannot_synchronously_wait_on_itself(gateway):
    instance, _ = gateway

    async def exercise():
        return instance.start_platform(_PID)

    # 自等待会锁住全部平台直至同步接口超时；从另一个线程只给这个操作两秒。
    assert asyncio.run_coroutine_threadsafe(exercise(), instance._loop).result(timeout=2) is False


def test_scheduling_after_shutdown_disposes_the_coroutine(gateway):
    instance, _ = gateway
    instance.shutdown()
    pending = asyncio.sleep(0)
    try:
        assert instance._run_coro(pending) is False
        assert pending.cr_frame is None
    finally:
        pending.close()


def test_public_send_reports_shutdown_or_same_thread_without_blocking(gateway, service):
    instance, _ = gateway
    send = instance.get_adapter(_PID).send = AsyncMock(return_value=SendResult(True))
    assert service.send_to_platform(_PID, "room", "test").success

    async def from_loop():
        return service.send_to_platform(_PID, "room", "self")

    assert not instance._run_coro(from_loop()).success
    instance.shutdown()
    assert not service.send_to_platform(_PID, "room", "closed").success
    send.assert_awaited_once_with("room", "test")


@pytest.mark.parametrize("final_stop", [False, True])
def test_rapid_switches_end_in_last_requested_state(gateway, service, monkeypatch, final_stop):
    instance, _ = gateway
    adapter = instance.get_adapter(_PID)
    instance._running = adapter.is_connected = True
    scheduled = []
    schedule = instance._schedule_coro

    def track(coro):
        done = asyncio.Event()
        scheduled.append(done)

        async def tracked():
            try:
                return await coro
            finally:
                done.set()

        return schedule(tracked())

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()

        async def disconnect():
            entered.set()
            await release.wait()
            adapter.is_connected = False

        async def connect():
            adapter.is_connected = True
            return True

        adapter.stop.side_effect = disconnect
        adapter.start.side_effect = connect
        service.stop()
        assert service.start()
        await asyncio.wait_for(entered.wait(), 2)
        if final_stop:
            service.stop()
        release.set()
        await asyncio.wait_for(asyncio.gather(*(done.wait() for done in scheduled)), 2)

    with monkeypatch.context() as patch:
        patch.setattr(instance, "_schedule_coro", track)
        asyncio.run_coroutine_threadsafe(exercise(), instance._loop).result(timeout=5)
    assert instance._running == adapter.is_connected == (not final_stop)
    assert adapter.start.await_count == int(not final_stop)


def test_startup_catalog_failure_releases_worker_and_storage(tmp_path, monkeypatch):
    instances = []

    def fail(instance):
        instances.append(instance)
        raise ValueError("unavailable catalog")

    monkeypatch.setattr(manager.PlatformManager, "_load_adapters", fail)
    monkeypatch.setattr("im_services.core.session_manager.get_gateway_data_dir", lambda: tmp_path)
    with pytest.raises(ValueError, match="unavailable catalog"):
        manager.PlatformManager()
    (failed,) = instances
    try:
        assert not failed._loop_thread.is_alive()
        assert not failed.session_manager._close.alive
    finally:
        failed.shutdown()


def test_broken_adapter_dependencies_do_not_abort_start_of_other_platforms(gateway):
    instance, platform = gateway
    broken = GatewayPlatformDef(
        "im-broken",
        "im-broken",
        _adapter,
        check_requirements=Mock(side_effect=ImportError("optional SDK")),
        is_enabled=lambda: True,
    )
    manager.catalog.list_platforms = lambda: [broken, platform]
    manager.catalog.get = lambda pid: broken if pid == "im-broken" else platform
    assert instance.start_all() == {"im-broken": False, _PID: True}
    instance.get_adapter(_PID).start.assert_awaited_once()


def test_global_stop_covers_individually_started_adapter(gateway):
    instance, _ = gateway
    adapter = instance.get_adapter(_PID)
    assert instance.start_platform(_PID)
    adapter.is_connected = True
    instance._run_coro(instance._stop_all_async())
    adapter.stop.assert_awaited_once()


def test_slow_platform_does_not_delay_other_disconnects(gateway):
    instance, _ = gateway
    instance._running = True
    second = instance._adapters["im-second"] = _adapter()

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow():
            entered.set()
            await release.wait()

        instance.get_adapter(_PID).stop.side_effect = slow
        stopping = asyncio.create_task(instance._stop_all_async())
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.sleep(0)
        stopped = second.stop.await_count
        release.set()
        await asyncio.wait_for(stopping, 2)
        return stopped

    assert instance._run_coro(exercise()) == 1
