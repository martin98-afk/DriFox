"""工具热重载的订阅、过滤器与会话版本边界。"""

import gc
import weakref
from dataclasses import replace

from drifox_zero import turns
from plugins.tool_backend.toolkit.registry import ToolRegistry


def test_old_unsubscribe_cannot_cancel_new_registration_of_same_callable():
    registry = ToolRegistry()
    seen = []

    def observe(version):
        seen.append(version)

    stale = registry.subscribe(observe)
    registry.off_change(observe)
    current = registry.subscribe(observe)
    stale()
    stale()
    registry.register("a", {}, source="plugin:a", danger="safe")
    current()
    registry.unregister("a")
    assert seen == [0, 0, 1]


def test_removed_callback_not_retained_by_unsubscribe():
    registry = ToolRegistry()

    def observe(_version):
        pass

    ref = weakref.ref(observe)
    unsubscribe = registry.subscribe(observe)
    registry.off_change(observe)
    del observe
    gc.collect()
    assert ref() is None
    unsubscribe()


def test_cleanup_handle_does_not_pin_retired_tool_registry():
    registry = ToolRegistry()
    ref = weakref.ref(registry)
    unsubscribe = registry.subscribe(lambda _version: None)
    del registry
    gc.collect()
    assert ref() is None
    unsubscribe()


def test_listener_order_and_identity_when_subscribed_twice():
    registry = ToolRegistry()
    seen = []

    def first(version):
        seen.append(("first", version))

    registry.subscribe(first)
    registry.subscribe(lambda v: seen.append(("second", v)))
    cancel_last = registry.subscribe(first)
    seen.clear()
    cancel_last()
    registry.register("a", {}, source="plugin:a", danger="safe")
    assert seen == [("first", 1), ("second", 1)]


def test_unload_removes_schema_filters_from_live_and_previous_sessions():
    registry = ToolRegistry()
    registry.register_schema_filter("other", lambda items, _ctx: [*items, "other"])
    registry.register_schema_filter("demo", lambda items, _ctx: [*items, "old"])
    old = turns.Version()
    registry.replace_plugin_tools("demo", {}, {}, lambda items, _ctx: [*items, "new"])
    assert old.run(registry.apply_schema_filters, []) == ["other", "old"]
    assert registry.apply_schema_filters([]) == ["other", "new"]
    # 只有过滤器、未注册工具的插件也要彻底卸载。
    assert registry.unregister_by_source("plugin:demo") == 0
    assert old.run(registry.apply_schema_filters, []) == ["other"]
    assert registry.apply_schema_filters([]) == ["other"]


def test_replacements_follow_reload_and_revocation_in_each_session():
    registry = ToolRegistry()
    registry.register("legacy", {}, source="plugin:a", danger="safe", metadata={"superseded_by": "new"})
    registry.register("stable", {}, source="plugin:b", danger="safe")
    visible = {"legacy", "new", "stable"}
    old = turns.Version()
    assert registry.superseded_names(visible) == {"legacy"}
    before = registry.snapshot()
    registry.replace_plugin_tools("a", before, {"legacy": replace(before["legacy"], metadata={})}, None)
    assert registry.superseded_names(visible) == set()
    assert old.run(registry.superseded_names, visible) == {"legacy"}
    assert not old.run(registry.superseded_names, {"legacy"})
    assert registry.unregister_by_source("plugin:a") == 1
    assert not old.run(registry.superseded_names, visible)


def test_clear_releases_filter_only_registry():
    registry = ToolRegistry()
    registry.register_schema_filter("probe", lambda items, _ctx: [])
    assert not registry.apply_schema_filters([{"name": "a"}])
    registry.clear()
    assert registry.apply_schema_filters([{"name": "a"}]) == [{"name": "a"}]
