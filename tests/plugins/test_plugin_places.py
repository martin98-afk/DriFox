# -*- coding: utf-8 -*-
"""插件扩展获取全量插件及界面位置：能力池 catalog 与服务调用者归属。"""

import pytest
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities.pool import current_service_caller
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.capabilities import ui_core

READ = "service.store:read"


class _FakePM:
    def __init__(self, items, enabled=()):
        self.items = list(items)
        self.enabled = set(enabled)

    def get_plugin(self, name):
        return next((item for item in self.items if item.name == name), None)

    def list_plugins(self):
        return list(self.items)

    def is_enabled(self, name):
        return name in self.enabled


class _Info:
    def __init__(self, name, title="", *, system=False, disabled=False, blocked=False, version="1.0.0", ui=True, caps=()):
        self.name = name
        self.manifest = {"display_name": {"zh": title}} if title else {}
        if caps:
            self.manifest["capabilities"] = list(caps)
        self.version = version
        self.description = f"{title} 描述" if title else ""
        self.is_system = system
        self.disabled_by_user = disabled
        self.load_blocked = blocked
        self.components = {"ui": True} if ui else {}


@pytest.fixture
def registry():
    reg = CapabilityRegistry()
    yield reg
    reg.clear()


def _pool(reg, name):
    return reg.build_pool(plugin=name, host=None, surface="tool", declared={READ})


def test_service_caller_tracks_calling_plugin_and_resets(registry):
    source, reader = _pool(registry, "store"), _pool(registry, "reader")
    seen = []

    def read():
        seen.append(current_service_caller())
        return 7

    source.provide(READ, read)
    assert reader[READ]() == 7
    assert seen == ["reader"]
    assert current_service_caller() == ""


def test_service_caller_restored_after_error(registry):
    source, reader = _pool(registry, "store"), _pool(registry, "reader")

    def boom():
        assert current_service_caller() == "reader"
        raise RuntimeError("boom")

    source.provide(READ, boom)
    with pytest.raises(RuntimeError):
        reader[READ]()
    assert current_service_caller() == ""


def test_service_caller_visible_in_async_published_service(registry):
    import asyncio

    source, reader = _pool(registry, "store"), _pool(registry, "reader")
    seen = []

    async def read():
        seen.append(current_service_caller())
        await asyncio.sleep(0)
        seen.append(current_service_caller())
        return 11

    source.provide(READ, read)
    assert asyncio.run(reader[READ]()) == 11
    assert seen == ["reader", "reader"]
    assert current_service_caller() == ""


def test_service_caller_visible_when_sync_service_returns_coroutine(registry):
    import asyncio

    source, reader = _pool(registry, "store"), _pool(registry, "reader")
    seen = []

    async def inner():
        seen.append(current_service_caller())
        await asyncio.sleep(0)
        seen.append(current_service_caller())
        return 3

    def read():
        return inner()

    source.provide(READ, read)
    assert asyncio.run(reader[READ]()) == 3
    assert seen == ["reader", "reader"]
    assert current_service_caller() == ""


def test_service_caller_stack_uses_innermost_published_caller(registry):
    store = registry.build_pool(plugin="store", host=None, surface="tool", declared={"service.store:outer"})
    mid = registry.build_pool(plugin="mid", host=None, surface="tool", declared={"service.mid:inner"})
    leaf = registry.build_pool(plugin="leaf", host=None, surface="tool", declared={"service.store:outer"})
    seen = []

    def inner():
        seen.append(("inner", current_service_caller()))

    def outer():
        seen.append(("outer-before", current_service_caller()))
        mid["service.mid:inner"]()
        seen.append(("outer-after", current_service_caller()))

    mid.provide("service.mid:inner", inner)
    store.provide("service.store:outer", outer)
    leaf["service.store:outer"]()
    assert seen == [("outer-before", "leaf"), ("inner", "mid"), ("outer-after", "leaf")]
    assert current_service_caller() == ""


@pytest.fixture
def places_env(fresh_registry, monkeypatch):
    reg = fresh_registry
    called = []
    monkeypatch.setattr(reg, "_apply_ui_command", lambda name: None)
    reg.register_floating_card("panel-plugin", "panel-card", QWidget, container="right", title="面板")
    reg.register_titlebar_tab("stopped-plugin", "stopped-tab", "停用")
    reg.register_settings_card("settings-only", "settings-card", "仅设置", QWidget)
    reg.register_ui_command(
        "orion", "打开或关闭星际观测站", lambda arg="": called.append(arg), owner="event-deck", override_external=False
    )
    reg.note_layout_mount(
        "mount-1",
        "event-deck",
        [
            {"target": "chat", "place": "float", "title": "gate"},
            {"target": "desktop", "place": "cover", "title": "cockpit"},
        ],
    )
    pm = _FakePM(
        [
            _Info("event-deck", "星际观测站", caps=["service.desktop-studio:layout"]),
            _Info("panel-plugin", "面板插件"),
            _Info("tool-only", "纯工具", system=True, ui=False),
            _Info("stopped-plugin", "停用插件", disabled=True),
            _Info("settings-only", "仅设置插件"),
            _Info("pinball", "布局游戏", caps=["service.desktop-studio:layout"]),
        ],
        enabled={"event-deck", "panel-plugin", "tool-only", "settings-only", "pinball"},
    )
    monkeypatch.setattr("plugins.extension_host.services.ui_catalog._manager", lambda: pm)
    return reg, pm, called


def _catalog():
    api = ui_core._plugin_entries(None)()
    return api["catalog"](), api


def test_catalog_lists_only_ui_plugins_and_their_places(places_env):
    data, api = _catalog()
    items = {item["name"]: item for item in data["plugins"]}
    # 只收带界面入口或声明布局服务的插件：纯工具、仅设置面板的插件不进清单
    assert set(items) == {"event-deck", "panel-plugin", "stopped-plugin", "pinball"}

    event = items["event-deck"]
    assert event["title"] == "星际观测站"
    labels = [place["label"] for place in event["places"]]
    assert labels == ["聊天区浮层", "桌面覆盖", "命令 /orion"]
    assert event["direct_ui"] is True
    assert event["layout_commands"] == ["orion"]

    panel = items["panel-plugin"]
    assert [place["label"] for place in panel["places"]] == ["右侧工作台"]
    assert panel["direct_ui"] is False

    # 只有清单声明布局服务、当前尚未挂载的插件也算直接改界面
    assert items["pinball"]["direct_ui"] is True
    assert items["pinball"]["places"] == []

    assert items["stopped-plugin"]["enabled"] is False
    assert [place["label"] for place in items["stopped-plugin"]["places"]] == ["标题栏"]
    # 原有入口接口保持不变：只有注册过入口的插件出现在 entries()
    assert {e["plugin_name"] for e in api["entries"]()} == {"panel-plugin"}


def test_extra_hub_plugins_only_user_plugins_without_entry(places_env):
    from plugins.qt_frontend.plugin_places import extra_hub_plugins

    _reg, pm, _called = places_env
    from plugins.qt_frontend.dependencies import ui_settings

    extra = extra_hub_plugins({"panel-plugin"}, ui_settings)
    assert {item["name"] for item in extra} == {"event-deck", "stopped-plugin", "pinball"}


def test_layout_activate_runs_plugin_ui_command(places_env):
    _reg, _pm, called = places_env
    _data, api = _catalog()
    assert api["activate"]("layout", "orion") is True
    assert called == [""]
    assert api["activate"]("layout", "missing-command") is False
    _pm.enabled.remove("event-deck")
    assert not api["activate"]("layout", "orion")
    _pm.enabled.add("event-deck")
    _pm.items[0].load_blocked = True
    assert not api["activate"]("layout", "orion")
    assert called == [""]


def test_catalog_removes_unmounted_layout_places(places_env):
    reg, _pm, _called = places_env
    reg.remove_layout_mount("mount-1")
    data, _api = _catalog()
    event = next(item for item in data["plugins"] if item["name"] == "event-deck")
    labels = [place["label"] for place in event["places"]]
    assert "聊天区浮层" not in labels and "桌面覆盖" not in labels
    assert "命令 /orion" in labels


def test_layout_mounts_cannot_supply_command_ownership(fresh_registry, monkeypatch):
    from plugins.qt_frontend.plugin_places import collect_plugin_places

    mount = {"plugin_name": "display", "places": [{"kind": "command", "key": "open", "label": "位置"}]}
    monkeypatch.setattr(fresh_registry, "get_layout_mounts", lambda: [mount])
    monkeypatch.setattr(fresh_registry, "get_ui_commands", lambda: {"open": ("说明", lambda _: None, "owner")})
    places = collect_plugin_places(fresh_registry)
    assert not any(p["kind"] == "command" for p in places.get("display", []))
    assert any(p["key"] == "open" for p in places["owner"])


def test_directory_projections_do_not_share_private_manifest(places_env):
    from plugins.qt_frontend.dependencies import ui_settings

    _, manager, _ = places_env
    info = manager.items[0]
    info.plugin_type, info.overridden_by = "user", ""
    info.manifest["config"] = {"internal": True}
    info.manifest["private"] = "hidden"
    metadata = ui_settings.edit_metadata_v1(info.name)
    assert metadata["editable"] and metadata["location"] == ""
    assert not {"config", "private"}.intersection(metadata["manifest"])
    metadata["manifest"]["display_name"].clear()
    assert info.manifest["display_name"]["zh"] == "星际观测站"


def test_directory_v1_copies_only_public_mount_fields(places_env):
    import json
    from plugins.qt_frontend.dependencies import ui_settings

    row = {"kind": "layout", "key": "x", "title": "demo", "handler": object(), "internal": "hidden"}
    data = ui_settings.directory_v1({"event-deck": [row]})
    assert "hidden" not in json.dumps(data)
    row["title"] = "changed"
    assert next(item for item in data["plugins"] if item["name"] == "event-deck")["places"][0]["title"] == "demo"


def test_navigation_v1_threshold_visibility(places_env, monkeypatch):
    from types import SimpleNamespace
    from plugins.qt_frontend.dependencies import ui_settings
    from plugins.extension_host.services import settings_ui

    _, pm, _ = places_env
    monkeypatch.setattr(pm, "is_initialized", lambda: True, raising=False)

    def field(key, kind="number", env=""):
        return SimpleNamespace(key=key, type=kind, env=env, label=key, collapsed_group="", pipeline={"role": "plain", "unit_field": "unit"})

    schema = SimpleNamespace(title="test", form_fields=[field("value"), field("unit"), field("secret", "password"), field("x", env="X")])
    monkeypatch.setattr(settings_ui, "schema_for", lambda name: schema)
    rows = {r["name"]: r["thresholds"] for r in ui_settings.navigation_v1(search=True)}
    assert rows["event-deck"] == [{"key": "value", "title": "value", "group": ""}]
    assert rows["stopped-plugin"] == []
