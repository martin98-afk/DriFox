"""通过正式加载器验证更新失败时的 UI 注册、包缓存和下一次更新。"""

import os
import sys
from types import SimpleNamespace

import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol

NAME = "transaction-view"
MODULE = "ui_plugin_transaction_view"
ENTRY = """
from .nested.value import version
from _test_ui_reload import updates
def register_ui(registry):
    updates.append(version)
def unload_ui(registry):
    updates.append("unloaded")
"""


@pytest.fixture
def loaded(tmp_path, qapp, monkeypatch):
    ui = tmp_path / "ui"
    (ui / "nested").mkdir(parents=True)
    write_text_keep_eol(ui / "__init__.py", ENTRY)
    write_text_keep_eol(ui / "nested/value.py", "version = 1")
    registry = UIPluginRegistry()
    registry.updates = []
    monkeypatch.setitem(sys.modules, "_test_ui_reload", SimpleNamespace(updates=registry.updates))
    try:
        assert registry.load_plugin(NAME, tmp_path)
        assert registry.updates == [1]
        yield registry, tmp_path
    finally:
        registry.unload_plugin(NAME)


@pytest.mark.parametrize("broken", ["def register_ui(", "value = 1", "return 1\ndef register_ui(registry): pass"])
def test_failed_preflight_preserves_instance(loaded, broken):
    registry, root = loaded
    original = sys.modules[MODULE]
    write_text_keep_eol(root / "ui/__init__.py", broken)
    assert registry.reload_plugin(NAME, root) is False
    assert sys.modules[MODULE] is original
    assert registry.is_loaded(NAME) and registry.updates == [1]


def test_relative_plugin_root_keeps_nested_imports(loaded, monkeypatch):
    registry, root = loaded
    monkeypatch.chdir(root.parent)
    write_text_keep_eol(root / "ui/nested/value.py", "version = 2")
    assert registry.reload_plugin(NAME, root.relative_to(root.parent))
    assert registry.updates[-1] == 2


def test_nested_same_size_edit_and_rollback(loaded):
    registry, root = loaded
    original = sys.modules[MODULE]
    child = sys.modules[MODULE + ".nested.value"]
    source = root / "ui/nested/value.py"
    stamp = source.stat()
    write_text_keep_eol(source, "version = 2")
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    write_text_keep_eol(root / "ui/__init__.py", ENTRY + "\nraise RuntimeError('broken')")
    assert registry.reload_plugin(NAME, root) is False
    assert sys.modules[MODULE] is original
    assert sys.modules[MODULE + ".nested.value"] is child
    assert registry.updates[-1] == 1
    write_text_keep_eol(root / "ui/__init__.py", ENTRY)
    assert registry.reload_plugin(NAME, root)
    assert registry.updates[-1] == 2
    assert sys.modules[MODULE + ".nested.value"].version == 2


def test_checked_source_is_the_executed_source(loaded, monkeypatch):
    from drifox_zero.loaders import _ast_guard

    registry, root = loaded
    guard = _ast_guard.guard_plugin_module

    def change_during_check(*args, **kwargs):
        valid = guard(*args, **kwargs)
        write_text_keep_eol(root / "ui/__init__.py", ENTRY.replace("append(version)", "append(99)"))
        return valid

    monkeypatch.setattr(_ast_guard, "guard_plugin_module", change_during_check)
    assert registry.reload_plugin(NAME, root)
    assert registry.updates[-1] == 1


def test_unchanged_sources_reuse_compilation_but_not_module_state(loaded, monkeypatch):
    from plugins.qt_frontend.loaders.webview_imports import _PluginSourceLoader

    registry, root = loaded
    key = MODULE + ".nested.value"
    old = sys.modules[key]
    old.version = 99
    compile_calls = []
    original = _PluginSourceLoader.source_to_code

    def counted(self, data, path, **kwargs):
        compile_calls.append(path)
        return original(self, data, path, **kwargs)

    monkeypatch.setattr(_PluginSourceLoader, "source_to_code", counted)
    assert registry.reload_plugin(NAME, root)
    assert sys.modules[key] is not old and registry.updates[-1] == 1
    assert not compile_calls
    path = root / "ui/nested/value.py"
    stamp = path.stat()
    write_text_keep_eol(path, "version = 3")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert registry.reload_plugin(NAME, root)
    assert registry.updates[-1] == 3 and compile_calls == [str(path)]


def test_ui_entry_cache_tracks_content_rechecks_grants_and_releases_code(loaded, monkeypatch):
    import ast
    import gc
    import weakref

    registry, root = loaded
    entry = root / "ui/__init__.py"
    parsed = []
    parse = ast.parse

    def counted(source, *args, **kwargs):
        if isinstance(source, str) and "register_ui" in source:
            parsed.append(source)
        return parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", counted)
    code = weakref.ref(sys.modules[MODULE].__spec__.loader_state)
    assert registry.reload_plugin(NAME, root)
    assert sys.modules[MODULE].__spec__.loader_state is code() and not parsed
    stamp = entry.stat()
    write_text_keep_eol(entry, ENTRY.replace("append(version)", "append(88 + 11)"))
    os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert registry.reload_plugin(NAME, root) and registry.updates[-1] == 99
    assert len(parsed) == 1
    gc.collect()
    assert code() is None

    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir()
    write_text_keep_eol(manifest, '{"module_prefixes":["temporary_ui_probe"]}')
    # 注册一个自有别名，随后撤回声明。热缓存不得绕过新的清单。
    write_text_keep_eol(entry, "import sys\nsys.modules['temporary_ui_probe'] = sys.modules[__name__]\n" + ENTRY)
    monkeypatch.delitem(sys.modules, "temporary_ui_probe", raising=False)
    try:
        assert registry.reload_plugin(NAME, root)
        old = sys.modules[MODULE]
        write_text_keep_eol(manifest, "{}")
        assert not registry.reload_plugin(NAME, root)
        assert sys.modules[MODULE] is old
        assert registry.updates[-1] == 1 and len(parsed) == 2
    finally:
        sys.modules.pop("temporary_ui_probe", None)


def test_ui_watcher_prepares_code_without_running_plugin_or_changing_annotations(loaded, monkeypatch):
    import ast
    from concurrent.futures import ThreadPoolExecutor

    from plugins.extension_host.loaders import tool_preflight

    registry, root = loaded
    entry = root / "ui/__init__.py"
    source = ENTRY + "\ndef probe(x: int): pass\n#" + "x" * 4200
    write_text_keep_eol(entry, source)
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(tool_preflight.prepare_changes, [(2, str(entry))], ui=True).result()
    stamp = tool_preflight.version_of(entry.stat())
    prepared = tool_preflight.peek(entry, stamp)
    assert prepared is not None and prepared.code is not None
    assert registry.updates == [1]
    parse = ast.parse

    def no_reparse(data, *args, **kwargs):
        assert data != source
        return parse(data, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", no_reparse)
    assert registry.reload_plugin(NAME, root)
    assert sys.modules[MODULE].__spec__.loader_state is prepared.code
    assert sys.modules[MODULE].probe.__annotations__["x"] is int
    assert tool_preflight.peek(entry, stamp) is None


def test_prepared_ui_checks_live_permissions_and_discards_racing_edits(loaded):
    from plugins.extension_host.loaders import tool_preflight

    registry, root = loaded
    entry = root / "ui/__init__.py"
    source = ENTRY.replace("append(version)", "append(12)") + "\n#" + "x" * 4200
    write_text_keep_eol(entry, source)
    events = [(2, str(entry))]
    stamp = entry.stat()
    tool_preflight.prepare_changes(events, ui=True)
    write_text_keep_eol(entry, source.replace("append(12)", "append(34)"))
    os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert registry.reload_plugin(NAME, root) and registry.updates[-1] == 34
    previous = sys.modules[MODULE]
    write_text_keep_eol(entry, "import sys\nsys.modules['os'] = None\n" + source)
    tool_preflight.prepare_changes(events, ui=True)
    assert not registry.reload_plugin(NAME, root)
    assert sys.modules[MODULE] is previous and registry.updates[-1] == 34


def test_watcher_child_syntax_failure_keeps_old_ui_and_handles_repair(loaded, monkeypatch):
    from plugins.extension_host.loaders import tool_preflight

    monkeypatch.setattr(tool_preflight, "_pending", {})
    registry, root = loaded
    original = sys.modules[MODULE]
    child = root / "ui/nested/value.py"
    write_text_keep_eol(child, "version = (")
    tool_preflight.prepare_changes([(2, str(child))], ui=True, ui_root=root / "ui")
    assert not registry.reload_plugin(NAME, root)
    assert sys.modules[MODULE] is original
    assert registry.updates == [1]
    # 修复事件可能还在路上，过时的语法错误不能挡住已经修好的文件。
    write_text_keep_eol(child, "version = 2")
    assert registry.reload_plugin(NAME, root)
    assert registry.updates == [1, "unloaded", 2]


def test_watcher_child_compiles_exact_bytes_once_without_execution(loaded, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from plugins.extension_host.loaders import tool_preflight
    from plugins.qt_frontend.loaders.webview_imports import _PluginSourceLoader

    monkeypatch.setattr(tool_preflight, "_pending", {})
    registry, root = loaded
    child = root / "ui/nested/value.py"
    compiled = []
    compile_source = _PluginSourceLoader.source_to_code

    def counted(self, data, path, **kwargs):
        compiled.append(path)
        return compile_source(self, data, path, **kwargs)

    monkeypatch.setattr(_PluginSourceLoader, "source_to_code", counted)
    source = "from threading import current_thread, main_thread\nassert current_thread() is main_thread()\nversion = 2"
    for version in (2, 3):
        write_text_keep_eol(child, source.replace("version = 2", f"version = {version}"))
        stamp = child.stat()
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(tool_preflight.prepare_changes, [(2, str(child))], ui=True, ui_root=root / "ui").result()
        assert child in tool_preflight._pending
        if version == 3:
            write_text_keep_eol(child, source.replace("version = 2", "version = 4"))
            os.utime(child, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert registry.reload_plugin(NAME, root)
        assert compiled == ([] if version == 2 else [str(child)])
        assert tool_preflight.take_child_code(child, child.read_bytes()) is None
    assert registry.updates == [1, "unloaded", 2, "unloaded", 4]


def test_child_preparation_cannot_leave_ui_root(loaded, monkeypatch):
    from plugins.extension_host.loaders import tool_preflight

    monkeypatch.setattr(tool_preflight, "_pending", {})
    _, root = loaded
    outside = root / "other"
    outside.mkdir()
    peer = outside / "peer.py"
    write_text_keep_eol(peer, "raise RuntimeError('must not run')")
    link = root / "ui/alias"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("当前平台无法创建测试软链接")
    events = [(2, str(path)) for path in (peer, link / "peer.py", root / "ui/../other/peer.py")]
    tool_preflight.prepare_changes(events, ui=True, ui_root=root / "ui")
    assert not tool_preflight._pending


def test_large_child_reuses_isolated_compiler_then_releases_it(loaded, monkeypatch):
    from concurrent import interpreters
    from concurrent.futures import ThreadPoolExecutor

    from plugins.extension_host.loaders import tool_preflight as prep

    registry, root = loaded
    path = root / "ui/nested/value.py"
    monkeypatch.setattr(prep, "_pending", {})
    ids = {i.id for i in interpreters.list_all()}

    def prepare(version):
        source = f"version = {version}\ndef label(x: int): return x\n#" + "x" * 33000
        write_text_keep_eol(path, source)
        prep.prepare_changes([(2, str(path))], ui=True, ui_root=root / "ui")
        return prep._compiler.instance

    def expire():
        prep._compiler.expires = 0
        prep.expire_pending()
        assert prep._compiler.instance is None

    with ThreadPoolExecutor(max_workers=1) as worker:
        try:
            first = worker.submit(prepare, 8).result(timeout=5)
            if isinstance(first, prep._FrozenCompiler):
                assert first.process.is_alive()
            else:
                assert first.id not in ids
            assert registry.reload_plugin(NAME, root)
            assert worker.submit(prepare, 9).result(timeout=5) is first
            assert registry.reload_plugin(NAME, root)
            child = sys.modules[MODULE + ".nested.value"]
            assert child.label.__annotations__["x"] is int
            assert child.label.__code__.co_filename == str(path)
            assert registry.updates == [1, "unloaded", 8, "unloaded", 9]
            worker.submit(expire).result(timeout=5)
            if isinstance(first, prep._FrozenCompiler):
                assert not first.process.is_alive()
            else:
                assert first.id not in {i.id for i in interpreters.list_all()}
        finally:
            worker.submit(prep.close_compiler).result(timeout=5)


def test_failed_compiler_setup_falls_back_without_repeated_attempts(loaded, monkeypatch):
    from concurrent import interpreters
    from concurrent.futures import ThreadPoolExecutor

    from plugins.extension_host.loaders import tool_preflight as prep

    calls = []

    def unavailable():
        calls.append(1)
        raise RuntimeError("unavailable")

    registry, root = loaded
    path = root / "ui/nested/value.py"
    monkeypatch.setattr(interpreters, "create", unavailable)
    monkeypatch.setattr(prep, "_FrozenCompiler", unavailable)
    with ThreadPoolExecutor(max_workers=1) as worker:
        for i in (5, 6):
            write_text_keep_eol(path, f"version = {i}\n#" + "x" * 33000)
            worker.submit(prep.prepare_changes, [(2, str(path))], ui=True, ui_root=root / "ui").result(timeout=5)
            assert registry.reload_plugin(NAME, root)
            assert registry.updates[-1] == i
    assert calls == [1]


def test_prepared_syntax_error_keeps_diagnostics(loaded, monkeypatch):
    from plugins.extension_host.loaders import tool_preflight as prep

    _, root = loaded
    path = root / "ui/nested/value.py"
    monkeypatch.setattr(prep, "_pending", {})
    write_text_keep_eol(path, "version = 2\n    bad = 3\n")
    prep.prepare_changes([(2, str(path))], ui=True, ui_root=root / "ui")
    with pytest.raises(IndentationError) as error:
        prep.take_child_code(path, path.read_bytes())
    assert error.value.filename == str(path)
    assert error.value.lineno == 2 and error.value.text.strip() == "bad = 3"
    assert path not in prep._pending


def test_frozen_child_skips_interpreter_and_oversized_source(loaded, monkeypatch):
    from concurrent import interpreters
    from concurrent.futures import ThreadPoolExecutor

    from plugins.extension_host.loaders import tool_preflight as prep

    registry, root = loaded
    path = root / "ui/nested/value.py"
    monkeypatch.setattr(prep, "_pending", {})
    # 只模拟预编译器的打包环境。改进程级 sys.frozen 会让 Windows 用打包参数启动普通 Python。
    monkeypatch.setattr(prep, "sys", SimpleNamespace(platform=sys.platform, flags=sys.flags, frozen=True))
    monkeypatch.setattr(interpreters, "create", lambda: pytest.fail("frozen build created an interpreter"))
    with ThreadPoolExecutor(max_workers=1) as worker:
        try:
            for size in (prep._MAX_BYTES, prep._MAX_BYTES + 1):
                write_text_keep_eol(path, "version = 7\n#".ljust(size, "x"))
                worker.submit(prep.prepare_changes, [(2, str(path))], ui=True, ui_root=root / "ui").result(timeout=10)
                assert (path in prep._pending) == (size == prep._MAX_BYTES)
                assert registry.reload_plugin(NAME, root) and registry.updates[-1] == 7
        finally:
            worker.submit(prep.close_compiler).result(timeout=5)


@pytest.mark.parametrize("redirect", ["entry", "child", "parent"])
def test_symlink_replacement_preserves_active_ui(loaded, redirect):
    registry, root = loaded
    original = sys.modules[MODULE]
    target = root / {"entry": "ui/__init__.py", "child": "ui/nested/value.py", "parent": "ui/nested"}[redirect]
    outside = root / target.name
    target.rename(outside)
    try:
        target.symlink_to(outside, target_is_directory=outside.is_dir())
    except OSError:
        pytest.skip("当前环境不支持创建符号链接")
    assert not registry.reload_plugin(NAME, root)
    assert registry.updates == [1] and sys.modules[MODULE] is original
    target.unlink()
    outside.rename(target)
    assert registry.reload_plugin(NAME, root)
