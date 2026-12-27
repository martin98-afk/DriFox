"""空载启动不应因为探测模块属性或没有依赖的插件而导入整套 SDK。"""

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock


def test_discovery_does_not_import_unused_sdks(tmp_path):
    # 其他用例可能已加载 SDK，启动新的解释器检查首次导入。
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import sys
from pathlib import Path

from plugins.qt_frontend.utils.design_tokens import invalidate_font_cache
from drifox_zero.deps_loader import ensure_deps_on_path

invalidate_font_cache()
assert "plugins.qt_frontend.widgets.markdown_block_viewer" not in sys.modules
assert "plugins.qt_frontend.widgets.card_render_core" not in sys.modules
root = Path(os.environ["DRIFOX_DATA_DIR"])
assert ensure_deps_on_path(root) == []
(root / "deps" / sys.platform).mkdir(parents=True)
assert ensure_deps_on_path(root)
assert "openai" not in sys.modules and "httpx" not in sys.modules

plugin = root / "overlap"
(plugin / "deps").mkdir(parents=True)
(plugin / "deps" / "httpx.py").touch()
assert ensure_deps_on_path(plugin)
assert "httpx" in sys.modules
assert not Path(sys.modules["httpx"].__file__).is_relative_to(plugin)
assert "openai" not in sys.modules
from plugins.tool_runtime.toolkit.mcp_tools import discover_and_merge
import plugins.tool_runtime.toolkit.mcp_tools as tools

assert callable(discover_and_merge)
assert not hasattr(tools, "__path__")
assert not hasattr(tools, "missing")
assert "mcp" not in sys.modules
from importlib.util import find_spec

if find_spec("mcp") is not None:
    from plugins.tool_runtime.toolkit.mcp_tools import ClientSession
    from mcp.client.session import ClientSession as Session

    assert ClientSession is Session
""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "DRIFOX_DATA_DIR": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"},
        timeout=30,
        check=True,
    )


def test_plugin_imports_warm_mcp_only_for_loadable_external_plugins(monkeypatch, tmp_path):
    from plugins.extension_host.managers import plugin_manager as pm

    ready, start = MagicMock(), MagicMock()
    monkeypatch.setattr("plugins.tool_runtime.runtime.mcp_sdk_bootstrap.mark_deps_ready", ready)
    monkeypatch.setattr("plugins.tool_runtime.runtime.mcp_sdk_bootstrap.mcp_sdk_available", lambda: True)
    monkeypatch.setattr("plugins.tool_runtime.runtime.mcp_sdk_bootstrap.start_warmup", start)
    manager = pm.PluginManager()
    manager._plugins = {
        "builtin": pm.PluginInfo("builtin", {}, tmp_path, plugin_type="system"),
        "blocked": pm.PluginInfo("blocked", {}, tmp_path, platform_compatible=False),
    }
    manager._prepare_mcp_imports()
    ready.assert_called_once_with()
    start.assert_not_called()

    manager._plugins["external"] = pm.PluginInfo("external", {}, tmp_path)
    manager._prepare_mcp_imports("builtin")
    start.assert_not_called()
    manager._prepare_mcp_imports("external")
    start.assert_called_once_with()
    start.reset_mock()
    manager._prepare_mcp_imports()
    start.assert_called_once_with()


def test_tray_and_capability_registration_skip_unused_backends(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from importlib import import_module
from unittest.mock import Mock, patch

from plugins.qt_frontend.tray_manager import TrayManager
from plugins.qt_frontend.widgets.cards.settings.model_selector_card import _format_cost_number

with patch("plugins.qt_frontend.tray_manager.platform.system", return_value="Darwin"):
    TrayManager._kbd_register_hotkey(Mock(_hotkey_mode=None, _darwin_hotkey_warned=False), "alt+z")
assert "keyboard" not in sys.modules
assert _format_cost_number(3.0) == "3"
registry = Mock()
import_module("plugins.capability-manager.ui").register_ui(registry)
registry.register_floating_card.assert_called_once()
for name in ("web_pages", "provider_edit_web_card", "plugin_settings_page", "context_pipeline_page", "secret_mode_card"):
    assert "plugins.qt_frontend.widgets.cards.settings." + name not in sys.modules, name
from plugins.qt_frontend.widgets.cards.settings.web_pages import build_document_parts, model_selector

prefix = "plugins.qt_frontend.widgets.cards.settings.web_pages."
assert prefix + "base" not in sys.modules
build_document_parts({"sections": [{"rows": [{"type": "providers"}]}]})
for name in ("base", "providers", "models"):
    assert prefix + name in sys.modules, name
for name in ("personal", "hooks", "mcp", "plugins"):
    assert prefix + name not in sys.modules, name

""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "DRIFOX_DATA_DIR": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"},
        timeout=30,
        check=True,
    )
