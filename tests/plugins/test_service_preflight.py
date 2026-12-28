"""服务预编译不能替代当次授权、源码复核或事务回滚。"""

import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import _service_code, service_loader
from plugins.extension_host.loaders import source_preflight, tool_preflight
from tools.eol_guard import write_text_keep_eol as write

_NAME = "save-probe"
_CID = f"service.{_NAME}:read"
_ENTRY = f"from .child import value\ndef register_services(pool): pool.provide({_CID!r}, lambda: value)\n"
_PADDING = "# padding\n" * 4000


@pytest.fixture
def service(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / _NAME
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"save-probe","capabilities":["service.save-probe:read"]}')
    entry, child = root / "services/__init__.py", root / "services/child.py"
    entry.parent.mkdir()
    write(entry, _ENTRY)
    write(child, "value = 1\n" + _PADDING)
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(service_loader, "ensure_registered", lambda _: None)
    monkeypatch.setattr(_service_code, "_cache", {})
    try:
        assert host._do_single_reload(_NAME, "services")["services"]
        pool = reg.build_pool(plugin="probe", host=None, surface=service_loader.primary_surface(), declared={_CID})
        assert pool[_CID]() == 1
        yield pm, host, entry, child, pool
    finally:
        reg.clear()


def test_identical_save_skips_only_healthy_ordinary_service(service):
    pm, host, entry, child, pool = service
    saved = pool[_CID]
    seen = []
    host._plugin_watcher_thread = threading.current_thread()
    host._hot_reload_requested.connect(lambda name, part: seen.append((name, part)))

    def emit(*paths):
        seen.clear()
        assert host._emit_precise_known_changes([(2, str(p)) for p in paths], host._build_plugin_path_index())
        return seen.copy()

    write(child, child.read_text())
    assert emit(entry, child) == [] and saved() == 1
    manifest = entry.parents[1] / ".drifox-plugin/plugin.json"
    assert emit(child, manifest) == [(_NAME, "__manifest__")]
    write(child, "value = 2")
    # 另一份已导入文件变化也不能因本文件相同而消重。
    assert emit(entry) == [(_NAME, "services")]
    write(child, "value = (")
    assert not host._do_single_reload(_NAME, "services")["services"]
    assert saved() == 1
    write(child, "value = 1\n" + _PADDING)
    assert emit(child) == [(_NAME, "services")]
    assert host._do_single_reload(_NAME, "services")["services"]
    assert pm.runtime_snapshot(_NAME)["state"] == "active"
    assert emit(child) == []


@pytest.mark.parametrize("target", ["entry", "child", "manifest"])
def test_save_during_trial_retains_previous_generation(service, monkeypatch, target):
    pm, host, entry, child, pool = service
    manifest = entry.parents[1] / ".drifox-plugin/plugin.json"
    saved = pool[_CID]
    write(child, "value = 2\n" + _PADDING)
    path = {"entry": entry, "child": child, "manifest": manifest}[target]
    stamp = path.stat()
    original = path.read_text()
    replacement = {
        "entry": original.replace("lambda", "Lambda"),
        "child": original.replace("value = 2", "value = 3"),
        "manifest": original.replace(":read", ":noop"),
    }[target]
    assert original != replacement and len(original) == len(replacement)
    stage = service_loader._stage

    def change(*args, **kwargs):
        stage(*args, **kwargs)
        write(path, replacement)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    monkeypatch.setattr(service_loader, "_stage", change)
    assert not host._do_single_reload(_NAME, "services")["services"]
    assert saved() == pool[_CID]() == 1
    assert pm.runtime_snapshot(_NAME)["components"]["services"] == "retained"
    monkeypatch.setattr(service_loader, "_stage", stage)
    write(path, original)
    assert host._do_single_reload(_NAME, "services")["services"]
    assert pool[_CID]() == 2


def test_isolated_preflight_does_not_execute_or_trust_old_stamp(service, monkeypatch):
    pm, host, _, child, pool = service
    plugin = pm.get_plugin(_NAME)
    marker = []
    monkeypatch.setattr(sys, "_drifox_probe", marker, raising=False)
    body = "import sys\nsys._drifox_probe.append(1)\nvalue = 2\n" + _PADDING
    write(child, body)
    stamp = child.stat()

    def prepare():
        try:
            return source_preflight.prepare_services(plugin, [(2, str(child))])
        finally:
            tool_preflight.close_compiler()

    with ThreadPoolExecutor(1) as executor:
        assert not executor.submit(prepare).result(timeout=10)
    assert not marker and _service_code._cache[child][0] == body
    write(child, body.replace("value = 2", "value = 3"))
    os.utime(child, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert host._do_single_reload(_NAME, "services")["services"]
    assert marker == [1] and pool[_CID]() == 3


def test_cached_writes_are_checked_against_live_owner_and_grants(service, monkeypatch):
    pm, _, _, child, _ = service
    plugin = pm.get_plugin(_NAME)
    body = "import sys as s\ns.modules['probe_owned'] = None\n" + _PADDING
    write(child, body)
    plugin.manifest["module_prefixes"] = ["probe_owned"]
    source_preflight.prepare_services(plugin, [(2, str(child))])
    monkeypatch.setattr(_service_code, "analyze", lambda *args: pytest.fail("unexpected recompile"))
    assert _service_code.checked_code(child, body, plugin)
    other = ModuleType("probe_owned")
    other.__file__ = str(child.parents[2] / "other.py")
    monkeypatch.setitem(sys.modules, "probe_owned", other)
    with pytest.raises(ImportError):
        _service_code.checked_code(child, body, plugin)
    monkeypatch.delitem(sys.modules, "probe_owned")
    plugin.manifest["module_prefixes"] = []
    with pytest.raises(ImportError):
        _service_code.checked_code(child, body, plugin)


def test_invalid_prepared_source_and_limits(service, monkeypatch):
    pm, host, _, child, pool = service
    plugin = pm.get_plugin(_NAME)
    write(child, _PADDING + "def broken(")
    source_preflight.prepare_services(plugin, [(2, str(child))])
    with pytest.raises(SyntaxError) as exc:
        _service_code.checked_code(child, child.read_text(), plugin)
    assert exc.value.filename == str(child)
    assert not host._do_single_reload(_NAME, "services")["services"]
    assert pool[_CID]() == 1
    for i in range(22):
        _service_code.prepare(child.with_name(f"file{i}.py"), _PADDING)
    assert len(_service_code._cache) == _service_code._MAX_FILES
    monkeypatch.setattr(_service_code.time, "monotonic", lambda: float("inf"))
    _service_code.expire()
    assert not _service_code._cache


@pytest.mark.parametrize(
    "operation", ["del table['outside_probe']", "table.pop('outside_probe')", "table.__delitem__('outside_probe')"]
)
def test_service_cannot_remove_another_module(service, monkeypatch, operation):
    pm, host, _, child, pool = service
    other = ModuleType("outside_probe")
    monkeypatch.setitem(sys.modules, "outside_probe", other)
    body = f"from sys import modules as table\n{operation}\nvalue = 2\n" + _PADDING
    write(child, body)
    source_preflight.prepare_services(pm.get_plugin(_NAME), [(2, str(child))])
    assert not host._do_single_reload(_NAME, "services")["services"]
    assert sys.modules["outside_probe"] is other and pool[_CID]() == 1


def test_overflow_batch_prepares_only_its_own_files(service, monkeypatch):
    from plugins.extension_host.loaders import batch_preflight

    pm, host, entry, child, pool = service
    root = pm.get_plugin(_NAME).path
    write(child, "value = 8\n" + _PADDING)
    outside = root.parent / "other.py"
    write(outside, _PADDING + "raise AssertionError")
    batch_preflight.prepare(_NAME, root, {"services": {str(child), str(outside)}})
    assert outside not in _service_code._cache
    analyze = _service_code.analyze

    def small_only(source, filename, optimize):
        assert filename == str(entry)
        return analyze(source, filename, optimize)

    monkeypatch.setattr(_service_code, "analyze", small_only)
    assert host._do_single_reload(_NAME, "services")["services"]
    assert pool[_CID]() == 8


def test_large_service_components_share_bounded_cache(service, monkeypatch):
    pm, _, _, child, _ = service
    root = child.parent
    paths = [root / f"part{i}.py" for i in range(32)]
    for path in paths:
        write(path, _PADDING)
    write(child, _PADDING * 10)
    paths.append(child)
    source_preflight.prepare_services(pm.get_plugin(_NAME), [(2, str(p)) for p in paths])
    assert set(paths) <= _service_code._cache.keys()
    monkeypatch.setattr(_service_code, "analyze", lambda *args: pytest.fail("不应在主线程编译"))
    for path in paths:
        assert _service_code.checked_code(path, path.read_text(), pm.get_plugin(_NAME)) is not None


def test_normalized_unicode_module_name_still_checked(service):
    pm, _, _, child, _ = service
    plugin = pm.get_plugin(_NAME)
    body = "import sys\nsys.ｍｏｄｕｌｅｓ['outside_probe'] = None\n" + _PADDING
    assert "modules" not in body
    write(child, body)
    source_preflight.prepare_services(plugin, [(2, str(child))])
    with pytest.raises(ImportError):
        _service_code.checked_code(child, body, plugin)


def test_service_skip_requires_complete_unchanged_source_set(service, monkeypatch):
    pm, _, entry, child, _ = service
    plugin = pm.get_plugin(_NAME)
    events = [(2, str(child))]
    assert source_preflight.prepare_services(plugin, events)
    token = plugin.runtime.begin("services")
    assert not source_preflight.prepare_services(plugin, events)
    plugin.runtime.finish("services", token, True)
    manifest = entry.parents[1] / ".drifox-plugin/plugin.json"
    write(manifest, manifest.read_text().replace(":read", ":noop"))
    assert not source_preflight.prepare_services(plugin, events)
    monkeypatch.setitem(plugin.manifest, "service_process", {})
    _service_code._cache.clear()
    assert not source_preflight.prepare_services(plugin, events)
    assert not _service_code._cache


@pytest.mark.parametrize("operation", ["disable", "rescan"])
def test_newer_decision_during_service_registration_wins(service, monkeypatch, operation):
    pm, host, _, child, pool = service
    saved = pool[_CID]
    write(child, "value = 9")
    original = service_loader._stage

    def change(*args, **kwargs):
        original(*args, **kwargs)
        if operation == "rescan":
            assert pm.rescan_plugin(_NAME)
        else:
            monkeypatch.setattr(pm, "is_component_enabled", lambda *args: False)

    monkeypatch.setattr(service_loader, "_stage", change)
    assert not host._do_single_reload(_NAME, "services")["services"]
    assert saved() == pool[_CID]() == 1
