"""真实 UI 包的预检、模块归属和失败恢复，不执行磁盘上的半成品。"""

import os
import sys
from types import ModuleType

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host.loaders import tool_preflight
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def ui(qapp, monkeypatch):
    reg = UIPluginRegistry()
    reg.timeline = []
    observer = ModuleType("_test_ui_timeline")
    observer.timeline = reg.timeline
    monkeypatch.setitem(sys.modules, observer.__name__, observer)
    caps = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    yield reg, caps
    for name in list(reg._loaded_plugins):
        reg.unload_plugin(name)
    caps.clear()


def make(root, label):
    ui = root / "ui"
    (ui / "nested").mkdir(parents=True)
    write(ui / "nested/detail.py", f"label = {label!r}\n")
    write(
        ui / "__init__.py",
        "from .nested.detail import label\n"
        "from _test_ui_timeline import timeline\ndef register_ui(reg): timeline.append((__name__, label))\n"
        "def unload_ui(reg): timeline.append((__name__, 'stop-' + label))\n",
    )
    return root


@pytest.mark.parametrize("prepared", [False, True])
def test_bad_imported_child_keeps_original_instance_and_scope(tmp_path, ui, prepared):
    reg, caps = ui
    name = "ownership-bad-child"
    root = make(tmp_path, "original")
    assert reg.load_plugin(name, root)
    package = reg.timeline[0][0]
    entry = sys.modules[package]
    child = sys.modules[package + ".nested.detail"]
    released = []
    pool = caps.build_pool(plugin=name, host=None, surface="ui", declared=[])
    pool.on_dispose(lambda: released.append(1))
    path = root / "ui/nested/detail.py"
    write(path, "def broken(")
    if prepared:
        tool_preflight.prepare_changes([(2, str(path))], ui=True, ui_root=root / "ui")
    assert not reg.reload_plugin(name, root)
    assert reg.timeline == [(package, "original")] and not released
    assert sys.modules[package] is entry and sys.modules[child.__name__] is child
    write(path, "label = 'recovered'\n")
    assert reg.reload_plugin(name, root)
    assert reg.timeline == [(package, v) for v in ("original", "stop-original", "recovered")]
    assert released == [1]
    reg.unload_plugin(name)
    assert not any(key == package or key.startswith(package + ".") for key in sys.modules)


def test_new_entry_can_retire_invalid_dependency(tmp_path, ui):
    reg, _ = ui
    root = make(tmp_path, "old")
    assert reg.load_plugin("ownership-new-entry", root)
    package = reg.timeline[0][0]
    write(root / "ui/nested/detail.py", "def unfinished(")
    write(root / "ui/__init__.py", "from _test_ui_timeline import timeline\ndef register_ui(reg): timeline.append((__name__, 'new'))")
    assert reg.reload_plugin("ownership-new-entry", root)
    assert reg.timeline[-1] == (package, "new")
    assert package + ".nested.detail" not in sys.modules


def test_normalized_name_collision_isolates_relative_imports_and_rollback(tmp_path, ui):
    reg, _ = ui
    first, second = "pair-test", "pair_test"
    a, b = [make(tmp_path / name, name) for name in (first, second)]
    assert reg.load_plugin(first, a)
    assert reg.load_plugin(second, b)
    (left, _), (right, _) = reg.timeline
    assert left != right
    roots = {key: sys.modules[key] for key in (left, right, left + ".nested.detail", right + ".nested.detail")}
    entry = b / "ui/__init__.py"
    write(entry, entry.read_text() + "raise RuntimeError('failed')\n")
    assert not reg.reload_plugin(second, b)
    assert all(sys.modules[key] is obj for key, obj in roots.items())
    assert reg.timeline[-1] == (right, second)
    reg.unload_plugin(first)
    assert left not in sys.modules
    assert sys.modules[right + ".nested.detail"].label == second
    assert reg.timeline.count((left, "stop-" + first)) == 1


def test_same_named_replacement_is_neither_called_nor_removed(tmp_path, ui, monkeypatch):
    reg, _ = ui
    root = make(tmp_path, "owned")
    name = "ownership-replaced"
    assert reg.load_plugin(name, root)
    key = reg.timeline[0][0]
    alien = ModuleType(key)
    alien.unload_ui = lambda _: pytest.fail("unrelated package was unloaded")
    child = ModuleType(key + ".nested.detail")
    # 模拟其他加载器接管名称。按本次实际注册的对象清理，测试结束也不能恢复旧模块。
    for module in (alien, child):
        sys.modules.pop(module.__name__)
        monkeypatch.setitem(sys.modules, module.__name__, module)
    assert reg.unload_plugin(name)
    assert sys.modules[key] is alien and sys.modules[child.__name__] is child
    assert key + ".nested" not in sys.modules


def test_previous_callback_cannot_import_from_new_generation(tmp_path, ui):
    reg, _ = ui
    root = make(tmp_path, "one")
    entry = root / "ui/__init__.py"
    write(entry, entry.read_text() + "def late():\n    from .nested.detail import label\n    return label\n")
    name = "ownership-late-import"
    assert reg.load_plugin(name, root)
    package = reg.timeline[0][0]
    late = sys.modules[package].late
    assert late() == "one"
    write(root / "ui/nested/detail.py", "label = 'two'\n")
    assert reg.reload_plugin(name, root)
    assert sys.modules[package].late() == "two"
    with pytest.raises(ImportError, match="已失效"):
        late()


def test_replaced_child_blocks_reload_without_disposing_owner(tmp_path, ui):
    reg, _ = ui
    root = make(tmp_path, "one")
    name = "ownership-protected-child"
    assert reg.load_plugin(name, root)
    package = reg.timeline[0][0]
    key = package + ".nested.detail"
    old = sys.modules[key]
    foreign = ModuleType(key)
    foreign.label = "another"
    sys.modules[key] = foreign
    try:
        assert not reg.reload_plugin(name, root)
        assert reg.is_loaded(name) and reg.timeline == [(package, "one")]
        assert sys.modules[key] is foreign
    finally:
        sys.modules[key] = old
    assert reg.reload_plugin(name, root)


@pytest.mark.parametrize(
    "failure",
    [
        "raise SystemExit(7)",
        "def register_ui(reg): raise SystemExit(7)",
        "def register_ui(reg): yield 1",
        "async def helper(): pass\ndef register_ui(reg): return helper()",
    ],
)
def test_incomplete_registration_or_exit_cannot_replace_working_ui(tmp_path, ui, failure):
    reg, _ = ui
    root = make(tmp_path, "one")
    name = "ownership-exit"
    entry = root / "ui/__init__.py"
    write(entry, entry.read_text() + "def unload_ui(reg): raise SystemExit(3)\n")
    assert reg.load_plugin(name, root)
    package = reg.timeline[0][0]
    old = sys.modules[package]
    write(entry, entry.read_text() + failure + "\n")
    assert not reg.reload_plugin(name, root)
    assert reg.is_loaded(name) and sys.modules[package] is old
    assert reg.timeline[-1] == (package, "one")
    assert reg.unload_plugin(name) and package not in sys.modules


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="需要 POSIX 管道")
@pytest.mark.parametrize("filename", ["ui/__init__.py", "ui/nested/detail.py"])
def test_special_files_rejected_before_blocking_read(tmp_path, ui, monkeypatch, filename):
    from pathlib import Path

    from plugins.qt_frontend.loaders.webview_imports import _PluginSourceLoader

    reg, _ = ui
    root = make(tmp_path, "one")
    name = "ownership-pipe"
    assert reg.load_plugin(name, root)
    package = reg.timeline[0][0]
    target = root / filename
    target.unlink()
    os.mkfifo(target)

    def prevent_open(get_data):
        def read(instance, *args, **kwargs):
            path = Path(args[0]) if isinstance(instance, _PluginSourceLoader) else instance
            if path == target:
                pytest.fail("不应读取管道")
            return get_data(instance, *args, **kwargs)

        return read

    monkeypatch.setattr(Path, "read_text", prevent_open(Path.read_text))
    monkeypatch.setattr(_PluginSourceLoader, "get_data", prevent_open(_PluginSourceLoader.get_data))
    assert not reg.reload_plugin(name, root)
    assert reg.is_loaded(name) and reg.timeline == [(package, "one")]
