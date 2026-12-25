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

from app.plugins.deps_loader import ensure_deps_on_path

assert ensure_deps_on_path(Path(os.environ["DRIFOX_DATA_DIR"])) == []
assert "openai" not in sys.modules
from app.tools.mcp_tools import discover_and_merge
import app.tools.mcp_tools as tools

assert callable(discover_and_merge)
assert not hasattr(tools, "__path__")
assert not hasattr(tools, "missing")
assert "mcp" not in sys.modules
from importlib.util import find_spec

if find_spec("mcp") is not None:
    from app.tools.mcp_tools import ClientSession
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
    from app.plugins.managers import plugin_manager as pm

    ready, start = MagicMock(), MagicMock()
    monkeypatch.setattr(pm, "_mark_mcp_deps_ready", ready)
    monkeypatch.setattr(pm, "mcp_sdk_available", lambda: True)
    monkeypatch.setattr(pm, "_start_mcp_warmup", start)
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
