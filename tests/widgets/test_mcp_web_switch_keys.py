# -*- coding: utf-8 -*-
"""回归测试：MCP 网页列表的开关 key 必须被写入分发识别

背景（根因）：
- 用户反馈「设置里的 MCP 开关没反应」。
- 行开关由 _mcp_item 生成，key 为 ``mcp:{name}``；而 values_provider
  与 writers 使用的是 ``mcp_on:{name}``。点击后 bridge.setValue 带着
  ``mcp:{name}`` 进来，_write_mcp_value 不匹配任何分支直接 return，
  配置与连接都不变；界面开关却在 JS 侧已翻转，看起来像「点了没反应」。
- 同时 values 的 key 与开关 key 不一致，重建后初始态只能依赖 item.checked。

修复：行开关 key 统一为 ``mcp_on:{name}``，与 values/writer 对齐。
"""

from tests.mcp_settings_harness import bind_connections
import sys
from unittest.mock import MagicMock

import pytest
from PyQt5.QtWidgets import QApplication


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    return QApplication.instance() or QApplication(sys.argv)


def _make_card():
    """绕过重量级 __init__，只保留被测方法用到的状态"""
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.cfg = MagicMock()
    card.cfg.mcp_enabled.value = True
    bridge = MagicMock()
    card._mcp_bridge = lambda: bridge
    card._mcp_icon_uri = lambda data: ""
    return card, bridge


def _make_item(card, name="srv1", enabled=True):
    from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import MCPServerRow

    data = {"name": name, "type": "stdio", "command": "echo", "enabled": enabled}
    return card._mcp_item(data, True, {}, MCPServerRow)


def test_server_switch_key_routes_to_enabled_changed():
    card, bridge = _make_card()
    item = _make_item(card)

    card._write_mcp_value(item["key"], "false")

    bridge._on_enabled_changed.assert_called_once_with("srv1", False)


def test_server_switch_key_matches_values_key():
    card, _bridge = _make_card()
    item = _make_item(card)

    values = {"mcp_global": True, "mcp_on:srv1": True}

    assert item["key"] in values, (
        f"开关 key {item['key']!r} 不在 values 里，重建后初始态读不到权威值"
    )


def test_global_switch_key_routes_to_global_switch():
    card, bridge = _make_card()

    card._write_mcp_value("mcp_global", "false")

    bridge._on_global_switch.assert_called_once_with(False)


def test_mode_routes_without_flipping_the_resident_switch():
    card, bridge = _make_card()
    card._write_mcp_value("mcp_mode:wiki", "auto")
    bridge._on_mode_changed.assert_called_once_with("wiki", "auto")
    bridge._on_enabled_changed.assert_not_called()


def test_mode_round_trip_without_starting_or_rewriting_credentials(tmp_path, monkeypatch, qtbot):
    import json

    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _McpListBridge

    pm = PluginManager()
    path = tmp_path / ".mcp.json"
    original = {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/wiki.js"], "enabled": True}
    path.write_text(json.dumps({"mcpServers": {"wiki": original}}), encoding="utf-8")
    monkeypatch.setattr(pm, "get_mcp_configs", lambda: [path])
    monkeypatch.setattr(pm, "_trigger_plugin_changed_hook", MagicMock())
    from PyQt5.QtCore import QObject

    bridge = _McpListBridge.__new__(_McpListBridge)
    QObject.__init__(bridge)
    bridge._modesDone.connect(bridge._on_modes_done)
    bridge.cfg = MagicMock()
    monkeypatch.setattr("plugins.extension_host.services.mcp_settings._manager", lambda: pm)
    bridge._get_servers = pm.get_mcp_servers
    clients = bind_connections(bridge, update=pm.update_mcp_server)
    bridge._refresh_status_dots = MagicMock()
    bridge._update_mcp_token_count = MagicMock()
    for mode in ("auto", "off", "always"):
        bridge._pending_server_switches = {"wiki": (mode, str(path))}
        with qtbot.waitSignal(bridge._modesDone):
            bridge._do_debounced_switch()
        assert bridge._connection_mode(pm.get_mcp_servers()[0]) == mode
        if mode != "always":
            clients.connect_server_background.assert_not_called()
        saved = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["wiki"]
        assert saved == {**original, "enabled": mode == "always", "onDemand": mode == "auto"}
    clients.connect_server_background.assert_called_once()
    assert clients.disconnect_server_background.call_count == 2



def test_authorizing_row_keeps_cancel_button():
    """授权等待期间重渲染列表（切页/热重载）按钮必须仍是「中止」。

    旧实现只按 authorized（有无 token）生成按钮，重渲染后退回「授权」，
    用户再点一次只会重复发起授权并立刻失败。
    """
    from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import MCPServerRow

    card, _bridge = _make_card()
    data = {
        "name": "filezbox-mcp",
        "type": "http",
        "description": "api.zbox.filez.com",
        "enabled": True,
        "editable": False,
        "state": "failed",
        "tools": [],
        "authorized": False,
        "authorizing": True,
        "credential": None,
        "mode": "always",
    }
    item = card._mcp_item(data, True, {}, MCPServerRow)
    assert item["auth"] == {"label": "中止", "action": "mcp:cancel:filezbox-mcp", "danger": True}

    data["authorizing"] = False
    item = card._mcp_item(data, True, {}, MCPServerRow)
    assert item["auth"] == {"label": "授权", "action": "mcp:authorize:filezbox-mcp", "danger": False}


def test_source_changed_before_commit_cannot_retarget_another_server(monkeypatch):
    from plugins.extension_host.services import mcp_settings

    pm = MagicMock()
    pm.get_mcp_servers.return_value = [{"name": "same", "_source": "/plugin/.mcp.json"}]
    monkeypatch.setattr(mcp_settings, "_manager", lambda: pm)
    old = "/user-custom/.mcp.json"
    assert mcp_settings.apply_modes({"same": ("always", old)}, global_on=True) == [("same", "failed")]
    assert not mcp_settings.remove_user_server("same", old)
    assert mcp_settings.save_editor("same", "/plugin/.mcp.json", {"name": "same", "_source": old})
    pm.update_mcp_server.assert_not_called()
    pm.remove_mcp_server.assert_not_called()


def test_web_projection_omits_secrets_and_unedited_empty_value(monkeypatch):
    from plugins.tool_backend.toolkit import mcp_tools
    from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import MCPServerRow

    card, bridge = _make_card()
    fake = MagicMock()
    fake.get_credential.return_value = "sensitive"
    monkeypatch.setattr(mcp_tools, "get_credential", fake.get_credential)
    for config in ({"command": "node", "args": ["sensitive"]}, {"type": "http", "url": "http://u:sensitive@localhost"}):
        data = dict(config, name="demo", credential={"label": "Key"}, _source="/owner/.mcp.json")
        item = card._mcp_item(data, True, {}, MCPServerRow)
        assert "sensitive" not in str(item) and "value" not in item["cred"]
    fake.get_credential.assert_not_called()
    card._write_mcp_value("mcp_cred:demo", "")
    bridge._write_credential.assert_not_called()
