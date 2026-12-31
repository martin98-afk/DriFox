"""发现缓存、可见插件与配置读取应使用同一份有效来源。"""

import json
from pathlib import Path

from plugins.extension_host.managers import plugin_manager
from tools.eol_guard import write_text_keep_eol as write


def _plugin(root, name, *, directory=None, folder=".drifox-plugin"):
    path = root / (directory or name) / folder / "plugin.json"
    path.parent.mkdir(parents=True)
    write(path, json.dumps({"name": name, "version": "1.0.0"}))
    return path


def test_safe_mode_signatures_do_not_probe_external_plugins(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    primary = _plugin(pm._SYSTEM_PLUGIN_DIR, "primary")
    _plugin(pm._SYSTEM_PLUGIN_DIR, "primary", folder=".claude-plugin")
    fallback = _plugin(pm._SYSTEM_PLUGIN_DIR, "fallback", folder=".claude-plugin")
    _plugin(pm._app_data_dir / "plugins", "user")
    _plugin(pm._CLAUDE_PLUGIN_CACHE_DIR, "external")
    _plugin(pm._SYSTEM_PLUGIN_DIR, "_unused")
    pm._safe_mode = True
    paths = []
    stamp = plugin_manager.manifest_stamp

    def track(path):
        paths.append(Path(path))
        return stamp(path)

    monkeypatch.setattr(plugin_manager, "manifest_stamp", track)
    original = pm._plugins_dir_signature(include_mtime=False)
    assert paths == [fallback.parents[1] / ".drifox-plugin/plugin.json", fallback, primary]
    primary.unlink()
    assert original != pm._plugins_dir_signature(include_mtime=False)
    assert paths[-1] == primary.parents[1] / ".claude-plugin/plugin.json"


def test_mid_rescan_edit_never_persists_old_contents_with_new_stamp(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    path = _plugin(pm._SYSTEM_PLUGIN_DIR, "sample")
    with monkeypatch.context() as patch:
        patch.setattr(pm, "_activate_discovery", lambda p: write(path, '{"name":"sample","version":"2.0.0"}'))
        pm.rescan(force=True, load_ui=False)
    assert pm.get_plugin("sample").version == "1.0.0"
    assert not pm._try_load_from_discovery_cache()
    assert [p.version for p in pm.rescan(load_ui=False)["changed"]] == ["2.0.0"]
    assert pm._try_load_from_discovery_cache() and pm.get_plugin("sample").version == "2.0.0"


def test_lsp_fallback_only_for_manifestless_folders(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    user = pm._app_data_dir / "plugins"
    for name in ("disabled", "blocked", "hidden", "visible"):
        path = _plugin(user, name, directory=f"dir-{name}")
        write(path.parents[1] / ".lsp.json", '{"demo": {}}')
    pm._plugins, _ = pm._scan_selected_plugins()
    pm.get_plugin("disabled").disabled_by_user = True
    pm.get_plugin("blocked").plugin_deps_reason = "缺少前置"
    pm._disabled_components_cache = frozenset({"hidden:lsp", "off:lsp"})
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: set(pm._plugins))
    for directory in ("loose", "off", "incomplete"):
        (user / directory).mkdir()
        write(user / directory / ".lsp.json", '{"demo": {}}')
    _plugin(user, "incomplete")
    configs = pm.get_lsp_configs()
    assert [row["plugin"] for row in configs] == ["visible", "loose"]
    assert configs[0] == pm.get_plugin_lsp_config("visible")
    assert configs[1]["source"] == str(user / "loose/.lsp.json")
    for name in ("disabled", "blocked", "hidden"):
        assert pm.get_plugin_lsp_config(name) is None


def test_all_resource_views_share_filtering_and_ownership(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    user = pm._app_data_dir / "plugins"
    for root, name in ((pm._SYSTEM_PLUGIN_DIR, "bundled"), (user, "extra"), (user, "hidden")):
        folder = _plugin(root, name).parents[1]
        (folder / "skills").mkdir()
    pm._plugins, _ = pm._scan_selected_plugins()
    pm._disabled_components_cache = frozenset({"hidden:skills"})
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: set(pm._plugins))
    system_path = pm._SYSTEM_PLUGIN_DIR / "bundled/skills"
    user_path = user / "extra/skills"
    assert pm.get_plugin_dirs("skills") == [system_path, user_path]
    assert pm.get_plugin_dirs_named("skills", include_user=False) == [("bundled", system_path)]
    assert pm.get_skills_with_plugin() == [
        {"path": system_path, "plugin_name": "bundled", "is_system": True},
        {"path": user_path, "plugin_name": "extra", "is_system": False},
    ]


def test_marketplace_snapshot_reads_enabled_once_per_refresh(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    for name in ("sample-a", "sample-b"):
        _plugin(pm._SYSTEM_PLUGIN_DIR, name)
    pm._plugins, _ = pm._scan_selected_plugins()
    enabled = {"sample-a"}
    reads = []
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: reads.append(True) or enabled.copy())
    monkeypatch.setattr(pm, "is_enabled", lambda name: name in pm._get_enabled_set())
    assert plugin_manager.runtime_snapshots()["sample-a"]["enabled"]
    enabled.clear()
    assert not plugin_manager.runtime_snapshots()["sample-a"]["enabled"]
    assert len(reads) == 2
