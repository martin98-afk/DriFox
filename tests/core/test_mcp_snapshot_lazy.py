"""普通会话创建工具快照时，只读已有连接，不启动 SDK 和事件循环。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.tool_runtime.toolkit import BuiltinTools, ToolRegistry, _session_schemas
from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager


@pytest.fixture
def owner(monkeypatch):
    reg = Mock()
    reg.apply_schema_filters.side_effect = lambda schemas, _: schemas
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: reg)
    cfg = SimpleNamespace(mcp_enabled=SimpleNamespace(value=True))
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: cfg)
    pm = Mock()
    pm.get_mcp_servers.return_value = [{"name": "clock", "enabled": False, "onDemand": True}]
    monkeypatch.setattr("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", lambda: pm)
    instance = BuiltinTools.__new__(BuiltinTools)
    instance._mcp_manager = None
    return instance, cfg


def test_catalog_does_not_initialize_idle_mcp(owner, monkeypatch):
    bt, _ = owner
    create = Mock(return_value=Mock())
    create.return_value.get_tool_schemas.return_value = []
    monkeypatch.setattr(MCPClientManager, "_instance", None)
    monkeypatch.setattr(MCPClientManager, "get_instance", create)
    assert _session_schemas([], bt, "before") == []
    create.assert_not_called()
    # 实际启动工具仍能取到管理器，且只 acquire 一次。
    assert bt.mcp_manager is create.return_value
    _session_schemas([], bt, "after")
    create.assert_called_once()
    create.return_value.acquire.assert_called_once()


def test_catalog_rechecks_shared_connections_and_settings(owner, monkeypatch):
    bt, cfg = owner
    manager = Mock()
    schema = {"type": "function", "function": {"name": "mcp__clock__time"}}
    manager.get_tool_schemas.side_effect = [[schema], []]
    monkeypatch.setattr(MCPClientManager, "_instance", None)
    monkeypatch.setattr(MCPClientManager, "get_instance", lambda: MCPClientManager._instance)
    assert _session_schemas([], bt, "before") == []
    monkeypatch.setattr(MCPClientManager, "_instance", manager)
    cfg.mcp_enabled.value = False
    assert _session_schemas([], bt, "off") == []
    cfg.mcp_enabled.value = True
    assert _session_schemas([], bt, "connected") == [schema]
    assert _session_schemas([], bt, "disconnected") == []
    manager.acquire.assert_called_once()


def test_first_async_operation_starts_one_loop_and_shutdown_is_final(monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from plugins.tool_runtime.runtime import mcp_sdk_bootstrap

    warmup = Mock()
    monkeypatch.setattr(mcp_sdk_bootstrap, "ensure_warmup", warmup)
    monkeypatch.setattr(MCPClientManager, "_instance", None)
    manager = MCPClientManager.get_instance()
    assert manager.get_tool_schemas() == [] and manager._thread is None
    warmup.assert_not_called()

    async def current():
        return asyncio.get_running_loop()

    try:
        with ThreadPoolExecutor(6) as pool:
            loops = list(pool.map(lambda _: manager._run_async(current(), timeout=3), range(12)))
        assert all(loop is manager._loop for loop in loops)
        warmup.assert_called_once()
    finally:
        manager.shutdown()
        thread = manager._thread
        if thread:
            thread.join(3)
            assert not thread.is_alive()
        if manager._loop:
            manager._loop.close()
    with pytest.raises(RuntimeError, match="已关闭"):
        manager._run_async(current(), timeout=1)
    warmup.assert_called_once()
