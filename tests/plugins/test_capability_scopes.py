"""按插件与 surface 隔离能力实现、别名和持有的资源。"""

import pytest

from app.plugins.capabilities.pool import CapabilityDenied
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
