"""通过实际能力池验证前端挂载、归属、刷新和换代。"""

import pytest
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities.bootstrap import ensure_registered
from drifox_zero.capabilities.registry import CapabilityRegistry
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def caps(qapp, fresh_registry, monkeypatch):
    caps = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    ensure_registered("ui")
    yield caps
    caps.clear()


def pool(caps, name="demo", declared=("ui.slots",), surface="ui"):
    return caps.build_pool(plugin=name, host=None, surface=surface, declared=set(declared))


def test_frontend_declares_slots(caps, fresh_registry):
    assert "ui.slots" not in pool(caps, declared=())
    assert "ui.slots" not in pool(caps, surface="tool")
    slots = pool(caps)["ui.slots"]
    rows = {r["id"]: r for r in slots("list")}
    assert set(fresh_registry._regions) <= rows.keys()
    assert rows["menu:tab"]["required"] == ["label", "action_func"]
    assert rows["sidebar"]["description"]
    assert "service" not in rows
    with pytest.raises(ValueError):
        slots("register", slot="demo:panel", entry_id="view", payload=1)
    fresh_registry.declare_region("demo:panel", "panel", "前端新增面板")
    assert slots("list")[-1]["required"] == ["payload"]
    slots("register", slot="demo:panel", entry_id="view", payload=1)
    assert fresh_registry.get_region_entry("demo:panel", "view").plugin_name == "demo"
    assert fresh_registry.unload_plugin("demo")
    assert not fresh_registry.get_region_entries("demo:panel")
    assert not fresh_registry._slot_handles


def test_typed_slots_and_scope(caps, fresh_registry):
    reg = fresh_registry
    root = pool(caps)
    child = root.branch("ui.slots")
    slots = child["ui.slots"]
    calls = []
    slots("register", slot="toolbar:input", entry_id="slot-demo", on_click=calls.append)
    reg.get_input_buttons()[0].on_click("hello")
    assert calls == ["hello"] and "slot-demo" in reg._ui_commands
    slots("register", slot="menu:tab", entry_id="item", label="打开", action_func=lambda ctx: True)
    assert reg.get_context_actions("tab")[0].action_func({})
    assert not reg.get_context_actions("message_card")
    slots("register", slot="settings:plugins", entry_id="page", title="示例", widget_class=QWidget)
    assert reg.get_settings_cards()[0].widget_class is QWidget
    slots("register", slot="footer:stat", entry_id="stat", provider=lambda ctx: {"text": "OK"})
    assert reg.get_footer_stat("stat").provider({})["text"] == "OK"
    assert not root["ui.slots"]("unregister", slot="footer:stat", entry_id="stat")
    child.close()
    assert not reg.get_settings_cards() and not reg.get_input_buttons() and not reg.get_context_actions("tab")
    assert not reg._context_actions and not reg._settings_cards and not reg._input_buttons
    assert not reg.get_footer_stats() and "slot-demo" not in reg._ui_commands
    assert not reg._slot_handles


def test_no_foreign_write_or_delete(caps, fresh_registry):
    slots, other = pool(caps)["ui.slots"], pool(caps, "other")["ui.slots"]
    args = dict(slot="sidebar", entry_id="widget")
    for options in (dict(plugin_name="other"), dict(metadata={"auto_config_card": True}), dict(payload="raw")):
        with pytest.raises((TypeError, ValueError)):
            slots("register", **args, label="A", **options)
    slots("register", **args, label="A")
    with pytest.raises(ValueError):
        other("register", **args, label="B", priority=100)
    assert not other("unregister", **args)
    assert fresh_registry.get_sidebar_items()[0].label == "A"
    assert slots("unregister", **args)
    assert not slots("unregister", **args)
    other("register", **args, label="B")
    caps.release_plugin("demo")
    assert fresh_registry.get_sidebar_items()[0].label == "B"
    caps.release_plugin("other")
    assert not fresh_registry.get_sidebar_items()


def test_legacy_replacement_survives_old_scope(caps, fresh_registry):
    slots = pool(caps)["ui.slots"]
    slots("register", slot="toolbar:input", entry_id="sample", tooltip="A")
    fresh_registry.register_input_button("legacy", "sample", tooltip="B")
    caps.release_plugin("demo")
    assert fresh_registry.get_input_buttons()[0].tooltip == "B"
    assert fresh_registry._input_buttons["sample"].plugin_name == "legacy"


def test_real_ui_entry_reload(tmp_path, caps, fresh_registry, monkeypatch):
    name = "slot-demo-test"
    monkeypatch.setattr(caps, "resolve_declared", lambda plugin: frozenset({"ui.slots"}))
    root = tmp_path / name
    (root / "ui").mkdir(parents=True)
    source = """from drifox_zero.sdk import caps_for

def register_ui(_):
    slots = caps_for("ui.slots", surface="ui")
    slots("register", slot="welcome:action", entry_id="action", handler=lambda *_: None)
    slots("register", slot="sidebar", entry_id="demo-entry", label="LABEL")
"""
    try:
        for label in ("first", "replacement"):
            write(root / "ui/__init__.py", source.replace("LABEL", label))
            assert fresh_registry.load_plugin(name, root)
            assert [v.label for v in fresh_registry.get_sidebar_items()] == [label]
            assert len(fresh_registry._slot_handles) == 2
    finally:
        fresh_registry.unload_plugin(name)
    assert not fresh_registry._slot_handles and not fresh_registry.get_sidebar_items()


def test_every_advertised_slot_roundtrips(caps, fresh_registry):
    slots = pool(caps)["ui.slots"]
    rows = slots("list")
    assert len(rows) >= 37
    for row in rows:
        key = dict(slot=row["id"], entry_id="test-slot")
        fields = {"widget_class": QWidget, "title": "标题", "label": "示例"}
        options = {k: fields.get(k, lambda *_: None) for k in row["required"]}
        if row["id"] == "workbench:tab":
            options.update(payload="1", metadata={"tab_id": "test"})
        if row["id"] == "card:floating":
            options["container"] = "right"
        if row["id"] == "message:output":
            options.update(name="布局", description="示例", groups=lambda *_: [])
        assert slots("register", **key, **options)
        assert slots("unregister", **key)
        assert not fresh_registry._has_any_registration("demo"), row
        assert not fresh_registry._slot_handles


def test_registration_failure_rolls_back(caps, fresh_registry, monkeypatch):
    def fail(_name):
        raise RuntimeError("command failed")

    slots = pool(caps)["ui.slots"]
    monkeypatch.setattr(fresh_registry, "_apply_ui_command", fail)
    with pytest.raises(RuntimeError, match="command failed"):
        slots("register", slot="toolbar:input", entry_id="rollback", on_click=lambda _: None)
    assert not fresh_registry._slot_handles and not fresh_registry._ui_commands
    assert not fresh_registry.get_input_buttons() and not fresh_registry._input_buttons


def test_isolated_view_does_not_get_direct_callbacks(caps, fresh_registry):
    slots = pool(caps)["ui.slots"]
    fresh_registry._isolated_ui["demo"] = object()
    assert slots("list") == []
    with pytest.raises(PermissionError):
        slots("register", slot="sidebar", entry_id="item", label="test")


def test_only_slots_are_exposed(fresh_registry):
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    entry = UIEntry(fresh_registry, "demo")
    for name in dir(fresh_registry):
        if name.startswith(("register_", "unregister_")) and name not in {
            "register_sync_directory",
            "register_sync_file",
        }:
            assert not hasattr(entry, name), name
    assert not hasattr(entry, "get_instance")
    assert not hasattr(entry, "declare_region")


def test_update_card_without_replacing_it(caps, fresh_registry, monkeypatch):
    slots = pool(caps)["ui.slots"]
    key = dict(slot="card:floating", entry_id="badge")
    slots(
        "register", **key, title="标题", widget_class=QWidget, container="right", metadata={"primary_entry": "sidebar"}
    )
    card = fresh_registry._floating_cards["badge"]
    metadata = {"primary_entry": "sidebar", "sidebar_badge": "3"}
    assert not pool(caps, "other")["ui.slots"]("update", **key, metadata=metadata)
    from unittest.mock import Mock

    refresh = Mock()
    monkeypatch.setattr(fresh_registry, "is_loaded", lambda name: name == "demo")
    monkeypatch.setattr(fresh_registry, "refresh_sidebar_launcher", refresh)
    assert slots("update", **key, metadata=metadata)
    assert slots("update", **key, metadata=metadata)
    refresh.assert_called_once_with(badge_card_id="badge")
    assert card is fresh_registry._floating_cards["badge"] and card.metadata == metadata
    with pytest.raises(ValueError):
        slots("update", **key, metadata={})
    assert slots("unregister", **key)
    assert not fresh_registry._sidebar_items


def test_same_plugin_can_customize_automatic_card(caps, fresh_registry):
    reg = fresh_registry
    reg.register_settings_card("demo", "demo-config", "自动", QWidget, metadata={"auto_config_card": True})
    original = reg._settings_cards["demo-config"]
    key = dict(slot="settings:plugins", entry_id="demo-config")
    options = dict(title="自定义", widget_class=QWidget, priority=1)
    with pytest.raises(ValueError):
        pool(caps, "other")["ui.slots"]("register", **key, **options)
    slots = pool(caps)["ui.slots"]
    assert slots("register", **key, **options)
    assert reg._settings_cards["demo-config"].title == "自定义"
    assert slots("unregister", **key)
    assert reg._settings_cards["demo-config"] is original
    assert reg.get_region_entry("settings:plugins", "demo-config").payload is original
    assert slots("register", **key, **options)
    reg.unload_plugin("demo")
    assert reg._settings_cards["demo-config"] is original
    reg.unregister_auto_config_cards("demo")
    assert not reg._settings_cards


def test_derived_command_cannot_replace_another_plugin(caps, fresh_registry):
    reg = fresh_registry
    slots = pool(caps)["ui.slots"]
    slots("register", slot="command", entry_id="demo:open", description="打开", handler=lambda _: None)
    with pytest.raises(ValueError):
        pool(caps, "other")["ui.slots"](
            "register",
            slot="card:floating",
            entry_id="demo:open",
            title="另一个",
            widget_class=QWidget,
            container="right",
        )
    assert "demo:open" not in reg._floating_cards
    assert reg._ui_commands["demo:open"][2] == "demo"


def test_entry_is_a_closed_facade(caps, fresh_registry, monkeypatch):
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    reg = fresh_registry
    monkeypatch.setattr(caps, "resolve_declared", lambda plugin: frozenset({"ui.slots"}))
    reg.future_api = lambda: reg
    reg._window_main_widgets["demo"] = object()
    entry = UIEntry(reg, "demo")
    controls = UIEntry(reg)
    worker = UIEntry(reg, "worker", views=object())
    for view in (entry, controls, worker):
        for name in (
            "_registry",
            "_UIEntry__registry",
            "__dict__",
            "_views",
            "_plugin",
            "_slots",
            "_windows",
            "_window_main_widgets",
            "future_api",
            "get_instance",
            "load_plugin",
            "unload_plugin",
            "register_window",
            "register_slot_entry",
            "declare_region",
            "get_ui_commands",
        ):
            with pytest.raises(AttributeError):
                getattr(view, name)
        with pytest.raises(AttributeError):
            view._registry = reg
    with pytest.raises(KeyError):
        controls["ui.slots"]
    assert not hasattr(controls, "publish_service")
    assert not hasattr(worker, "open_window")
    assert not hasattr(entry.open_window, "__self__")
    entry.chat_window_snapshot().clear()
    assert "demo" in reg._window_main_widgets
    assert entry["ui.slots"]("list")
    snapshot = entry.chat_window_snapshot
    pending = UIEntry(reg, "demo")
    caps.release_plugin("demo", surface="ui")
    with pytest.raises(PermissionError):
        snapshot()
    for old in (entry, pending):
        with pytest.raises(PermissionError):
            old["ui.slots"]
    assert UIEntry(reg, "demo")["ui.slots"]("list")


def test_builtin_ui_uses_slots(fresh_registry):
    import ast
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "plugins"
    private = {name for name in dir(fresh_registry) if name.startswith(("register_", "unregister_"))} - {
        "register_sync_directory",
        "register_sync_file",
    }
    for path in root.glob("*/ui/**/*.py"):
        if path.relative_to(root).parts[0] == "qt_frontend":
            continue
        source = path.read_text(encoding="utf-8-sig")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in private, (path, node.lineno, node.attr)
        if "ui.slots" in source:
            manifest = root / path.relative_to(root).parts[0] / ".drifox-plugin/plugin.json"
            assert "ui.slots" in json.loads(manifest.read_text(encoding="utf-8-sig"))["capabilities"], path
