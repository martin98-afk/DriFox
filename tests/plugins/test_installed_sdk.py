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
    registry.register_welcome_tab("old-example", "example", "Example", lambda *args: None)
""",
    )
    monkeypatch.syspath_prepend(str(installed))
    registry = UIPluginRegistry()
    try:
        assert registry.load_plugin(installed.name, installed)
        assert "example" in registry.get_welcome_tabs()
        assert set(legacy_sdk._helpers.packages) == {"example_core"}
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
    assert not hasattr(module.UIPluginRegistry.get_instance(), "unload_plugin")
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
