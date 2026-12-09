# -*- coding: utf-8 -*-
"""能力池 plugin.enable：启用/禁用编排（写配置 → 全组件补载 → 刷新侧栏）。"""
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def env():
    """PluginManager / 主线程投递 / 补载 / 侧栏刷新 四件套替身"""
    pm = MagicMock()
    state = {"enabled": False, "exists": True}

    pm.get_plugin.side_effect = lambda name: MagicMock() if state["exists"] else None
    pm.is_enabled.side_effect = lambda name: state["enabled"]
    pm.enable_plugin.side_effect = lambda name, **kw: state.update(enabled=True)
    pm.disable_plugin.side_effect = lambda name, **kw: state.update(enabled=False)

    def _run_on_main_thread(fn, wait=False, timeout=5.0):
        fn()
        return True

    reload_components = MagicMock(return_value=MagicMock())
    registry = MagicMock()

    with (
        patch("app.plugins.managers.plugin_manager.PluginManager.get_instance", return_value=pm),
        patch("app.core.services.plugin_host_service.run_on_main_thread", side_effect=_run_on_main_thread),
        patch(
            "app.plugins.capabilities.providers.plugin_host.reload_components",
            reload_components,
        ),
        patch(
            "app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance",
            return_value=registry,
        ),
    ):
        yield {"pm": pm, "state": state, "reload_components": reload_components, "registry": registry}


def _api(caller=""):
    from app.plugins.capabilities.providers.plugin_host import enable_disable

    ctx = MagicMock(plugin=caller, surface="ui", registry=None)
    return enable_disable(host=MagicMock(_window_id="w1"), ctx=ctx)


class TestPluginEnable:
    def test_enable_writes_config_then_reloads_components(self, env):
        env["state"]["enabled"] = False
        result = _api()("demo", True)
        assert result == {"ok": True, "name": "demo", "enabled": True, "reason": ""}
        env["pm"].enable_plugin.assert_called_once_with("demo", load_components=False)
        env["reload_components"].assert_called_once()
        name, enabled = env["reload_components"].return_value.call_args[0]
        assert (name, enabled) == ("demo", True)
        env["registry"].refresh_sidebar_launcher.assert_called_once()

    def test_disable_writes_config_then_cleans_components(self, env):
        env["state"]["enabled"] = True
        result = _api()("demo", False)
        assert result["ok"] is True and result["reason"] == ""
        env["pm"].disable_plugin.assert_called_once_with("demo", load_components=False)
        assert env["reload_components"].return_value.call_args[0][1] is False

    def test_no_change_is_idempotent(self, env):
        env["state"]["enabled"] = True
        result = _api()("demo", True)
        assert result["reason"] == "no_change" and result["ok"] is True
        env["pm"].enable_plugin.assert_not_called()
        env["reload_components"].assert_not_called()

    def test_self_disable_rejected(self, env):
        env["state"]["enabled"] = True
        result = _api(caller="demo")("demo", False)
        assert result == {"ok": False, "name": "demo", "enabled": False, "reason": "self"}
        env["pm"].disable_plugin.assert_not_called()

    def test_missing_plugin(self, env):
        env["state"]["exists"] = False
        result = _api()("ghost", True)
        assert result["reason"] == "missing" and result["ok"] is False

    def test_protected_plugin_detected_by_state_unchanged(self, env):
        """_NON_DISABLEABLE 只记 warning 不抛异常 → 靠状态比对识别"""
        env["state"]["enabled"] = True

        def _refuse(name, **kw):
            return None  # 模拟拒绝：状态不变

        env["pm"].disable_plugin.side_effect = _refuse
        result = _api()("plugin-marketplace", False)
        assert result == {"ok": False, "name": "plugin-marketplace", "enabled": True, "reason": "protected"}
        env["reload_components"].assert_not_called()

    def test_empty_name(self, env):
        result = _api()("  ", True)
        assert result["reason"] == "missing"

    def test_main_thread_bridge_unavailable(self, env):
        with patch("app.core.services.plugin_host_service.run_on_main_thread", return_value=False):
            result = _api()("demo", True)
        assert result["reason"] == "unavailable" and result["ok"] is False

    def test_orchestration_error_reported_not_swallowed(self, env):
        """编排抛异常 → reason=error + detail，而不是误报 timeout"""
        env["state"]["enabled"] = False

        def _boom(name, **kw):
            raise RuntimeError("boom")

        env["pm"].enable_plugin.side_effect = _boom
        result = _api()("demo", True)
        assert result["ok"] is False and result["reason"] == "error"
        assert "boom" in result["detail"]

    def test_main_thread_timeout(self, env):
        with patch("app.core.services.plugin_host_service.run_on_main_thread", return_value=True):
            result = _api()("demo", True)
        assert result["reason"] == "timeout" and result["ok"] is False
