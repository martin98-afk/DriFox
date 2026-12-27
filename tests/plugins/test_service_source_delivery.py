"""保存路径与重载请求同批交付，手动重载、停止监听与新一轮保存彼此隔离。"""

from threading import Event

import pytest

from drifox_zero import distribution
from drifox_zero.loaders import service_loader
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def delivery(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    base = pm._SYSTEM_PLUGIN_DIR.parent.resolve()
    pm._SYSTEM_PLUGIN_DIR = base / "plugins"
    monkeypatch.setattr(distribution, "_root", base)
    root = pm._SYSTEM_PLUGIN_DIR / "source_probe"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"source_probe","capabilities":[]}')
    (root / "services").mkdir()
    write(root / "services/__init__.py", "def register_services(pool): pass")
    assert pm.rescan_plugin(root.name)
    original = distribution.bundled()
    monkeypatch.setattr(distribution, "bundled", lambda: {**original, root.name: {}})
    seen, queued, timers = [], [], []
    host._plugin_watcher_stop = Event()
    host._plugin_watcher_started = True
    host._watch_batch_ready.connect(lambda *args: queued.append(args))
    host._hot_reload_requested.connect(host._on_hot_reload_requested)
    monkeypatch.setattr(host, "_arm_reload_timer", lambda delay: timers.append(host._do_debounced_reload))
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *args: None)

    def save(filename):
        path = root / "services" / filename
        write(path, "value = 1")
        assert host._emit_precise_known_changes([(2, str(path))], host._build_plugin_path_index())
        return path

    def reload(name, plugin, *, source_paths):
        assert name == root.name and plugin is not None
        seen.append(set(source_paths))
        return True

    monkeypatch.setattr(service_loader, "reload_services", reload)
    return host, root.name, save, seen, queued, timers


def test_overlapping_delivery_cannot_steal_next_batch(delivery):
    host, name, save, seen, queued, timers = delivery
    a = save("a.py")
    host._deliver_watcher_batch(*queued.pop())
    b = save("b.py")
    host._reload_single_plugin(name, "services")
    assert seen == [set()]
    timers.pop()()
    assert seen == [set(), {a}]
    host._deliver_watcher_batch(*queued.pop())
    c = save("c.py")
    host._deliver_watcher_batch(*queued.pop())
    assert len(timers) == 1
    timers.pop()()
    assert seen == [set(), {a}, {b, c}]


def test_watcher_stop_retires_both_scheduled_and_inflight_paths(delivery):
    host, name, save, seen, queued, timers = delivery
    save("scheduled.py")
    host._deliver_watcher_batch(*queued.pop())
    save("inflight.py")
    host._stop_plugin_watcher(wait=False)
    host._plugin_watcher_stop = Event()
    host._plugin_watcher_started = True
    host._reload_stopped = False
    host._deliver_watcher_batch(*queued.pop())
    timers.clear()
    fresh = save("new.py")
    host._deliver_watcher_batch(*queued.pop())
    timers.pop()()
    assert seen == [{fresh}]


def test_explicit_manifest_supersedes_partial_source_request(delivery):
    host, name, save, seen, queued, timers = delivery
    save("a.py")
    host._deliver_watcher_batch(*queued.pop())
    host._schedule_debounced_reload(name, "__manifest__")
    timers.pop()()
    assert seen == [set()]
    assert not host._pending_source_paths


@pytest.mark.parametrize("order", ["together", "source_first", "manifest_first"])
def test_manifest_save_and_source_save_keep_changed_files_for_retry(delivery, order):
    host, name, save, seen, queued, timers = delivery
    path = save("a.py")
    source_batch = queued.pop()
    manifest = path.parent.parent / ".drifox-plugin/plugin.json"
    events = [(2, str(manifest))]
    if order == "together":
        path = path.with_name("b.py")
        write(path, "value = 2")
        events.append((2, str(path)))
    assert host._emit_precise_known_changes(events, host._build_plugin_path_index())
    if order == "source_first":
        host._deliver_watcher_batch(*source_batch)
    host._deliver_watcher_batch(*queued.pop())
    if order == "manifest_first":
        host._deliver_watcher_batch(*source_batch)
    timers.pop()()
    assert seen == [{path, manifest}]
    assert not host._pending_source_paths


def test_explicit_manifest_before_file_event_still_checks_entire_plugin(delivery):
    host, name, save, seen, queued, timers = delivery
    host._schedule_debounced_reload(name, "__manifest__")
    save("late.py")
    host._deliver_watcher_batch(*queued.pop())
    timers.pop()()
    assert seen == [set()] and not host._pending_source_paths
    next_file = save("next.py")
    host._deliver_watcher_batch(*queued.pop())
    timers.pop()()
    assert seen[-1] == {next_file}


def test_watcher_manifest_alone_does_not_scan_unrelated_source(delivery):
    from plugins.extension_host.managers.plugin_manager import PluginManager

    host, name, _, seen, queued, timers = delivery
    path = PluginManager.get_instance().get_plugin(name).path / ".drifox-plugin/plugin.json"
    assert host._emit_precise_known_changes([(2, str(path))], host._build_plugin_path_index())
    host._deliver_watcher_batch(*queued.pop())
    timers.pop()()
    assert seen == [{path}] and not host._pending_source_paths
    host._reload_single_plugin(name, "__manifest__")
    assert seen[-1] == set()


def test_turn_waiting_full_refresh_cannot_be_narrowed_by_a_new_save(delivery, monkeypatch):
    from types import SimpleNamespace

    from drifox_zero import turns
    from plugins.extension_host import host as host_module
    from plugins.extension_host.managers.plugin_manager import PluginManager

    host, name, save, seen, queued, timers = delivery
    resumes = []
    monkeypatch.setattr(host_module, "dispatch", SimpleNamespace(call_later=lambda delay, fn: resumes.append(fn)))
    monkeypatch.setattr(turns, "busy", lambda: False)
    plugin = PluginManager.get_instance().get_plugin(name)
    host._wait_for_turn(SimpleNamespace(name=name, plugin=plugin, source_paths=()), "services")
    save("late.py")
    host._deliver_watcher_batch(*queued.pop())
    resumes.pop()()
    timers.pop()()
    assert seen == [set()] and not host._pending_source_paths


def test_repairing_partial_manifest_retries_queued_sources(delivery):
    host, name, save, seen, queued, timers = delivery
    path = save("a.py")
    manifest = path.parent.parent / ".drifox-plugin/plugin.json"
    original = manifest.read_text()
    write(manifest, "{")
    host._deliver_watcher_batch(*queued.pop())
    timers.pop()()
    assert not seen
    write(manifest, original)
    assert host._emit_precise_known_changes([(2, str(manifest))], host._build_plugin_path_index())
    host._deliver_watcher_batch(*queued.pop())
    timers.pop()()
    assert seen == [{path, manifest}]
    assert not host._pending_source_paths


def test_shared_service_waits_for_both_turns(delivery, monkeypatch, qtbot):
    """注册表支持并发换代时，共享服务的普通业务修改仍须等待最后一个回合。"""
    from drifox_zero import turns

    host, name, save, seen, queued, timers = delivery
    catalog = {**distribution.bundled(), name: {"system_services": {"turn_bound": True}}}
    monkeypatch.setattr(distribution, "bundled", lambda: catalog)
    turns.pin(host, "desktop")
    turns.pin(host, "im")
    try:
        first = save("first.py")
        host._deliver_watcher_batch(*queued.pop())
        timers.pop()()
        assert not seen and (name, "services") in host._turn_waiting
        turns.release(host, "desktop")
        second = save("second.py")
        host._deliver_watcher_batch(*queued.pop())
        timers.pop()()
        assert not seen and not timers
    finally:
        turns.release(host, "desktop")
        turns.release(host, "im")
    qtbot.waitUntil(lambda: len(timers) == 1)
    timers.pop()()
    assert seen == [{first, second}]
    assert not host._turn_waiting and not host._pending_source_paths
