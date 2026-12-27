"""主线程落地时核对调用者的旧授权，超时不能留下迟到的启停操作。"""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.foundation import dependencies
from plugins.foundation.capabilities import plugin_host, ui_core


@pytest.fixture
def control(monkeypatch):
    reg = CapabilityRegistry()
    reg.register("plugin.control", ui_core._plugin_control, surface="ui")
    reg.register("plugin.enable", plugin_host.enable_disable, surface="ui")
    permissions = {"plugin.control", "plugin.enable"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    pool = reg.build_pool(plugin="caller", host=None, surface="ui")
    target = Mock()
    monkeypatch.setattr(dependencies, "host_service", lambda: target)
    monkeypatch.setattr(dependencies, "frontend_plugins", target)
    monkeypatch.setattr(dependencies, "extensions_manager", lambda: target)
    yield reg, pool, permissions, target
    reg.clear()


@pytest.mark.parametrize("event", ["unload", "revoke", "replace"])
def test_queued_reload_requires_original_grant(control, monkeypatch, event):
    reg, pool, permissions, target = control
    queue = []
    bridge = Mock()
    bridge.run_on_main_thread.side_effect = lambda fn, **kw: queue.append(fn) or True
    monkeypatch.setattr(dependencies, "extensions_host", bridge)
    assert pool["plugin.control"]()["reload"]("other", wait=False)
    if event == "unload":
        reg.release_plugin("caller")
    elif event == "revoke":
        permissions.clear()
        reg.invalidate_declared("caller")
        permissions.add("plugin.control")
        reg.invalidate_declared("caller")
    else:
        reg.register("plugin.control", lambda _: None, surface="ui")
    with pytest.raises(CapabilityDenied):
        queue.pop()()
    assert not target.mock_calls


@pytest.mark.parametrize("action", ["reload", "unload_ui", "enable"])
def test_timeout_cancels_pending_mutation(control, monkeypatch, action):
    _, pool, _, target = control
    queue = []
    bridge = Mock()
    bridge.run_on_main_thread.side_effect = lambda fn, **kw: queue.append(fn) or False
    monkeypatch.setattr(dependencies, "extensions_host", bridge)
    if action == "enable":
        assert not pool["plugin.enable"]("other")["ok"]
    else:
        assert not pool["plugin.control"]()[action]("other")
    queue.pop()()
    assert not target.mock_calls


@pytest.mark.parametrize("action", ["unload_ui", "enable"])
def test_sync_control_rechecks_after_waiting_for_dispatch(control, monkeypatch, action):
    reg, pool, _, target = control

    def dispatch(fn, *, wait, timeout):
        assert wait
        reg.release_plugin("caller")
        fn()
        return True

    bridge = Mock()
    bridge.run_on_main_thread.side_effect = dispatch
    monkeypatch.setattr(dependencies, "extensions_host", bridge)
    with pytest.raises(CapabilityDenied):
        if action == "enable":
            pool["plugin.enable"]("other")
        else:
            pool["plugin.control"]()[action]("other")
    assert not target.mock_calls


def test_qt_drops_retired_request_and_runs_successor(control, qtbot):
    from plugins.qt_frontend.dispatch import install_dispatcher

    install_dispatcher()
    reg, pool, _, target = control
    with ThreadPoolExecutor(1) as worker:
        old = pool["plugin.control"]()["reload"]
        assert worker.submit(old, "obsolete", wait=False).result(timeout=3)
        reg.release_plugin("caller")
        fresh = reg.build_pool(plugin="caller", host=None, surface="ui")
        new = fresh["plugin.control"]()["reload"]
        assert worker.submit(new, "live", wait=False).result(timeout=3)
    qtbot.waitUntil(lambda: target.reload_plugin_targeted.called, timeout=3000)
    target.reload_plugin_targeted.assert_called_once_with("live", action=None)
