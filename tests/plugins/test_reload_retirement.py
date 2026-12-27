"""局部更新不能在失效的服务之间重绑，也不能把旧目录事件转发给另一个来源。"""

import threading
from contextlib import ExitStack

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host import reload_events
from tools.eol_guard import write_text_keep_eol as write

IDS = ("service.store:first", "service.store:second", "service.store:third")


@pytest.mark.parametrize("reason", ["release", "revoke", "branch", "trial"])
def test_consumers_only_see_live_services(monkeypatch, reason):
    reg = CapabilityRegistry()
    producer = reg.build_pool(plugin="store", surface="tool", host=None, declared=IDS)
    reader = reg.build_pool(plugin="client", surface="tool", host=None, declared=IDS)
    group = producer.branch(*IDS[:2]) if reason == "branch" else producer
    calls = []

    def start(ready):
        calls.append(tuple(ready))
        for cid, fn in ready.items():
            assert fn() == cid

    try:
        for cid in IDS[:2]:
            group.provide(cid, lambda key=cid: key)
        producer.provide(IDS[-1], lambda: IDS[-1])
        old = reader[IDS[0]]
        binding = reader.inject([], start, optional=IDS)
        if reason == "release":
            with ExitStack() as cleanup:
                reg.release_plugin("store", cleanup=cleanup)
                assert calls == [IDS]
                assert not any(cid in reader for cid in IDS)
        elif reason == "revoke":
            monkeypatch.setattr(reg, "resolve_declared", lambda _: {IDS[-1]})
            reg.invalidate_declared("store")
        elif reason == "branch":
            group.close()
        else:
            with ExitStack() as cleanup, reg.stage_reload("store", cleanup, surface="tool") as publish:
                candidate = reg.build_pool(plugin="store", surface="tool", host=None, declared=IDS)
                candidate.provide(IDS[-1], lambda: IDS[-1])
                with publish():
                    pass
        expected = () if reason == "release" else IDS[-1:]
        assert calls == [IDS, expected]
        assert binding.snapshot()["status"] == "active"
        with pytest.raises(CapabilityDenied):
            old()
        binding()
    finally:
        reg.clear()


def _install(root, name):
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"' + name + '","capabilities":[]}')
    return manifest


def test_path_index_survives_edits_but_not_source_switch(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    name = "demo"
    system = pm._SYSTEM_PLUGIN_DIR / name
    user = pm._app_data_dir / pm._USER_PLUGIN_DIR_NAME / name
    _install(system, name)
    assert pm.rescan_plugin(name)
    original = svc._build_plugin_path_index()
    svc._watcher_prefixes_ref = [original]
    with monkeypatch.context() as patch:
        patch.setattr(pm, "list_plugins", lambda: pytest.fail("ordinary edit scanned all plugins"))
        assert pm.rescan_plugin(name)
        svc._rebuild_watcher_prefixes()
        assert svc._watcher_prefixes_ref[0] is original
        groups, _ = reload_events.partition([(2, str(system / "ui/view.py"))], original)
        assert list(groups[name]) == ["ui"]
    monkeypatch.setattr(pm, "_allow_user_override", lambda: True)
    manifest = _install(user, name)
    assert pm.rescan_plugin(name)
    assert pm.get_plugin(name).path == user
    seen = []
    svc._hot_reload_requested.connect(lambda *args: seen.append(args))
    svc._emit_precise_known_changes([(2, str(system / "ui/old.py")), (2, str(user / "commands/c.md"))], original)
    assert seen == [(name, "commands")]
    svc._rebuild_watcher_prefixes()
    current = svc._watcher_prefixes_ref[0]
    assert current == {reload_events.normalize_path(user): name}
    assert original == {reload_events.normalize_path(system): name}
    manifest.unlink()
    assert pm.rescan_plugin(name)
    svc._rebuild_watcher_prefixes()
    assert svc._watcher_prefixes_ref[0] == original
    assert svc._watcher_prefixes_ref[0] is not original


@pytest.mark.parametrize("when", ["delivery", "timer", "merge"])
def test_delayed_edit_cannot_reload_replacement_source(plugin_reload_host, monkeypatch, when):
    pm, svc = plugin_reload_host
    name = "demo"
    system = pm._SYSTEM_PLUGIN_DIR / name
    user = pm._app_data_dir / pm._USER_PLUGIN_DIR_NAME / name
    _install(system, name)
    assert pm.rescan_plugin(name)
    packets, calls, timers = [], [], []
    svc._plugin_watcher_stop = threading.Event()
    svc._plugin_watcher_started = True
    svc._watch_batch_ready.connect(lambda *args: packets.append(args))
    svc._hot_reload_requested.connect(svc._on_hot_reload_requested)
    monkeypatch.setattr(svc, "_arm_reload_timer", lambda delay: timers.append(svc._do_debounced_reload))
    monkeypatch.setattr(svc, "_do_single_reload", lambda p, c: calls.append((p, c)) or {})
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda *args: None)
    monkeypatch.setattr(pm, "_allow_user_override", lambda: True)

    def send(path):
        svc._emit_precise_known_changes([(2, str(path))], svc._build_plugin_path_index())

    send(system / "ui/view.py")
    if when != "delivery":
        svc._deliver_watcher_batch(*packets.pop())
    _install(user, name)
    assert pm.rescan_plugin(name)
    assert pm.get_plugin(name).path == user
    if when == "delivery":
        svc._deliver_watcher_batch(*packets.pop())
    if when == "merge":
        send(user / "commands/active.md")
        svc._deliver_watcher_batch(*packets.pop())
    while timers:
        timers.pop()()
    assert calls == ([(name, "commands")] if when == "merge" else [])
    assert not svc.__dict__.get("_pending_watch_roots")


def test_new_source_replaces_queued_service_paths(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    name = "demo"
    system = pm._SYSTEM_PLUGIN_DIR / name
    user = pm._app_data_dir / pm._USER_PLUGIN_DIR_NAME / name
    monkeypatch.setattr(pm, "_allow_user_override", lambda: True)
    stop = svc._plugin_watcher_stop = threading.Event()
    svc._plugin_watcher_started = True
    svc._hot_reload_requested.connect(svc._on_hot_reload_requested)
    timers, calls = [], []
    monkeypatch.setattr(svc, "_arm_reload_timer", lambda delay: timers.append(svc._do_debounced_reload))
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda *args: None)
    monkeypatch.setattr(svc, "_reload_single_plugin", lambda *args, **kw: calls.append(kw["source_paths"]) or {})
    key = (name, "services")
    for root in (system, user):
        _install(root, name)
        assert pm.rescan_plugin(name)
        svc._deliver_watcher_batch(stop, (key,), False, {name: (root / "services/a.py",)}, {key: root})
    assert len(timers) == 1
    timers.pop()()
    assert calls == [(user / "services/a.py",)]
    assert not svc._pending_watch_roots and not svc._pending_source_paths


def test_reentrant_regrant_cannot_lose_new_publication(monkeypatch):
    reg = CapabilityRegistry()
    grants = set(IDS)
    monkeypatch.setattr(reg, "resolve_declared", lambda _: grants)
    producer = reg.build_pool(plugin="store", surface="tool", host=None)
    reader = reg.build_pool(plugin="client", surface="tool", host=None)
    observed = []

    def observe(ready):
        assert not reg._lock._is_owned()
        observed.append(tuple(fn() for fn in ready.values()))
        if not ready:
            grants.update(IDS)
            reg.invalidate_declared("store")
            new = reg.build_pool(plugin="store", surface="tool", host=None)
            new.provide_many({cid: lambda: 2 for cid in IDS})

    try:
        group = producer.provide_many({cid: lambda: 1 for cid in IDS})
        stale = reader[IDS[0]]
        binding = reader.inject([], observe, optional=IDS)
        grants.clear()
        reg.invalidate_declared("store")
        group()
        assert observed == [(1, 1, 1), (), (2, 2, 2)]
        assert reader[IDS[0]]() == 2
        with pytest.raises(CapabilityDenied):
            stale()
        binding()
    finally:
        reg.release_plugin("client")
        reg.clear()


@pytest.mark.parametrize(("structural", "delay"), [(False, 1), (True, 35)])
def test_preparation_consumes_only_ordinary_edit_wait(plugin_reload_host, monkeypatch, structural, delay):
    import time

    _, svc = plugin_reload_host
    stop = svc._plugin_watcher_stop = threading.Event()
    svc._plugin_watcher_started = True
    svc._hot_reload_requested.connect(svc._on_hot_reload_requested)
    delays = []
    monkeypatch.setattr(svc, "_arm_reload_timer", delays.append)
    svc._deliver_watcher_batch(stop, (("demo", "ui"),), structural, started=time.monotonic() - 0.1)
    assert delays == [delay]
