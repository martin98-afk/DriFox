# shortcuts.json 持久化 + _apply_ui_command 覆盖语义回归测试
# 守护 UI 插件命令快捷键链路（2026-09-14 修复：带冒号 UI 命令快捷键重启失效+孤儿命令）
import json
import tempfile
from pathlib import Path

import pytest

from plugins.session_backend.core.commands import shortcuts as shortcut_store


@pytest.fixture()
def isolated_app_data(monkeypatch):
    tmp = Path(tempfile.mkdtemp())
    import plugins.foundation.utils.app_paths as U

    monkeypatch.setattr(U, "get_app_data_dir", lambda: tmp)
    yield tmp


@pytest.fixture()
def clean_cmd_manager():
    from plugins.session_backend.core.commands.command_manager import CommandManager

    mgr = CommandManager.get_instance()
    saved = dict(mgr._commands)
    yield mgr
    mgr._commands = saved


def test_guarded_reload_shares_fixed_store_with_ui(isolated_app_data, monkeypatch):
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.qt_frontend import ui_plugin_registry

    monkeypatch.setattr(shortcut_store, "_shortcuts_cache", None)
    ensure_registered("ui")
    pool = CapabilityRegistry.get_instance().build_pool(
        surface="ui", plugin="shortcut-manager", host=None, declared={"command.reload", "command.read"}
    )
    writer = pool["command.reload"]()
    read = pool["command.read"]()["shortcuts"]
    assert set(writer) == {"reload", "save_shortcut", "save_shortcuts"}
    assert writer["save_shortcuts"]({"demo": "", "other": "F2"})
    snapshot = read()
    snapshot.clear()
    assert ui_plugin_registry.load_ui_command_shortcuts() == {"demo": "", "other": "F2"}
    assert writer["save_shortcut"]("demo", "")
    assert read() == {"other": "F2"}
    assert writer["save_shortcuts"]({1: "F3"}) is False
    assert read() == {"other": "F2"}


def test_shortcuts_json_write_and_clear(isolated_app_data):
    from plugins.qt_frontend import ui_plugin_registry as R

    shortcut_store._shortcuts_cache = None
    R.save_ui_command_shortcut("quick-screenshot:quick-screenshot", "Ctrl+Shift+S")
    f = isolated_app_data / "plugins/user-custom/shortcuts.json"
    assert json.loads(f.read_text(encoding="utf-8")) == {"quick-screenshot:quick-screenshot": "Ctrl+Shift+S"}

    R.save_ui_command_shortcut("quick-screenshot:quick-screenshot", "")
    assert json.loads(f.read_text(encoding="utf-8")) == {}
    shortcut_store._shortcuts_cache = None


def test_apply_ui_command_overrides_stale_shortcut(isolated_app_data, clean_cmd_manager):
    """旧兜底 md 先注册带过期 shortcut → UI 命令注册时以 JSON 为准覆盖"""
    from plugins.session_backend.core.commands.command_manager import CommandType
    from plugins.qt_frontend import ui_plugin_registry as R

    shortcut_store._shortcuts_cache = None
    R.save_ui_command_shortcut("qs:cmd", "Ctrl+Shift+S")
    clean_cmd_manager.register(name="qs:cmd", command_type=CommandType.FUNCTION, description="旧", shortcut="F9")

    reg = R.UIPluginRegistry.get_instance()
    reg.register_ui_command(name="qs:cmd", description="新", handler=lambda a: None, owner="tp")
    cmd = clean_cmd_manager.get_command("qs:cmd")
    assert cmd.shortcut == "Ctrl+Shift+S"
    assert cmd.description == "新"

    reg.unregister_ui_command("qs:cmd")
    shortcut_store._shortcuts_cache = None


def test_apply_ui_command_preserves_external_when_no_mapping(isolated_app_data, clean_cmd_manager):
    """JSON 无映射 + 同名外部命令 → 不抢占（让位语义不受影响）"""
    from plugins.session_backend.core.commands.command_manager import CommandType
    from plugins.qt_frontend import ui_plugin_registry as R

    shortcut_store._shortcuts_cache = None
    clean_cmd_manager.register(name="ext:cmd", command_type=CommandType.FUNCTION, description="外部", shortcut="F10")

    reg = R.UIPluginRegistry.get_instance()
    reg.register_ui_command(name="ext:cmd", description="UI", handler=lambda a: None, owner="tp", override_external=False)
    assert clean_cmd_manager.get_command("ext:cmd").shortcut == "F10"

    reg.unregister_ui_command("ext:cmd")
    shortcut_store._shortcuts_cache = None


def test_fresh_ui_command_registers_with_shortcut(isolated_app_data, clean_cmd_manager):
    """新命令 + JSON 映射 → 直接带 shortcut 注册；注销后映射保留（重装恢复）"""
    from plugins.qt_frontend import ui_plugin_registry as R

    shortcut_store._shortcuts_cache = None
    R.save_ui_command_shortcut("fresh:cmd", "Ctrl+Alt+K")
    reg = R.UIPluginRegistry.get_instance()
    reg.register_ui_command(name="fresh:cmd", description="新命令", handler=lambda a: None, owner="tp")
    assert clean_cmd_manager.get_command("fresh:cmd").shortcut == "Ctrl+Alt+K"

    reg.unregister_ui_command("fresh:cmd")
    assert not clean_cmd_manager.has_command("fresh:cmd")
    assert R.load_ui_command_shortcuts().get("fresh:cmd") == "Ctrl+Alt+K"  # 重装后自动恢复

    R.save_ui_command_shortcut("fresh:cmd", "")  # 清理
    shortcut_store._shortcuts_cache = None


def test_write_retains_external_shortcut_edits(isolated_app_data, monkeypatch):
    from plugins.qt_frontend import ui_plugin_registry as registry

    monkeypatch.setattr(shortcut_store, "_shortcuts_cache", None)
    registry.save_ui_command_shortcut("first", "F1")
    path = shortcut_store._get_ui_shortcuts_file()
    path.write_bytes(b'{"first":"F3","another":"F4"}')
    registry.save_ui_command_shortcut("mine", "F2")
    expected = {"first": "F3", "another": "F4", "mine": "F2"}
    assert json.loads(path.read_bytes()) == expected
    assert registry.load_ui_command_shortcuts() == expected


@pytest.mark.parametrize("bad", [b'{"incomplete":', b'[]', b'{"a":null}'])
def test_unreadable_shortcuts_are_not_overwritten(isolated_app_data, monkeypatch, bad):
    from plugins.qt_frontend import ui_plugin_registry as registry

    monkeypatch.setattr(shortcut_store, "_shortcuts_cache", None)
    path = shortcut_store._get_ui_shortcuts_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bad)
    assert registry.save_ui_command_shortcut("next", "F2") is False
    assert path.read_bytes() == bad
    path.write_bytes(b'{"restored":"F3"}')
    assert registry.load_ui_command_shortcuts() == {"restored": "F3"}


def test_migration_commit_failure_keeps_legacy_binding(isolated_app_data, monkeypatch, clean_cmd_manager):
    from plugins.qt_frontend import ui_plugin_registry as registry

    monkeypatch.setattr(shortcut_store, "_shortcuts_cache", None)
    registry.save_ui_command_shortcut("demo:open", "F4")
    path = shortcut_store._get_ui_shortcuts_file()

    def fail(*args):
        raise OSError("写入失败")

    monkeypatch.setattr(shortcut_store.os, "replace", fail)
    reg = registry.UIPluginRegistry.get_instance()
    assert reg._resolve_ui_command_shortcut("open", "demo", clean_cmd_manager) == "F4"
    assert json.loads(path.read_bytes()) == {"demo:open": "F4"}
    assert registry.load_ui_command_shortcuts() == {"demo:open": "F4"}
    assert list(path.parent.iterdir()) == [path]
