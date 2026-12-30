"""从 watchfiles 路径到真实宿主重载的回归。"""

import json
import sys
import threading
from types import ModuleType, SimpleNamespace

from drifox_zero import kernel
from tools.eol_guard import write_text_keep_eol


def _plugin(pm, name="demo", **extra):
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, json.dumps({"name": name, **extra}))
    return root


def _watch(svc):
    seen = []
    svc._watcher_dedup_cache = {}
    svc._watcher_dedup_lock = threading.Lock()
    svc._hot_reload_requested.connect(lambda name, comp: seen.append((name, comp)))
    return seen


def test_manifest_directory_noise_preserves_services_and_real_edits(plugin_reload_host):
    pm, svc = plugin_reload_host
    root = _plugin(pm)
    pm.rescan_plugin("demo")
    seen = _watch(svc)
    index = svc._build_plugin_path_index()
    folder = root / ".drifox-plugin"
    manifest = folder / "plugin.json"
    noise = (2, str(folder))
    assert svc._emit_precise_known_changes([noise], index)
    assert seen == []
    # 文件通知、目录增删与混合批次保留原来的派发语义。
    for batch in ([(2, str(manifest)), noise], [(3, str(folder))], [(1, str(folder))]):
        assert svc._emit_precise_known_changes(batch, index)
    assert seen == [("demo", "__manifest__")] * 3

    # 只有目录通知也要发现清单连续写入，不能按父目录时间戳吞掉修改。
    for version in ("1", "2"):
        write_text_keep_eol(manifest, json.dumps({"name": "demo", "version": version}))
        assert svc._emit_precise_known_changes([noise], index)
    assert seen == [("demo", "__manifest__")] * 5


def test_last_save_within_dedup_window_is_delivered(plugin_reload_host):
    pm, svc = plugin_reload_host
    root = _plugin(pm)
    path = root / "ui" / "page.py"
    path.parent.mkdir()
    pm.rescan_plugin("demo")
    seen = _watch(svc)
    for version in (1, 2):
        write_text_keep_eol(path, f"v = {version}")
        for _ in range(2):
            assert svc._emit_precise_known_changes([(2, str(path))], svc._build_plugin_path_index())
    assert seen == [("demo", "ui")] * 2


def test_atomic_replace_and_last_tool_removal(plugin_reload_host):
    pm, svc = plugin_reload_host
    root = _plugin(pm)
    path = root / "tools" / "a.py"
    path.parent.mkdir()
    write_text_keep_eol(path, "def register(registry): pass")
    pm.rescan_plugin("demo")
    seen = _watch(svc)
    path.unlink()
    assert svc._emit_precise_known_changes([(3, str(path))], svc._build_plugin_path_index())
    assert seen == [("demo", "tools")]


def test_mixed_suppressed_batch_includes_new_and_existing(plugin_reload_host):
    pm, svc = plugin_reload_host
    old = _plugin(pm)
    pm.rescan_plugin("demo")
    new = _plugin(pm, "fresh")
    seen = _watch(svc)
    svc._watcher_pending_reload = True
    svc._watcher_pending_changes = [(2, str(old / "ui/page.py")), (1, str(new / ".drifox-plugin/plugin.json"))]
    assert svc.consume_watcher_pending()
    assert sorted(seen) == sorted([("demo", "ui"), ("__NEW__", "fresh")])
    assert not pm.has_plugin("fresh")


def test_manifest_error_keeps_old_registration_and_recovers(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    root = _plugin(pm)
    (root / "commands").mkdir()
    pm.rescan_plugin("demo")
    old = pm.get_plugin("demo")
    manifest = root / ".drifox-plugin" / "plugin.json"
    called = []
    kernel.get_reloader_registry().register("commands", lambda ctx: called.append(ctx.plugin) or True)
    write_text_keep_eol(manifest, "{")
    svc._do_single_reload("demo", "__manifest__")
    assert pm.get_plugin("demo") is old and not called
    write_text_keep_eol(manifest, '{"name":"demo","version":"2.0.0"}')
    assert svc._do_single_reload("demo", "__manifest__")["commands"]
    assert called == [pm.get_plugin("demo")] and called[0].version == "2.0.0"


def test_delete_cannot_purge_another_plugins_modules(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    root = _plugin(pm, module_prefixes=["other_mod", "owned_mod"])
    (root / "skills").mkdir()
    pm.rescan_plugin("demo")
    for mod, directory in (("other_mod", root.parent / "other"), ("owned_mod", root)):
        module = ModuleType(mod)
        module.__file__ = str(directory / "a.py")
        monkeypatch.setitem(sys.modules, mod, module)
    (root / ".drifox-plugin/plugin.json").unlink()
    svc._do_single_reload("demo", "__manifest__")
    assert "other_mod" in sys.modules and "owned_mod" not in sys.modules


def test_debounced_manifest_and_sentinel_collapse_by_real_name(plugin_reload_host, monkeypatch):
    _, svc = plugin_reload_host
    seen, changes = [], []
    monkeypatch.setattr(svc, "_do_single_reload", lambda p, c: seen.append((p, c)) or {"skills": True})
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name: changes.append(name))
    svc._pending_reload_targets = {
        ("b", "ui"),
        ("b", "__manifest__"),
        ("a", "commands"),
        ("__NEW__", "a"),
        ("__NEW__", "c"),
    }
    svc._do_debounced_reload()
    assert seen == [("__NEW__", "a"), ("b", "__manifest__"), ("__NEW__", "c")]
    assert changes == ["a", "b", "c"]


def test_process_retirement_only_terminates_the_previous_generation(monkeypatch):
    import threading

    from plugins.tool_backend.capabilities.process_registry import ProcessRegistry

    reg = ProcessRegistry()
    calls, jobs = [], []
    reg._records["a"] = ["old"]
    monkeypatch.setattr(reg, "_terminate", lambda record: calls.append(record) or True)
    monkeypatch.setattr(
        threading,
        "Thread",
        lambda target, args, **kw: SimpleNamespace(start=lambda: jobs.append(lambda: target(*args))),
    )
    reg.retire_plugin("a")
    reg.retire_plugin("a")
    reg._records["a"] = ["new"]
    assert not calls and len(jobs) == 1
    jobs[0]()
    assert calls == ["old"]
    assert reg._records == {"a": ["new"]}


def test_startup_idle_observes_watcher_and_delivery(plugin_reload_host, monkeypatch):
    _, host = plugin_reload_host
    clock = SimpleNamespace(monotonic=lambda: 30.0)
    monkeypatch.setattr("plugins.extension_host.host.time", clock)
    assert host.reload_idle_ms() is None

    def prepare(*args):
        assert host.reload_idle_ms() == 0

    monkeypatch.setattr(host, "_emit_precise_known_changes", prepare)
    host._dispatch_watcher_changes([], {})
    clock.monotonic = lambda: 30.25
    assert host.reload_idle_ms() == 250
    host._reload_pending = True
    assert host.reload_idle_ms() == 0
    host._reload_pending = False
    monkeypatch.setattr(host, "_replay_pending_config_cards", lambda: None)
    monkeypatch.setattr(host, "_trigger_plugin_changed_hook", lambda *args: None)
    host.emit_plugin_changed({}, "demo")
    assert host.reload_idle_ms() == 0
