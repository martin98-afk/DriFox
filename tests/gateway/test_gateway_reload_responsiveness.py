"""用真实平台循环验证慢断开、连续重载与被撤销的握手。"""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from drifox_zero.sdk import GatewayPlatformDef
from im_services.core import manager
from im_services.core.platforms import Platforms
from im_services.gateway import GatewayService


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    catalog = Platforms()
    monkeypatch.setattr(manager, "catalog", catalog)
    monkeypatch.setattr(manager, "_manager_instance", None)
    monkeypatch.setattr(GatewayService, "_instance", None)
    monkeypatch.setattr("im_services.core.session_manager.get_gateway_data_dir", lambda: tmp_path)
    instances = []

    def create():
        service = GatewayService()
        service._manager = manager.create_platform_manager(None, None)
        instances.append(service._manager)
        return service

    yield catalog, create
    for instance in instances:
        instance.shutdown()


def adapter():
    return SimpleNamespace(is_connected=False, last_error=None, start=AsyncMock(return_value=True), stop=AsyncMock())


def register(catalog, service, instance, pid="reload-test"):
    definition = GatewayPlatformDef(pid, pid, lambda: instance, is_enabled=lambda: True)
    return catalog.register(pid, definition, service)


def test_reload_detaches_immediately_and_serializes_only_same_platform(gateway, qtbot):
    catalog, create = gateway
    stopping = threading.Event()
    release = threading.Event()
    stopped = threading.Event()

    async def slow_stop():
        stopping.set()
        async with asyncio.timeout(3):
            while not release.is_set():
                await asyncio.sleep(0.01)
        stopped.set()

    service = create()
    old = service.get_manager()
    first = adapter()
    first.stop.side_effect = slow_stop
    remove = register(catalog, service, first)
    assert old.start_all()["reload-test"]
    loop = old._loop
    try:
        remove()
        service.shutdown()
        assert old.get_adapter("reload-test") is None
        qtbot.waitUntil(stopping.is_set, timeout=1000)
        assert not stopped.is_set() and loop.is_running()

        # 中间一代在前一代退出前又被撤销，不能取消第一代的清理。
        middle = create()
        second = adapter()
        remove_middle = register(catalog, middle, second)
        middle_manager = middle.get_manager()
        middle_manager.start_all_async()
        qtbot.waitUntil(lambda: "reload-test" in middle_manager._connecting)
        remove_middle()
        middle.shutdown()

        latest = create()
        third, other = adapter(), adapter()
        register(catalog, latest, third)
        register(catalog, latest, other, "reload-other")
        current = latest.get_manager()
        current.start_all_async()
        qtbot.waitUntil(lambda: other.start.await_count == 1)
        assert not stopped.is_set()
        third.start.assert_not_awaited()
        release.set()
        qtbot.waitUntil(lambda: third.start.await_count == 1 and loop.is_closed())
        assert stopped.is_set()
        first.stop.assert_awaited_once()
        second.start.assert_not_awaited()
        second.stop.assert_awaited_once()
        qtbot.waitUntil(lambda: not old._loop_thread.is_alive() and not middle_manager._loop_thread.is_alive())
    finally:
        release.set()


def test_reload_cancels_only_retired_probe(gateway, qtbot):
    catalog, create = gateway
    service = create()
    current = service.get_manager()
    entered = threading.Event()
    cancelled = threading.Event()

    async def probe():
        entered.set()
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.set()

    first = adapter()
    first.start.side_effect = probe
    remove = register(catalog, service, first)
    current.start_all_async()
    qtbot.waitUntil(entered.is_set)
    remove()
    replacement = adapter()
    register(catalog, service, replacement)
    qtbot.waitUntil(lambda: replacement.start.await_count == 1, timeout=1500)
    assert cancelled.is_set()
    first.stop.assert_awaited_once()
    replacement.stop.assert_not_awaited()


@pytest.mark.parametrize("all_platforms", [True, False])
def test_disable_during_reload_prevents_late_start(gateway, qtbot, all_platforms):
    from concurrent.futures import Future

    catalog, create = gateway
    service = create()
    current = service.get_manager()
    replacement = adapter()
    retiring = Future()
    manager.BasePlatformAdapter.track_disconnect("reload-test", retiring)
    try:
        register(catalog, service, replacement)
        current.start_all_async()
        qtbot.waitUntil(lambda: "reload-test" in current._connecting)
        if all_platforms:
            current.stop_all()
        else:
            current.stop_platform("reload-test")
        qtbot.waitUntil(lambda: replacement.stop.await_count == 1)
    finally:
        retiring.set_result(None)
    qtbot.waitUntil(lambda: not current._connecting)
    replacement.start.assert_not_awaited()
