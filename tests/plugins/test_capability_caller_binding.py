"""SDK 调用方身份与窗口销毁回调的生命周期。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QObject

from plugins.extension_host.capabilities import resolve
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host.managers.plugin_manager import PluginManager


def test_repeated_callback_binds_destroyed_once():
    first = QObject()
    second = QObject()
    resolve.note_host("binding-test", first)
    baseline = first.receivers(first.destroyed)
    assert baseline > 0
    try:
        for _ in range(50):
            for host in (second, first):
                resolve.note_host("binding-test", host)
                resolve.note_host("same-host", host)
        assert first.receivers(first.destroyed) == baseline
        assert second.receivers(second.destroyed) == baseline
        second.destroyed.emit()
        assert resolve._plugin_hosts["binding-test"] is first
        first.destroyed.emit()
        assert not {"binding-test", "same-host"}.intersection(resolve._plugin_hosts)
    finally:
        resolve.forget_host("binding-test")
        resolve.forget_host("same-host")


def test_deferred_tab_deletion_keeps_replacement_and_uses_one_native_slot(qapp):
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QWidget

    old, current = QWidget(), QWidget()
    baseline = old.receivers(old.destroyed)
    resolve.note_host("switching", old)
    resolve.note_host("closing", old)
    connections = old.receivers(old.destroyed) - baseline
    resolve.note_host("switching", current)
    old.deleteLater()
    QCoreApplication.sendPostedEvents(old, QEvent.DeferredDelete)
    assert "closing" not in resolve._plugin_hosts
    assert resolve._plugin_hosts["switching"] is current
    current.deleteLater()
    QCoreApplication.sendPostedEvents(current, QEvent.DeferredDelete)
    assert "switching" not in resolve._plugin_hosts
    assert connections == 1


def test_background_binding_cleans_up_if_tab_closes_before_delivery(qapp):
    from threading import Thread

    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QWidget

    old = QWidget()
    worker = Thread(target=resolve.note_host, args=("late-bind", old))
    worker.start()
    worker.join(timeout=3)
    assert not worker.is_alive() and resolve._plugin_hosts["late-bind"] is old
    old.deleteLater()
    QCoreApplication.sendPostedEvents(old, QEvent.DeferredDelete)
    qapp.processEvents()
    assert "late-bind" not in resolve._plugin_hosts


def test_explicit_name_cannot_borrow_a_second_plugins_manifest(tmp_path, monkeypatch):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "allowed", surface="tool")
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr("drifox_zero.capabilities.bootstrap.ensure_registered", lambda _: None)
    pm = PluginManager()
    monkeypatch.setattr(PluginManager, "_instance", pm)
    roots = tmp_path / "plugins"
    pm._plugins = {
        "demo": SimpleNamespace(path=roots / "demo", manifest={"capabilities": []}),
        "other": SimpleNamespace(path=roots / "other", manifest={"capabilities": ["session.read"]}),
    }
    source = roots / "demo" / "tools" / "probe.py"
    ns = {"resolve": resolve}
    exec(
        compile(
            "def probe(name):\n"
            '    return resolve.caps_for("session.read", plugin=name, surface="tool"), '
            'resolve.pool_for(plugin=name, surface="tool")\n',
            str(source),
            "exec",
        ),
        ns,
    )
    assert ns["probe"]("other") == (None, None)
    assert ns["probe"]("demo")[0] is None
    assert resolve.caps_for("session.read", plugin="other", surface="tool") == "allowed"


@pytest.mark.parametrize("legacy", [False, True])
def test_saved_sensitive_function_tracks_its_own_authority_only(legacy, monkeypatch):
    reg = CapabilityRegistry()
    permissions = {"process.start"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _name: permissions)
    reg.register("process.start", lambda _: lambda: 1)
    if legacy:
        reg.register("process.start", lambda _: lambda: 1, legacy_key="launch")
    pool = reg.build_pool(plugin="probe", host=None, surface="ui")
    saved = pool.legacy("launch", "process.start") if legacy else pool["process.start"]
    reg.register("session.read", lambda _: None)
    reg.invalidate_declared("unrelated")
    assert saved() == 1
    reg.register("process.start", lambda _: lambda: 2, legacy_key="launch" if legacy else "")
    with pytest.raises(CapabilityDenied) as err:
        saved()
    assert err.value.reason == "replaced"
    current = pool.legacy("launch", "process.start") if legacy else pool["process.start"]
    assert current() == 2
    permissions.clear()
    reg.invalidate_declared("probe")
    with pytest.raises(CapabilityDenied):
        current()


async def test_sensitive_async_function_rechecks_on_await():
    reg = CapabilityRegistry()
    calls = []

    async def send(value):
        calls.append(value)

    reg.register("platform.send", lambda _: send)
    pool = reg.build_pool(plugin="probe", host=None, surface="ui", declared={"platform.send"})
    pending = pool["platform.send"]("message")
    reg.release_plugin("probe")
    with pytest.raises(CapabilityDenied) as err:
        await pending
    assert err.value.reason == "disposed"
    assert not calls


def test_tool_trial_publishes_only_on_success_and_retires_outside_lock(plugin_reload_host, monkeypatch):
    from plugins.tool_backend.loaders import plugin_tool_loader as tools
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from tools.eol_guard import write_text_keep_eol

    pm, svc = plugin_reload_host
    name = "probe-tool-scope"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"probe-tool-scope","api_version":2,"capabilities":[]}')
    source = root / "tools" / "probe.py"
    source.parent.mkdir()
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "alive", surface="tool")
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    watcher = tools.PluginToolWatcher(ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(tools, "ensure_plugin_tool_watcher", lambda: watcher)
    pools, retired, notifications = [], [], []

    def observe(version):
        if version:
            notifications.append((watcher._scan_lock.locked(), [bool(pool) for pool in pools]))

    watcher._registry.on_change(observe)
    ui = reg.build_pool(plugin=name, host=None, surface="ui", declared=set())
    ui.on_dispose(lambda: retired.append(("ui", False)))
    load = tools._load_module

    def track(*args, **kwargs):
        module = load(*args, **kwargs)
        pool = reg.build_pool(plugin=name, host=None, surface="tool", declared={"session.read"})
        pools.append(pool)
        attempt = len(pools)
        pool.on_dispose(lambda: retired.append((attempt, watcher._scan_lock.locked())))
        return module

    monkeypatch.setattr(tools, "_load_module", track)
    good = (
        "def register(registry):\n"
        "    registry.register('scope_probe', {'description': 'probe', 'parameters': "
        "{'type': 'object', 'properties': {}}}, impl=lambda: 1, danger='safe')\n"
    )
    try:
        write_text_keep_eol(source, good)
        assert svc._do_single_reload(name, "tools")["tools"]
        assert not retired
        write_text_keep_eol(source, good + "    raise RuntimeError('broken')\n")
        assert not svc._do_single_reload(name, "tools")["tools"]
        assert retired == [(2, False)]
        assert pools[0]["session.read"] == "alive"
        assert not pools[1]
        write_text_keep_eol(source, good)
        assert svc._do_single_reload(name, "tools")["tools"]
        assert retired == [(2, False), (1, False)]
        assert not pools[0] and pools[2]["session.read"] == "alive"
    finally:
        watcher.unload_plugin(name)
    assert retired == [(2, False), (1, False), (3, False)]
    assert notifications == [(False, [True]), (False, [False, False, True]), (False, [False, False, False])]
    reg.release_plugin(name)
    assert retired[-1] == ("ui", False)


@pytest.mark.parametrize("release", [True, False])
def test_tool_trial_observes_concurrent_unload_or_revocation(monkeypatch, release):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "alive", surface="tool")
    allowed = {"session.read"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _name: allowed)
    retired = []
    with ThreadPoolExecutor(1) as worker, ExitStack() as cleanup, reg.stage_reload("probe", cleanup, surface="tool") as publish:
        pool = reg.build_pool(plugin="probe", host=None, surface="tool")
        pool.on_dispose(lambda: retired.append(True))
        assert pool["session.read"] == "alive"
        if release:
            worker.submit(reg.release_plugin, "probe").result(timeout=3)
            with pytest.raises(RuntimeError, match="试载已失效"), publish():
                pytest.fail("卸载后不应发布工具")
        else:
            allowed.clear()
            worker.submit(reg.invalidate_declared, "probe").result(timeout=3)
            with publish():
                assert not pool
        assert not pool and not retired
    assert retired == ([True] if release else [])
    reg.release_plugin("probe")
    assert retired == [True]
    assert not reg._trials


def test_tool_publish_detects_concurrent_removal():
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    reg = ToolRegistry()
    reg.register(
        "sample", {"description": "sample", "parameters": {}}, impl=lambda: 1, source="plugin:probe", danger="safe"
    )
    before = reg.snapshot()
    assert reg.unregister("sample")
    with pytest.raises(RuntimeError, match="重载期间"):
        reg.replace_plugin_tools("probe", before, {}, None)


@pytest.mark.parametrize("target", [None, "ab", (123, {}), ("mcp__test__demo", "invalid")])
def test_bad_tool_forwarding_result_stays_with_its_entry(target):
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    reg = ToolRegistry()
    reg.register(
        "relay",
        {"description": "relay", "parameters": {}},
        impl=lambda: 1,
        metadata={"resolve_call": lambda args: target},
        source="plugin:probe",
        danger="safe",
    )
    call = {"function": {"name": "relay", "arguments": "{}"}}
    assert reg.resolve_forwarded_call(call) is call
