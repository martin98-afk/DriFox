"""只重建绑定变化的功能。卸载、重入和撤权不复活历史句柄。"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry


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
    from plugins.qt_frontend.capabilities.history_core import _session_history_write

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


def test_optional_dependency_follows_availability_and_grant_ceiling(monkeypatch):
    reg = CapabilityRegistry()
    permissions = {"session.read", "session.write"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    pool = view(reg, *permissions)
    calls = []

    def setup(ready):
        values = tuple(ready.values())
        calls.append(("start", values))
        ready.on_dispose(lambda: calls.append(("stop", values)))

    reg.register("process.start", lambda _: pytest.fail("undeclared optional capability was constructed"))
    stop = pool.inject("session.read", setup, optional=["session.write", "process.start", "session.read"])
    assert not calls
    reg.register("session.read", lambda _: "r")
    reg.register("session.write", lambda _: 1)
    reg.register("session.write", lambda _: 2)
    reg.unregister("session.write")
    reg.register("session.write", lambda _: 3)
    permissions.remove("session.write")
    reg.invalidate_declared("probe")
    permissions.add("session.write")
    reg.invalidate_declared("probe")
    reg.register("session.write", lambda _: 4)
    stop()
    stop()
    versions = [("r",), ("r", 1), ("r", 2), ("r",), ("r", 3), ("r",)]
    assert calls == [(event, pair) for pair in versions for event in ("start", "stop")]
    assert not reg._effects


def test_setup_rollback_closes_only_its_own_resources_in_reverse_order():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: 1)
    pool = view(reg, "session.read")
    calls = []
    pool.on_dispose(lambda: calls.append("plugin"))

    def broken(ready):
        ready.on_dispose(lambda: calls.append("first"))
        ready.on_dispose(lambda: 1 / 0)
        ready.on_dispose(lambda: calls.append("last"))
        raise ValueError("failed")

    with pytest.raises(ValueError, match="failed"):
        pool.inject(["session.read"], broken)
    assert calls == ["last", "first"] and not reg._effects
    reg.release_plugin("probe")
    assert calls == ["last", "first", "plugin"]


def test_rebind_cleanup_is_local_even_if_next_setup_fails():
    reg = CapabilityRegistry()
    pool = view(reg, "session.read")
    history = []
    calls = []

    def setup(ready):
        n = ready["session.read"]
        history.append(ready)
        ready.on_dispose(lambda: calls.append(-n))
        calls.append(n)
        if n == 2:
            raise RuntimeError("bad update")
        return lambda: calls.append(0)

    stop = pool.inject(["session.read"], setup)
    for n in (1, 2, 3):
        reg.register("session.read", lambda _, *, value=n: value)
    with pytest.raises(RuntimeError):
        history[0].on_dispose(lambda: calls.append(123))
    stop()
    assert calls == [1, 0, -1, 2, -2, 3, 0, -3]
    assert not reg._effects


def test_activation_cleanup_is_synchronous_and_early_release_runs_once():
    reg = CapabilityRegistry()
    pool = view(reg, "session.read")
    events = []

    async def invalid():
        pytest.fail("不能在卸载后启动异步清理")

    with pytest.raises(TypeError, match="同步"):
        pool.on_dispose(invalid)
    close = pool.on_dispose(lambda: invalid())
    with pytest.raises(TypeError, match="同步"):
        close()
    close()

    def start(ready):
        version = ready["session.read"]
        events.append(f"start{version}")
        early = ready.on_dispose(lambda: events.append(f"early{version}"))
        early()
        early()
        ready.on_dispose(lambda: events.append(f"stop{version}"))

    stop = pool.inject("session.read", start)
    reg.register("session.read", lambda _: 1)
    reg.register("session.write", lambda _: 42)
    reg.unregister("session.read")
    reg.register("session.read", lambda _: 2)
    stop()
    stop()
    reg.clear()
    assert events == ["start1", "early1", "stop1", "start2", "early2", "stop2"]


def test_exit_during_setup_or_disposal_unwinds_remaining_callbacks():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: 1)
    pool = view(reg, "session.read")
    events = []

    def exit_early():
        raise SystemExit(3)

    def start(ready):
        ready.on_dispose(lambda: events.append("closed"))
        ready.on_dispose(exit_early)
        exit_early()

    with pytest.raises(RuntimeError, match="退出"):
        pool.inject("session.read", start)
    assert not reg._effects and events == ["closed"]
    reg.clear()


def test_optional_overlap_reconfiguration():
    from drifox_zero.capabilities.injection import _Handle

    reg = CapabilityRegistry()
    pool = view(reg, "session.read", "session.write")
    read, update, denied = "session.read", "session.write", "process.start"
    try:
        reg.register(read, lambda _: "r")
        calls = []
        handle = pool.inject([read, read], lambda ready: calls.append(tuple(ready)), optional=[read, denied, update])
        assert handle.snapshot()["optional"] == [update]
        assert calls == [(read,)]
        assert isinstance(handle, _Handle)
        handle.reconfigure(pool, [update, update], [denied, read, update, read])
        state = handle.snapshot()
        assert state["required"] == [update] and state["optional"] == [read] and state["missing"] == [update]
        with pytest.raises(CapabilityDenied):
            handle.reconfigure(pool, [denied], [denied, update])
        assert handle.snapshot() == state
        reg.register(update, lambda _: "w")
        assert calls == [(read,), (update, read)]
        handle()
        assert not reg._effects
    finally:
        reg.clear()


def test_history_read_snapshots_and_write_rejections(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.qt_frontend.capabilities import history_core

    record = {"session_id": "s", "messages": [{"content": "original"}]}
    history = SimpleNamespace(
        get_session_by_session_id=lambda sid: record,
        get_session_messages=lambda sid: record["messages"],
    )
    monkeypatch.setattr(history_core, "_history", lambda: history)
    host = SimpleNamespace(_archive_history_session=Mock(), _on_archived_session_deleted=lambda path: False)
    reads = history_core._session_history(host)
    writes = history_core._session_history_write(host)
    assert not reads.keys() & writes.keys()
    reads["session"]("s")["messages"].clear()
    reads["messages"]("s")[0]["content"] = "changed"
    assert record["messages"] == [{"content": "original"}]
    assert reads["session"]("other") is None
    assert not writes["archive"]("s")
    host._archive_history_session.assert_not_called()
    assert not writes["delete_archived"]("x.json")
    assert not writes["set_pinned"]("s", "false")
