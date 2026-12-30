"""能力管理：静态目录、重启、组开关与真实智能体目录。"""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

page = import_module("plugins.capability-manager.ui.page")
ROOT = Path(__file__).resolve().parents[2] / "plugins"


def test_catalog_never_executes_disabled_module(tmp_path):
    folder = tmp_path / "tools"
    folder.mkdir()
    (folder / "sample.py").write_text(
        'raise RuntimeError("不要执行")\n'
        "def register(registry):\n"
        '    registry.register("example", {"description":"查文档"}, cn_name="示例")\n',
        encoding="utf8",
    )
    tool = SimpleNamespace(path=tmp_path, version="1")
    items = page.ToolCatalog(tmp_path / "cache").items(tool, [], False, set())
    assert items[0]["label"] == "示例"
    assert items[0]["detail"] == "查文档"


def test_catalog_after_restart(tmp_path):
    plugin = SimpleNamespace(path=tmp_path, version="1")
    params = {"properties": {"path": {"type": "string", "description": "文件名"}}, "required": ["path"]}
    reg = SimpleNamespace(
        name="read", display_cn_name="读取", description="读取文件", schema={"function": {"parameters": params}}
    )
    cache = tmp_path / "cache"
    page.ToolCatalog(cache).items(plugin, [reg], True, set())
    result = page.ToolCatalog(cache).items(plugin, [], False, set())
    assert result[0]["params"][0]["required"] is True
    assert result[0]["detail"] == "读取文件"
    plugin.version = "2"
    assert page.ToolCatalog(cache).items(plugin, [], False, set()) == []


@pytest.mark.parametrize("tab,folder", [("agents", "system-agents"), ("tools", "system-web")])
def test_group_keeps_item_preferences(qapp, tmp_path, tab, folder):
    pm = MagicMock()
    pm.list_plugins.return_value = [
        SimpleNamespace(
            name=folder, path=ROOT / folder, version="1", is_system=True, description="说明", components={tab: True}
        )
    ]
    pm.is_enabled.return_value = True
    pm.is_component_enabled.return_value = False
    pm.disabled_items.return_value = ["websearch"] if tab == "tools" else ["build"]
    with (
        patch.object(page.CapabilityPage, "_create_view"),
        patch.object(page.CapabilityPage, "load"),
        patch.object(page, "plugin_catalog", pm),
        patch.object(page.CapabilityPage, "_component_switches", return_value=pm),
        patch("plugins.extension_host.host.PluginHostService.get_instance"),
        patch("plugins.tool_runtime.toolkit._ensure_plugin_tools_loaded"),
    ):
        panel = page.CapabilityPage()
        panel._view = None
        panel.catalog = page.ToolCatalog(tmp_path)
        group = panel.payload(tab)["groups"][0]
        assert not group["checked"]
        entries = {item["id"]: item for item in group["items"]}
        assert any(x["checked"] for x in entries.values())
        assert not entries[pm.disabled_items.return_value[0]]["checked"]
        if tab == "agents":
            assert entries["build"]["help"]
            assert entries["build"]["label"] == "编写代码"
            assert entries["build"]["key"] == "item:system-agents:agents:build"
        else:
            assert entries["websearch"]["params"]
        panel.write_value(group["items"][0]["key"], "true")
        pm.set_component_enabled.assert_not_called()
        pm.set_item_enabled.assert_not_called()
        panel._reload.stop()
        panel.deleteLater()


def test_overview_reads_declared_host_services(qtbot, monkeypatch):
    from plugins.extension_host.managers.plugin_manager import PluginManager

    monkeypatch.setattr(PluginManager, "is_initialized", lambda self: True)
    monkeypatch.setattr(PluginManager, "get_mcp_servers", lambda self: [{"name": "demo"}])
    monkeypatch.setattr(page.CapabilityPage, "_create_view", lambda self: setattr(self, "_view", None))
    monkeypatch.setattr(page.CapabilityPage, "load", lambda self: None)
    with patch("plugins.tool_runtime.toolkit._ensure_plugin_tools_loaded"):
        panel = page.CapabilityPage()
        qtbot.addWidget(panel)
        overview = panel.payload("overview")
    for tab in ("agents", "tools", "mcp"):
        assert "items" in overview[tab], overview[tab]
    assert [item["label"] for item in overview["mcp"]["items"]] == ["demo"]


def test_close_and_reload(qtbot, monkeypatch, tmp_path):
    from PyQt5.QtCore import QObject, pyqtSignal

    class Host(QObject):
        plugin_changed = pyqtSignal(dict)

    host = Host()
    monkeypatch.setattr(page.CapabilityPage, "_create_view", lambda self: setattr(self, "_view", None))
    monkeypatch.setattr(page.CapabilityPage, "load", lambda self: None)
    with patch("plugins.extension_host.host.PluginHostService.get_instance", return_value=host):
        panel = page.CapabilityPage()
    qtbot.addWidget(panel)
    from plugins.tool_runtime.runtime import capability_learning
    from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsPageBridge

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    bridge = SettingsPageBridge(panel)
    assert '"total": 0' in bridge.detail("learning", "{}")
    assert not capability_learning._db_path().exists()
    with qtbot.waitSignal(panel.closed, timeout=500):
        panel.run_action("capability:close")
    notify = MagicMock()
    monkeypatch.setattr(panel, "call_js", notify)
    monkeypatch.setattr(panel, "isVisible", lambda: True)
    for _ in range(3):
        host.plugin_changed.emit({})
    qtbot.waitUntil(lambda: notify.called, timeout=1200)
    notify.assert_called_once_with("refreshCapabilities")
    monkeypatch.setattr(panel, "isVisible", lambda: False)
    panel._skills_cache = [1]
    host.plugin_changed.emit({})
    assert panel._skills_cache is None
    assert not panel._reload.isActive()


def test_hook_editor_routes_to_inline_form_without_qt_hook_edit_card(monkeypatch):
    """回归：HookEditCard 类已被删除，编辑/添加不得再 import 它抛 ImportError"""
    from plugins.qt_frontend.widgets.cards.global_card_controller import GlobalCardController

    class FakeOwner:
        def __init__(self):
            self.calls = []

        def open_hook_editor(self, hook_id="", hook_data=None):
            self.calls.append((hook_id, hook_data))

    owner = FakeOwner()
    ctrl = GlobalCardController.__new__(GlobalCardController)
    monkeypatch.setattr(ctrl, "_ability_owner", lambda: owner)

    ctrl._show_hook_edit_card("h_1", {"id": "h_1"})
    ctrl._show_hook_add_card()

    assert owner.calls == [("h_1", {"id": "h_1"}), ("", {})]


def test_hook_form_save_and_reopen_roundtrip(qapp, tmp_path, monkeypatch):
    """保存内嵌表单后能被 HookManager 落盘，并且再次打开读到最新内容"""
    import json

    hm_file = tmp_path / "hooks.json"
    hm_file.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {
                                    "id": "hk_unit_1",
                                    "type": "command",
                                    "command": "echo initial-val",
                                    "enabled": True,
                                    "statusMessage": "初始名称",
                                }
                            ],
                        }
                    ]
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    from plugins.conversation_engine.core.hooks.hook_manager import HookManager

    hm = HookManager()
    hm.reload_global_hooks(str(hm_file))

    fake_ctrl = MagicMock()
    fake_ctrl._tab_manager.backend.hook_manager = hm

    with (
        patch.object(page.CapabilityPage, "_create_view"),
        patch.object(page.CapabilityPage, "load"),
        patch("plugins.extension_host.host.PluginHostService.get_instance"),
        patch.object(page.CapabilityPage, "refresh"),
        patch("plugins.qt_frontend.widgets.cards.global_card_controller.get_global_card_controller", return_value=fake_ctrl),
    ):
        panel = page.CapabilityPage()
        panel.payload("hooks")
        bridge = panel.hookListCard
        assert bridge._hook_manager is hm
        bridge._hooks_config_file = hm_file

        raw_before = panel._hook_form(json.dumps({"mode": "load", "id": "hk_unit_1"}))
        assert raw_before["body"] == "echo initial-val"
        assert raw_before["statusMessage"] == "初始名称"
        assert isinstance(raw_before.get("tools"), list)

        saved = panel._hook_form(
            json.dumps(
                {
                    "mode": "save",
                    "id": "hk_unit_1",
                    "event": "PostToolUse",
                    "type": "command",
                    "body": "echo updated-val",
                    "matcher": "Bash|Edit",
                    "statusMessage": "更新后名称",
                    "commandWindows": "",
                    "enabled": True,
                }
            )
        )
        assert saved.get("ok") is True, saved

        raw_after = panel._hook_form(json.dumps({"mode": "load", "id": "hk_unit_1"}))
        assert raw_after["body"] == "echo updated-val"
        assert raw_after["event"] == "PostToolUse"
        assert raw_after["matcher"] == "Bash|Edit"
        assert raw_after["statusMessage"] == "更新后名称"

        created = panel._hook_form(
            json.dumps(
                {
                    "mode": "save", "id": "", "event": "BuildSystemPrompt", "type": "prompt",
                    "body": "提示词正文 <custom_tag>", "matcher": "", "statusMessage": "新建提示",
                }
            )
        )
        assert created.get("ok") is True and created["id"]
        loaded_new = panel._hook_form(json.dumps({"mode": "load", "id": created["id"]}))
        assert loaded_new["type"] == "prompt"
        assert loaded_new["body"] == "提示词正文 <custom_tag>"
        assert panel.hookListCard is bridge
        bridge.showAddHookCard.emit()
        fake_ctrl._show_hook_add_card.assert_called_once_with()

        panel._reload.stop()
        panel.deleteLater()


def test_hook_matcher_tools_use_claude_style_and_skip_mcp(monkeypatch):
    """匹配条件多选候选：Claude 风格工具名（与 hook 上下文 tool_name 一致），MCP 工具不进候选"""
    from plugins.tool_runtime.toolkit.registry import ToolRegistry
    from plugins.tool_runtime.toolkit.tool_name_mapper import ToolNameMapper

    fake_regs = [SimpleNamespace(name=n) for n in ("bash", "multi_edit", "mcp__fs__read")]
    fake_registry = SimpleNamespace(list=lambda: fake_regs)
    monkeypatch.setattr(ToolRegistry, "get_instance", classmethod(lambda cls: fake_registry))
    claude_names = {"bash": "Bash", "multi_edit": "MultiEdit"}
    monkeypatch.setattr(
        ToolNameMapper,
        "to_claude_style",
        classmethod(lambda cls, name: claude_names.get(name, name)),
    )

    assert page.CapabilityPage._hook_matcher_tools() == ["Bash", "MultiEdit"]


def test_hook_form_js_uses_matcher_chips_and_puts_exec_first_in_detail():
    """静态回归：匹配条件为 chips+自定义正则；详情执行内容排在事件元信息之前"""
    ui_dir = ROOT / "capability-manager" / "ui"
    js = (ui_dir / "view.js").read_text(encoding="utf-8")
    css = (ui_dir / "view.css").read_text(encoding="utf-8")

    assert "hookMatcherPresets" in js and "ca-he-chip" in js
    assert "ca-he-segbtn" in js, "类型切换应为分段按钮，避免 Servo 下拉遮挡"
    assert "ca-he-foot" not in js, "底部重复按钮组已移除，保存固定在页头"

    build = js[js.index("function buildHookDetail") : js.index("function stringType")]
    assert build.index("execCard=el(") < build.index("const ctx=el('section','ca-ctx')")
    assert build.index("dbody.append(execCard)") < build.index("dbody.append(ctx)")
    assert ".ca-exec-top" in css and ".ca-he-chips" in css


def test_loading_and_pin_preferences_do_not_enable_plugins(monkeypatch):
    cfg = SimpleNamespace(
        tool_loading=SimpleNamespace(value="auto"),
        pinned_tools=SimpleNamespace(value=[]),
        ai_capability_state=SimpleNamespace(value={}),
        set=lambda item, value, save: setattr(item, "value", value),
    )
    panel = SimpleNamespace(cfg=cfg, _reload=MagicMock())
    catalog = MagicMock()
    monkeypatch.setattr(page, "plugin_catalog", catalog)
    registry = SimpleNamespace(has=lambda name: name == "wiki")
    monkeypatch.setattr("plugins.tool_runtime.toolkit.registry.ToolRegistry.get_instance", lambda: registry)
    update = page.CapabilityPage.write_value
    update(panel, "tool_loading", "false")
    assert cfg.tool_loading.value == "full"
    update(panel, "tool_loading", "true")
    update(panel, "pin_tool:wiki", "true")
    update(panel, "pin_tool:unknown", "true")
    assert cfg.tool_loading.value == "auto" and cfg.pinned_tools.value == ["wiki"]
    update(panel, "pin_tool:wiki", "false")
    assert cfg.pinned_tools.value == []
    assert not catalog.mock_calls


def test_mcp_deep_link_waits_for_document():
    panel = SimpleNamespace(_view=None, _loading=True, call_js=MagicMock())
    panel._send_pending_mcp_server = lambda: page.CapabilityPage._send_pending_mcp_server(panel)
    page.CapabilityPage.open_mcp_server(panel, "wiki")
    panel.call_js.assert_not_called()
    panel._view, panel._loading = object(), False
    panel._send_pending_mcp_server()
    panel._send_pending_mcp_server()
    panel.call_js.assert_called_once_with("openCapabilityMcp", "wiki")


def test_hide_runtime_plugins_without_tools(tmp_path, monkeypatch):
    pm = MagicMock()
    pm.list_plugins.return_value = [
        SimpleNamespace(name=name, path=tmp_path / name, version="1", is_system=True, description="", components={"tools": True})
        for name in ("python-runtime", "node-runtime", "real")
    ]
    pm.disabled_items.side_effect = lambda name, tab: ["docs"] if name == "real" else []
    monkeypatch.setattr("plugins.tool_runtime.toolkit._ensure_plugin_tools_loaded", lambda: None)
    monkeypatch.setattr("plugins.tool_runtime.toolkit.registry.ToolRegistry.get_instance", MagicMock())
    from plugins.foundation.utils.config import Settings

    monkeypatch.setattr(page, "plugin_catalog", pm)
    panel = SimpleNamespace(
        cfg=Settings.get_instance(), _component_switches=lambda: pm, catalog=page.ToolCatalog(tmp_path)
    )
    result = page.CapabilityPage._components(panel, "tools")
    assert [g["id"] for g in result["groups"]] == ["real"]
    assert result["groups"][0]["items"][0]["checked"] is False


def test_overview_keeps_learning_off_the_two_switches():
    script = (ROOT / "capability-manager/ui/view.js").read_text(encoding="utf-8")
    quick = script.split("function loadingBar(info){", 1)[1].split("function openLearning()", 1)[0]
    assert quick.index("control('AI 接管','ai_capability_management'") < quick.index("control('按需调用','tool_loading'")
    assert all(token not in quick for token in ("ca-note", "readHistory", "info.last", "学习记录"))
    assert "button('',openLearning,'ca-tile')" in script
    assert "results:'学习成果',process:'学习过程',records:'执行记录'" in script


def test_selection_strategy_and_model_writes_are_validated():
    cfg = SimpleNamespace(
        tool_selection=SimpleNamespace(value="auto"),
        tool_selection_model=SimpleNamespace(value=""),
        llm_saved_providers=SimpleNamespace(value={"p": {"模型名称": "small", "API_KEY": "private"}}),
        set=lambda item, value, save: setattr(item, "value", value),
    )
    panel = SimpleNamespace(cfg=cfg, _reload=MagicMock())
    update = page.CapabilityPage.write_value
    for mode in ("fast", "auto", "precise", "deep"):
        update(panel, "tool_selection", mode)
        assert cfg.tool_selection.value == mode
    update(panel, "tool_selection", "invalid")
    assert cfg.tool_selection.value == "deep"
    update(panel, "tool_selection_model", "p||small")
    update(panel, "tool_selection_model", "other||unknown")
    assert cfg.tool_selection_model.value == "p||small"
    update(panel, "tool_selection_model", "")
    assert not cfg.tool_selection_model.value
