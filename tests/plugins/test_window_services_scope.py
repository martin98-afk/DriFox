# -*- coding: utf-8 -*-
"""WindowServiceRegistry 作用域迁移：window_id → session scope（兼容别名）。"""
from __future__ import annotations

from plugins.qt_frontend.window_services import WindowServiceRegistry


def test_register_with_scope_is_gettable_by_scope():
    reg = WindowServiceRegistry()
    inst = object()
    reg.register("subagent", inst, plugin_name="p", scope="sess-1")
    assert reg.get("subagent", scope="sess-1") is inst
    assert reg.get("subagent", scope="sess-other") is None


def test_legacy_window_id_is_scope_alias():
    reg = WindowServiceRegistry()
    inst = object()
    reg.register("subagent", inst, plugin_name="p", window_id="sess-1")
    assert reg.get("subagent", "sess-1") is inst
    assert reg.get("subagent", scope="sess-1") is inst


def test_global_fallback_when_scope_missing():
    reg = WindowServiceRegistry()
    inst = object()
    reg.register("im_gateway", inst, plugin_name="p")
    assert reg.get("im_gateway") is inst
    assert reg.get("im_gateway", "any-scope") is inst


def test_drop_scope_and_legacy_drop_window_alias():
    reg = WindowServiceRegistry()
    a, b = object(), object()
    reg.register("k", a, plugin_name="p", scope="s1")
    reg.register("k", b, plugin_name="p", scope="s2")
    assert reg.drop_scope("s1") == [a]
    assert reg.get("k", "s1") is None
    assert reg.get("k", "s2") is b
    assert reg.drop_window("s2") == [b]  # 兼容别名
    assert reg.get("k", "s2") is None


def test_unregister_plugin_clears_scope_buckets():
    reg = WindowServiceRegistry()
    a, b = object(), object()
    reg.register("k", a, plugin_name="p", scope="s1")
    reg.register("k", b, plugin_name="other", scope="s2")
    removed = reg.unregister_plugin("p")
    assert removed == [a]
    assert reg.get("k", "s1") is None
    assert reg.get("k", "s2") is b


def test_keys_includes_scope_buckets():
    reg = WindowServiceRegistry()
    reg.register("a", object(), scope="s1")
    reg.register("b", object())
    assert reg.keys() == ["a", "b"]


def test_detaching_one_view_preserves_other_services_and_its_replacement():
    reg = WindowServiceRegistry()
    old, new, sibling = object(), object(), object()
    reg.register("subagent", old, plugin_name="p", scope="chat")
    reg.register("other", sibling, plugin_name="other", scope="chat")
    reg.register("subagent", new, plugin_name="p", scope="chat")
    assert not reg.unregister("subagent", old, scope="chat")
    assert reg.get("subagent", scope="chat") is new
    assert reg.unregister("subagent", new, scope="chat")
    assert reg.get("other", scope="chat") is sibling
    assert reg.unregister("other", sibling, scope="chat")
    assert "chat" not in reg._by_scope
