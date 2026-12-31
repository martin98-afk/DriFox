"""监听线程的资源上限、模块所有权和失败回滚。"""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from plugins.tool_backend.loaders import plugin_tool_loader as loader
from plugins.extension_host.loaders import tool_preflight as prep
from tools.eol_guard import write_text_keep_eol as write

ENTRY = "def register(registry): pass\n" + "# padding\n" * 500


@pytest.fixture
def entries(tmp_path, monkeypatch):
    folder = tmp_path / "tools"
    folder.mkdir()
    monkeypatch.setattr(prep, "_pending", {})
    paths = [folder / f"entry_{i}.py" for i in range(10)]
    for path in paths:
        write(path, ENTRY)
    return paths


def test_preparation_is_bounded_one_shot_and_expires_while_idle(entries, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(prep, "time", SimpleNamespace(monotonic=lambda: now[0]))
    for path in entries:
        prep.prepare_changes([(2, str(path))])
    assert list(prep._pending) == entries[-8:]
    assert prep.take_code(entries[-1], ENTRY)
    assert prep.take_code(entries[-1], ENTRY) is None
    now[0] = 11.0
    assert prep.take_code(entries[-2], ENTRY) is None
    prep.expire_pending()
    assert not prep._pending


def test_batch_delete_and_size_limits_bypass_preparation(entries):
    prep.prepare_changes([(2, str(entries[0]))] * 17)
    assert not prep._pending
    write(entries[0], "def register(r): pass\n")
    write(entries[1], ENTRY + "#" * (256 * 1024))
    prep.prepare_changes([(2, str(entries[0])), (2, str(entries[1])), (3, str(entries[2]))])
    assert not prep._pending


def test_module_key_collision_and_foreign_replacement(entries):
    left, right = "prepare-owner", "prepare-owner_entry"
    peer = entries[0].parent / "0.py"
    write(peer, ENTRY)
    try:
        first = loader._load_module(left, entries[0], strict=True)
        second = loader._load_module(right, peer, strict=True)
        assert first is not None and second is not None
        assert first.__name__ != second.__name__
        assert sys.modules[first.__name__] is first
        external = ModuleType(second.__name__)
        sys.modules[second.__name__] = external
        try:
            assert loader._purge_tool_modules(right) == 0
            assert sys.modules[second.__name__] is external
        finally:
            sys.modules.pop(second.__name__, None)
        assert loader._purge_tool_modules(left) == 1
    finally:
        loader._purge_tool_modules(left)
        loader._purge_tool_modules(right)


def test_failed_module_exec_restores_previous_object(entries):
    plugin = "prepare-rollback"
    path = entries[0]
    try:
        original = loader._load_module(plugin, path, strict=True)
        assert original is not None
        write(path, ENTRY + "raise RuntimeError('failed')\n")
        with pytest.raises(RuntimeError):
            loader._load_module(plugin, path, strict=True)
        assert sys.modules.get(original.__name__) is original
    finally:
        loader._purge_tool_modules(plugin)


@pytest.mark.parametrize("ui", [False, True])
def test_large_entry_isolated_analysis_matches_host_and_checks_current_policy(entries, ui):
    from concurrent.futures import ThreadPoolExecutor

    from drifox_zero.loaders import _ast_guard as guard

    path = entries[0]
    entry = "register_ui" if ui else "register"
    if ui:
        path = path.parent.parent / "ui" / "__init__.py"
        path.parent.mkdir()
    prefix = "import sys, socket\nsys.modules['temporary_example'] = None\n"
    source = prefix + f"def {entry}(registry: int): pass\n" + "# filler\n" * 4300

    def prepare(text):
        write(path, text)
        prep.prepare_changes([(2, str(path))], ui=ui)
        return getattr(prep._compiler, "instance", None)

    with ThreadPoolExecutor(max_workers=1) as worker:
        try:
            instance = worker.submit(prepare, source).result(timeout=5)
            assert instance is not None
            assert "temporary_example" not in sys.modules
            if isinstance(instance, prep._FrozenCompiler):
                # 独立进程只接收固定的编译入口，不能发送任意探针执行。
                with pytest.raises(ValueError, match="未知的预处理入口"):
                    instance.call(_imported_host_ui)
            else:
                assert not instance.call(_imported_host_ui)
            code = prep.take_code(path, source)
            assert code is not None and code.co_filename == str(path)
            assert not guard.guard_plugin_module(source, path, entry_names=(entry,))
            assert guard.guard_plugin_module(
                source, path, entry_names=(entry,), allowed_sys_modules=["temporary_example"]
            )
            # 更换策略后仍要重新裁决，不能缓存一次允许的结论。
            assert not guard.guard_plugin_module(source, path, entry_names=(entry,))
            clean = source.removeprefix(prefix)
            assert worker.submit(prepare, clean).result(timeout=5) is instance
            result = {}
            clean_code = prep.take_code(path, clean)
            assert clean_code is not None
            exec(clean_code, result)
            assert result[entry].__annotations__["registry"] == (int if ui else "int")
            worker.submit(prepare, clean).result(timeout=5)
            assert prep.take_code(path, clean.replace("filler", "change")) is None
            compile_error = clean + "\nreturn 1"
            assert worker.submit(prepare, compile_error).result(timeout=5) is instance
            assert prep.take_code(path, compile_error) is None
            invalid = clean + "\ndef broken(:"
            assert worker.submit(prepare, invalid).result(timeout=5) is instance
            assert prep.take_code(path, invalid) is None
            assert not guard.guard_plugin_module(invalid, path, entry_names=(entry,))
        finally:
            worker.submit(prep.close_compiler).result(timeout=5)


def _imported_host_ui():
    import sys

    return "app" in sys.modules or "PyQt5" in sys.modules or "loguru" in sys.modules


@pytest.mark.parametrize("frozen", [False, True])
def test_large_entry_falls_back_to_host_analysis_without_losing_checks(entries, monkeypatch, frozen):
    from concurrent import interpreters
    from concurrent.futures import ThreadPoolExecutor

    from drifox_zero.loaders import _ast_guard as guard

    attempts = []

    def unavailable():
        attempts.append(1)
        raise RuntimeError("interpreter unavailable")

    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(interpreters, "create", unavailable)
    monkeypatch.setattr(prep, "_FrozenCompiler", unavailable)
    path = entries[0]
    with ThreadPoolExecutor(max_workers=1) as worker:
        for i in range(2):
            source = f"import sys\nsys.modules['temporary_example'] = {i}\n" + ENTRY + "#" + "x" * 33000
            write(path, source)
            worker.submit(prep.prepare_changes, [(2, str(path))]).result(timeout=5)
            assert prep.take_code(path, source) is not None
            assert not guard.guard_plugin_module(source, path)
    assert attempts == ([1, 1] if frozen else [1])


def test_discovery_and_tool_loader_reject_non_regular_entries(entries, monkeypatch):
    import os

    from plugins.extension_host.managers.plugin_manager import _tool_status

    path = entries[0]
    for entry in entries:
        entry.unlink()
    if hasattr(os, "mkfifo"):
        os.mkfifo(path)
    else:
        try:
            write(path.parent.parent / "other.py", ENTRY)
            path.symlink_to(path.parent.parent / "other.py")
        except OSError:
            pytest.skip("当前环境不支持创建符号链接")
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", lambda *args: pytest.fail("不应打开异常入口"))
        patch.setattr(type(path), "read_text", lambda *args, **kw: pytest.fail("不应读取异常入口"))
        assert _tool_status(path.parent) is None
        with pytest.raises(PermissionError):
            loader._load_module("invalid-entry", path, strict=True)


def test_queue_window_keeps_original_byte_budget_and_releases_extra_slots(entries):
    with prep.batch_window():
        for path in entries:
            write(path, ENTRY + "#" * (prep._MAX_BYTES - len(ENTRY)))
        prep.prepare_changes([(2, str(path)) for path in entries])
        assert list(prep._pending) == entries[-8:]
        for path in entries:
            write(path, ENTRY)
        prep.prepare_changes([(2, str(path)) for path in entries])
        assert list(prep._pending) == entries
    prep.prepare_changes([(2, str(entries[0]))])
    assert len(prep._pending) == 8


@pytest.mark.parametrize("managed", [True, False])
def test_release_only_after_last_pinned_tool_version(plugin_reload_host, managed):
    import gc
    from drifox_zero import turns

    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "tool-release"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"tool-release","capabilities":[]}')
    entry = root / "tools/probe.py"
    entry.parent.mkdir()

    def save(version):
        write(
            entry,
            f"__drifox_release_globals__ = {managed}\nvalue = {version}\n"
            "def register(registry):\n"
            "    registry.register('release_probe', {'description':'probe','parameters':"
            "{'type':'object','properties':{}}}, impl=lambda: value, danger='safe')\n",
        )

    watcher = loader.PluginToolWatcher(loader.ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])
    try:
        save(1)
        assert pm.rescan_plugin(root.name)
        assert watcher.reload_plugin(root.name)
        first, second = turns.Version(), turns.Version()
        get = watcher._registry.get
        previous = get("release_probe")
        assert previous is not None and previous.impl is not None
        old = previous.impl
        write(entry, "def register(registry): raise RuntimeError()")
        assert not watcher.reload_plugin(root.name)
        assert old() == 1
        save(2)
        assert watcher.reload_plugin(root.name)
        current = get("release_probe")
        assert current is not None and current.impl is not None and current.impl() == 2
        assert first.run(get, "release_probe").impl() == 1
        del first
        gc.collect()
        assert second.run(get, "release_probe").impl() == 1
        del second
        gc.collect()
        if managed:
            assert not old.__globals__
        else:
            assert old() == 1
    finally:
        watcher.unload_plugin(root.name)


def test_recent_code_bounded_by_count_bytes_and_exact_source(tmp_path):
    recent = loader._RecentCode()
    for i in range(80):
        recent.remember(tmp_path / f"{i}.py", ENTRY, i)
    assert len(recent.items) == 64
    assert recent.lookup(tmp_path / "2.py", ENTRY) == 2
    assert recent.lookup(tmp_path / "2.py", ENTRY.replace("pass", "True")) is None
    assert recent.lookup(tmp_path / "64.py", ENTRY) is None
    recent = loader._RecentCode()
    text = "#" + "界" * 400000
    recent.remember("first", text, 1)
    recent.remember("second", text, 2)
    assert list(recent.items) == ["first"]


def test_partial_save_reexecutes_unchanged_sources_and_rechecks_policy(plugin_reload_host, monkeypatch):
    import os

    pm, _ = plugin_reload_host
    monkeypatch.delenv("PLUGIN_CODE_CACHE", raising=False)
    root = pm._SYSTEM_PLUGIN_DIR / "recent-tool"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    spec = '{"name":"recent-tool","capabilities":[]}'
    write(manifest, spec)
    path = root / "tools/probe.py"
    path.parent.mkdir()
    source = (
        "value = 1\nstate = []\n"
        "def register(registry):\n"
        "    registry.register('recent_probe', {'description':'probe','parameters':"
        "{'type':'object','properties':{}}}, impl=lambda: (value, state), danger='safe')\n" + "# padding\n" * 500
    )
    write(path, source)
    watcher = loader.PluginToolWatcher(loader.ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])

    def invoke():
        reg = watcher._registry.get("recent_probe")
        assert reg is not None and reg.impl is not None
        return reg.impl()

    try:
        assert pm.rescan_plugin(root.name)
        prep.prepare_changes([(2, str(path))])
        assert watcher.reload_plugin(root.name)
        cache = watcher._recent
        assert cache is not None and cache.lookup(path, source) is not None
        _, first = invoke()
        first.append(7)
        assert watcher.reload_plugin(root.name)
        assert invoke() == (1, [])
        good = watcher._recent
        assert good is not None and good.lookup(path, source) is cache.lookup(path, source)
        write(manifest, '{"name":"recent-tool","service_process":{"actions":["read"]}}')
        assert not watcher.reload_plugin(root.name)
        assert watcher._recent is good
        write(manifest, spec)
        stamp = path.stat()
        write(path, source.replace("value = 1", "value = 2"))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert watcher.reload_plugin(root.name)
        assert invoke() == (2, [])
        monkeypatch.setenv("PLUGIN_CODE_CACHE", "0")
        assert watcher.reload_plugin(root.name)
        assert watcher._recent is None
    finally:
        watcher.unload_plugin(root.name)
    assert watcher._recent is None


@pytest.mark.parametrize("independent", [True, False])
def test_incremental_registration_preserves_only_independent_entries(plugin_reload_host, independent):
    import gc
    import os
    from drifox_zero import turns

    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "independent-tools"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    spec = '{"name":"independent-tools","capabilities":[]'
    write(manifest, spec + (',"tool_reload":"independent"}' if independent else "}"))
    (root / "tools").mkdir()
    watcher = loader.PluginToolWatcher(loader.ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])
    get = watcher._registry.get

    def implementation(name):
        reg = get(name)
        assert reg is not None and reg.impl is not None
        return reg.impl

    def save(name, value):
        path = root / "tools" / (name + ".py")
        write(
            path,
            f"value = {value}\nclosed = []\n"
            "__drifox_release_globals__ = True\n"
            "def register(registry):\n"
            f"    registry.register('{name}', {{'description':'probe','parameters':"
            "{'type':'object','properties':{}}}, impl=lambda: value, danger='safe', "
            "metadata={'on_plugin_unload':lambda: closed.append(value)})\n",
        )
        return path

    try:
        save("alpha", 1)
        path = save("beta", 2)
        assert pm.rescan_plugin(root.name)
        assert watcher.reload_plugin(root.name)
        first = implementation("alpha")
        second = implementation("beta")
        a, b = first.__globals__["closed"], second.__globals__["closed"]
        original = first.__globals__["__drifox_tool_scope__"]()
        version = turns.Version()
        write(path, "def register(registry): raise RuntimeError()")
        assert not watcher.reload_plugin(root.name, incremental=True)
        assert implementation("alpha") is first and implementation("beta") is second
        assert not original.closed and not a and not b
        save("beta", 2)
        stamp = path.stat()
        save("beta", 3)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert watcher.reload_plugin(root.name, incremental=True)
        assert (implementation("alpha") is first) is independent
        assert implementation("alpha")() == 1 and implementation("beta")() == 3
        assert version.run(get, "beta").impl() == 2 and not a and not b
        assert original.closed and not implementation("alpha").__globals__["__drifox_tool_scope__"]().closed
        del version
        gc.collect()
        assert b == [2] and not second.__globals__
        assert a == ([] if independent else [1])
        current = get("alpha")
        path.unlink()
        save("gamma", 4)
        assert watcher.reload_plugin(root.name, incremental=True)
        assert get("alpha") is not current and get("beta") is None and implementation("gamma")() == 4
        current = get("alpha")
        assert watcher.reload_plugin(root.name)
        assert get("alpha") is not current
        write(manifest, spec + ',"service_process":{"actions":["read"]}}')
        assert not watcher.reload_plugin(root.name, incremental=True)
    finally:
        watcher.unload_plugin(root.name)
    assert a == [1]


@pytest.mark.parametrize("order", ["watch", "manual", "watch manual", "manual watch"])
def test_incremental_registration_requires_only_watcher_requests(plugin_reload_host, monkeypatch, order):
    from drifox_zero.kernel import get_reloader_registry

    pm, host = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "independent-edit"
    (root / ".drifox-plugin").mkdir(parents=True)
    (root / "tools").mkdir()
    write(
        root / ".drifox-plugin/plugin.json", '{"name":"independent-edit","capabilities":[],"tool_reload":"independent"}'
    )
    write(root / "tools/entry.py", ENTRY)
    assert pm.rescan_plugin(root.name)
    timers, calls = [], []
    monkeypatch.setattr(host, "_arm_reload_timer", lambda delay: timers.append(host._do_debounced_reload))
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *args: None)
    get_reloader_registry().register("tools", lambda ctx: calls.append(ctx.incremental) or True)
    for event in order.split():
        host._watch_request = ((root.name, "tools"), root) if event == "watch" else None
        host._schedule_debounced_reload(root.name, "tools")
    host._watch_request = None
    assert len(timers) == 1
    timers.pop()()
    assert calls == [order == "watch"]


def test_ui_startup_prefers_entries_and_bounds_children(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "_pending", {})
    monkeypatch.setattr(prep, "_MAX_PENDING_BYTES", 50000)
    roots = [tmp_path / name for name in ("first", "second")]
    marker = tmp_path / "executed"
    source = f"open({str(marker)!r}, 'x').close()\nvalue = 1\n#" + "x" * 33000
    entry = "def register_ui(reg): pass\n#" + "x" * 4500
    for root in roots:
        ui = root / "ui"
        (ui / "nested").mkdir(parents=True)
        write(ui / "__init__.py", entry)
        write(ui / "panel.py", source)
        write(ui / "small.py", "value = 1")
        write(ui / "oversized.py", "#" * (prep._MAX_BYTES + 1))
        write(ui / "nested/panel.py", source)
    prep.prepare_ui_startup(iter(roots))
    first = roots[0] / "ui/panel.py"
    assert set(prep._pending) == {first, *(root / "ui/__init__.py" for root in roots)}
    assert not marker.exists()
    for root in roots:
        assert prep.take_code(root / "ui/__init__.py", entry)
    old = first.read_bytes()
    write(first, source.replace("value = 1", "value = 2"))
    assert prep.take_child_code(first, first.read_bytes()) is None
    assert prep.take_child_code(first, old) is None
    assert not prep._pending


def test_multi_entry_gate_rechecks_settings_after_registration(plugin_reload_host, monkeypatch):
    from types import SimpleNamespace

    from plugins.tool_backend import dependencies

    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "gate-tools"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"gate-tools","capabilities":[],"tool_reload":"independent"}')
    (root / "tools").mkdir()
    watcher = loader.PluginToolWatcher(loader.ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])
    original = loader.contribute
    settings = SimpleNamespace(disabled_plugin_components=SimpleNamespace(value=[]))
    calls = []

    def config():
        calls.append(True)
        return settings

    def disable_after_register(*args):
        result = original(*args)
        settings.disabled_plugin_components.value = ["gate-tools:tools:item_0"]
        return result

    try:
        for i in range(12):
            path = root / f"tools/item_{i}.py"
            write(
                path,
                "def register(registry):\n"
                f"    registry.register('item_{i}', {{'description':'probe','parameters':"
                "{'type':'object','properties':{}}}, impl=lambda: 1, danger='safe')\n",
            )
        assert pm.rescan_plugin(root.name)
        assert watcher.reload_plugin(root.name)
        previous = watcher._registry.get("item_0")
        monkeypatch.setattr(dependencies, "base_settings", config)
        monkeypatch.setattr(loader, "contribute", disable_after_register)
        write(path, path.read_text().replace("lambda: 1", "lambda: 2"))
        assert not watcher.reload_plugin(root.name, incremental=True)
        assert watcher._registry.get("item_0") is previous and previous is not None
        assert watcher._registry.get("item_11").impl() == 1
        assert 2 <= len(calls) < 12
    finally:
        watcher.unload_plugin(root.name)
