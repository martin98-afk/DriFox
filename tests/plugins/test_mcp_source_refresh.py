"""MCP 配置从初次发现到修改、禁用和删除使用相同的文件格式。"""

import json
from types import SimpleNamespace

import pytest

from plugins.extension_host import dependencies
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def manager(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    monkeypatch.setattr(dependencies, "base_paths", SimpleNamespace(get_app_data_dir=lambda: pm._app_data_dir))
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: set(pm._plugins))
    monkeypatch.setattr(pm, "_get_disabled_set", set)
    monkeypatch.setattr(pm, "_trigger_plugin_changed_hook", lambda *args: None)
    monkeypatch.setattr(pm, "_load_plugin_components", lambda name: None)
    return pm


@pytest.mark.parametrize("existing", [False, True])
def test_first_server_immediately_visible_without_rescanning_others(manager, existing):
    user = manager._app_data_dir / "plugins"
    for name in ("other", "user-custom") if existing else ("other",):
        path = user / name / ".drifox-plugin/plugin.json"
        path.parent.mkdir(parents=True)
        write(path, json.dumps({"name": name}))
    manager._plugins, _ = manager._scan_selected_plugins()
    other = manager.get_plugin("other")
    assert manager.get_mcp_servers() == []
    manager.add_mcp_server("demo", {"command": "python"})
    assert [item["name"] for item in manager.get_mcp_servers()] == ["demo"]
    assert manager.get_plugin("other") is other


@pytest.mark.parametrize("directory", ["user-custom", "bundled"])
@pytest.mark.parametrize("format_name", ["legacy", "wrapped", "flat"])
def test_edit_and_remove_match_reader_with_utf8_bom(manager, monkeypatch, directory, format_name):
    path = manager._app_data_dir / "plugins" / directory / ".mcp.json"
    path.parent.mkdir(parents=True)
    entries = {"demo": {"command": "python", "onDemand": True}, "keep": {"command": "node"}}
    if format_name == "legacy":
        entries = {"Servers": [{"name": name, **cfg} for name, cfg in entries.items()]}
    content = entries if format_name == "flat" else {"mcpServers": entries}
    write(path, "\ufeff" + json.dumps(content))
    monkeypatch.setattr(manager, "get_mcp_configs", lambda: [path])
    edited = {"_source": str(path), "args": [str(path.parent / "demo.py")]}
    assert manager.update_mcp_server("demo", edited)
    assert edited["args"] == [str(path.parent / "demo.py")]
    assert "${CLAUDE_PLUGIN_ROOT}/demo.py" in path.read_text(encoding="utf-8-sig")
    assert manager.get_mcp_servers()[0]["command"] == "python"
    assert manager.update_mcp_server("demo", {"_source": "demo", "name": "renamed"})
    renamed, keep = manager.get_mcp_servers()
    assert renamed["name"] == "renamed" and renamed["command"] == "python" and keep["name"] == "keep"
    assert not manager.update_mcp_server("renamed", {"_source": "renamed", "name": "keep"})
    manager.remove_mcp_server("renamed")
    saved = {item["name"]: item for item in manager.get_mcp_servers()}
    assert saved["keep"]["command"] == "node"
    if directory == "user-custom":
        assert "renamed" not in saved
    else:
        assert saved["renamed"]["enabled"] is False
        assert saved["renamed"]["onDemand"] is False


def test_legacy_add_preserves_siblings_and_names(manager):
    path = manager._app_data_dir / "plugins/user-custom/.mcp.json"
    path.parent.mkdir(parents=True)
    write(path, '\ufeff{"mcpServers":{"Servers":[{"name":"old","command":"node"}]}}')
    manager.add_mcp_server("demo", {"command": "python", "_source": "ignored"})
    assert manager.update_mcp_server("demo", {"_source": str(path), "enabled": False})
    assert json.loads(path.read_bytes())["mcpServers"]["Servers"] == [
        {"name": "old", "command": "node"},
        {"name": "demo", "command": "python", "enabled": False},
    ]


def test_saved_source_wins_over_stale_editor(manager):
    manager.add_mcp_server("demo", {"command": "node"})
    config = manager.get_mcp_servers()[0]
    with pytest.raises(ValueError):
        manager.add_mcp_server("demo", {"command": "python"})
    path = manager._app_data_dir / "plugins/user-custom/.mcp.json"
    write(path, '{"mcpServers":{"demo":{"command":"node"},"other":{"command":"saved"}}}')
    assert not manager.update_mcp_server("demo", {**config, "name": "other"})
    write(path, '{"mcpServers":{"other":{"command":"saved"}}}')
    assert not manager.update_mcp_server("demo", {**config, "name": "new"})
    assert json.loads(path.read_bytes()) == {"mcpServers": {"other": {"command": "saved"}}}


def test_discovery_does_not_reenable_explicitly_disabled_custom_server(manager, monkeypatch):
    enabled = []
    monkeypatch.setattr(manager, "_get_disabled_set", lambda: {"user-custom"})
    monkeypatch.setattr(manager, "enable_plugin", enabled.append)
    manager.add_mcp_server("demo", {"command": "python"})
    assert not enabled
    assert manager.get_mcp_servers() == []


def test_malformed_legacy_item_does_not_hide_valid_servers(manager, monkeypatch):
    path = manager._app_data_dir / "legacy.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, '{"mcpServers":{"Servers":[null,{"name":"demo","command":"python"}]}}')
    monkeypatch.setattr(manager, "get_mcp_configs", lambda: [path])
    first = manager.get_mcp_servers()
    assert [item["name"] for item in first] == ["demo"]
    first.clear()
    assert manager.get_mcp_servers()[0]["name"] == "demo"


def test_invalidation_during_read_does_not_republish_old_servers(manager, monkeypatch):
    path = manager._app_data_dir / "sample.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, '{"one": {}}')
    monkeypatch.setattr(manager, "get_mcp_configs", lambda: [path])
    build = manager._build_mcp_entry

    def interrupt(*args):
        write(path, '{"two": {}}')
        manager.invalidate_mcp_cache()
        return build(*args)

    with monkeypatch.context() as patch:
        patch.setattr(manager, "_build_mcp_entry", interrupt)
        manager.get_mcp_servers()
    assert [item["name"] for item in manager.get_mcp_servers()] == ["two"]


@pytest.mark.parametrize("filename", [".mcp.json", ".drifox-plugin/plugin.json"])
def test_add_never_replaces_unreadable_existing_config(manager, filename):
    path = manager._app_data_dir / "plugins/user-custom" / filename
    path.parent.mkdir(parents=True)
    write(path, '{"mcpServers":')
    with pytest.raises(ValueError):
        manager.add_mcp_server("demo", {"command": "python"})
    assert path.read_text(encoding="utf-8") == '{"mcpServers":'
