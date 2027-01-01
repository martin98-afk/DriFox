"""锁屏远程引擎。单测不锁定真实桌面，也不改动宿主的电源策略。"""

import importlib
import os
from unittest.mock import Mock

import pytest


@pytest.fixture
def manager():
    mod = _import_manager()
    mgr = mod.get_lock_screen_remote_manager()
    mgr._win = Mock(available=False)
    mgr._power = Mock()
    mgr._power.active.return_value = True
    mgr._power.acquire.return_value = True
    yield mgr
    mgr.disable()


def _import_manager():
    """导入引擎模块（隔离单例，避免测试间相互污染）。"""
    import plugins.integrations.system.lock_screen_remote as mod

    # 重置模块级单例，保证每个测试独立
    mod._manager_instance = None
    importlib.reload(mod)
    return mod


def test_singleton_is_unique():
    mod = _import_manager()
    a = mod.get_lock_screen_remote_manager()
    b = mod.get_lock_screen_remote_manager()
    assert a is b
    assert isinstance(a, mod.LockScreenRemoteManager)


def test_enable_disable_toggles_state(manager):
    mgr = manager

    assert mgr.is_enabled() is False
    status_off = mgr.status()
    assert status_off["enabled"] is False

    s_on = mgr.enable(lock_now=False, keep_display_on=True)
    assert s_on["enabled"] is True
    assert mgr.is_enabled() is True
    assert s_on["keep_display_on"] is True

    assert s_on["power_request_active"]
    mgr._power.lock_workstation.assert_not_called()
    mgr.enable()
    mgr._power.acquire.assert_called_once_with(True)
    # 更改显示器策略时重新申请
    s_on2 = mgr.enable(lock_now=False, keep_display_on=False)
    assert s_on2["enabled"] is True
    assert s_on2["keep_display_on"] is False

    s_off = mgr.disable()
    assert s_off["enabled"] is False
    assert mgr.is_enabled() is False

    # disable 二次调用安全
    s_off2 = mgr.disable()
    assert s_off2["enabled"] is False
    assert mgr._power.release.call_count == 2


def test_toggle(manager):
    mgr = manager
    assert mgr.is_enabled() is False
    mgr.toggle()
    assert mgr.is_enabled() is True
    mgr.toggle()
    assert mgr.is_enabled() is False


def test_status_keys_present():
    mod = _import_manager()
    mgr = mod.get_lock_screen_remote_manager()
    keys = set(mgr.status().keys())
    assert {
        "enabled",
        "platform_windows",
        "lock_now",
        "keep_display_on",
        "power_request_active",
    } <= keys


def test_reassert_timer_stopped_after_disable(manager):
    mgr = manager
    mgr._win = Mock(available=True)
    mgr.enable(lock_now=False)
    assert mgr._reassert_timer is not None
    mgr.disable()
    assert mgr._reassert_timer is None


def test_rejected_lost_and_retried_power_request(manager):
    manager._power.acquire.side_effect = [FileNotFoundError(), False, True, True]
    assert not manager.enable(lock_now=True)["enabled"]
    assert not manager.enable()["enabled"]
    manager._power.lock_workstation.assert_not_called()
    assert manager.enable()["enabled"]
    manager._power.active.return_value = False
    assert not manager.status()["power_request_active"]
    manager._power.active.return_value = True
    manager._power.lock_workstation.return_value = False
    status = manager.enable(lock_now=True)
    assert status["enabled"] and status["lock_requested"] is False


@pytest.mark.skipif(os.name != "posix", reason="需要 POSIX 管道")
def test_linux_inhibitor_handshake_and_release(monkeypatch):
    mod = _import_manager()
    power = mod._LinuxPower()
    popen = mod.subprocess.Popen
    commands = []

    def launch(args, **kwargs):
        commands.append(args)
        return popen(args[-3:], **kwargs)

    monkeypatch.setattr(mod.subprocess, "Popen", launch)
    for display in (True, False):
        try:
            assert power.acquire(display)
            assert ("--what=sleep:idle" if display else "--what=sleep") in commands[-1]
            assert power.active()
            proc = power._process
        finally:
            power.release()
        assert proc.poll() == 0
        assert not power.active()
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **kw: popen(["/bin/sh", "-c", "exit 1"], **kw))
    assert not power.acquire(True)
    assert not power.active()


async def test_remote_api_reports_request_failures(manager):
    pytest.importorskip("fastapi")
    from plugins.integrations.local_service.api_server import LLMAPIService

    routes = LLMAPIService().app.routes
    enable = next(route.endpoint for route in routes if route.path == "/system/lock-remote/enable")
    manager._power.acquire.side_effect = [False, True]
    assert not (await enable())["success"]
    manager._power.lock_workstation.return_value = False
    result = await enable({"lock_now": True})
    assert not result["success"]
    assert result["status"]["enabled"] and result["status"]["lock_requested"] is False
    assert (await enable())["success"]
