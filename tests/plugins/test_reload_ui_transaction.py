"""通过正式加载器验证更新失败时的 UI 注册、包缓存和下一次更新。"""

import os
import sys

import pytest

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol

NAME = "transaction-view"
MODULE = "ui_plugin_transaction_view"
ENTRY = """
from .nested.value import version
def register_ui(registry):
    registry.updates.append(version)
def unload_ui(registry):
    registry.updates.append("unloaded")
"""


@pytest.fixture
def loaded(tmp_path, qapp):
    ui = tmp_path / "ui"
    (ui / "nested").mkdir(parents=True)
    write_text_keep_eol(ui / "__init__.py", ENTRY)
    write_text_keep_eol(ui / "nested/value.py", "version = 1")
    registry = UIPluginRegistry()
    registry.updates = []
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
    from app.plugins.loaders import _ast_guard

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
    from app.plugins.loaders.webview_imports import _PluginSourceLoader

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

    from app.plugins.loaders import tool_preflight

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
    from app.plugins.loaders import tool_preflight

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
