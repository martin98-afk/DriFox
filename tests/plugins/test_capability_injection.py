"""只重建绑定变化的功能。卸载、重入和撤权不复活历史句柄。"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.plugins.capabilities.pool import CapabilityDenied
from app.plugins.capabilities.registry import CapabilityRegistry


def view(reg, *ids, surface="ui"):
    return reg.build_pool(plugin="probe", host=None, surface=surface, declared=set(ids))


@pytest.mark.parametrize("legacy", [False, True])
def test_unregister_then_restore_same_provider_retires_saved_function(legacy):
    reg = CapabilityRegistry()

    def provide(host):
        return lambda: "ok"

    def install():
        reg.register("process.start", provide)
        if legacy:
            reg.register("process.start", provide, legacy_key="launch")

    install()
    pool = view(reg, "process.start")

    def get():
        return pool.legacy("launch", "process.start") if legacy else pool["process.start"]

    saved = get()
    reg.unregister("process.start")
    install()
    with pytest.raises(CapabilityDenied, match="提供者已更换"):
        saved()
    assert get() is not saved and get()() == "ok"


def test_regrant_cannot_resurrect_a_dormant_pool_or_saved_function(monkeypatch):
    reg = CapabilityRegistry()
    permissions = {"process.start", "session.read"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    reg.register("process.start", lambda _: lambda: "ok")
    reg.register("session.read", lambda _: object())
    pool = view(reg, *permissions)
    saved, retained = pool["process.start"], pool["session.read"]
    permissions.remove("process.start")
    reg.invalidate_declared("probe")
    permissions.add("process.start")
    reg.invalidate_declared("probe")
    with pytest.raises(CapabilityDenied) as err:
        saved()
    assert err.value.reason == "undeclared"
    assert pool.status("process.start") == "undeclared"
    assert pool["session.read"] is retained
    assert view(reg, *permissions)["process.start"]() == "ok"


def test_saved_history_action_is_guarded_without_mutating_the_provider_dict():
    from app.plugins.capabilities.providers.history_core import _session_history_write

    reg = CapabilityRegistry()
    api = _session_history_write(None)
    raw = api["rename"]
    reg.register("session.history.write", lambda _: api)
    pool = view(reg, "session.history.write")
    action = pool["session.history.write"]["rename"]
    assert api["rename"] is raw and action("s", "title") is False
    reg.release_plugin("probe")
    with pytest.raises(CapabilityDenied) as err:
        action("s", "title")
    assert err.value.reason == "disposed"


def test_unrelated_registration_keeps_cached_spec_pool_and_host_values(monkeypatch):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: object())
    pool = view(reg, "session.read")
    original = pool["session.read"]
    monkeypatch.setattr(reg, "_select", lambda *args: pytest.fail("unrelated change rebuilt spec"))
    reg.register("process.start", lambda _: None)
    assert view(reg, "session.read") is pool
    assert pool["session.read"] is original


def test_injection_waits_for_all_and_restarts_only_its_dependencies():
    reg = CapabilityRegistry()
    pool = view(reg, "session.read", "session.write")
    log = []

    def setup(values):
        pair = tuple(values.values())
        log.append(("start", pair))
        return lambda: log.append(("stop", pair))

    dispose = pool.inject(["session.read", "session.write"], setup)
    reg.register("session.read", lambda _: "a")
    assert not log
    reg.register("session.write", lambda _: 1)
    reg.register("session.read", lambda _: "ignored", surface="tool")
    reg.register("session.write", lambda _: "special", legacy_key="alias")
    reg.register("model.config", lambda _: "other")
    assert log == [("start", ("a", 1))]
    reg.register("session.write", lambda _: 2)
    reg.unregister("session.read")
    reg.register("session.read", lambda _: "b")
    dispose()
    dispose()
    reg.unregister("session.read")
    reg.release_plugin("probe")
    assert log == [(event, pair) for pair in (("a", 1), ("a", 2), ("b", 2)) for event in ("start", "stop")]
    assert not reg._effects


def test_revoking_dependency_stops_effect_without_regrant(monkeypatch):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: 1)
    permissions = {"session.read"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    pool = view(reg, *permissions)
    calls = []
    pool.inject(["session.read"], lambda _: calls.append(1) or (lambda: calls.append(0)))
    reg.invalidate_declared("probe")
    assert calls == [1]
    permissions.clear()
    reg.invalidate_declared("probe")
    permissions.add("session.read")
    reg.invalidate_declared("probe")
    reg.register("session.read", lambda _: 2)
    assert calls == [1, 0] and not reg._effects


def test_denied_dependency_does_not_register_an_effect():
    reg = CapabilityRegistry()
    pool = view(reg, "session.read")
    with pytest.raises(CapabilityDenied) as err:
        pool.inject(["session.read", "process.start"], lambda _: pytest.fail("unexpected"))
    assert err.value.reason == "undeclared" and not reg._effects


def test_reentrant_replacement_and_disposal_during_setup():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: 1)
    pool = view(reg, "session.read")
    calls = []

    def setup(values):
        number = values["session.read"]
        calls.append(number)
        if number == 1:
            reg.register("session.read", lambda _: 2)
        else:
            reg.release_plugin("probe")
        return lambda: calls.append(-number)

    close = pool.inject(["session.read"], setup)
    close()
    assert calls == [1, -1, 2, -2] and not reg._effects


def test_setup_and_cleanup_can_reenter_registry_from_other_threads():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: 1)
    pool = view(reg, "session.read")
    calls = []
    with ThreadPoolExecutor(max_workers=1) as worker:

        def interact():
            worker.submit(reg.register, "session.write", lambda _: 1).result(timeout=2)
            calls.append(1)

        pool.inject(["session.read"], lambda _: interact() or interact)
        reg.unregister("session.read")
        assert calls == [1, 1]
    reg.clear()
