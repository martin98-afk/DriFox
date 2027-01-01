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
    reg.register(parse_config_schema("demo-p4", {"title": "动效", "fields": [
        dict(key="fps", type="number", label="帧率", min=1, max=60, default="12"),
        dict(key="wave", type="bool", label="波纹", default=True),
        dict(key="color", type="select", label="颜色", options=["blue", "red"], default="red"),
        dict(key="title", type="text", label="标题", default="Hello"),
        dict(key="password", type="password", label="凭证", default="PRIVATE"),
        dict(key="url", type="text", label="地址", default="PRIVATE"),
        dict(key="internal", type="number", hidden=True, default=9),
        dict(key="bound", type="bool", env="DEMO_P4_ENV"),
    ]}))
    bus = Mock()
    monkeypatch.setattr(service, "event_bus", lambda: bus)
    yield cfg, bus
    reg.unregister_plugin("demo-p4")


def test_read_app_and_compare_before_writing(env):
    cfg, _ = env
    row = service.inspect_settings(query="回车换行")["items"][0]
    assert row["key"] == "ctrl_enter_send" and row["value"] is False
    assert service.inspect_settings(query="深色模式")["items"][0]["options"] == ["auto", "light", "dark"]
    assert service.inspect_settings(query="通知声音")["items"][0]["labels"]["glass"]
    assert service.inspect_settings(query="ai_capability_management")["total"] == 0
    assert service.inspect_settings()["has_more"]
    assert service.inspect_settings(page=2)["items"]
    receipt = service.configure(key="ctrl_enter_send", expected=False, value=True)
    assert receipt["changed"] and json.loads(cfg.file.read_bytes())["General"]["CtrlEnterSend"] is True
    assert not service.configure(key="ctrl_enter_send", expected=True, value=True)["changed"]
    with pytest.raises(ValueError, match="已变化"):
        service.configure(key="ctrl_enter_send", expected=False, value=False)
    for key, value in [("ctrl_enter_send", 0), ("ui_music_volume", 101), ("ui_chat_width", "huge"),
                       ("ai_capability_management", False), ("llm_desktop_automation_enabled", True)]:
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
    assert dict(plugin=plugin, title="动效", available=4) in items
    result = service.inspect_settings(plugin=plugin)
    assert {r["key"] for r in result["items"]} == {"fps", "wave", "color", "title"}
    assert "PRIVATE" not in json.dumps(result)
    form = PluginConfigForm(plugin)
    qtbot.addWidget(form)
    store = PluginConfigStore()
    for key, old, new in (("wave", True, False), ("fps", 12, 24), ("title", "Hello", "你好"), ("color", "red", "blue")):
        result = service.configure(plugin=plugin, key=key, expected=old, value=new)
        assert result["changed"] and result["value"] == new
        bus.publish.assert_called_with("plugin.config.changed", plugin_name=plugin, key=key, keys=(key,))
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
        ("fps", 12, 30), ("fps", 17, 61), ("color", "red", "invalid"), ("wave", True, 1),
        ("password", "PRIVATE", "x"), ("internal", 9, 3), ("bound", False, True), ("url", "PRIVATE", "x"),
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
