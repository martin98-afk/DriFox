"""插件卸载与启停跨越宿主边界的回归测试。"""

from types import SimpleNamespace


def test_directory_sync_follows_registering_plugin(tmp_path):
    from plugins.integrations.sync.config_sync import list_sync_content_providers
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    ensure_registered("ui")
    reg = UIPluginRegistry.get_instance()
    for owner in ("old-owner", "new-owner"):
        pool = CapabilityRegistry.get_instance().build_pool(
            surface="ui", host=None, plugin=owner, declared={"sync.register"}
        )
        assert pool["sync.register"]("shared-dir", local_dir=str(tmp_path))
    reg.unload_plugin("old-owner")
    assert any(p.provider_id == "shared-dir" for p in list_sync_content_providers())
    assert reg.unload_plugin("new-owner")
    assert all(p.provider_id != "shared-dir" for p in list_sync_content_providers())


def test_theme_reload_drops_disabled_plugin(tmp_path, monkeypatch):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.foundation.utils import app_paths as utils
    from plugins.qt_frontend.utils.theme_manager import ThemeManager

    monkeypatch.setattr(utils, "get_app_data_dir", lambda: tmp_path)
    plugin = tmp_path / "plugins" / "custom" / "themes"
    user = tmp_path / "themes"
    for directory, key in ((plugin, "from-plugin"), (user, "standalone")):
        directory.mkdir(parents=True)
        (directory / "example.yaml").write_text(f"id: {key}")
    paths = [plugin]
    monkeypatch.setattr(PluginManager, "get_instance", lambda: SimpleNamespace(
        is_initialized=lambda: True, get_theme_paths=lambda: paths
    ))
    monkeypatch.setattr(ThemeManager, "_instance", None)
    manager = ThemeManager()
    assert set(manager.list_themes()) == {"from-plugin", "standalone"}
    paths.clear()
    manager.reload()
    assert set(manager.list_themes()) == {"standalone"}


def test_template_sources_respect_disabled_plugin(tmp_path, monkeypatch):
    from plugins.tool_runtime.team.template_manager import TemplateManager
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.foundation.utils import app_paths as utils

    monkeypatch.setattr(utils, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(PluginManager, "get_instance", lambda: SimpleNamespace(
        is_initialized=lambda: True, has_plugin=lambda name: name != "user-custom",
        is_enabled=lambda name: False, is_component_enabled=lambda *args: True,
        is_item_enabled=lambda *args: True, get_plugin_dirs_named=lambda component: [],
    ))
    manager = TemplateManager()
    assert manager.list_templates() == []
    assert not manager.exists("default-team")


def test_cleared_hotkey_stays_unbound(monkeypatch):
    from plugins.conversation_engine.core.commands.command_manager import CommandManager
    from plugins.qt_frontend.tray_manager import TrayManager

    monkeypatch.setattr(CommandManager, "get_instance", lambda: SimpleNamespace(
        get_command=lambda name: SimpleNamespace(shortcut="")
    ))
    assert TrayManager._read_hotkey_from_command() == ""


def test_sync_watcher_rebinds_when_provider_lifecycle_changes(tmp_path, monkeypatch):
    """插件停用后，监听器必须释放旧目录并在新插件启用后重新绑定。"""
    import sys
    import threading

    import plugins.integrations.sync.config_sync as sync_mod

    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    old_dir.mkdir()
    new_dir.mkdir()
    providers = [sync_mod.SyncContentProvider("old", "旧", str(old_dir))]
    watch_calls = []

    def fake_watch(*paths, **kwargs):
        watch_calls.append(tuple(paths))
        if len(watch_calls) == 1:
            yield {(1, str(old_dir / "data.json"))}
            providers[:] = [sync_mod.SyncContentProvider("new", "新", str(new_dir))]
            yield set()
        else:
            kwargs["stop_event"].set()
            yield set()

    monkeypatch.setitem(sys.modules, "watchfiles", SimpleNamespace(watch=fake_watch))
    monkeypatch.setattr(sync_mod, "list_sync_content_providers", lambda: list(providers))

    service = sync_mod.ConfigSyncService.__new__(sync_mod.ConfigSyncService)
    service._config_path = tmp_path / "app.config"
    service._user_custom_path = tmp_path / "user-custom"
    service._ext_dirty = {}
    service._config_dirty = False
    service._custom_dirty = False
    service._on_config_changed = lambda: None
    stop = threading.Event()

    service._watch_loop(stop)

    assert watch_calls[0][-1] == old_dir
    assert watch_calls[1][-1] == new_dir
    assert service._ext_dirty == {"old": True}


def test_disabled_provider_dirty_flag_does_not_keep_sync_pending(tmp_path, monkeypatch):
    """已卸载 provider 的旧 dirty 标志不能继续触发上传。"""
    import plugins.integrations.sync.config_sync as sync_mod

    service = sync_mod.ConfigSyncService.__new__(sync_mod.ConfigSyncService)
    service._config_dirty = False
    service._custom_dirty = False
    service._ext_dirty = {"removed-plugin": True}
    monkeypatch.setattr(sync_mod, "list_sync_content_providers", lambda: [])

    assert service._has_dirty_units() is False
