"""局部撤权、试载和释放只允许访问本插件的缓存键。"""

from contextlib import ExitStack

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry


class _PointLookups(dict):
    def __iter__(self):
        pytest.fail("局部操作不应遍历全部插件缓存")

    keys = values = items = __iter__


def test_local_operations_do_not_scan_other_plugins_or_leave_signatures(monkeypatch):
    reg = CapabilityRegistry()
    cid = "session.write"
    grants = {cid}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: grants)
    monkeypatch.setattr("drifox_zero.capabilities.registry._CACHE_MAX", 8)
    for surface in ("ui", "tool"):
        reg.register(cid, lambda _: lambda: True, surface=surface)

    def get(plugin, surface="tool"):
        return reg.build_pool(plugin=plugin, host=None, surface=surface, declared=grants)

    other, old, sibling = get("other"), get("target"), get("target", "ui")
    with monkeypatch.context() as patch:
        for index in ("_pool_specs", "_hostless_pools"):
            patch.setattr(reg, index, _PointLookups(getattr(reg, index)))
        with ExitStack() as cleanup, reg.stage_reload("target", cleanup, surface="tool") as publish:
            candidate = get("target")
            with publish():
                pass
        assert old.status(cid) == "disposed" and candidate[cid]()
        assert get("target", "ui") is sibling
        reg.release_plugin("target", surface="tool")
        assert candidate.status(cid) == "disposed" and get("target", "ui") is sibling
        grants.clear()
        reg.invalidate_declared("target")
        assert cid not in sibling
        grants.add(cid)
        assert get("other") is other and other[cid]()
        reg.release_plugin("target")
        assert "target" not in reg._plugin_specs
        reg.clear()
        assert not reg._plugin_specs and not reg._cache_users


def test_cache_indexes_follow_eviction_replacement_and_full_reset(monkeypatch):
    monkeypatch.setattr("drifox_zero.capabilities.registry._CACHE_MAX", 5)
    reg = CapabilityRegistry()
    cid = "session.read"
    for i in range(100):
        name = f"plugin-{i}"
        reg.build_pool(plugin=name, host=None, surface="tool", declared={cid})
        if i % 11 == 0:
            reg.register(cid, lambda _: i, surface="tool")
        if i % 7 == 0:
            reg.release_plugin(name)
        keys = set(reg._pool_specs)
        assert set(reg._hostless_pools) <= keys
        assert set().union(*reg._plugin_specs.values()) == set().union(*reg._cache_users.values()) == keys
        assert len(reg._plugin_specs) <= len(keys) <= 5
    reg.clear()
    assert not reg._plugin_specs and not reg._cache_users
