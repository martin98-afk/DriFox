"""按插件与 surface 隔离能力实现、别名和持有的资源。"""

import threading

import pytest

from app.plugins.capabilities.pool import CapabilityDenied
from app.plugins.capabilities.providers import ui_core
from app.plugins.capabilities.registry import CapabilityRegistry


def test_provider_change_refreshes_held_pool_and_hostless_cache():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda h: "old")
    kwargs = dict(surface="ui", host=None, plugin="a", declared={"session.read"})
    pool = reg.build_pool(**kwargs)
    assert pool["session.read"] == "old"
    reg.register("session.read", lambda h: "new")
    assert reg.build_pool(**kwargs)["session.read"] == "new"
    assert pool["session.read"] == "new"
    reg.unregister("session.read", surface="ui")
    assert "session.read" not in pool
    with pytest.raises(CapabilityDenied):
        pool["session.read"]


def test_legacy_key_is_bound_to_registration_even_after_cache_hit():
    reg = CapabilityRegistry()
    for surface in ("ui", "tool"):
        reg.register("session.read", lambda h: "public", surface=surface)
        reg.register("session.write", lambda h: "main", surface=surface)
        reg.register("session.write", lambda h: "special", surface=surface, legacy_key="write")
    limited = reg.build_pool(surface="ui", host=None, plugin="a", declared={"session.read"})
    with pytest.raises(CapabilityDenied):
        limited.legacy("write", "session.read")
    full = reg.build_pool(surface="ui", host=None, plugin="b", declared=None)
    assert full.legacy("write", "session.write") == "special"
    with pytest.raises(CapabilityDenied):
        full.legacy("write", "session.read")
    reg.unregister("session.write", surface="ui")
    reg.register("session.write", lambda h: "replacement")
    assert full.legacy("write", "session.write") == "replacement"
    tool = reg.build_pool(surface="tool", host=None, plugin="b", declared=None)
    assert tool.legacy("write", "session.write") == "special"


def test_manifest_revocation_is_local_and_old_views_never_gain_new_permissions(monkeypatch):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda h: "read")
    reg.register("session.write", lambda h: "write")
    permissions = {"a": {"session.read"}, "b": {"session.read"}}
    monkeypatch.setattr(reg, "resolve_declared", lambda plugin: permissions[plugin])
    a, b = [reg.build_pool(surface="ui", host=None, plugin=p) for p in ("a", "b")]
    assert a["session.read"] == b["session.read"] == "read"
    permissions["a"] = {"session.write"}
    reg.invalidate_declared("a")
    assert not a.names()
    assert b["session.read"] == "read"
    assert reg.build_pool(surface="ui", host=None, plugin="a").names() == ["session.write"]


def test_scoped_cleanup_is_reverse_order_idempotent_and_isolated():
    reg = CapabilityRegistry()
    log = []
    pool = reg.build_pool(surface="ui", host=None, plugin="a", declared=set())
    other = reg.build_pool(surface="ui", host=None, plugin="b", declared=set())
    other.on_dispose(lambda: log.append("other"))
    pool.on_dispose(lambda: log.append("first"))
    early = pool.on_dispose(lambda: log.append("early"))
    pool.on_dispose(lambda: 1 / 0)
    pool.on_dispose(lambda: log.append("last"))
    early()
    early()
    reg.release_plugin("a")
    reg.release_plugin("a")
    assert log == ["early", "last", "first"]
    with pytest.raises(RuntimeError):
        pool.on_dispose(lambda: None)
    reg.clear()
    assert log == ["early", "last", "first", "other"]


def test_require_preflights_every_permission_before_constructing_values():
    reg = CapabilityRegistry()
    calls = []
    reg.register("session.read", lambda h: calls.append("read") or "value")
    pool = reg.build_pool(surface="ui", host=None, plugin="a", declared={"session.read"})
    with pytest.raises(CapabilityDenied):
        pool.require("session.read", "session.write")
    assert not calls
    assert pool.require("session.read") == {"session.read": "value"}
    assert calls == ["read"]


def test_removed_plugin_cannot_reopen_as_legacy_and_reinstall_gets_a_new_scope(plugin_reload_host):
    pm, _ = plugin_reload_host
    from types import SimpleNamespace

    reg = CapabilityRegistry()
    reg.register("session.read", lambda h: "value")
    info = SimpleNamespace(manifest={"api_version": 2, "capabilities": ["session.read"]})
    pm._plugins["a"] = info
    old = reg.build_pool(surface="ui", host=None, plugin="a")
    assert old["session.read"] == "value"
    del pm._plugins["a"]
    reg.release_plugin("a")
    assert not reg.build_pool(surface="ui", host=None, plugin="a").names()
    pm._plugins["a"] = info
    reg.invalidate_declared("a")
    assert reg.build_pool(surface="ui", host=None, plugin="a")["session.read"] == "value"
    with pytest.raises(CapabilityDenied):
        old["session.read"]


@pytest.mark.parametrize("surface", ["ui", "tool"])
def test_background_tasks_cancel_on_dispose_and_drop_late_callbacks(monkeypatch, surface):
    reg = CapabilityRegistry()
    reg.register("task.background", ui_core._task_background, surface=surface)
    kwargs = dict(surface=surface, host=None, plugin="a", declared={"task.background"})
    run = reg.build_pool(**kwargs)["task.background"]
    posted, delivered = [], []
    monkeypatch.setattr(ui_core, "post_to_main", posted.append)
    started, finish = threading.Event(), threading.Event()

    def work(handle):
        started.set()
        finish.wait(timeout=3)
        return "late"

    done = run(lambda handle: "early", on_done=delivered.append)
    done._future.result(timeout=3)
    assert len(posted) == 1
    task = run(work, on_done=delivered.append)
    try:
        assert started.wait(timeout=3)
        reg.release_plugin("a", surface=surface)
        assert task.cancelled()
    finally:
        finish.set()
        task._future.result(timeout=3)
    assert task.snapshot()["status"] == "cancelled"
    fresh = reg.build_pool(**kwargs)["task.background"]
    fresh(lambda handle: "new", on_done=delivered.append)._future.result(timeout=3)
    for callback in posted:
        callback()
    assert delivered == ["new"]
    with pytest.raises(RuntimeError):
        run(lambda handle: "stale")


def test_background_error_survives_queued_delivery_and_disappears_on_unload(monkeypatch):
    reg = CapabilityRegistry()
    reg.register("task.background", ui_core._task_background)
    run = reg.build_pool(surface="ui", host=None, plugin="a", declared={"task.background"})["task.background"]
    posted, errors = [], []
    monkeypatch.setattr(ui_core, "post_to_main", posted.append)
    for _ in range(2):
        run(lambda task: 1 / 0, on_error=errors.append)._future.result(timeout=3)
    assert len(posted) == 2
    posted[0]()
    reg.release_plugin("a")
    posted[1]()
    assert len(errors) == 1 and isinstance(errors[0], ZeroDivisionError)
