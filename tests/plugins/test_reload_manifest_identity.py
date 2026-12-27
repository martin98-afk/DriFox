"""热更新以生效清单为准，不能把同大小的新版清单和旧的表单混在一起。"""

import json
import os

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write

_NAME = "manifest-probe"


@pytest.fixture
def host(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / _NAME
    (root / ".drifox-plugin").mkdir(parents=True)
    (root / "skills").mkdir()
    ui, config, caps = UIPluginRegistry(), PluginConfigRegistry(), CapabilityRegistry()
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", lambda: config)
    monkeypatch.setattr(UIPluginRegistry, "_instance", ui)
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    caps.register("process.start", lambda _: lambda: "ok")
    yield pm, svc, root / ".drifox-plugin/plugin.json", ui, config, caps
    caps.clear()


def _manifest(key="alpha", capability="process.start"):
    return json.dumps(
        {
            "name": _NAME,
            "api_version": 2,
            "capabilities": [capability],
            "config_schema": {"title": key, "fields": [{"key": key, "type": "text", "label": key}]},
        }
    )


def _replace_same_stamp(path, contents):
    old = path.stat()
    other = path.with_suffix(".new")
    write(other, contents)
    os.utime(other, ns=(old.st_atime_ns, old.st_mtime_ns))
    other.replace(path)
    assert path.stat().st_size == old.st_size and path.stat().st_mtime_ns == old.st_mtime_ns


def test_same_stamp_rescan_revokes_old_handle_and_replaces_card(host):
    pm, _, path, ui, config, caps = host
    write(path, _manifest())
    assert pm.rescan(load_ui=False)["added"]
    assert pm.replay_config_cards() == 1
    old = caps.build_pool(surface="ui", plugin=_NAME, host=None)["process.start"]
    assert old() == "ok"
    _replace_same_stamp(path, _manifest("bravo", "session.write"))
    assert [p.name for p in pm.rescan(load_ui=False)["changed"]] == [_NAME]
    with pytest.raises(CapabilityDenied):
        old()
    assert config.get(_NAME).fields[0].key == "bravo"
    assert pm.replay_config_cards() == 1
    assert [c.title for c in ui.get_settings_cards()] == ["bravo"]


def test_targeted_reload_uses_current_schema_and_reuses_unchanged_card(host, monkeypatch):
    pm, _, path, ui, config, _ = host
    write(path, _manifest())
    assert pm.rescan_plugin(_NAME)
    assert pm.replay_config_cards() == 1
    before = ui.get_settings_cards()[0]
    with monkeypatch.context() as patch:
        patch.setattr(pm, "_blocked_names", lambda: pytest.fail("源码编辑不应遍历其它插件的门禁"))
        assert pm.rescan_plugin(_NAME)
    assert pm.replay_config_cards() == 0
    assert ui.get_settings_cards()[0] is before
    _replace_same_stamp(path, _manifest("bravo"))
    assert pm.rescan_plugin(_NAME)
    assert config.get(_NAME).fields[0].key == "bravo"
    assert pm.replay_config_cards() == 1
    assert ui.get_settings_cards()[0].title == "bravo"
    write(path, json.dumps({"name": _NAME, "capabilities": []}))
    assert pm.rescan_plugin(_NAME)
    assert not ui.get_settings_cards() and config.get(_NAME) is None
    with monkeypatch.context() as patch:
        patch.setattr(ui, "unregister_auto_config_cards", lambda _: pytest.fail("不能重复清理整个 UI 注册表"))
        assert pm.rescan_plugin(_NAME)


def test_lost_schema_or_failed_card_replay_is_repaired(host, monkeypatch):
    pm, _, path, ui, config, _ = host
    write(path, _manifest())
    assert pm.rescan_plugin(_NAME)
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise RuntimeError("UI not ready")

        patch.setattr(ui, "register_settings_card", fail)
        assert pm.replay_config_cards() == 0
    assert pm.rescan_plugin(_NAME)
    assert pm.replay_config_cards() == 1
    config.unregister_plugin(_NAME)
    assert pm.rescan_plugin(_NAME)
    assert config.get(_NAME).title == "alpha"
    ui.unregister_auto_config_cards(_NAME)
    assert pm.rescan_plugin(_NAME)
    assert pm.replay_config_cards() == 1
    assert ui.get_settings_cards()[0].title == "alpha"


@pytest.mark.parametrize("route", ["all", "target", "peer", "target-invalid", "all-invalid", "reinstall"])
def test_settings_sync_without_source_edit_retires_and_restores_once(host, monkeypatch, qtbot, route):
    from drifox_zero.kernel import get_reloader_registry

    pm, svc, path, _, _, caps = host
    disabled = set()
    monkeypatch.setattr(pm, "_get_disabled_set", disabled.copy)
    svc._agent_manager = None
    write(path, _manifest())
    other = pm._SYSTEM_PLUGIN_DIR / "peer" / ".drifox-plugin/plugin.json"
    other.parent.mkdir(parents=True)
    write(other, '{"name":"peer","capabilities":[]}')
    assert len(pm.rescan(load_ui=False)["added"]) == 2
    calls = []
    get_reloader_registry().register("skills", lambda ctx: calls.append(ctx.plugin is not None) or True)
    get_reloader_registry().register("commands", lambda ctx: True)
    old = caps.build_pool(surface="ui", plugin=_NAME, host=None)
    saved = old["process.start"]
    retired = []
    old.on_dispose(lambda: retired.append(1))

    def apply():
        if route.startswith("all"):
            svc.reload_plugin_subsystems()
        elif route == "reinstall" and disabled:
            svc._do_single_reload("__NEW__", _NAME)
        else:
            svc._do_single_reload(_NAME if route.startswith("target") else "peer", "commands")

    if route.endswith("-invalid"):
        write(path, '{"name":')
    disabled.add(_NAME)
    apply()
    apply()
    assert retired == [1] and calls == [False]
    with pytest.raises(CapabilityDenied):
        saved()
    disabled.clear()
    if route.endswith("-invalid"):
        # 清单尚未修复时，解除禁用不能使旧权限重新生效，也不能试载磁盘上的新代码。
        svc.reload_plugin_subsystems()
        assert calls == [False]
        assert caps.resolve_declared(_NAME) == frozenset()
        write(path, _manifest())
    apply()
    qtbot.waitUntil(lambda: len(calls) >= 2, timeout=1000)
    assert calls == [False, True]
    assert caps.build_pool(surface="ui", plugin=_NAME, host=None)["process.start"]() == "ok"
    with pytest.raises(CapabilityDenied):
        saved()


def test_override_policy_change_reselects_existing_sources(host, monkeypatch):
    pm, _, path, _, _, _ = host
    write(path, _manifest())
    alternate = pm._app_data_dir / "plugins" / _NAME / ".drifox-plugin/plugin.json"
    alternate.parent.mkdir(parents=True)
    write(alternate, _manifest("bravo"))
    monkeypatch.setattr(pm, "_allow_user_override", lambda: False)
    assert pm.rescan(load_ui=False)["added"][0].plugin_type == "system"
    monkeypatch.setattr(pm, "_allow_user_override", lambda: True)
    assert pm.rescan(load_ui=False)["changed"][0].plugin_type == "user"
    monkeypatch.setattr(pm, "_allow_user_override", lambda: False)
    assert pm.rescan(load_ui=False)["changed"][0].plugin_type == "system"


@pytest.mark.parametrize("initially_disabled", [True, False])
def test_full_scan_after_targeted_settings_change_does_not_skip_reversal(host, monkeypatch, initially_disabled):
    pm, svc, path, _, _, _ = host
    disabled = {_NAME} if initially_disabled else set()
    monkeypatch.setattr(pm, "_get_disabled_set", disabled.copy)
    svc._agent_manager = None
    write(path, _manifest())
    assert pm.rescan(load_ui=False)["added"]
    disabled.symmetric_difference_update({_NAME})
    svc._reload_single_plugin(_NAME, "__manifest__")
    assert pm.get_plugin(_NAME).disabled_by_user is not initially_disabled
    disabled.symmetric_difference_update({_NAME})
    svc.reload_plugin_subsystems()
    assert pm.get_plugin(_NAME).disabled_by_user is initially_disabled


def test_settings_read_failure_keeps_last_disabled_policy(host, monkeypatch):
    from plugins.foundation.utils.config import Settings

    pm, _, path, _, _, caps = host
    write(path, _manifest())
    with monkeypatch.context() as patch:
        patch.setattr(pm, "_get_disabled_set", lambda: {_NAME})
        assert pm.rescan(load_ui=False)["added"]
    assert pm.get_plugin(_NAME).disabled_by_user

    def unavailable():
        raise RuntimeError("同步中")

    monkeypatch.setattr(Settings, "get_instance", unavailable)
    assert not pm.sync_disabled_gates()
    assert pm.get_plugin(_NAME).disabled_by_user
    assert caps.resolve_declared(_NAME) == frozenset()


def test_malformed_api_version_cannot_expand_permissions_on_reload(host):
    pm, _, path, _, _, caps = host
    write(path, json.dumps({"name": _NAME, "api_version": 2}))
    assert pm.rescan_plugin(_NAME)
    for api in ("2", True, {}, [2]):
        write(path, json.dumps({"name": _NAME, "api_version": api}))
        assert pm.rescan_plugin(_NAME)
        assert any("capabilities" in w for w in pm.get_plugin(_NAME).manifest_warnings)
        assert caps.build_pool(surface="ui", plugin=_NAME, host=None).status("process.start") == "undeclared"
    # 合法旧版插件仍能使用兼容授权，显式清单则继续按列表裁剪。
    write(path, json.dumps({"name": _NAME}))
    assert pm.rescan_plugin(_NAME)
    assert caps.build_pool(surface="ui", plugin=_NAME, host=None)["process.start"]() == "ok"
    write(path, json.dumps({"name": _NAME, "api_version": "2", "capabilities": ["session.read"]}))
    assert pm.rescan_plugin(_NAME)
    assert caps.build_pool(surface="ui", plugin=_NAME, host=None).declared() == {"session.read"}


@pytest.mark.parametrize("body", ["{", '{"api_version":"2"}', "x" * (256 * 1024 + 1)], ids=["broken", "api", "size"])
def test_invalid_early_ui_manifest_keeps_empty_grants(host, body):
    from plugins.extension_host.capabilities.resolve import _early_ui_grants

    pm, _, path, *_ = host
    pm._initialized = False
    write(path, body)
    namespace = {"__file__": str(path.parents[1] / "ui/__init__.py")}
    assert _early_ui_grants(_NAME, namespace) == {"declared": frozenset()}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="需要 POSIX 命名管道")
def test_manifest_swapped_to_fifo_at_open_fails_without_waiting(tmp_path, monkeypatch):
    from plugins.extension_host.managers.plugin_manager import _manifest_bytes

    path = tmp_path / "plugin.json"
    write(path, "{}")
    original_open = os.open

    def swap_at_open(name, flags, *args, **kwargs):
        if os.fspath(name) == str(path):
            path.unlink()
            os.mkfifo(path)
            assert flags & os.O_NONBLOCK  # 若回归，立即报错以免测试挂住
        return original_open(name, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", swap_at_open)
        with pytest.raises(OSError, match="普通文件"):
            _manifest_bytes(path)


@pytest.mark.parametrize("kind", ["file", "directory", "oversize", "pipe"])
def test_discovery_and_entry_guard_share_manifest_limits(tmp_path, kind, monkeypatch):
    from drifox_zero.contracts.manifest_schema import read_manifest_module_prefixes
    from plugins.extension_host.managers.plugin_manager import _load_manifest_file

    path = tmp_path / ".drifox-plugin/plugin.json"
    path.parent.mkdir()
    source = '{"name":"test","module_prefixes":["demo"]}'
    write(path, source)
    assert read_manifest_module_prefixes(tmp_path) == ["demo"]
    if kind == "oversize":
        write(path, source + " " * (256 * 1024))
    elif kind == "pipe":
        if not hasattr(os, "mkfifo"):
            pytest.skip("当前环境不支持命名管道")
        path.unlink()
        os.mkfifo(path)
        monkeypatch.setattr(type(path), "read_text", lambda *a, **kw: pytest.fail("不应打开管道"))
    else:
        item = path if kind == "file" else path.parent
        peer = item.rename(tmp_path / "redirect")
        try:
            item.symlink_to(peer, target_is_directory=kind == "directory")
        except OSError:
            pytest.skip("当前环境不支持符号链接")
    assert _load_manifest_file(path) is None
    assert read_manifest_module_prefixes(tmp_path) == []
