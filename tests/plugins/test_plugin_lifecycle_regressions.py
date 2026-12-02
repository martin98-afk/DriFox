"""插件卸载与启停跨越宿主边界的回归测试。"""

from types import SimpleNamespace


def test_directory_sync_follows_registering_plugin(tmp_path):
    from app.core.sync.config_sync import list_sync_content_providers
    from app.plugins.capabilities.bootstrap import ensure_registered
    from app.plugins.capabilities.registry import CapabilityRegistry
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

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
    from app.plugins.managers.plugin_manager import PluginManager
    from app.utils import utils
    from app.utils.theme_manager import ThemeManager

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
    from app.core.team.template_manager import TemplateManager
    from app.plugins.managers.plugin_manager import PluginManager
    from app.utils import utils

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
    from app.core.commands.command_manager import CommandManager
    from app.tray_manager import TrayManager

    monkeypatch.setattr(CommandManager, "get_instance", lambda: SimpleNamespace(
        get_command=lambda name: SimpleNamespace(shortcut="")
    ))
    assert TrayManager._read_hotkey_from_command() == ""
