"""兼容键和批量取值共用换代语义。无关签名不应因一次旧键发布失去缓存。"""

from contextlib import ExitStack

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry, _ProviderBatch


def test_alias_redirect_invalidates_only_old_and_new_grants():
    reg = CapabilityRegistry()
    a, b, other = "session.read", "session.write", "model.config"
    for cid in (a, b, other):
        reg.register(cid, lambda _, *, name=cid: name, surface="tool")

    def get(cid):
        return reg.build_pool(plugin="caller", surface="tool", host=None, declared={cid})

    first, second, unrelated = map(get, (a, b, other))
    assert unrelated.legacy("save", other) == other
    reg.register(a, lambda _: 1, legacy_key="save", surface="tool")
    assert first.legacy("save", a) == 1
    assert get(other) is unrelated and not unrelated._spec.stale
    with pytest.raises(CapabilityDenied):
        unrelated.legacy("save", other)
    reg.register(b, lambda _: 2, legacy_key="save", surface="tool")
    assert second.legacy("save", b) == 2
    with pytest.raises(CapabilityDenied):
        first.legacy("save", a)
    reg.unregister(b, surface="tool")
    assert unrelated.legacy("save", other) == other
    assert first.legacy("save", a) == a
    assert get(other) is unrelated and not unrelated._spec.stale
    reg.clear()


def test_system_removals_and_replacements_share_one_invalidation():
    reg = CapabilityRegistry()
    old, new = _ProviderBatch(), _ProviderBatch()
    for batch in (old, new):
        batch.register("session.read", lambda _: "primary", surface="tool")
    old.register("session.read", lambda _: "alias", legacy_key="read", surface="tool")
    old.register("session.write", lambda _: "write", surface="tool")

    def install(batch):
        with ExitStack() as cleanup:
            reg.replace_services({("test", "tool"): batch}, generation=reg._bootstrap_token, cleanup=cleanup)

    install(old)
    reader = reg.build_pool(plugin="reader", host=None, surface="tool", declared=None)
    assert reader.legacy("read", "session.read") == "alias" and "session.write" in reader
    generation = reg._entries_version
    install(new)
    assert reg._entries_version == generation + 1
    assert reader.legacy("read", "session.read") == "primary" and "session.write" not in reader
    reg.clear()


@pytest.mark.parametrize("by_group", [True, False])
def test_bulk_read_detects_reentrant_replacement_even_with_same_value(by_group):
    reg = CapabilityRegistry()
    keys = ("session.read", "session.write")
    pool = reg.build_pool(plugin="caller", host=None, surface="tool", declared=keys)
    shared = object()
    reads = []

    def change(_, *, key):
        reads.append(key)
        if len(reads) == 1:
            return shared
        reg.register(reads[0], lambda _: shared, surface="tool")
        assert pool[reads[0]] is shared
        return "done"

    for cid in keys:
        reg.register(cid, lambda host, *, key=cid: change(host, key=key), surface="tool")
    with pytest.raises(CapabilityDenied) as err:
        pool.group("session") if by_group else pool.require(*keys)
    assert err.value.reason == "replaced"
    assert pool.group("session") == {reads[0]: shared, reads[1]: "done"}
    reg.clear()


def test_alias_only_removal_and_cross_surface_cleanup():
    reg = CapabilityRegistry()
    for side in ("tool", "ui"):
        reg.register("session.read", lambda _: "alias", surface=side, legacy_key="read")
        reg.register("session.read", lambda _: "primary", surface=side)
    ui = reg.build_pool(plugin="caller", host=None, surface="ui", declared={"session.read"})
    assert ui.legacy("read", "session.read") == "alias"
    reg.unregister("session.read", surface="tool")
    assert ui.legacy("read", "session.read") == "alias"
    reg.register("session.write", lambda _: "redirected", surface="tool", legacy_key="read")
    reg.unregister("session.read")
    assert "session.read" not in reg._aliases_by_id
    reg.unregister("session.write")
    assert not reg._aliases_by_id and not reg._legacy_entries
    reg.register("session.write", lambda _: "alias", surface="ui", legacy_key="save")
    reg.clear()
    assert not reg._aliases_by_id and not reg._legacy_entries
