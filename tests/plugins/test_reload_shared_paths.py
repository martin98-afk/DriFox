"""共享源码的分派与候选代码预编译边界。"""

import json
import os
import threading

import pytest

from drifox_zero.contracts.manifest_schema import validate_manifest
from plugins.tool_backend.loaders import plugin_tool_loader
from tools.eol_guard import write_text_keep_eol


def _setup(host):
    pm, svc = host
    root = pm._SYSTEM_PLUGIN_DIR / "probe"
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    (root / "tools").mkdir()
    (root / "ui").mkdir()
    write_text_keep_eol(root / "ui/__init__.py", "")
    write_text_keep_eol(root / "tools/tool.py", "def register(registry): pass")
    paths = {"core": ["ui", "tools"], "core/views": ["ui"], "manager.py": ["ui"]}
    write_text_keep_eol(manifest, json.dumps({"name": "probe", "reload_paths": paths}))
    assert pm.rescan_plugin("probe")
    svc._watcher_dedup_cache = {}
    svc._watcher_dedup_lock = threading.Lock()
    return root


def test_shared_code_uses_longest_directory_and_component_union(plugin_reload_host):
    root = _setup(plugin_reload_host)
    _, svc = plugin_reload_host
    seen = []
    svc._hot_reload_requested.connect(lambda name, c: seen.append((name, c)))

    def emit(*paths):
        seen.clear()
        svc._emit_precise_known_changes([(2, str(root / path)) for path in paths], svc._build_plugin_path_index())
        return seen.copy()

    assert emit("core/views/details.py") == [("probe", "ui")]
    assert emit("manager.py") == [("probe", "ui")]
    assert emit("core/api.py", "ui/theme.css") == [("probe", "ui"), ("probe", "tools")]
    assert emit("core2/api.py", "README.md", "core/stats.json") == []
    assert emit("core/api.py", ".drifox-plugin/plugin.json") == [("probe", "__manifest__")]


def test_shared_ui_assets_refresh_only_the_declared_view(plugin_reload_host):
    root = _setup(plugin_reload_host)
    pm, svc = plugin_reload_host
    plugin = pm.get_plugin("probe")
    paths = plugin.manifest["reload_paths"]
    paths["core/theme.json"] = ["ui"]
    paths["core/private"] = ["tools"]
    seen = []
    svc._hot_reload_requested.connect(lambda name, c: seen.append((name, c)))
    index = svc._build_plugin_path_index()
    for path in ("core/views/style.qss", "core/script.JS", "core/image.svg", "core/theme.json"):
        assert svc._emit_precise_known_changes([(2, str(root / path))], index)
    assert seen == [("probe", "ui")] * 4
    seen.clear()
    for path in ("core/stats.json", "core/private/style.css", "core2/body.html", "core/secret.env"):
        svc._emit_precise_known_changes([(2, str(root / path))], index)
    assert not seen


def test_invalid_shared_paths_cannot_route_control_events():
    invalid = {
        "../sibling": ["ui"],
        "/abs": ["tools"],
        ".": ["ui"],
        "ui": ["tools"],
        "lib": ["__manifest__"],
        "core": ["unknown"],
        "other": "ui",
        "bad": [{}],
    }
    data, warnings = validate_manifest({"name": "probe", "reload_paths": invalid})
    assert warnings and not data.get("reload_paths")


def test_preparation_does_not_execute_and_cannot_mask_new_content(plugin_reload_host, monkeypatch):
    root = _setup(plugin_reload_host)
    _, svc = plugin_reload_host
    path = root / "tools/tool.py"
    source = "def register(registry): pass\nVERSION = 1\n" + "# padding\n" * 1000
    write_text_keep_eol(path, source)
    stamp = path.stat()
    from plugins.extension_host.loaders import tool_preflight

    tool_preflight.prepare_changes([(2, str(path))])
    assert tool_preflight.peek(path, tool_preflight.version_of(path.stat()))
    write_text_keep_eol(path, source.replace("VERSION = 1", "VERSION = 2"))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    monkeypatch.delitem(__import__("sys").modules, "_plugin_tool_probe_tool", raising=False)
    try:
        assert plugin_tool_loader._load_module("probe", path, strict=True).VERSION == 2
        write_text_keep_eol(path, source + "import sys\nsys.modules['sys'] = None\n")
        tool_preflight.prepare_changes([(2, str(path))])
        with pytest.raises(ImportError):
            plugin_tool_loader._load_module("probe", path, strict=True)
    finally:
        plugin_tool_loader._purge_tool_modules("probe")


def test_prepared_tool_rechecks_runtime_ownership(plugin_reload_host, monkeypatch):
    import sys
    from types import ModuleType

    from plugins.extension_host.loaders import tool_preflight

    root = _setup(plugin_reload_host)
    path = root / "tools/tool.py"
    write_text_keep_eol(root / ".drifox-plugin/plugin.json", '{"name":"probe","module_prefixes":["demo_owned"]}')
    write_text_keep_eol(
        path, "import sys\nsys.modules['demo_owned'] = None\ndef register(registry): pass\n" + "# padding\n" * 1000
    )
    tool_preflight.prepare_changes([(2, str(path))])
    assert tool_preflight.peek(path, tool_preflight.version_of(path.stat()))
    outside = ModuleType("demo_owned")
    outside.__file__ = str(root.parent / "other/demo.py")
    monkeypatch.setitem(sys.modules, "demo_owned", outside)
    with pytest.raises(ImportError):
        plugin_tool_loader._load_module("probe", path, strict=True)
    assert sys.modules["demo_owned"] is outside


def test_shared_change_refreshes_a_registered_tool(plugin_reload_host, monkeypatch):
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    pm, svc = plugin_reload_host
    root = _setup(plugin_reload_host)
    registry = ToolRegistry()
    watcher = plugin_tool_loader.PluginToolWatcher(registry, roots=[pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", lambda: watcher)
    helper = root / "core/api.py"
    helper.parent.mkdir()
    write_text_keep_eol(helper, "version = 1")
    write_text_keep_eol(
        root / "tools/tool.py",
        """from pathlib import Path
from runpy import run_path
version = run_path(str(Path(__file__).parent.parent / 'core/api.py'))['version']
def register(registry):
    registry.register('helper_version', {'description':'test','parameters':{'type':'object','properties':{}}},
                      impl=lambda: version, danger='safe')
""",
    )
    seen = []
    svc._hot_reload_requested.connect(lambda name, component: seen.append((name, component)))
    try:
        assert svc._do_single_reload("probe", "tools")["tools"]
        assert registry.get("helper_version").impl() == 1
        write_text_keep_eol(helper, "version = 2")
        svc._emit_precise_known_changes([(2, str(helper))], svc._build_plugin_path_index())
        assert seen == [("probe", "ui"), ("probe", "tools")]
        assert svc._do_single_reload(*seen[-1])["tools"]
        assert registry.get("helper_version").impl() == 2
    finally:
        watcher.unload_plugin("probe")


def test_watcher_skips_only_proven_identical_shared_source(plugin_reload_host, monkeypatch):
    from drifox_zero import distribution
    from drifox_zero.loaders import live_source

    pm, svc = plugin_reload_host
    pm._SYSTEM_PLUGIN_DIR = pm._SYSTEM_PLUGIN_DIR.with_name("plugins")
    root = _setup(plugin_reload_host)
    plugin = pm.get_plugin("probe")
    plugin.components["services"] = True
    plugin.manifest["reload_paths"]["manager.py"] = ["services"]
    path = root / "manager.py"
    write_text_keep_eol(path, "value = 1")
    info = {"probe": {"system_services": {}, "reload_paths": {"manager.py": ["services"]}}}
    monkeypatch.setattr(distribution, "root", lambda: root.parents[1])
    monkeypatch.setattr(distribution, "bundled", lambda: info)
    monkeypatch.setattr(live_source, "bundled", lambda: info)
    monkeypatch.setattr(live_source, "trusted_path", lambda directory: directory == root)
    for attr in ("_sources", "_prepared", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, attr, {})
    live_source.track("probe", root)
    svc._plugin_watcher_thread = threading.current_thread()
    seen, notes = [], []
    svc._hot_reload_requested.connect(lambda name, c: seen.append(c))
    monkeypatch.setattr(svc, "_merge_source_paths", lambda sources: notes.extend(sources))
    monkeypatch.setattr(svc, "_is_watcher_duplicate", lambda *_: False)

    def emit(kind=2):
        svc._emit_precise_known_changes([(kind, str(path))], svc._build_plugin_path_index())

    emit()
    assert not notes and not seen
    write_text_keep_eol(path, "value = 2")
    emit()
    assert seen == ["services"] and notes == ["probe"]
    write_text_keep_eol(path, "value = 1")
    live_source._retry[root] = {path}
    emit()
    assert seen == ["services"] * 2 and notes == ["probe"] * 2
    live_source._retry.clear()
    write_text_keep_eol(path, "value = 1")
    emit(1)
    assert seen == ["services"] * 3 and notes == ["probe"] * 3


def test_bundled_python_sources_are_routed_to_services(plugin_reload_host, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    from drifox_zero.distribution import bundled
    from plugins.extension_host import reload_events

    pm, _ = plugin_reload_host
    root = Path(__file__).resolve().parents[2] / "plugins"
    for name, manifest in bundled().items():
        folder = root / name
        data, _ = validate_manifest(manifest)
        plugin = SimpleNamespace(name=name, path=folder, manifest=data, components={"services": True})
        monkeypatch.setattr(pm, "get_plugin", lambda key, current=plugin: current)
        paths = [
            file
            for file in folder.rglob("*.py")
            if file != folder / "__init__.py"
            and not set(file.relative_to(folder).parts) & {"tests", "deps", "__pycache__"}
        ]
        if not paths:
            continue
        events = [(2, str(path)) for path in paths]
        groups, unknown = reload_events.partition(events, reload_events.PathIndex([plugin], None))
        assert not unknown
        assert set(groups[name].get("services", [])) == set(events), name
        if name == "tool_backend":
            config = (2, str(folder / ".lsp.json"))
            source = (2, str(folder / "lsp/lsp_client.py"))
            groups, _ = reload_events.partition([config, source], {folder: name})
            assert groups[name] == {"lsp": [config], "services": [source]}


def test_ordinary_shipped_plugins_route_their_shared_python_modules(plugin_reload_host, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    from drifox_zero.kernel import KNOWN_COMPONENTS
    from plugins.extension_host import reload_events

    pm, _ = plugin_reload_host
    root = Path(__file__).resolve().parents[2] / "plugins"
    for manifest in root.glob("*/.drifox-plugin/plugin.json"):
        data, _ = validate_manifest(json.loads(manifest.read_bytes()))
        if data.get("system_services"):
            continue
        folder = manifest.parent.parent
        shared = [
            (2, str(file))
            for file in folder.rglob("*.py")
            if file != folder / "__init__.py"
            and file.relative_to(folder).parts[0] not in KNOWN_COMPONENTS
            and not set(file.relative_to(folder).parts) & {"tests", "deps", "assets", "__pycache__"}
        ]
        if not shared:
            continue
        name = data["name"]
        plugin = SimpleNamespace(name=name, path=folder, manifest=data, components=data.get("components", {}))
        monkeypatch.setattr(pm, "get_plugin", lambda key, current=plugin: current)
        groups, unknown = reload_events.partition(shared, reload_events.PathIndex([plugin], None))
        assert not unknown
        assert {event for batch in groups[name].values() for event in batch} == set(shared), name
