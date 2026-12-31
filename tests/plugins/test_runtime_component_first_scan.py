"""组件首次扫描共享、失败重试与重复 ID 的作用域归属。"""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from plugins.extension_host.loaders import runtime_component_loader as runtime
from plugins.runtime_bridge.registries.loop_policy_registry import LoopPolicyRegistry
from tools.eol_guard import write_text_keep_eol

ITEM = 'class Item:\n    id = "shared"\ndef register(registry):\n    registry.register(Item())\n'


@pytest.fixture
def cold(monkeypatch, plugin_reload_host):
    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR
    registry = LoopPolicyRegistry()
    monkeypatch.setattr(runtime, "_plugin_roots", lambda: [root])
    monkeypatch.setattr(runtime, "_LOADER_SPECS", {"loop_policies": lambda: registry})
    for key in ("_warmup_component_stamps", "_warmup_component_done", "_watchers", "_loaders"):
        monkeypatch.setattr(runtime, key, {})
    loader = runtime._persistent_loader("loop_policies")
    yield root, loader
    loader.unload_plugin("rt-start")


def _entry(root, source="def register(registry): pass\n"):
    entry = root / "rt-start" / "loop_policies" / "entry.py"
    entry.parent.mkdir(parents=True, exist_ok=True)
    write_text_keep_eol(entry, source)


def test_watcher_first_keeps_registered_instance_until_explicit_reload(cold):
    root, loader = cold
    _entry(root, ITEM)
    watcher = runtime.ensure_runtime_watcher("loop_policies")
    original = loader._registry.policies()["shared"]
    scope = sys.modules[original.__module__].__drifox_runtime_scope__

    assert runtime.warmup_component("loop_policies") is None
    assert runtime.warmup_host_components() == {"loop_policies": {"rt-start"}}
    assert loader._registry.policies()["shared"] is original
    assert not scope.closed
    watcher.scan_now()
    assert loader._registry.policies()["shared"] is not original
    assert scope.closed


def test_watcher_and_worker_share_inflight_scan(cold, monkeypatch):
    _, loader = cold
    started, release = threading.Event(), threading.Event()
    calls = []

    def scan():
        calls.append(True)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return set()

    monkeypatch.setattr(loader, "scan_roots", scan)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(runtime.ensure_runtime_watcher, "loop_policies")
        try:
            assert started.wait(3)
            assert runtime.warmup_component("loop_policies") is None
        finally:
            release.set()
        watcher = future.result(timeout=3)
    assert runtime.ensure_runtime_watcher("loop_policies") is watcher
    assert len(calls) == 1


def test_watcher_waits_for_inflight_worker_without_restarting_it(cold, monkeypatch):
    _, loader = cold
    started, release = threading.Event(), threading.Event()

    def scan():
        assert not started.is_set()
        started.set()
        assert release.wait(5)
        return set()

    monkeypatch.setattr(loader, "scan_roots", scan)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(runtime.warmup_component, "loop_policies")
        try:
            assert started.wait(3)
            done = runtime._warmup_component_done["loop_policies"]
            wait = done.wait

            def observe_wait(timeout):
                release.set()
                return wait(timeout)

            monkeypatch.setattr(done, "wait", observe_wait)
            runtime.ensure_runtime_watcher("loop_policies")
            assert done.is_set()
        finally:
            release.set()
        assert future.result(timeout=3) == set()


def test_repeated_warmup_does_not_yield_between_already_loaded_components(cold, monkeypatch):
    sleeps = []
    monkeypatch.setattr(runtime, "time", SimpleNamespace(perf_counter=runtime.time.perf_counter, sleep=sleeps.append))
    runtime.warmup_runtime_components()
    sleeps.clear()
    assert runtime.warmup_runtime_components() == {}
    assert not sleeps


def test_discovery_rechecks_enabled_plugins_once(cold, plugin_reload_host, plugin_enabled, monkeypatch):
    root, loader = cold
    pm, _ = plugin_reload_host
    _entry(root, ITEM)
    monkeypatch.setattr(pm, "_initialized", False)
    restore = plugin_enabled("rt-start")
    try:
        runtime.ensure_runtime_watcher("loop_policies")
        assert "shared" in loader._registry.policies()
    finally:
        restore()
    pm._initialized = True
    monkeypatch.setattr(pm, "has_plugin", lambda name: name == "rt-start")
    monkeypatch.setattr(pm, "is_enabled", lambda _: False)
    assert runtime.warmup_component("loop_policies") == set()
    assert not loader._registry.policies()
    assert runtime.warmup_component("loop_policies") is None


def test_watcher_cannot_mark_failed_entry_as_warmed(cold):
    root, loader = cold
    _entry(root, 'def register(registry): raise OSError("transient")\n')
    runtime.ensure_runtime_watcher("loop_policies")
    assert not loader._sources
    _entry(root)
    assert runtime.warmup_component("loop_policies") == {"rt-start"}
    assert runtime.warmup_component("loop_policies") is None


def test_watcher_retries_if_scan_raises(cold, monkeypatch):
    root, loader = cold
    root.mkdir(exist_ok=True, parents=True)

    def fail(_):
        raise OSError("transient")

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "_ordered_plugin_dirs", fail)
        with pytest.raises(OSError):
            runtime.ensure_runtime_watcher("loop_policies")
    runtime.ensure_runtime_watcher("loop_policies")
    assert loader._scan_roots_cache == [root]


def test_watcher_registration_is_reentrant(cold, monkeypatch):
    _, loader = cold
    nested = []

    def scan():
        assert not runtime._watchers_lock.locked()
        event = runtime._warmup_component_done["loop_policies"]
        monkeypatch.setattr(event, "wait", lambda *_: pytest.fail("注册回调不能等待自己"))
        nested.append(runtime.ensure_runtime_watcher("loop_policies"))
        return set()

    monkeypatch.setattr(loader, "scan_roots", scan)
    watcher = runtime.ensure_runtime_watcher("loop_policies")
    assert nested == [watcher]


def test_duplicate_entry_retires_only_its_own_scope(cold, monkeypatch):
    root, loader = cold
    _entry(root, ITEM)
    write_text_keep_eol(root / "rt-start" / "loop_policies" / "second.py", ITEM)
    scopes = []
    original = runtime.contribute

    def track(component, scope, register, submit):
        scopes.append(scope)
        return original(component, scope, register, submit)

    monkeypatch.setattr(runtime, "contribute", track)
    assert loader.scan_roots() == {"rt-start"}
    assert [scope.closed for scope in scopes] == [False, True]
    assert set(loader._modules["rt-start"]) == {loader._registry.policies()["shared"].__module__}
    assert loader.reload_plugin("rt-start")
    assert [scope.closed for scope in scopes] == [True, True, False, True]
    loader.unload_plugin("rt-start")
    assert all(scope.closed for scope in scopes)


def test_user_registration_without_override_skips_shadow_scan(cold, monkeypatch):
    root, loader = cold
    _entry(root, ITEM)
    monkeypatch.setattr(runtime, "_root_kind", lambda _: "user")

    class Offers(dict):
        def values(self):
            pytest.fail("新增 ID 不应遍历全部候选入口")

    loader._offers = Offers()
    assert loader.scan_roots() == {"rt-start"}
    assert "shared" in loader._registry.policies()


def test_partial_entry_owns_only_the_ids_it_registered(cold, tmp_path, monkeypatch):
    root, loader = cold
    _entry(root, ITEM)
    second = root / "rt-start" / "loop_policies" / "second.py"
    write_text_keep_eol(second, ITEM + '    other = Item()\n    other.id = "unique"\n    registry.register(other)\n')
    user = tmp_path / "user"
    monkeypatch.setattr(runtime, "_root_kind", lambda path: "user" if path == user else "system")
    assert loader.scan_roots([root, user]) == {"rt-start"}
    initial = loader._registry.policies()
    scope = sys.modules[initial["unique"].__module__].__drifox_runtime_scope__
    override = user / "other" / "loop_policies" / "entry.py"
    override.parent.mkdir(parents=True)
    write_text_keep_eol(override, ITEM.replace("shared", "unique"))
    try:
        assert loader.reload_plugin("other")
        assert scope.closed
        assert loader._registry.policies()["shared"] is initial["shared"]
    finally:
        loader.unload_plugin("other")
    restored = loader._registry.policies()
    assert restored["shared"] is initial["shared"]
    assert restored["unique"] is not initial["unique"]
    assert restored["unique"].__module__ == initial["unique"].__module__
