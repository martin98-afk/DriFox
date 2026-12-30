"""真实 SDK 入口和失效模块之间的隔离，覆盖同名更新与回滚。"""

import sys
from concurrent.futures import ThreadPoolExecutor
from threading import current_thread, main_thread
from types import SimpleNamespace

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.tool_backend.loaders import plugin_tool_loader as tools
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.tool_backend.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol as write

_NAME = "generation-probe"
_PROBE = """
from drifox_zero.sdk import caps_for, pool_for

def probe():
    pool = pool_for()
    return caps_for("session.read"), caps_for("process.start"), None if pool is None else pool.names()
"""


@pytest.fixture
def bound(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / _NAME
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"generation-probe","api_version":2,"capabilities":["session.read"]}')
    caps = CapabilityRegistry()
    for side in ("ui", "tool"):
        caps.register("session.read", lambda _, ctx: ctx.surface, surface=side)
        caps.register("process.start", lambda _: "sensitive", surface=side)
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    monkeypatch.setattr("drifox_zero.capabilities.bootstrap.ensure_registered", lambda _: None)
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve._resolve_host", lambda *args: None)
    watcher = tools.PluginToolWatcher(ToolRegistry(), roots=[root.parent])
    monkeypatch.setattr(tools, "ensure_plugin_tool_watcher", lambda: watcher)
    ui = UIPluginRegistry()
    ui.test_state = SimpleNamespace(callbacks={})
    monkeypatch.setitem(sys.modules, "_test_ui_generation", ui.test_state)
    monkeypatch.setattr(UIPluginRegistry, "_instance", ui)
    try:
        yield root, svc, ui, watcher, caps
    finally:
        watcher.unload_plugin(_NAME)
        ui.unload_plugin(_NAME)
        caps.clear()


def test_loaded_ui_child_cannot_reopen_after_replacement_or_removal(bound):
    root, svc, ui, _, _ = bound
    (root / "ui").mkdir()
    entry = root / "ui/__init__.py"
    source = "from .child import probe\nimport _test_ui_generation as state\ndef register_ui(registry):\n    state.callbacks['probe'] = probe\n"
    write(root / "ui/child.py", _PROBE)
    write(entry, source)
    assert svc._do_single_reload(_NAME, "ui")["ui"]
    old = ui.test_state.callbacks["probe"]
    assert old() == ("ui", None, ["session.read"])
    write(entry, source + "    raise RuntimeError('broken')\n")
    assert not svc._do_single_reload(_NAME, "ui")["ui"]
    assert ui.test_state.callbacks["probe"] is old and old() == ("ui", None, ["session.read"])
    write(entry, source)
    assert svc._do_single_reload(_NAME, "ui")["ui"]
    assert old() == (None, None, None)
    assert ui.test_state.callbacks["probe"]() == ("ui", None, ["session.read"])
    ui.unload_plugin(_NAME)
    assert ui.test_state.callbacks["probe"]() == (None, None, None)


def test_tool_caller_is_bound_through_trial_commit_failure_and_unload(bound, monkeypatch):
    root, svc, _, watcher, _ = bound
    (root / "tools").mkdir()
    entry = root / "tools/tester.py"
    source = (
        _PROBE
        + """
def register(registry):
    registry.register('generation_tool', {'description':'probe','parameters':{'type':'object','properties':{}}},
                      impl=probe, danger='safe')
"""
    )
    write(entry, source)
    assert svc._do_single_reload(_NAME, "tools")["tools"]
    old = watcher._registry.get("generation_tool").impl
    assert old() == ("tool", None, ["session.read"])
    original = tools._load_module
    candidates = []

    def observe(*args, **kwargs):
        module = original(*args, **kwargs)
        assert module is not None
        candidates.append(module.probe)
        with ThreadPoolExecutor(1) as worker:
            assert worker.submit(old).result(timeout=2) == ("tool", None, ["session.read"])
        return module

    with monkeypatch.context() as patch:
        patch.setattr(tools, "_load_module", observe)
        write(entry, source + "    raise RuntimeError('broken')\n")
        assert not svc._do_single_reload(_NAME, "tools")["tools"]
        assert candidates[0]() == (None, None, None)
        assert old() == ("tool", None, ["session.read"])
        write(entry, source)
        assert svc._do_single_reload(_NAME, "tools")["tools"]
    assert old() == (None, None, None)
    assert candidates[-1]() == ("tool", None, ["session.read"])
    watcher.unload_plugin(_NAME)
    assert candidates[-1]() == (None, None, None)


def test_require_does_not_return_mixed_generations():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "old")

    def change(_):
        reg.register("session.read", lambda _: "new")
        return "write"

    reg.register("session.write", change)
    pool = reg.build_pool(surface="ui", plugin="demo", host=None, declared=None)
    with pytest.raises(CapabilityDenied) as err:
        pool.require("session.read", "session.write")
    assert err.value.reason == "replaced"
    assert pool.require("session.read", "session.write") == {"session.read": "new", "session.write": "write"}


def test_background_provider_update_is_delivered_on_ui_thread(qtbot):
    reg = CapabilityRegistry()
    pool = reg.build_pool(surface="ui", plugin="demo", host=None, declared={"session.read"})
    seen = []

    def setup(values):
        seen.append((values["session.read"], current_thread()))
        return lambda: seen.append(("stop", current_thread()))

    pool.inject(["session.read"], setup)
    with ThreadPoolExecutor(1) as worker:
        for i in range(5):
            worker.submit(reg.register, "session.read", lambda _, *, value=i: value).result(timeout=2)
        assert not seen
        qtbot.waitUntil(lambda: len(seen) == 1, timeout=3000)
        worker.submit(reg.release_plugin, "demo").result(timeout=2)
        qtbot.waitUntil(lambda: len(seen) == 2, timeout=3000)
    assert seen == [(4, main_thread()), ("stop", main_thread())]
    assert not reg._effects


def test_alignment_preserves_existing_tool_generation_and_skips_ui_tools(bound, monkeypatch):
    root, _, _, watcher, reg = bound
    load = tools._load_module
    calls = []

    def track(*args, **kwargs):
        calls.append(args[0])
        return load(*args, **kwargs)

    def plugin(path, tool):
        source = path / "tools/entry.py"
        source.parent.mkdir(parents=True)
        write(
            source,
            "def register(registry):\n"
            f"    registry.register('{tool}', {{'description':'probe','parameters':"
            "{'type':'object','properties':{}}}, impl=lambda:True, danger='safe')\n",
        )

    plugin(root, "first")
    # 模拟 import 阶段直接加载，watcher 尚无记账。
    table = watcher._registry
    tools.load_plugin_tools(table, [root.parent])
    old = table.get("first")
    assert old is not None
    pool = reg.build_pool(surface="tool", host=None, plugin=_NAME, declared={"session.read"})
    helpers = root.parent / "ui-only" / "tools"
    helpers.mkdir(parents=True)
    write(helpers / "helper.py", "def helper(): return 42\n")
    table.register("dynamic", {}, danger="safe", source="plugin:ui-only")
    plugin(root.parent / "late", "later")
    monkeypatch.setattr(tools, "_load_module", track)
    watcher.scan_now(force=False)
    assert calls == ["late"]
    assert table.get("first") is old and pool["session.read"] == "tool"
    assert table.get("later") and table.get("dynamic")
    calls.clear()
    monkeypatch.setattr(tools, "_is_plugin_enabled", lambda n: n != _NAME)
    watcher.scan_now(force=False)
    assert not calls and not pool
    assert table.get("first") is None and table.get("later") and table.get("dynamic")
    watcher.unload_plugin("late")


def test_failed_alignment_keeps_other_tools_and_defers_setup_until_publication(bound, plugin_reload_host):
    root, _, _, watcher, reg = bound
    pm, _ = plugin_reload_host
    directory = root / "tools"
    directory.mkdir()
    source = directory / "entry.py"
    created = []
    reg.register("session.read", lambda _: created.append("setup") or "tool", surface="tool")
    # 让正式发现机制解析清单，避免未授权时在 inject 前就失败。
    write(
        source,
        "from drifox_zero.sdk import pool_for\n"
        "def register(registry):\n"
        "    pool_for().inject(['session.read'], lambda _: None)\n"
        "    registry.register('partial', {'description':'probe','parameters':"
        "{'type':'object','properties':{}}}, impl=lambda:True, danger='safe')\n"
        "    raise ValueError('broken')\n",
    )
    assert pm.rescan_plugin(_NAME)
    watcher.scan_now(force=False)
    assert not watcher._registry.get("partial")
    assert _NAME not in watcher._loaded
    assert not created and not reg._effects
    write(source, source.read_text().split("    raise ValueError")[0])
    watcher.scan_now(force=False)
    assert created == ["setup"] and watcher._registry.get("partial")


@pytest.mark.parametrize("event", ["__manifest__", "skills", ("skills", "ui")])
def test_disappeared_ui_is_reported_once_and_its_injection_released(bound, event):
    root, svc, ui, _, reg = bound
    (root / "ui").mkdir()
    (root / "skills").mkdir()
    entry = root / "ui/__init__.py"
    write(
        entry,
        "from drifox_zero.sdk import pool_for\n"
        "import _test_ui_generation as state\ndef register_ui(registry):\n"
        "    def start(values):\n"
        "        state.lifecycle.append(values['session.read'])\n"
        "        return lambda: state.lifecycle.append('stop')\n"
        "    pool_for().inject(['session.read'], start)\n",
    )
    ui.test_state.lifecycle = []
    assert svc._do_single_reload(_NAME, "__manifest__")["ui"]
    assert ui.test_state.lifecycle == ["ui"]
    entry.unlink()
    result = svc._do_single_reload(_NAME, event)
    assert result["skills"] and result["ui"]
    assert ui.test_state.lifecycle == ["ui", "stop"] and not reg._effects and not ui.is_loaded(_NAME)
    assert not svc._do_single_reload(_NAME, "skills")["ui"]
    assert ui.test_state.lifecycle == ["ui", "stop"]


def test_ui_injection_runs_after_registration_and_skips_failed_candidates(bound):
    root, svc, ui, _, reg = bound
    (root / "ui").mkdir()
    entry = root / "ui/__init__.py"
    ui.test_state.events = []

    def unlocked():
        if not ui._load_lock.acquire(blocking=False):
            return False
        ui._load_lock.release()
        return True

    def check_registered(name):
        with ThreadPoolExecutor(1) as worker:
            return ui.is_loaded(name) and worker.submit(unlocked).result(timeout=2)

    ui.test_state.ready = check_registered

    def source(label):
        return (
            "from drifox_zero.sdk import pool_for\n"
            "import _test_ui_generation as state\ndef register_ui(registry):\n"
            "    def start(values):\n"
            f"        state.events.append(('start-{label}', state.ready('{_NAME}')))\n"
            f"        return lambda: state.events.append('stop-{label}')\n"
            "    pool_for().inject(['session.read'], start)\n"
        )

    write(entry, source("failed") + "    raise RuntimeError('reject')\n")
    assert not svc._do_single_reload(_NAME, "ui")["ui"]
    assert ui.test_state.events == [] and not reg._effects
    write(entry, source("first"))
    assert svc._do_single_reload(_NAME, "ui")["ui"]
    assert ui.test_state.events == [("start-first", True)]
    write(entry, source("failed") + "    raise RuntimeError('reject')\n")
    assert not svc._do_single_reload(_NAME, "ui")["ui"]
    assert ui.test_state.events == [("start-first", True), "stop-first", ("start-first", True)]
    ui.unload_plugin(_NAME)
    assert ui.test_state.events[-1] == "stop-first" and not reg._effects


def test_no_ui_effect_after_both_candidate_and_restore_fail(bound):
    root, svc, ui, _, reg = bound
    (root / "ui").mkdir()
    entry = root / "ui/__init__.py"
    ui.test_state.events = []
    ui.test_state.broken = False
    write(
        entry,
        "from drifox_zero.sdk import pool_for\n"
        "import _test_ui_generation as state\ndef register_ui(registry):\n"
        "    pool_for().inject(['session.read'], lambda _: state.events.append('started'))\n"
        "    if state.broken: raise RuntimeError('broken')\n",
    )
    assert svc._do_single_reload(_NAME, "ui")["ui"]
    ui.test_state.broken = True
    assert not svc._do_single_reload(_NAME, "ui")["ui"]
    assert ui.test_state.events == ["started"] and not reg._effects


def test_alignment_switches_root_even_when_plugin_and_tool_names_match(bound, monkeypatch):
    root, _, _, watcher, reg = bound
    user = root.parent.parent / "data/plugins"
    selected = root.parent
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: user.parent)
    monkeypatch.setattr(
        "plugins.extension_host.loaders._roots._is_selected_plugin_dir", lambda path: path.parent == selected
    )
    watcher._roots.append(user)

    for folder, value in [(root.parent, "system"), (user, "user")]:
        entry = folder / _NAME / "tools/entry.py"
        entry.parent.mkdir(parents=True)
        write(
            entry,
            "def register(registry):\n"
            "    registry.register('from_root', {'description':'probe','parameters':"
            "{'type':'object','properties':{}}}, "
            f"impl=lambda:'{value}', danger='safe', metadata={{'_plugin_root_kind':'user'}})\n",
        )

    watcher.scan_now(force=False)
    first = watcher._registry.get("from_root")
    assert first.impl() == "system" and first.metadata["_plugin_root_kind"] == "system"
    old = reg.build_pool(surface="tool", host=None, plugin=_NAME, declared={"session.read"})
    selected = user
    watcher.scan_now(force=False)
    assert watcher._registry.get("from_root").impl() == "user"
    assert old.status("session.read") == "disposed"
    selected = root.parent
    watcher.scan_now(force=False)
    assert watcher._registry.get("from_root").impl() == "system"


@pytest.mark.parametrize("origin, surface", [("ui", "tool"), ("tools", "ui")])
def test_explicit_surface_keeps_original_module_lifetime(bound, origin, surface):
    root, svc, ui, watcher, reg = bound
    write(
        root / ".drifox-plugin/plugin.json",
        '{"name":"generation-probe","api_version":2,"capabilities":["process.start"]}',
    )
    reg.register("process.start", lambda _: lambda: "live", surface=surface)
    entry = root / origin / ("__init__.py" if origin == "ui" else "probe.py")
    entry.parent.mkdir()
    source = f"from drifox_zero.sdk import pool_for\ndef probe(): return pool_for(surface='{surface}')\n"
    if origin == "ui":
        source += "import _test_ui_generation as state\ndef register_ui(registry): state.callbacks['probe'] = probe\n"
    else:
        source += (
            "def register(registry):\n"
            "    registry.register('cross_probe', {'description':'probe','parameters':"
            "{'type':'object','properties':{}}}, impl=probe, danger='safe')\n"
        )
    write(entry, source)
    assert svc._do_single_reload(_NAME, origin)[origin]
    resident = reg.build_pool(plugin=_NAME, surface=surface, host=None)
    probe = ui.test_state.callbacks["probe"] if origin == "ui" else watcher._registry.get("cross_probe").impl
    crossing = probe()
    released = []
    crossing.on_dispose(lambda: released.append("retired"))
    launch = crossing["process.start"]
    assert launch() == "live"
    assert svc._do_single_reload(_NAME, origin)[origin]
    assert released == ["retired"]
    assert crossing.status("process.start") == "disposed"
    with pytest.raises(CapabilityDenied):
        launch()
    assert resident["process.start"]() == "live"
    assert probe() is None


def test_ui_requesting_tool_api_retires_with_ui_not_tools(bound):
    root, svc, ui, _, reg = bound
    write(root / ".drifox-plugin/plugin.json", '{"name":"generation-probe","capabilities":["process.start"]}')
    reg.register("process.start", lambda _: lambda: "live", surface="tool")
    (root / "ui").mkdir()
    write(
        root / "ui/__init__.py",
        "from drifox_zero.sdk import pool_for\n"
        "import _test_ui_generation as state\ndef register_ui(registry):\n"
        "    state.callbacks['cross'] = pool_for(surface='tool')\n",
    )
    assert svc._do_single_reload(_NAME, "ui")["ui"]
    own = reg.build_pool(surface="tool", host=None, plugin=_NAME)
    pool = ui.test_state.callbacks["cross"]
    calls = []
    pool.on_dispose(lambda: calls.append("closed"))
    saved = pool["process.start"]
    reg.release_plugin(_NAME, surface="tool")
    assert not own
    assert saved() == "live" and not calls
    assert svc._do_single_reload(_NAME, "ui")["ui"]
    assert calls == ["closed"] and not pool
    with pytest.raises(CapabilityDenied, match="卸载"):
        saved()
    assert ui.test_state.callbacks["cross"]["process.start"]() == "live"


def test_tool_trial_requesting_ui_cannot_publish_early_or_leak(bound):
    root, svc, _, watcher, reg = bound
    entry = root / "tools/probe.py"
    entry.parent.mkdir()
    source = (
        "from drifox_zero.sdk import pool_for\n"
        "def register(registry):\n"
        "    pool = pool_for(surface='ui')\n"
        "    pool.inject(['session.read'], lambda ready: ready['session.read'](VERSION))\n"
        "    registry.register('cross_probe', {'description':'probe','parameters':{'type':'object','properties':{}}},"
        " impl=lambda: pool, danger='safe')\n"
    )
    calls = []

    def start(version):
        calls.append((version, watcher._scan_lock.locked()))
        return lambda: calls.append((-version, watcher._scan_lock.locked()))

    reg.register("session.read", lambda _: start)
    write(entry, "VERSION = 1\n" + source)
    assert svc._do_single_reload(_NAME, "tools")["tools"]
    old = watcher._registry.get("cross_probe").impl()
    write(entry, "VERSION = 2\n" + source + "    raise RuntimeError('broken')\n")
    assert not svc._do_single_reload(_NAME, "tools")["tools"]
    assert old and calls == [(1, False)]
    write(entry, "VERSION = 3\n" + source)
    assert svc._do_single_reload(_NAME, "tools")["tools"]
    assert not old and calls == [(1, False), (-1, False), (3, False)]
    watcher.unload_plugin(_NAME)
    assert calls[-1] == (-3, False) and not reg._effects


@pytest.mark.parametrize("change", ["rewrite", "add", "remove", "manifest", "unreadable", "disabled"])
def test_tool_trial_rejects_changes_during_registration(bound, monkeypatch, change):
    import os

    root, svc, _, watcher, _ = bound
    entry = root / "tools/probe.py"
    entry.parent.mkdir()
    manifest = root / ".drifox-plugin/plugin.json"
    code = (
        "def register(registry):\n"
        "    registry.register('trial_probe', {'description':'probe','parameters':"
        "{'type':'object','properties':{}}}, impl=lambda: VERSION, danger='safe')\n"
    )
    write(entry, code + "VERSION = 1\n")
    assert svc._do_single_reload(_NAME, "tools")["tools"]
    previous = watcher._registry.get("trial_probe")
    write(entry, code + "VERSION = 2\n")
    call = tools.contribute
    listing = os.listdir

    def unreadable(path):
        if path == entry.parent:
            raise PermissionError("cannot list tools")
        return listing(path)

    def intercept(*args, **kwargs):
        result = call(*args, **kwargs)
        if change == "rewrite":
            stamp = entry.stat()
            write(entry, code + "VERSION = 3\n")
            os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        elif change == "add":
            write(entry.with_name("second.py"), "def register(registry): pass\n")
        elif change == "remove":
            entry.unlink()
        elif change == "manifest":
            write(manifest, '{"name":"generation-probe","api_version":2,"capabilities":[]}')
        elif change == "unreadable":
            patch.setattr(os, "listdir", unreadable)
        else:
            patch.setattr(tools, "_is_item_enabled", lambda *args: False)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(tools, "contribute", intercept)
        assert not watcher.reload_plugin(_NAME)
    assert watcher._registry.get("trial_probe") is previous and previous.impl() == 1
    write(entry, code + "VERSION = 4\n")
    assert svc._do_single_reload(_NAME, "tools")["tools"]
    assert watcher._registry.get("trial_probe").impl() == 4


def test_tool_trial_rechecks_manifest_before_exec(bound, monkeypatch):
    root, svc, _, watcher, _ = bound
    entry = root / "tools/probe.py"
    entry.parent.mkdir()
    write(entry, "def register(registry): pass\n")
    assert svc._do_single_reload(_NAME, "tools")["tools"]
    executed = []
    from plugins.extension_host.loaders import tool_preflight

    def replace_manifest(*args):
        write(root / ".drifox-plugin/plugin.json", '{"name":"generation-probe","capabilities":[]}')
        return None

    monkeypatch.setattr(tool_preflight, "take_code", replace_manifest)
    monkeypatch.setattr(tools, "execute_entry", lambda *args: executed.append(True))
    assert not watcher.reload_plugin(_NAME)
    assert not executed


@pytest.mark.parametrize(
    "check",
    [
        "def __drifox_health__(): return False",
        "def __drifox_health__(): raise SystemExit(1)",
        "async def __drifox_health__(): return True",
    ],
)
def test_tool_health_check_rolls_back_every_entry(bound, check):
    root, svc, _, watcher, _ = bound
    entry = root / "tools/first.py"
    entry.parent.mkdir()
    source = (
        "def register(registry):\n"
        "    registry.register('health_probe', {'description':'probe','parameters':"
        "{'type':'object','properties':{}}}, impl=lambda: VERSION, danger='safe')\n"
    )
    write(entry, source + "VERSION = 1\n")
    assert svc._do_single_reload(_NAME, "tools")["tools"]
    previous = watcher._registry.get("health_probe")
    write(entry, source + "VERSION = 2\n")
    other = entry.with_name("second.py")
    write(other, "def register(registry): pass\n" + check)
    assert not watcher.reload_plugin(_NAME)
    assert watcher._registry.get("health_probe") is previous and previous.impl() == 1
    write(other, "def register(registry): pass\ndef __drifox_health__(): return True\n")
    assert watcher.reload_plugin(_NAME)
    assert watcher._registry.get("health_probe").impl() == 2
