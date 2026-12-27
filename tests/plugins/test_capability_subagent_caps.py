# -*- coding: utf-8 -*-
"""P2 新增能力在能力池中的可见性与形状

插件声明 storage.db / model.config_for / config.write 后，ui 与 tool 两个
surface 都必须取到实现（catalog 登记 + 两套 provider 注册的联调守卫）。
"""

import pytest

from plugins.session_storage.capabilities.db_guard import PluginDBProxy

_NEW_CAPS = frozenset({"storage.db", "model.config_for", "config.write"})


@pytest.fixture(scope="module")
def registry():
    from plugins.conversation_engine.capabilities import tool_core as models_tool, ui_core as models_ui
    from plugins.foundation.capabilities import ui_core as config
    from plugins.session_storage.capabilities import tool_core as db_tool, ui_core as db_ui
    from plugins.tool_runtime.capabilities import tool_core, ui_core
    from drifox_zero.capabilities.registry import CapabilityRegistry

    reg = CapabilityRegistry()
    for provider in (models_tool, models_ui, config, db_tool, db_ui, tool_core, ui_core):
        provider.register(reg)
    yield reg
    reg.clear()


def test_ui_surface_exposes_new_capabilities(registry):
    pool = registry.build_pool(surface="ui", host=object(), plugin="demo", declared=_NEW_CAPS)

    assert isinstance(pool["storage.db"], PluginDBProxy)
    assert pool["storage.db"].table_prefix == "plugin_demo_"
    assert callable(pool["config.write"])
    assert callable(pool["model.config_for"])


def test_tool_surface_exposes_new_capabilities(registry, monkeypatch):
    pool = registry.build_pool(surface="tool", host=object(), plugin="demo", declared=_NEW_CAPS)

    assert isinstance(pool["storage.db"], PluginDBProxy)
    assert pool["storage.db"].table_prefix == "plugin_demo_"
    # tool 侧的模型解析依赖活跃窗口；无窗口时返回恒 None 的实现
    monkeypatch.setattr(
        "plugins.extension_host.capabilities.resolve.active_main_widget", lambda: None
    )
    assert pool["model.config_for"]("gpt-4o") is None


def test_undeclared_capability_denied(registry):
    from drifox_zero.capabilities.pool import CapabilityDenied

    pool = registry.build_pool(surface="ui", host=object(), plugin="demo", declared=frozenset())

    with pytest.raises(CapabilityDenied):
        _ = pool["storage.db"]


def test_ui_subagent_run_returns_window_manager(registry, monkeypatch):
    """子代理插件按宿主注册管理器，不能取到另一宿主的服务。"""
    from types import SimpleNamespace

    from plugins.qt_frontend import window_services

    services = window_services.WindowServiceRegistry()
    monkeypatch.setattr(window_services, "get_window_services", lambda: services)
    manager = object()
    services.register("subagent", manager, scope="host")
    services.register("subagent", object(), scope="other")
    host = SimpleNamespace(_window_id="host")
    pool = registry.build_pool(surface="ui", host=host, plugin="demo", declared={"subagent.run"})
    assert pool["subagent.run"] is manager


def test_ui_subagent_run_none_before_ready(registry):
    """manager 是延迟创建的，未就绪时返回 None 而不是抛错。"""

    class _Host:
        backend = type("B", (), {"sub_agent_manager": None})()

    pool = registry.build_pool(
        surface="ui", host=_Host(), plugin="demo", declared=frozenset({"subagent.run"})
    )

    assert pool["subagent.run"] is None

