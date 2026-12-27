"""真实宿主跨 Qt 分片。一个插件只重扫、广播一次，旧批次不能跨实例运行。"""

import os
import threading

import pytest

from drifox_zero.kernel import get_reloader_registry
from tools.eol_guard import write_text_keep_eol as write

_NAME = "split-demo"
_COMPONENTS = ("commands", "skills", "ui")


@pytest.fixture
def split(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / _NAME
    (root / ".drifox-plugin").mkdir(parents=True)
    write(root / ".drifox-plugin/plugin.json", '{"name":"split-demo","capabilities":[]}')
    for component in _COMPONENTS:
        (root / component).mkdir()
    write(root / "ui/__init__.py", "")
    assert pm.rescan_plugin(_NAME)
    calls, scans, signals, timers = [], [], [], []
    scan = pm.rescan_plugin
    monkeypatch.setattr(pm, "rescan_plugin", lambda name: scans.append(name) or scan(name))
    monkeypatch.setattr(svc, "_RELOAD_BUDGET_MS", 0)
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name: signals.append((name, result.copy())))
    monkeypatch.setattr(svc, "_arm_reload_timer", lambda delay: timers.append(svc._do_debounced_reload))
    for component in _COMPONENTS:
        get_reloader_registry().register(component, lambda ctx: calls.append(ctx.component) or True)
        svc._schedule_debounced_reload(_NAME, component)
    return pm, svc, calls, scans, signals, timers


def test_one_scan_and_final_signal_for_split_work(split):
    _, svc, calls, scans, signals, timers = split
    for component in _COMPONENTS:
        assert len(timers) == 1 and not signals
        timers.pop()()
        assert calls[-1] == component
    assert not svc._reload_pending and not timers
    assert scans == [_NAME] and calls == list(_COMPONENTS)
    assert len(signals) == 1 and signals[0][0] == _NAME
    assert all(signals[0][1][c] for c in _COMPONENTS)


def test_same_component_resaved_while_paused_runs_after_publication(split):
    _, svc, calls, scans, signals, timers = split
    timers.pop()()
    svc._schedule_debounced_reload(_NAME, "commands")
    while timers:
        timers.pop()()
    assert scans == [_NAME, _NAME]
    assert calls == [*_COMPONENTS, "commands"]
    assert len(signals) == 2


@pytest.mark.parametrize("reason", ["disabled", "blocked", "unloaded", "stop"])
def test_old_work_cannot_resume_after_retirement(split, reason):
    pm, svc, calls, _, signals, timers = split
    timers.pop()()
    if reason == "disabled":
        pm.get_plugin(_NAME).disabled_by_user = True
    elif reason == "blocked":
        pm.get_plugin(_NAME).api_compatible = False
    elif reason == "unloaded":
        pm._plugins.pop(_NAME)
    else:
        svc._stop_plugin_watcher(wait=False)
    timers.pop()()
    assert calls == ["commands"] and not signals and not timers and not svc._reload_pending


def test_authorization_and_shared_module_changes_finish_synchronously(split):
    pm, _, calls, _, signals, timers = split
    path = pm.get_plugin(_NAME).path / ".drifox-plugin/plugin.json"
    write(path, '{"name":"split-demo","capabilities":["session.read"],"module_prefixes":["demo_core"]}')
    timers.pop()()
    assert calls == list(_COMPONENTS) and len(signals) == 1 and not timers


def test_manual_reload_is_synchronous_even_when_an_editor_batch_is_pending(split):
    _, svc, calls, _, signals, timers = split
    timers.pop()()
    result = svc._reload_single_plugin(_NAME, "__manifest__")
    assert all(result[c] for c in _COMPONENTS)
    assert calls == ["commands", *_COMPONENTS]
    assert len(timers) == 1 and not signals
    timers.pop()()
    assert calls == ["commands", *_COMPONENTS] and not timers and not signals


@pytest.mark.parametrize("event", ["__manifest__", ""])
def test_structure_change_supersedes_paused_snapshot(split, event):
    pm, svc, calls, scans, signals, timers = split
    timers.pop()()
    path = pm.get_plugin(_NAME).path / ".drifox-plugin/plugin.json"
    write(path, '{"name":"split-demo","capabilities":["session.read"]}')
    svc._schedule_debounced_reload(_NAME, event)
    while timers:
        timers.pop()()
    assert scans == [_NAME, _NAME] and calls == ["commands", *_COMPONENTS]
    assert len(signals) == 1 and all(signals[0][1][c] for c in _COMPONENTS)


def test_shared_reload_paths_never_split_even_with_unchanged_manifest(split):
    pm, _, calls, _, signals, timers = split
    path = pm.get_plugin(_NAME).path / ".drifox-plugin/plugin.json"
    write(path, '{"name":"split-demo","reload_paths":{"core":["ui","commands"]}}')
    assert pm.rescan_plugin(_NAME)
    timers.pop()()
    assert calls == list(_COMPONENTS) and len(signals) == 1 and not timers


def test_queued_file_batch_cannot_cross_watcher_restart(plugin_reload_host, qtbot):
    _, svc = plugin_reload_host
    old, new, received = threading.Event(), threading.Event(), []
    svc._plugin_watcher_stop = old
    svc._watch_batch_ready.connect(svc._deliver_watcher_batch)
    svc._hot_reload_requested.connect(lambda name, c: received.append((name, c)))
    worker = threading.Thread(target=lambda: svc._watch_batch_ready.emit(old, (("old", "tools"),), False))
    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive()
    old.set()
    svc._plugin_watcher_stop = new
    worker = threading.Thread(target=lambda: svc._watch_batch_ready.emit(new, (("new", "ui"), ("new", "tools")), False))
    worker.start()
    worker.join(timeout=2)
    qtbot.waitUntil(lambda: len(received) >= 2)
    assert received == [("new", "ui"), ("new", "tools")]


@pytest.mark.parametrize("disabled_name", [_NAME, "base", "unrelated"])
def test_settings_sync_between_slices_stops_only_affected_work(split, monkeypatch, disabled_name):
    pm, svc, calls, scans, signals, timers = split
    disabled = set()
    monkeypatch.setattr(pm, "_get_disabled_set", disabled.copy)
    for name in ("base", "unrelated"):
        path = pm._SYSTEM_PLUGIN_DIR / name / ".drifox-plugin/plugin.json"
        path.parent.mkdir(parents=True)
        write(path, '{"name":"' + name + '","capabilities":[]}')
        assert pm.rescan_plugin(name)
    root = pm.get_plugin(_NAME).path
    write(
        root / ".drifox-plugin/plugin.json",
        '{"name":"split-demo","capabilities":[],"dependencies":{"plugins":{"base":"*"}}}',
    )
    assert pm.rescan_plugin(_NAME)
    scans.clear()
    stopped = []
    monkeypatch.setattr(svc, "_deactivate_instance", lambda p: stopped.append(p.name) or {"commands": True})
    timers.pop()()
    assert calls == ["commands"]
    disabled.add(disabled_name)
    while timers:
        timers.pop()()
    assert scans == [_NAME]
    assert stopped == ([_NAME, "base"] if disabled_name == "base" else [disabled_name])
    assert calls == (list(_COMPONENTS) if disabled_name == "unrelated" else ["commands"])
    assert [name for name, _ in signals] == (["unrelated", _NAME] if disabled_name == "unrelated" else stopped)
    assert not svc._reload_pending


@pytest.mark.parametrize("replacement", ["same-stamp", "invalid", "removed", "identical"])
def test_resume_checks_manifest_before_watcher_notification(split, replacement):
    pm, svc, calls, scans, signals, timers = split
    timers.pop()()
    path = pm.get_plugin(_NAME).path / ".drifox-plugin/plugin.json"
    stamp = path.stat()
    if replacement == "removed":
        path.unlink()
    elif replacement == "invalid":
        write(path, "{")
    else:
        body = path.read_text()
        if replacement == "same-stamp":
            body = body.replace('"capabilities":[]', '"api_version":2  ')
        write(path, body)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert path.stat().st_size == stamp.st_size
    timers.pop()()
    if replacement == "identical":
        assert calls == ["commands", "skills"]
    else:
        assert calls == ["commands"] and not signals
        assert (_NAME, "__manifest__") in svc._pending_reload_targets
    while timers:
        timers.pop()()
    if replacement == "invalid":
        assert calls == ["commands"] and pm.has_plugin(_NAME)
    elif replacement == "removed":
        assert not pm.has_plugin(_NAME)
    elif replacement == "identical":
        assert scans == [_NAME] and calls == list(_COMPONENTS)
    else:
        assert scans == [_NAME, _NAME] and calls == ["commands", *_COMPONENTS]
    assert not svc._reload_pending


def test_revocation_is_applied_before_next_component_even_without_watch_event(split, monkeypatch):
    from drifox_zero.capabilities.pool import CapabilityDenied
    from drifox_zero.capabilities.registry import CapabilityRegistry

    pm, _, calls, scans, _, timers = split
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    path = pm.get_plugin(_NAME).path / ".drifox-plugin/plugin.json"
    initial = path.read_text().replace("[]", '["process.start"]')
    write(path, initial)
    assert pm.rescan_plugin(_NAME)
    scans.clear()

    def pool():
        return reg.build_pool(surface="ui", plugin=_NAME, host=None)

    reg.register("process.start", lambda _: lambda: "ok", surface="ui")
    saved = pool()["process.start"]
    checked = []

    def next_component(ctx):
        checked.append(pool().status("process.start"))
        return True

    get_reloader_registry().register("skills", next_component)
    try:
        timers.pop()()
        assert calls == ["commands"] and saved() == "ok"
        stamp = path.stat()
        write(path, initial.replace("process.start", "session.write"))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert path.stat().st_size == stamp.st_size
        while timers:
            timers.pop()()
        assert checked == ["undeclared"]
        assert scans == [_NAME, _NAME]
        with pytest.raises(CapabilityDenied):
            saved()
    finally:
        reg.clear()


def test_same_slice_rechecks_manifest_after_plugin_callback(split, monkeypatch):
    pm, svc, calls, scans, _, timers = split
    monkeypatch.setattr(svc, "_RELOAD_BUDGET_MS", 500)
    path = pm.get_plugin(_NAME).path / ".drifox-plugin/plugin.json"
    changed = '{"name":"split-demo","capabilities":["session.read"]}'

    def first(ctx):
        calls.append(ctx.component)
        if path.read_text() != changed:
            write(path, changed)
        return True

    get_reloader_registry().register("commands", first)
    timers.pop()()
    assert calls == ["commands"] and len(timers) == 1
    timers.pop()()
    assert scans == [_NAME, _NAME]
    assert calls == ["commands", *_COMPONENTS]
    assert pm.get_plugin(_NAME).manifest["capabilities"] == ["session.read"]
    assert not timers


def test_slow_component_yields_before_budget_overrun(split, monkeypatch):
    from types import SimpleNamespace

    from plugins.extension_host import host

    _, svc, calls, scans, signals, timers = split
    now = [0.0]
    monkeypatch.setattr(host, "time", SimpleNamespace(perf_counter=lambda: now[0], time=host.time.time))
    monkeypatch.setattr(svc, "_RELOAD_BUDGET_MS", 6)

    def slow(ctx):
        calls.append(ctx.component)
        now[0] += 0.004
        return True

    get_reloader_registry().register("commands", slow)
    timers.pop()()
    assert calls == ["commands"] and len(timers) == 1 and not signals
    timers.pop()()
    assert calls == list(_COMPONENTS) and scans == [_NAME]
    assert len(signals) == 1 and not timers
