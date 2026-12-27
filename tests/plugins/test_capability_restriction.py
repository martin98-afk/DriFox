"""子功能最小能力、已发出操作和安装审查的授权边界。"""

from contextlib import ExitStack

import pytest

from plugins.extension_host.capabilities.permission_review import review_manifest_permissions
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.contracts.capabilities import RestrictableCapabilityPoolView


def test_restricted_view_stays_lazy_and_cannot_widen_even_via_legacy_keys():
    reg = CapabilityRegistry()
    calls = []
    reg.register("state.kv", lambda _: "state")
    reg.register("session.read", lambda _: calls.append(1) or "v1")
    reg.register("session.write", lambda _: "write")
    reg.register("session.write", lambda _: "old", legacy_key="save")
    parent = reg.build_pool(surface="ui", plugin="demo", host=None, declared=None)
    assert isinstance(parent, RestrictableCapabilityPoolView)
    child = parent.restrict("session.read", "session.read")
    assert child.names() == ["session.read"] and not calls
    assert child.status("session.write") == child.status("state.kv") == "restricted"
    with pytest.raises(CapabilityDenied, match="子视图"):
        child.restrict("session.write")
    with pytest.raises(CapabilityDenied):
        child.legacy("save", "session.read")
    with pytest.raises(CapabilityDenied):
        child.require("session.read", "session.write")
    assert not calls and not child.restrict()
    assert child.group("session") == {"session.read": "v1"} and calls == [1]
    reg.register("plugin.log", lambda _: "log")
    reg.register("session.read", lambda _: "v2")
    assert child.names() == ["session.read"] and child["session.read"] == "v2"
    assert parent["session.write"] == "write" and parent["plugin.log"] == "log"
    reg.release_plugin("demo")
    assert child.status("session.read") == "disposed"
    with pytest.raises(CapabilityDenied, match="已卸载"):
        child.restrict()


def test_child_waits_for_provider_and_cannot_survive_revoke_or_regrant(monkeypatch):
    reg = CapabilityRegistry()
    policy = {"session.read", "session.write"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: policy)
    parent = reg.build_pool(surface="tool", plugin="demo", host=None)
    child = parent.restrict("session.read")
    sibling = parent.restrict("session.write")
    reg.register("session.write", lambda _: lambda: "live", surface="tool")
    calls = []
    assert child.status("session.read") == "unavailable"

    def start(ready):
        assert list(ready) == ["session.read"]
        calls.append(ready["session.read"])
        return lambda: calls.append("stop")

    child.inject(["session.read"], start, optional=["session.write"])
    assert not calls
    reg.register("session.read", lambda _: lambda: "v1", surface="tool")
    assert calls[0]() == "v1"
    policy.remove("session.read")
    reg.invalidate_declared("demo")
    policy.add("session.read")
    reg.invalidate_declared("demo")
    assert calls[1:] == ["stop"] and not reg._effects
    with pytest.raises(CapabilityDenied):
        calls[0]()
    with pytest.raises(CapabilityDenied):
        parent.restrict("session.read")
    assert sibling["session.write"]() == "live"
    assert reg.build_pool(surface="tool", plugin="demo", host=None).restrict("session.read")["session.read"]() == "v1"


def test_restricted_tool_candidate_does_not_escape_failed_registration():
    reg = CapabilityRegistry()
    reg.register("session.write", lambda _: lambda: "ok", surface="tool")
    options = dict(plugin="demo", surface="tool", host=None, declared={"session.write"})
    resident = reg.build_pool(**options)
    calls = []
    with ExitStack() as cleanup, reg.stage_reload("demo", cleanup, surface="tool"):
        child = reg.build_pool(**options).restrict("session.write")
        saved = child["session.write"]
        child.inject("session.write", calls.append)
    assert not calls and resident["session.write"]() == "ok"
    with pytest.raises(CapabilityDenied):
        saved()


@pytest.mark.parametrize("cid", ["model.complete", "config.write", "session.write", "secret.read", "input.write"])
@pytest.mark.parametrize("legacy", [True, False])
def test_saved_operation_checks_current_grant(cid, legacy, monkeypatch):
    reg = CapabilityRegistry()
    reg.register(cid, lambda _: lambda: "ok")
    if legacy:
        reg.register(cid, lambda _: lambda: "ok", legacy_key="alias")
    pool = reg.build_pool(plugin="x", surface="ui", host=None, declared={cid})
    saved = pool.legacy("alias", cid) if legacy else pool[cid]
    assert saved() == "ok"
    monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
    reg.invalidate_declared("x")
    with pytest.raises(CapabilityDenied) as err:
        saved()
    assert err.value.reason == "undeclared"


@pytest.mark.parametrize("manifest", [{"api_version": 2}, {"capabilities": None}, {"capabilities": "secret.read"}])
def test_invalid_or_strict_manifest_is_not_reviewed_as_full_access(manifest):
    review = review_manifest_permissions(manifest)
    assert not review["compatibility_mode"] and not review["required"]
    assert "空清单" in review["summary"][0]
