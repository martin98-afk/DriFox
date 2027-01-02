# -*- coding: utf-8 -*-
"""回归测试：插件热重载安装后 MCP 服务器必须自动补连

根因：MCP 热重载路径（ChatBackend._on_hot_reload_requested → main_widget
_on_plugin_hot_reload）只刷新服务器列表 + 断开孤儿连接（disconnect_missing），
从不主动连接新增的已启用服务器；唯一连接入口 _init_mcp_connections 只在
应用启动时调用一次。表现为插件热重载安装（带 .mcp.json）后配置显示开启
但 MCP 实际未启动。

修复：热重载刷新列表后调用 _McpListBridge.refresh_connections()（原 MCPListSettingCard 迁入能力管理逻辑桥）
补连所有「已启用但未连接」的服务器。本测试锁定该方法的补连语义：
- 全局开关关闭 → 不连接
- 已启用且未连接 → 触发 connect_server_background
- 已连接 → 跳过（幂等）
- 服务器自身禁用 → 跳过
"""

from tests.mcp_settings_harness import bind_connections
from pathlib import Path
from types import SimpleNamespace

from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _McpListBridge


class _FakeCfg:
    def __init__(self, enabled: bool):
        self.mcp_enabled = SimpleNamespace(value=enabled)


class _FakeMgr:
    """记录 connect_server_background 调用的 MCP 管理器替身"""

    def __init__(self, status_list):
        self._status_list = status_list
        self._connect_calls = []

    def get_status(self):
        return list(self._status_list)

    def connect_server_background(self, name, config, on_done=None):
        self._connect_calls.append((name, config))


def _make_card(enabled=True, servers=None, status_list=None):
    """构造不初始化 Qt 的 _McpListBridge，仅替换 refresh_connections 依赖"""
    card = _McpListBridge.__new__(_McpListBridge)
    card.cfg = _FakeCfg(enabled)
    card._get_servers = lambda: list(servers or [])
    mgr = _FakeMgr(status_list or [])
    bind_connections(card, mgr)
    return card, mgr


def _server(name, enabled=True):
    return {"name": name, "type": "stdio", "command": "echo", "args": [], "enabled": enabled}


def _status(name, connected):
    return {"name": name, "connected": connected}


class TestRefreshConnections:
    def test_global_off_skips_all(self):
        """全局开关关闭时，即使服务器已启用也不触发连接"""
        card, mgr = _make_card(enabled=False, servers=[_server("srv")])
        card.refresh_connections()
        assert mgr._connect_calls == []

    def test_connects_enabled_unconnected(self):
        """已启用但未连接的服务器 → 触发 connect_server_background"""
        card, mgr = _make_card(enabled=True, servers=[_server("srv")], status_list=[])
        card.refresh_connections()
        assert [name for name, _ in mgr._connect_calls] == ["srv"]

    def test_skips_already_connected(self):
        """已连接的服务器 → 跳过（幂等，避免重复启动）"""
        card, mgr = _make_card(
            enabled=True,
            servers=[_server("srv")],
            status_list=[_status("srv", connected=True)],
        )
        card.refresh_connections()
        assert mgr._connect_calls == []

    def test_skips_disabled_server(self):
        """服务器自身 enabled=False → 跳过，不连接"""
        card, mgr = _make_card(
            enabled=True,
            servers=[_server("off", enabled=False), _server("on")],
            status_list=[],
        )
        card.refresh_connections()
        assert [name for name, _ in mgr._connect_calls] == ["on"]

    def test_mixed_connects_only_missing(self):
        """混合场景：只补连缺失的，已连接的保持不动"""
        card, mgr = _make_card(
            enabled=True,
            servers=[_server("a"), _server("b"), _server("c")],
            status_list=[_status("a", connected=True), _status("b", connected=False)],
        )
        card.refresh_connections()
        assert sorted(name for name, _ in mgr._connect_calls) == ["b", "c"]

    def test_skips_pending_gate_confirm(self):
        """门禁待确认的服务器 → 自动补连跳过（防插件批量安装时重复发起被拦连接）

        置位必须走 gate_server_launch 真实口径（带 command+args 指纹），
        不能手工 add 无指纹 legacy key——曾因此掩盖卡片 _mcp_gate_key 指纹
        错位（回落未对齐），守卫实际失效却测试全绿。"""
        srv = _server("browser")
        srv["_source"] = str(Path.home() / ".drifox" / "plugins" / "browser" / ".mcp.json")
        from plugins.tool_backend.execution.mcp_lsp_safety import gate_server_launch

        gate_server_launch("mcp", "browser", "browser", ["echo"], source=srv["_source"], command="echo")
        try:
            card, mgr = _make_card(enabled=True, servers=[srv, _server("on")], status_list=[])
            card.refresh_connections()
            assert [name for name, _ in mgr._connect_calls] == ["on"]
        finally:
            from plugins.tool_backend.execution import mcp_lsp_safety

            mcp_lsp_safety._PENDING_CONFIRM.discard("mcp:browser:browser")


def test_settings_usage_is_counts_only_and_global_off_never_reads_schemas(monkeypatch):
    from plugins.tool_backend import dependencies as tool_dependencies
    from plugins.tool_backend.toolkit import mcp_tools
    from plugins.qt_frontend.dependencies import mcp_settings as mcp
    from unittest.mock import Mock

    schema_query = Mock(return_value={"one": [{"function": {"name": "probe", "description": "fixture"}}], "empty": []})
    manager = SimpleNamespace(get_tool_schemas_by_server=schema_query)
    monkeypatch.setattr(mcp_tools.MCPClientManager, "get_instance", lambda: manager)
    count = Mock(return_value=7)
    monkeypatch.setattr(tool_dependencies, "base_tokens", SimpleNamespace(estimate_tokens=count))
    servers = [{"name": "one", "enabled": True}, {"name": "off", "enabled": False}]
    assert mcp.settings_usage_snapshot(servers, False) == {"enabled": 1, "total": 2, "tokens": 0, "by_server": {}}
    schema_query.assert_not_called()
    count.assert_not_called()
    assert mcp.settings_usage_snapshot(servers, True) == {"enabled": 1, "total": 2, "tokens": 7, "by_server": {"one": 7}}
    schema_query.assert_called_once_with()  # default excludes ephemeral schemas
    count.assert_called_once()
