"""对话助手的桌面感知、配置保存和操作边界。"""

import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import Qt

from plugins.extension_host.contracts.plugin_config import parse_config_schema
from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
from plugins.foundation.utils.config import Settings
from plugins.qt_frontend.capabilities import assistant_settings as service
from plugins.qt_frontend.capabilities import tool_core
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.cards.settings.plugin_config_form import PluginConfigForm

manage = import_module("plugins.capability-manager.tools.manage")
desktop = import_module("plugins.system-diagnostics.tools.desktop")


@pytest.fixture
def env(tmp_path, monkeypatch, qapp):
    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg, "file", tmp_path / "app.config")
    monkeypatch.setattr(cfg, "_baseline", None)
    monkeypatch.setattr(cfg.secret_mode, "value", "none")
    monkeypatch.setattr(cfg.ai_capability_management, "value", True)
    monkeypatch.setattr(cfg.ctrl_enter_send, "value", False)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr("plugins.qt_frontend.capabilities.ui_core._resolve_tab_window", lambda: None)
    reg = PluginConfigRegistry.get_instance()
    reg.register(
        parse_config_schema(
            "demo-p4",
            {
                "title": "动效",
                "fields": [
                    dict(key="fps", type="number", label="帧率", min=1, max=60, default="12"),
                    dict(key="wave", type="bool", label="波纹", default=True),
                    dict(key="color", type="select", label="颜色", options=["blue", "red"], default="red"),
                    dict(key="title", type="text", label="标题", default="Hello"),
                    dict(key="password", type="password", label="凭证", default="PRIVATE"),
                    dict(key="url", type="text", label="地址", default="PRIVATE"),
                    dict(key="internal", type="number", hidden=True, default=9),
                    dict(key="bound", type="bool", env="DEMO_P4_ENV"),
                ],
            },
        )
    )
    bus = Mock()
    monkeypatch.setattr("plugins.extension_host.services.preferences.event_bus", lambda: bus)
    yield cfg, bus
    reg.unregister_plugin("demo-p4")


def test_read_app_and_compare_before_writing(env):
    cfg, _ = env
    row = service.inspect_settings(query="回车换行")["items"][0]
    assert row["key"] == "ctrl_enter_send" and row["value"] is False
    assert service.inspect_settings(query="深色模式")["items"][0]["options"] == ["auto", "light", "dark"]
    assert service.inspect_settings(query="通知声音")["items"][0]["labels"]["glass"]
    assert service.inspect_settings(query="llm_notify_sound")["items"][0]["key"] == "llm_notify_sound"
    assert service.inspect_settings(query="ai_capability_management")["total"] == 0
    assert service.inspect_settings()["has_more"]
    assert (
        service.inspect_settings(**service.inspect_settings()["next"])["items"]
        == service.inspect_settings(page=2)["items"]
    )
    assert service.inspect_settings(page=2)["items"] == service.inspect_settings(page="2")["items"]
    for page in ("-1", "1.5", True, 0):
        with pytest.raises(ValueError):
            service.inspect_settings(page=page)
    receipt = service.configure(key="ctrl_enter_send", expected=False, value=True)
    assert receipt["changed"] and json.loads(cfg.file.read_bytes())["General"]["CtrlEnterSend"] is True
    assert not service.configure(key="ctrl_enter_send", expected=True, value=True)["changed"]
    with pytest.raises(ValueError, match="已变化"):
        service.configure(key="ctrl_enter_send", expected=False, value=False)
    for key, value in [
        ("ctrl_enter_send", 0),
        ("ui_music_volume", 101),
        ("ui_chat_width", "huge"),
        ("ai_capability_management", False),
        ("llm_desktop_automation_enabled", True),
    ]:
        with pytest.raises(ValueError):
            service.configure(key=key, expected=getattr(cfg, key).value, value=value)
    cfg.ai_capability_management.value = False
    assert not service.inspect_settings()["ai_management"]
    with pytest.raises(PermissionError):
        service.configure(key="ctrl_enter_send", expected=True, value=False)


def test_plugin_discovery_commit_notify_and_live_form(env, qtbot):
    _, bus = env
    plugin = "demo-p4"
    items = service.inspect_settings(scope="plugins", query="帧率")["items"]
    assert any(r["plugin"] == plugin and r["available"] == 4 and r["matches"][0]["key"] == "fps" for r in items)
    assert service.inspect_settings(query="帧率")["items"] == items
    result = service.inspect_settings(plugin=plugin)
    assert {r["key"] for r in result["items"]} == {"fps", "wave", "color", "title"}
    assert "PRIVATE" not in json.dumps(result)
    form = PluginConfigForm(plugin)
    qtbot.addWidget(form)
    store = PluginConfigStore()
    for key, old, new in (("wave", True, False), ("fps", 12, 24), ("title", "Hello", "你好"), ("color", "red", "blue")):
        result = service.configure(plugin=plugin, key=key, expected=old, value=new)
        assert result["changed"] and result["value"] == new
        bus.publish.assert_called_with(
            "plugin.config.changed", plugin_name=plugin, key=key, keys=(key,), source="assistant"
        )
    assert not form._rows["wave"].isChecked() and form._rows["fps"].value() == 24
    assert form._rows["title"].text() == "你好" and store.get(plugin, "color") == "blue"
    assert not service.configure(plugin=plugin, key="fps", expected=24, value=24)["changed"]
    assert bus.publish.call_count == 4


def test_plugin_invalid_stale_and_protected_values(env):
    _, bus = env
    plugin = "demo-p4"
    store = PluginConfigStore()
    assert store.set_values(plugin, {"fps": 17})
    for key, old, new in [
        ("fps", 12, 30),
        ("fps", 17, 61),
        ("color", "red", "invalid"),
        ("wave", True, 1),
        ("password", "PRIVATE", "x"),
        ("internal", 9, 3),
        ("bound", False, True),
        ("url", "PRIVATE", "x"),
    ]:
        with pytest.raises(ValueError):
            service.configure(plugin=plugin, key=key, value=new, expected=old)
    with pytest.raises(ValueError):
        store.set_values(plugin, {"fps": 23}, expected={"fps": "12"})
    assert store.get(plugin, "fps") == "17"
    bus.publish.assert_not_called()


def test_numeric_strings_must_be_unambiguous_and_still_match_current_value(env):
    params = {"plugin": "demo-p4", "key": "fps"}
    assert service.inspect_settings(scope="plugins", query="极光 动效 帧率")["total"] >= 1
    assert service.configure(**params, expected="12", value="24")["value"] == 24
    for invalid in ("24.0", "24fps", "1e2", True, 25.0, "061"):
        with pytest.raises(ValueError):
            service.configure(**params, expected="24", value=invalid)
    with pytest.raises(ValueError, match="已变化"):
        service.configure(**params, expected="12", value="30")


def test_model_inventory_uses_runtime_schemas_and_never_exposes_secrets(env, monkeypatch):
    cfg, _ = env
    reg = PluginConfigRegistry.get_instance()
    monkeypatch.setattr(reg, "_schemas", {})
    monkeypatch.setattr(
        cfg.llm_saved_providers,
        "value",
        {"demo": {"name": "Demo", "模型名称": "flash", "API_KEY": "PRIVATE", "API_URL": "PRIVATE"}},
    )
    monkeypatch.setattr(cfg.llm_selected_model, "value", "demo")
    fields = [
        dict(key="active_model", type="model", label="生成模型", default="Studio:chat:v1"),
        dict(key="backup", type="model", label="备用", placeholder="不使用备用模型"),
        dict(key="required", type="model", label="必填", required=True),
        dict(key="internal", type="model", hidden=True, default="PRIVATE"),
        dict(key="bound", type="model", env="DEMO_P4_ENV", default="PRIVATE"),
        dict(key="api_key", type="model", label="密钥", default="PRIVATE"),
        dict(key="broken", type="model", default="https://PRIVATE"),
    ]
    reg.register(parse_config_schema("demo", {"title": "演示", "fields": fields}))
    for query in ("模型", "供应商", "服务商", "找出所有需要配置供应商以及模型的配置", "provider"):
        result = service.inspect_settings(query=query)
        assert result["total"] == 4 and result["app"]["default_model"] == "flash"
        assert result["coverage"]["required_missing"] == 1 and result["coverage"]["complete"]
        assert result["app"]["default_provider"] == "Demo"
        assert "PRIVATE" not in json.dumps(result)
        rows = {r["key"]: r for r in result["items"]}
        assert rows["active_model"]["model"] == "chat:v1" and rows["active_model"]["provider"] == "Studio"
        assert rows["backup"]["status"] == "不使用备用模型" and rows["required"]["status"] == "待配置"
    assert service.inspect_settings(scope="plugins", query="供应商")["total"] == 4
    assert service.inspect_settings(plugin="demo")["items"] == [
        {k: v for k, v in r.items() if k not in ("plugin", "section")} for r in result["items"]
    ]
    with pytest.raises(ValueError):
        service.configure(plugin="demo", key="active_model", expected="Studio:chat:v1", value="abc")


def test_model_profiles_and_next_page_preserve_filter(env, monkeypatch):
    reg = PluginConfigRegistry.get_instance()
    monkeypatch.setattr(reg, "_schemas", {})
    profiles = [{"id": "special", "label": "自选", "model": "Studio:fast", "description": "PRIVATE"}]
    reg.register(
        parse_config_schema(
            "system-subagent",
            {
                "fields": [
                    dict(key="model_profiles", type="textarea", default=json.dumps(profiles)),
                    dict(key="model_top", type="model", default="OLD"),
                    dict(key="tiered_models", type="bool", default=True),
                ]
            },
        )
    )
    result = service.inspect_settings(scope="models")
    assert result["total"] == 1 and result["items"][0]["profile"] == "special"
    assert result["items"][0]["tiered_models"] is True and result["items"][0]["model"] == "fast"
    assert "PRIVATE" not in json.dumps(result) and "OLD" not in json.dumps(result)
    for i in range(43):
        reg.register(parse_config_schema(f"demo-{i}", {"fields": [dict(key="choice", type="model")]}))
    for params in ({"scope": "plugins"}, {"query": "供应商"}):
        first = service.inspect_settings(**params)
        second = service.inspect_settings(**first["next"])
        assert first["has_more"] and not second["has_more"]
        assert len({r["plugin"] for r in first["items"] + second["items"]}) == 44


@pytest.fixture
def model_config(env, monkeypatch):
    cfg, _ = env
    reg = PluginConfigRegistry.get_instance()
    monkeypatch.setattr(reg, "_schemas", {})
    monkeypatch.setattr(
        cfg.llm_saved_providers,
        "value",
        {
            "demo": {
                "provider_name": "MiniMax",
                "模型名称": "DeepSeek-Flash",
                "模型列表": ["DeepSeek-Flash", "Disabled"],
                "模型关闭列表": ["Disabled"],
                "API_KEY": "PRIVATE",
            },
            "demo2": {"provider_name": "MiniMax", "模型名称": "Other", "模型列表": ["Other"]},
        },
    )
    for name in ("demo-review", "demo-title"):
        reg.register(
            parse_config_schema(
                name,
                {
                    "title": name,
                    "fields": [
                        dict(key="choice", type="model", label="模型"),
                        dict(key="visible", type="bool", default=True),
                        dict(key="private", type="model", hidden=True, default="PRIVATE"),
                    ],
                },
            )
        )
    reg.register(
        parse_config_schema(
            "system-subagent",
            {
                "fields": [
                    dict(key="model_profiles", type="textarea"),
                    dict(key="model_top", type="model"),
                    dict(key="subagent_model", type="model"),
                    dict(key="tiered_models", type="bool", default=False),
                ]
            },
        )
    )
    store = PluginConfigStore()
    profiles = {
        "profiles": [
            {"id": "special", "label": "自选", "description": "保留说明", "extra": 1, "model": ""},
            {"id": "top", "label": "顶级", "model": "MiniMax #2:Other"},
        ],
        "version": 2,
    }
    assert store.set_values("system-subagent", {"model_profiles": json.dumps(profiles)})
    return cfg, store, profiles


def test_bulk_model_switch_validates_and_preserves_profiles(model_config):
    cfg, store, profiles = model_config
    result = service.inspect_settings(scope="model_options", query="minimax的deepseekflash")
    assert result["total"] == 1
    value = result["items"][0]["value"]
    assert value == "MiniMax:DeepSeek-Flash"
    options = service.inspect_settings(scope="model_options")
    assert "PRIVATE" not in str(options) and "Disabled" not in str(options)
    assert "MiniMax #2:Other" in str(options)
    initial = service.inspect_settings(scope="models")
    assert initial["total"] == 5 and "保留说明" not in str(initial)
    params = {"key": "plugin_models", "expected": initial["revision"]}
    for bad in ("MiniMax:Disabled", "Missing:Flash", "", "MiniMax:Other"):
        with pytest.raises(ValueError):
            service.configure(**params, value=bad)
    assert not store.get("demo-review", "choice")
    updated = service.configure(**params, value=value)
    assert updated["verified"] == updated["changed"] == 5
    assert all(r["value"] == value for r in service.inspect_settings(scope="models")["items"])
    for row in profiles["profiles"]:
        row["model"] = value
    assert json.loads(store.get("system-subagent", "model_profiles")) == profiles
    assert store.get("system-subagent", "model_top") == value
    assert not store.get("system-subagent", "tiered_models")
    assert store.get("demo-review", "private") == "PRIVATE"
    assert store.get("demo-title", "visible")
    assert not service.configure(key="plugin_models", expected=updated["revision"], value=value)["changed"]
    with pytest.raises(ValueError, match="设置已变化"):
        service.configure(**params, value="MiniMax #2:Other")
    cfg.ai_capability_management.value = False
    with pytest.raises(PermissionError):
        service.configure(key="plugin_models", expected=updated["revision"], value="MiniMax #2:Other")
    assert "change" not in service.inspect_settings(scope="models")


def test_bulk_checks_every_page_and_skips_no_profiles(model_config):
    _, store, _ = model_config
    reg = PluginConfigRegistry.get_instance()
    reg.register(parse_config_schema("many", {"fields": [dict(key=f"model_{i}", type="model") for i in range(34)]}))
    first = service.inspect_settings(scope="models")
    last = service.inspect_settings(**first["next"])
    assert first["revision"] == last["revision"] and not last["has_more"]
    assert store.set_values("many", {"model_33": "MiniMax #2:Other"})
    with pytest.raises(ValueError, match="设置已变化"):
        service.configure(key="plugin_models", expected=first["revision"], value="MiniMax:DeepSeek-Flash")
    assert not store.get("demo-review", "choice")
    current = service.inspect_settings(scope="models")
    result = service.configure(key="plugin_models", expected=current["revision"], value="MiniMax:DeepSeek-Flash")
    assert result["verified"] == current["total"] == 39
    assert store.get("many", "model_33") == "MiniMax:DeepSeek-Flash"


def test_add_profile_preserves_metadata_and_switch(model_config):
    cfg, store, profiles = model_config
    name = "system-subagent"
    inventory = service.inspect_settings(scope="models", plugin=name)
    assert service.inspect_settings(query="子代理等级")["revision"] == inventory["revision"]
    params = dict(
        plugin=name,
        key="add_model_profile",
        expected=inventory["revision"],
        value="MiniMax:DeepSeek-Flash",
        label="编码",
        description="前端实现",
        profile="coding",
    )
    before = store.get(name, "model_profiles")
    for override in (dict(value="Demo:bad"), dict(profile="top"), dict(profile="bad id"), dict(expected="")):
        with pytest.raises(ValueError):
            service.configure(**(params | override))
        assert store.get(name, "model_profiles") == before
    receipt = service.configure(**params)
    assert receipt["added"]["profile"] == "coding" and not receipt["added"]["tiered_models"]
    stored = json.loads(store.get(name, "model_profiles"))
    assert stored["profiles"].pop() == dict(id="coding", label="编码", description="前端实现", model=params["value"])
    assert stored == profiles
    with pytest.raises(ValueError):
        service.configure(**(params | dict(profile="another")))
    assert not store.get(name, "tiered_models")
    cfg.ai_capability_management.value = False
    assert "add_profile" not in service.inspect_settings(scope="models", plugin=name)
    with pytest.raises(PermissionError):
        service.configure(**params)


def test_individual_profile_and_plugin_scope(model_config):
    _, store, _ = model_config
    value = "MiniMax:DeepSeek-Flash"
    receipt = service.configure(
        plugin="system-subagent", key="model_profiles", profile="special", expected="", value=value
    )
    assert receipt["verified"] == 1 and not store.get("system-subagent", "subagent_model")
    assert json.loads(store.get("system-subagent", "model_profiles"))["profiles"][1]["model"] == "MiniMax #2:Other"
    scoped = service.inspect_settings(scope="models", plugin="demo-title")
    assert (
        service.configure(plugin="demo-title", key="plugin_models", expected=scoped["revision"], value=value)[
            "verified"
        ]
        == 1
    )
    assert store.get("demo-title", "choice") == value and not store.get("demo-review", "choice")
    assert service.configure(plugin="demo-title", key="choice", expected=value, value="")["verified"] == 1
    assert store.get("demo-title", "choice") == ""


def test_model_batch_reports_partial_failure_and_stops(model_config, monkeypatch):
    _, store, _ = model_config
    initial = service.inspect_settings(scope="models")
    write = PluginConfigStore.set_values

    def conflict(self, plugin, values, **kwargs):
        if plugin == "demo-title":
            write(self, plugin, {"choice": "MiniMax #2:Other"})
        return write(self, plugin, values, **kwargs)

    monkeypatch.setattr(PluginConfigStore, "set_values", conflict)
    with pytest.raises(RuntimeError, match="demo-title.*demo-review"):
        service.configure(key="plugin_models", expected=initial["revision"], value="MiniMax:DeepSeek-Flash")
    assert store.get("demo-review", "choice") == "MiniMax:DeepSeek-Flash"
    assert store.get("demo-title", "choice") == "MiniMax #2:Other"
    assert not store.get("system-subagent", "subagent_model")


def test_no_ambient_desktop_authority():
    assert tool_core._desktop_configure(None, SimpleNamespace(plugin="other")) is None
    assert tool_core._desktop_inspect(None, SimpleNamespace(plugin="other")) is None
    fn = Mock()
    ctx = {"capabilities": {"service.qt_frontend:desktop_configure": fn, "service.qt_frontend:desktop_inspect": fn}}
    assert not desktop._ui(dict(ctx, is_subagent_call=True)).success
    for name in ("manage_settings", "manage_capabilities", "drifox_settings"):
        assert not manage._configure(dict(ctx, denied_tools={name})).success
    assert not manage._configure(dict(ctx, is_subagent_call=True)).success
    fn.assert_not_called()


def test_ctrl_enter_and_default_keys(env, qtbot):
    cfg, _ = env
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("test")
    sent = []
    edit.sendMessageRequested.connect(lambda: sent.append("send"))
    edit.sendMessageInverseRequested.connect(lambda: sent.append("inverse"))
    qtbot.keyClick(edit, Qt.Key_Return)
    qtbot.keyClick(edit, Qt.Key_Return, Qt.ControlModifier)
    assert sent == ["send", "inverse"]
    service.configure(key="ctrl_enter_send", expected=False, value=True)
    qtbot.keyClick(edit, Qt.Key_Return)
    assert "\n" in edit.toPlainText() and len(sent) == 2
    qtbot.keyClick(edit, Qt.Key_Return, Qt.ControlModifier)
    qtbot.keyClick(edit, Qt.Key_Return, Qt.ControlModifier | Qt.ShiftModifier)
    assert sent == ["send", "inverse"] * 2


def test_host_enforces_grant_and_emits_only_current_control_tokens(env, monkeypatch):
    from plugins.qt_frontend.dependencies import ui_settings

    cfg, bus = env
    notify = Mock()
    params = dict(plugin="demo-p4", key="fps", expected=12, value=20, choices=Mock(), observe=notify)
    monkeypatch.setattr(cfg.ai_capability_management, "value", False)
    with pytest.raises(PermissionError):
        ui_settings.configure_assistant_v1(**params)
    monkeypatch.setattr(cfg.ai_capability_management, "value", True)
    monkeypatch.setattr(cfg, "_closing", True, raising=False)
    with pytest.raises(RuntimeError):
        ui_settings.configure_assistant_v1(**params)
    monkeypatch.setattr(cfg, "_closing", False)
    notify.assert_not_called()
    bus.publish.assert_not_called()
    form = ui_settings.form_description_v1("demo-p4")
    revision = next(row["revision"] for row in form["fields"] if row["key"] == "fps")
    ui_settings.configure_assistant_v1(**params)
    notify.assert_called_once_with("demo-p4", form["generation"], "fps", revision, 20)
    params["choices"].assert_not_called()


def test_model_choices_omit_private_and_disabled_values(model_config):
    from plugins.qt_frontend.dependencies import model_selection

    cfg, _, _ = model_config
    cfg.llm_saved_providers.value["demo"]["模型列表"].extend(["sk-private", "https://private.example", "token:hidden"])
    assert model_selection.assistant_model_choices_v1() == ["MiniMax:DeepSeek-Flash", "MiniMax #2:Other"]


@pytest.mark.parametrize("flag", ["_suppress_save_reason", "_closing", "_closing_down"])
def test_app_write_blocked_during_sync_or_exit(env, monkeypatch, flag):
    from plugins.qt_frontend.capabilities.frontend_binding import _Connection

    cfg, _ = env
    monkeypatch.setattr(cfg, flag, True, raising=False)
    write = Mock()
    ready = {"config.read": lambda k: getattr(cfg, k).value, "config.write": write}
    link = _Connection(ready, None, False, features=ready)
    with pytest.raises(RuntimeError, match="同步"):
        service.configure(key="ctrl_enter_send", expected=False, value=True)
    with pytest.raises(RuntimeError, match="同步"):
        link.desktop("settings.set", key="ui_music_volume", expected=cfg.ui_music_volume.value, value=20)
    write.assert_not_called()
    assert cfg.ctrl_enter_send.value is False


def test_host_requires_local_writer_and_rechecks_before_apply(env, monkeypatch):
    from plugins.extension_host.services import app_settings
    from plugins.qt_frontend.dependencies import ui_settings

    cfg, _ = env
    params = dict(key="ctrl_enter_send", expected=False, value=True, choices=Mock(), observe=Mock())
    with pytest.raises(PermissionError, match="桌面"):
        ui_settings.configure_assistant_v1(**params)
    apply = Mock()
    with pytest.raises(RuntimeError, match="回读"):
        ui_settings.configure_assistant_v1(**params, apply_app=apply)
    apply.assert_called_once_with("ctrl_enter_send", False, True)
    apply.reset_mock()
    original = app_settings._validate

    def revoke(*args):
        original(*args)
        cfg.ai_capability_management.value = False

    monkeypatch.setattr(app_settings, "_validate", revoke)
    with pytest.raises(PermissionError, match="AI"):
        ui_settings.configure_assistant_v1(**params, apply_app=apply)
    apply.assert_not_called()


def test_app_numeric_and_failed_save_restore(env, monkeypatch):
    cfg, _ = env
    monkeypatch.setattr(cfg.ui_music_volume, "value", 30)
    for expected in [True, "030", "30.0", "30%"]:
        with pytest.raises(ValueError):
            service.configure(key="ui_music_volume", expected=expected, value="40")
    receipt = service.configure(key="ui_music_volume", expected="30", value="40")
    assert receipt["value"] == 40 and receipt["before"] == 30
    monkeypatch.setattr(cfg, "save", Mock(side_effect=OSError("disk")))
    with pytest.raises(OSError):
        service.configure(key="ui_music_volume", expected=40, value=50)
    assert cfg.ui_music_volume.value == 40


def test_desktop_rechecks_bound_reader_and_connection(env):
    from plugins.qt_frontend.capabilities.frontend_binding import _Connection

    write = Mock(return_value=True)
    params = dict(key="ui_music_volume", expected=40, value=1)

    def connect(reader):
        ready = {"config.read": reader, "config.write": write}
        return _Connection(ready, None, False, features=ready)

    def reader(*values):
        pending = iter(values)
        return lambda key: next(pending) if key == params["key"] else None

    with pytest.raises(ValueError, match="重新读取"):
        connect(reader(40, 41)).desktop("settings.set", **params)
    with pytest.raises(ValueError):
        connect(lambda key: False).desktop("settings.set", key="ctrl_enter_send", expected=False, value=True)
    with pytest.raises(TypeError):
        connect(reader()).desktop("settings.set", **params, fields_by_group={})

    def retire(key):
        if key == params["key"]:
            link.retire()
            return 40

    link = connect(retire)
    with pytest.raises(RuntimeError, match="退出"):
        link.desktop("settings.set", **params)
    write.assert_not_called()
    with pytest.raises(RuntimeError, match="回读"):
        connect(reader(40, 40, True)).desktop("settings.set", **params)
    write.assert_called_once_with("ui_music_volume", 1)


def test_app_appearance_refresh_only_after_valid_change(env, monkeypatch):
    from plugins.qt_frontend.utils import design_tokens, theme_mode

    cfg, _ = env
    monkeypatch.setattr(cfg.ui_font_size, "value", "2")
    monkeypatch.setattr(cfg.ui_theme_mode, "value", "auto")
    invalidate = Mock()
    mode = Mock(side_effect=lambda value: cfg.set(cfg.ui_theme_mode, value, save=True))
    refresh = Mock()
    monkeypatch.setattr(design_tokens, "invalidate_font_cache", invalidate)
    monkeypatch.setattr(theme_mode, "set_mode", mode)
    monkeypatch.setattr(service, "_refresh_windows", refresh)
    with pytest.raises(ValueError):
        service.configure(key="ui_theme_mode", expected="auto", value="invalid")
    assert not service.configure(key="ui_font_size", expected="2", value="2")["changed"]
    refresh.assert_not_called()
    service.configure(key="ui_font_size", expected="2", value="3")
    invalidate.assert_called_once_with()
    service.configure(key="ui_theme_mode", expected="auto", value="dark")
    mode.assert_called_once_with("dark")
    assert refresh.call_count == 2
