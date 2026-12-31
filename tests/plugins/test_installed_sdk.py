"""已安装扩展兼容由扩展宿主负责。新插件、引擎和全局解释器不安装 app 包。"""

from __future__ import annotations

import builtins
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from drifox_zero import sdk
from plugins.extension_host.loaders import legacy_sdk
from plugins.foundation.utils import app_paths
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def installed(tmp_path, monkeypatch):
    folder = tmp_path / "plugins" / "old-example"
    (folder / "ui").mkdir(parents=True)
    (folder / ".drifox-plugin").mkdir()
    write(folder / ".drifox-plugin/plugin.json", '{"name":"old-example","components":{"ui":true}}')
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(legacy_sdk, "_helpers", legacy_sdk._Helpers())
    monkeypatch.setattr(legacy_sdk, "_tracked", set())
    try:
        yield folder
    finally:
        legacy_sdk.close()


def test_old_entry_relative_child_and_explicit_helpers_are_local(installed, monkeypatch, qapp):
    imports = builtins.__import__
    utility = importlib.util.spec_from_file_location
    previous = {key for key in sys.modules if key == "app" or key.startswith("app.")}
    helper = installed / "example_core"
    helper.mkdir()
    write(helper / "__init__.py", "from app.plugins.sdk import ToolResult\n")
    write(installed / "runtime.py", "from app.plugins.sdk import caps_for\n")
    write(installed / "ui/child.py", "from app.plugins.sdk import theme_manager\n")
    write(
        installed / "ui/__init__.py",
        """import importlib.util
from pathlib import Path
from app.plugins.sdk import ToolResult
from .child import theme_manager
import example_core

spec = importlib.util.spec_from_file_location("own_runtime", Path(__file__).parents[1] / "runtime.py")
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)

def register_ui(registry):
    from drifox_zero import sdk
    assert runtime.caps_for is sdk.caps_for
    assert example_core.ToolResult is ToolResult is sdk.ToolResult
    assert theme_manager is sdk.theme_manager
    registry["ui.slots"](
        "register",
        slot="welcome:tab",
        entry_id="example",
        label="Example",
        render_func=lambda *args: None,
    )
""",
    )
    monkeypatch.syspath_prepend(str(installed))
    registry = UIPluginRegistry()
    try:
        assert registry.load_plugin(installed.name, installed)
        assert "example" in registry.get_welcome_tabs()
        assert set(legacy_sdk._helpers.packages) == {"example_core", "runtime"}
        assert sys.modules["example_core"].ToolResult is sdk.ToolResult
        assert builtins.__import__ is imports
        assert importlib.util.spec_from_file_location is utility
        assert previous == {key for key in sys.modules if key == "app" or key.startswith("app.")}
    finally:
        registry.unload_plugin(installed.name)
        legacy_sdk.release(installed.name)
        sys.modules.pop("example_core", None)
    assert legacy_sdk._helpers not in sys.meta_path
    assert not legacy_sdk._tracked


def test_old_paths_cannot_access_unknown_modules_or_manage_another_plugin(installed):
    module = ModuleType("test_installed")
    module.__file__ = str(installed / "ui/__init__.py")
    legacy_sdk.bind_imports(module, installed)
    exec(
        "from app.plugins.managers.plugin_config_store import PluginConfigStore\n"
        "from app.plugins.managers.plugin_manager import PluginManager\n"
        "from app.plugins.registries.ui_plugin_registry import UIPluginRegistry\n",
        vars(module),
    )
    with pytest.raises(PermissionError):
        module.PluginConfigStore().get_all("other")
    with pytest.raises(PermissionError):
        module.PluginManager.get_instance().set_component_enabled("other", "ui", False)
    controls = module.UIPluginRegistry.get_instance()
    assert not hasattr(controls, "unload_plugin")
    assert not hasattr(controls, "_window_main_widgets")
    assert not hasattr(controls.toggle_floating_card, "__self__")
    with pytest.raises(ImportError):
        exec("from app.core.conversation.backend import ChatBackend", vars(module))
    with pytest.raises(ImportError):
        exec("from app.plugins.sdk import _SYMBOLS", vars(module))


def test_retired_entry_points_only_resolve_published_members(installed):
    module = ModuleType("test_retired_entries")
    module.__file__ = str(installed / "ui/__init__.py")
    legacy_sdk.bind_imports(module, installed)
    exec(
        "from app.core.agent import Agent, AgentManager\n"
        "from app.core.chat_session import ChatSession\n"
        "from app.core.builtin_commands import FunctionCommandHandlers\n",
        vars(module),
    )
    assert module.FunctionCommandHandlers is sdk.FunctionCommandHandlers
    assert module.ChatSession.__name__ == "ChatSession"
    assert module.Agent.__name__ == "Agent"
    assert not hasattr(module.AgentManager.get_instance(), "cleanup_plugin_artifacts")
    with pytest.raises(ImportError):
        exec("from app.core.agent import PermissionResolver", vars(module))


def test_unrelated_file_does_not_inherit_bindings(installed):
    module = ModuleType("elsewhere")
    module.__file__ = str(installed.parent / "unrelated.py")
    legacy_sdk.bind_imports(module, installed)
    assert "__builtins__" not in vars(module)
    legacy_sdk.bind_imports(module, Path(module.__file__).parent)
    assert "__builtins__" not in vars(module)


def test_legacy_log_routes_are_read_only_and_local(installed):
    module = ModuleType("legacy_query")
    module.__file__ = str(installed / "tools/query.py")
    legacy_sdk.bind_imports(module, installed)
    exec("from app.core.infra.logging_setup import LOG_ROUTES", vars(module))
    assert isinstance(module.LOG_ROUTES, tuple)
    assert "mcp.log" in {name for name, _, _ in module.LOG_ROUTES}
    with pytest.raises(ImportError):
        exec("from app.core.infra.logging_setup import setup_logging", vars(module))


def test_new_helper_added_after_first_load_is_tracked(installed, monkeypatch):
    monkeypatch.syspath_prepend(str(installed))
    module = ModuleType("test_installed")
    module.__file__ = str(installed / "ui/__init__.py")
    legacy_sdk.bind_imports(module, installed)
    path = installed / "late_example.py"
    write(path, "value = 1")
    try:
        # 运行中给已有的 UI 入口新增一个本地依赖。首次导入后的保存也要能触达入口。
        helpers = legacy_sdk._helpers
        helpers.refresh(installed, "ui")
        exec("import late_example", vars(module))
        assert helpers.routes(installed) == {path.name: {"ui"}}
        assert module.late_example.value == 1
    finally:
        legacy_sdk.release(installed.name)
        sys.modules.pop("late_example", None)


def test_flat_shared_module_reloads_once_across_tool_and_dynamic_ui_import(installed, monkeypatch):
    path = installed / "_example_state.py"
    write(path, "value = 1")
    monkeypatch.syspath_prepend(str(installed))
    consumers = {}
    for component in ("tools", "ui"):
        module = ModuleType(component)
        module.__file__ = str(installed / component / "__init__.py")
        legacy_sdk.bind_imports(module, installed)
        consumers[component] = module
    tools = "import _example_state as state"
    ui = "from importlib import import_module\nstate = import_module('_example_state')"
    try:
        exec(tools, vars(consumers["tools"]))
        exec(ui, vars(consumers["ui"]))
        old = consumers["tools"].state
        assert old is consumers["ui"].state
        helpers = legacy_sdk._helpers
        assert helpers.routes(installed) == {path.name: {"tools", "ui"}}
        write(path, "value = 2")
        events = [(2, str(path))]
        group = dict.fromkeys(("tools", "ui"), events)
        helpers.mark(installed, group, set(group))
        assert helpers.refresh(installed, "tools")
        exec(tools, vars(consumers["tools"]))
        helpers.refresh(installed, "ui")
        exec(ui, vars(consumers["ui"]))
        assert consumers["tools"].state is consumers["ui"].state
        assert old.value == 1 and consumers["tools"].state.value == 2
    finally:
        legacy_sdk.release(installed.name)
        sys.modules.pop("_example_state", None)


def test_installed_package_edit_reaches_only_consumers_and_survives_bad_save(
    installed, plugin_reload_host, monkeypatch
):
    import os
    import py_compile

    from plugins.extension_host import reload_events

    pm, host = plugin_reload_host
    pm._app_data_dir = installed.parents[1]
    helper = installed / "example_core"
    helper.mkdir()
    write(helper / "__init__.py", "from .data import version")
    path = helper / "data.py"
    write(path, "version = 1")
    stamp = path.stat()
    py_compile.compile(str(path), doraise=True)
    (installed / "tools").mkdir()
    write(installed / "tools/example.py", "def register(registry): pass")
    facade = installed / "example_facade"
    facade.mkdir()
    write(facade / "__init__.py", "from example_core import version")
    write(
        installed / "ui/__init__.py",
        "from example_facade import version\nfrom _test_ui_versions import versions\ndef register_ui(registry): versions.append(version)",
    )
    monkeypatch.syspath_prepend(str(installed))

    class Registry(UIPluginRegistry):
        versions: list[int] = []

    registry = Registry()
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, "_test_ui_versions", SimpleNamespace(versions=registry.versions))
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    assert pm.rescan_plugin(installed.name)
    seen = []
    host._hot_reload_requested.connect(lambda name, component: seen.append((name, component)))
    try:
        assert registry.load_plugin(installed.name, installed)
        assert registry.versions == [1]
        assert pm.get_plugin(installed.name).has_component("tools")
        for value in ("2", "(", "3"):
            write(path, f"version = {value}")
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            events = [(2, str(path))]
            host._emit_precise_known_changes(events, host._build_plugin_path_index())
            assert seen == [(installed.name, "ui")]
            name, component = seen.pop()
            result = host._do_single_reload(name, component)
            assert bool(result["ui"]) == (value != "(")
            assert registry.is_loaded(name)
            assert registry.versions[-1] == (2 if value == "(" else int(value))
            status = pm.runtime_snapshot(name)
            if value == "(":
                receipt = status["receipts"]["ui"]
                assert receipt["state"] == "retained" and receipt["reason"] == "syntax"
                assert receipt["file"] == "example_core/data.py" and receipt["line"] == 1
                assert sys.modules["example_core"].version == 2
            else:
                assert not status["issues"]
        assert registry.versions == [1, 2, 3]
        # 安装器和手动重载都可能没有文件通知。上层包通过 from 绑定的值也要换代。
        write(path, "version = 4")
        assert host.reload_plugin_targeted(installed.name)["ui"]
        assert registry.versions == [1, 2, 3, 4]
        unrelated = ModuleType("example_core.data")
        sys.modules["example_core.data"] = unrelated
        legacy_sdk.release(installed.name)
        assert sys.modules.get("example_core.data") is unrelated
        assert "example_core" not in sys.modules and "example_facade" not in sys.modules
        groups, _ = reload_events.partition(events, host._build_plugin_path_index())
        assert not groups.get(installed.name)
        sys.modules.pop("example_core.data", None)
    finally:
        registry.unload_plugin(installed.name)
        legacy_sdk.release(installed.name)
        sys.modules.pop("example_facade", None)
        sys.modules.pop("example_core", None)
        sys.modules.pop("example_core.data", None)


def test_community_taskboard_save_through_native_watcher(plugin_reload_host, tmp_path, qtbot, monkeypatch):
    """可选社区验收。只操作临时副本，原生通知到真实卡片注册，中途语法错误不卸载卡片。"""
    import os
    import shutil
    import threading

    import watchfiles

    plugins = os.environ.get("DRIFOX_TEST_PLUGINS")
    if not plugins or not (Path(plugins) / "taskboard").is_dir():
        pytest.skip("需指定含 taskboard 的社区插件目录")
    pm, host = plugin_reload_host
    root = pm._app_data_dir / "plugins" / "taskboard"
    shutil.copytree(Path(plugins) / root.name, root, ignore=shutil.ignore_patterns("__pycache__", "deps", ".git"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: pm._app_data_dir)
    monkeypatch.setattr(legacy_sdk, "_helpers", legacy_sdk._Helpers())
    monkeypatch.setattr(legacy_sdk, "_tracked", set())
    monkeypatch.setattr(sys, "path", sys.path.copy())
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    assert pm.rescan_plugin(root.name)
    path = root / "taskboard_core/config.py"
    source = path.read_text("utf-8")
    ready = threading.Event()
    real_watch = watchfiles.watch

    def observe(*args, **kwargs):
        for batch in real_watch(*args, **kwargs):
            ready.set()
            yield batch

    def title():
        return sys.modules["ui_plugin_taskboard.board_card"].COLUMN_META["todo"]["title"]

    monkeypatch.setattr(watchfiles, "watch", observe)
    events = []
    monkeypatch.setattr(host, "emit_plugin_changed", lambda result, name: events.append((name, result["ui"])))
    host._watcher_suppress_refs = 0
    host._suppress_watcher_until = 0.0
    try:
        assert registry.load_plugin(root.name, root)
        assert title() == "待办"
        host._start_plugin_watcher()
        host._watcher_baseline_until = 0
        qtbot.waitUntil(ready.is_set, timeout=8000)
        for text, expected, ok in (("待审", "待审", True), ("(", "待审", False), ("任务", "任务", True)):
            old = sys.modules["ui_plugin_taskboard.board_card"]
            events.clear()
            write(path, source.replace("待办", text) if ok else text)
            qtbot.waitUntil(lambda: (root.name, ok) in events, timeout=5000)
            assert title() == expected
            if not ok:
                assert sys.modules["ui_plugin_taskboard.board_card"] is old
    finally:
        host._stop_plugin_watcher()
        registry.unload_plugin(root.name)
        legacy_sdk.close()
