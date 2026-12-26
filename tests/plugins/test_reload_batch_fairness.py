"""固定批次跨 Qt 分片推进，重入不会导致饥饿、重复启动或跨代广播。"""

from app.plugins import plugin_deps


def _isolated(svc, monkeypatch):
    timers, calls, events = [], [], []
    monkeypatch.setattr(svc, "_RELOAD_BUDGET_MS", 0)
    monkeypatch.setattr(svc, "_arm_reload_timer", lambda delay: timers.append(svc._do_debounced_reload))
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name="": events.append(name))
    monkeypatch.setattr(svc, "_do_single_reload", lambda p, c: calls.append((p, c)) or {})
    return timers, calls, events


def test_repeated_edits_cannot_starve_other_plugins(plugin_reload_host, monkeypatch):
    _, svc = plugin_reload_host
    timers, calls, events = _isolated(svc, monkeypatch)
    topology = []
    sort = plugin_deps.topo_order
    monkeypatch.setattr(plugin_deps, "topo_order", lambda names, deps: topology.append(names) or sort(names, deps))
    for name in ("c", "a", "b"):
        svc._schedule_debounced_reload(name, "ui")
    for _ in range(3):
        timers.pop()()
        svc._schedule_debounced_reload("a", "ui")
    assert events == ["a", "b", "c"]
    assert len(topology) == 1
    timers.pop()()
    assert calls == [(n, "ui") for n in ("a", "b", "c", "a")]
    assert not timers and not svc._reload_pending


def test_waiting_targets_merge_and_full_scan_does_not_consume_new_edits(plugin_reload_host, monkeypatch):
    _, svc = plugin_reload_host
    timers, calls, events = _isolated(svc, monkeypatch)
    monkeypatch.setattr(svc, "reload_plugin_subsystems", lambda: calls.append(("full", "")) or {})
    for name in ("a", "b", "c"):
        svc._schedule_debounced_reload(name, "ui")
    svc._schedule_debounced_reload()
    timers.pop()()
    svc._schedule_debounced_reload("b", "__manifest__")
    svc._schedule_debounced_reload("c", "skills")
    svc._schedule_debounced_reload("a", "commands")
    while timers:
        timers.pop()()
    assert calls == [
        ("a", "ui"),
        ("b", "__manifest__"),
        ("c", ("skills", "ui")),
        ("full", ""),
        ("a", "commands"),
    ]
    assert events == ["a", "b", "c", "", "a"]


def test_stop_during_reload_retires_rest_of_batch_and_signal(plugin_reload_host, monkeypatch):
    _, svc = plugin_reload_host
    timers, calls, events = _isolated(svc, monkeypatch)

    def shutdown(name, component):
        calls.append(name)
        svc._stop_plugin_watcher(wait=False)
        return {"ui": True}

    monkeypatch.setattr(svc, "_do_single_reload", shutdown)
    for name in ("a", "b"):
        svc._schedule_debounced_reload(name, "ui")
    timers.pop()()
    assert calls == ["a"]
    assert not events and not timers and not svc._reload_pending


def test_failed_dependency_lookup_does_not_stall_later_edits(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    timers, _, events = _isolated(svc, monkeypatch)

    def unavailable(name):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(pm, "get_plugin", unavailable)
    for name in ("b", "a"):
        svc._schedule_debounced_reload(name, "ui")
    while timers:
        timers.pop()()
    svc._schedule_debounced_reload("c", "ui")
    timers.pop()()
    assert events == ["a", "b", "c"] and not svc._reload_pending
