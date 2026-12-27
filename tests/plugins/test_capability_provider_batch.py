"""一批能力实现共同发布，依赖看不到中间结果。"""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from drifox_zero.capabilities import bootstrap
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def test_atomic_pair_and_alias_rebind_once(reg):
    reg.register("session.read", lambda _: "old")
    reg.register("session.write", lambda _: 1)
    reg.register("session.write", lambda _: 11, legacy_key="save")
    view = reg.build_pool(surface="ui", plugin="demo", host=None, declared={"session.read", "session.write"})
    calls = []

    def setup(ready):
        calls.append((*ready.values(), view.legacy("save", "session.write")))
        return lambda: calls.append("stop")

    view.inject("session.read", setup, optional="session.write")
    with reg.registration_batch() as batch:
        batch.register("session.read", lambda _: "candidate")
        batch.register("session.read", lambda _: "new")
        batch.register("session.write", lambda _: 2)
        batch.register("session.write", lambda _: 22, legacy_key="save")
        assert view.require("session.read", "session.write") == {"session.read": "old", "session.write": 1}
        assert calls == [("old", 1, 11)]
    assert calls == [("old", 1, 11), "stop", ("new", 2, 22)]
    assert len(reg._effects["session.read", "ui"]) == 1


def test_late_error_keeps_old_actions_and_all_caches(reg):
    reg.register("process.start", lambda _: lambda: "ok")
    args = dict(surface="ui", plugin="demo", host=None, declared={"process.start", "session.read"})
    pool = reg.build_pool(**args)
    old = pool["process.start"]
    with pytest.raises(KeyError):
        with reg.registration_batch() as batch:
            batch.register("process.start", lambda _: None)
            batch.register("session.read", lambda _: "new")
            batch.register("invalid", lambda _: None)
    assert reg.build_pool(**args) is pool and old() == "ok" and "session.read" not in pool
    with reg.registration_batch() as batch:
        batch.register("process.start", lambda _: lambda: "new")
    with pytest.raises(CapabilityDenied, match="提供者已更换"):
        old()
    assert pool["process.start"]() == "new"


@pytest.mark.parametrize("legacy", [False, True])
def test_conflicting_registration_discards_whole_batch(reg, legacy):
    alias = "save" if legacy else ""
    reg.register("session.write", lambda _: 0)
    with ThreadPoolExecutor(1) as worker, pytest.raises(RuntimeError, match="并发"):
        with reg.registration_batch() as batch:
            batch.register("session.read", lambda _: "discard")
            batch.register("session.write", lambda _: 1, legacy_key=alias)
            worker.submit(reg.register, "session.write", lambda _: 2, legacy_key=alias).result(timeout=2)
    pool = reg.build_pool(surface="ui", plugin="demo", host=None, declared=None)
    assert "session.read" not in pool
    assert pool.legacy("save", "session.write") == 2


def test_unrelated_changes_and_no_ops_do_not_rebuild_effects(reg):
    def read(_):
        return "stable"

    reg.register("session.read", read, surface="tool")
    args = dict(surface="tool", plugin="demo", host=None, declared={"session.read"})
    view = reg.build_pool(**args)
    starts = []
    view.inject("session.read", starts.append)
    with reg.registration_batch() as batch:
        batch.register("session.read", read, surface="tool")
        batch.register("session.write", lambda _: 0, surface="tool")
        batch.register("session.read", lambda _: 1, surface="ui")
        reg.register("session.write", lambda _: 2, surface="ui")
    assert reg.build_pool(**args) is view
    assert starts == [{"session.read": "stable"}]
    assert reg.build_pool(surface="ui", plugin="other", host=None, declared=None)["session.write"] == 2


def test_bootstrap_publishes_all_or_none_and_allows_reentrant_setup(monkeypatch, reg):
    from plugins.conversation_engine.capabilities import tool_core

    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(bootstrap, "_READY", {"ui": False, "tool": False})
    view = reg.build_pool(surface="tool", plugin="demo", host=None, declared=None)
    seen = []

    def setup(ready):
        with ThreadPoolExecutor(1) as worker:
            worker.submit(bootstrap.ensure_registered, "tool").result(timeout=2)
            seen.append(worker.submit(reg.has, "session.write", "tool").result(timeout=2))

    view.inject(["session.read"], setup)
    installs = []

    def install(batch):
        installs.append(threading.get_ident())
        batch.register("session.read", lambda _: "r", surface="tool")
        if len(installs) == 1:
            raise RuntimeError("interrupted")
        batch.register("session.write", lambda _: "w", surface="tool")

    monkeypatch.setattr(tool_core, "register", install)
    with pytest.raises(RuntimeError, match="interrupted"):
        bootstrap.ensure_registered("tool")
    assert not seen and not view and not bootstrap._READY["tool"]
    with ThreadPoolExecutor(4) as worker:
        list(worker.map(bootstrap.ensure_registered, ["tool"] * 8))
    assert seen == [True] and len(installs) == 2
