"""插件制作技能的可复制示例和宿主契约。"""

import json
import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.eol_guard import write_text_keep_eol

SKILLS = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills"
PLUGIN = SKILLS / "plugin-creator"
UI = SKILLS / "ui-plugin-creator"
SCRIPTS = PLUGIN / "scripts"


def _run(script, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *map(str, args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=30,
    )


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("ui/a.py", "from qfluentwidgets import PushButton"),
        ("ui/a.py", "def old():\n    import qfluentwidgets.components as controls"),
        ("ui/a.py", 'importlib.import_module("qfluentwidgets")'),
        ("requirements.txt", "PyQt-Fluent-Widgets>=1"),
        ("ui/compat.py", 'mod = __import__("qfluentwidgetspro")'),
        ("deps/common/bridge.py", "import qfluentwidgets as fw"),
        ("pyproject.toml", 'dependencies = ["PySide6_Fluent_Widgets"]'),
        (".drifox-plugin/plugin.json", '{"dependencies":{"pip":["PyQt6-Fluent-Widgets"]}}'),
        ("deps/darwin/qfluentwidgets/__init__.py", ""),
        ("ui/_vendor/PyQt_Fluent_Widgets-1.0-py3-none-any.whl", ""),
        ("install.ps1", "pip install PySide2-Fluent-Widgets"),
    ],
)
def test_reject_legacy_ui_dependency(tmp_path, path, source):
    file = tmp_path / path
    file.parent.mkdir(parents=True, exist_ok=True)
    write_text_keep_eol(file, source)
    result = _run("check_plugin_imports.py", tmp_path)
    assert result.returncode == 1 and "UI" in result.stdout, result.stderr


def test_reject_legacy_template(tmp_path):
    copy = tmp_path / "ui-plugin-creator"
    shutil.copytree(UI, copy)
    write_text_keep_eol(copy / "references/bad.md", "```python\nfrom qfluentwidgets import Action\n```\n")
    result = _run("check_skill_package.py", copy)
    assert result.returncode == 1 and "bad.md" in result.stdout, result.stderr


@pytest.mark.parametrize(
    "args",
    [
        ("check_skill_package.py", PLUGIN),
        ("check_skill_package.py", UI),
        ("check_manifest_fields.py",),
        ("sync_offline_testkit.py", "--check"),
        ("check_plugin_imports.py", UI / "assets/webui"),
    ],
)
def test_skill_checks(args):
    result = _run(*args)
    assert result.returncode == 0, result.stdout + result.stderr


def test_offline_capabilities_can_bind_and_dispose_without_host(tmp_path):
    """隔离 Python 搜索路径，仓库里缺失的打包文件不能由宿主代为补齐。"""
    kit = PLUGIN / "assets/offline_testkit"
    path = tmp_path / ".drifox-plugin/plugin.json"
    path.parent.mkdir()
    write_text_keep_eol(path, '{"name":"probe","api_version":2,"capabilities":["tool.inject"]}')
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from plugin_testkit import make_context
from PyQt5.QtWidgets import QApplication

app = QApplication([])
for surface in ("ui", "tool"):
    actions = []
    def setup(values):
        values["tool.inject"]()["probe"]()
        return lambda: actions.append("close")

    ctx = make_context(".", surface=surface, values={"tool.inject": lambda: {"probe": lambda: actions.append("ok")}})
    stop = ctx["capabilities"].inject(["tool.inject"], setup)
    stop()
    stop()
    assert actions == ["ok", "close"]
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(kit)], cwd=tmp_path, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr


def test_reference_contracts():
    from app.plugins import sdk
    from app.plugins.capabilities.catalog import CATALOG
    from app.plugins.kernel import KNOWN_COMPONENTS

    routes = (PLUGIN / "SKILL.md").read_text(encoding="utf-8")
    assert set(re.findall(r"`(\w+): true`", routes)) == KNOWN_COMPONENTS
    manifest = (PLUGIN / "references/manifest.md").read_text(encoding="utf-8")
    catalog = manifest.split("### 能力目录全集")[1].split("### 取能力")[0]
    documented = set()
    for row in catalog.splitlines():
        if row.startswith("| `"):
            documented.update(re.findall(r"`([\w.]+)`", row.split("|")[1]))
    assert documented == set(CATALOG)
    stable = (PLUGIN / "references/sdk-api.md").read_text(encoding="utf-8")
    assert set(re.findall(r"^\| `(\w+)` \|", stable, re.M)) == {
        name for name in sdk.__all__ if sdk.sdk_stability(name) == "stable"
    }


EXAMPLES = sorted((PLUGIN / "examples").iterdir()) + sorted((UI / "examples").iterdir())


@pytest.mark.parametrize("example", [d for d in EXAMPLES if d.is_dir()], ids=lambda path: path.name)
def test_example_in_host(tmp_path, example, qapp, monkeypatch):
    from app.plugins.capabilities import catalog
    from app.plugins.managers.plugin_manager import PluginManager
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    manifest = json.loads((example / ".drifox-plugin/plugin.json").read_text(encoding="utf-8"))
    name = manifest["name"]
    root = tmp_path / name
    shutil.copytree(example, root, ignore=shutil.ignore_patterns("__pycache__"))
    result = _run("check_plugin_imports.py", root)
    assert result.returncode == 0, result.stdout + result.stderr
    info = PluginManager.get_instance()._scan_one_plugin_dir(root, "user", activate=False)
    assert info and not info.load_blocked and not info.manifest_warnings
    assert info.manifest["components"] == manifest["components"]
    assert manifest["api_version"] == 2 and not catalog.unknown_declared(manifest["capabilities"])
    if info.has_component("tools"):
        from app.plugins.contracts.tool_result_view import prepare_result_view
        from app.plugins.loaders.plugin_tool_loader import _run_register
        from app.tools.registry import ToolRegistry

        registry = ToolRegistry()
        monkeypatch.setattr(ToolRegistry, "get_instance", lambda: registry)
        registered = _run_register(registry, name, root / "tools/example_tool.py", tmp_path, {})
        assert registered == {"example_text_stats"}
        tool = registry.get("example_text_stats")
        result = tool.impl(text="甲\n乙")
        assert result.success and result.content == "字符数 3，行数 2"
        block = {"type": "tool_result", "name": tool.name, "success": True, "result": result.content}
        prepare_result_view(block, None)
        assert block["_result_view"].items[0].text == result.content
    elif info.has_component("gateways"):
        from app.plugins.registries.gateway_platform_registry import GatewayPlatformRegistry

        gateway = GatewayPlatformRegistry()
        runpy.run_path(str(root / "gateways/example_gateway.py"))["register"](gateway)
        assert not gateway.get("example").is_enabled()
    else:
        ui = UIPluginRegistry()
        try:
            assert ui.load_plugin(name, root)
            if example.name == "welcome-tab":
                assert "example" in ui.get_welcome_tabs()
            elif example.name == "titlebar-list":
                widget = ui.get_titlebar_lists()[0].widget_factory(None, {})
                widget.deleteLater()
            elif example.name == "plugin-window":
                widget = ui.get_window_info(f"{name}:tool").widget_class()
                widget.refresh_theme()
                widget.deleteLater()
            else:
                widget = ui.get_floating_cards()[name].widget_class()
                widget.deleteLater()
        finally:
            ui.unload_plugin(name)


def test_native_card_templates(qapp, qtbot):
    from PyQt5.QtCore import QEvent, QTimer
    from PyQt5.QtWidgets import QWidget

    from app.plugins.sdk import FormDialog, LineEdit

    card = runpy.run_path(str(UI / "assets/card_template.py"))["CardTemplate"]()
    assert isinstance(card, QWidget)
    card.deleteLater()
    guide = (UI / "references/native-controls.md").read_text(encoding="utf-8")
    scope = {}
    exec(compile(guide.split("```python\n", 1)[1].split("```")[0], "native-controls.md", "exec"), scope)
    host = QWidget()
    host.resize(640, 480)
    alias = scope["AliasCard"](host)
    host.show()
    qapp.processEvents()
    collapsed = alias.height()
    alias.setExpand(True)
    qtbot.waitUntil(lambda: alias.height() > collapsed, timeout=1500)
    assert alias.isExpand and not alias.view.isHidden()
    initial_values = []

    def edit(text, action):
        def respond():
            dialog = host.findChildren(FormDialog)[-1]
            field = dialog.findChild(LineEdit)
            initial_values.append(field.text())
            field.setText(text)
            if action == "return":
                field.returnPressed.emit()
            else:
                getattr(dialog, action).click()

        QTimer.singleShot(10, respond)
        alias.edit_alias()

    edit("未设置", "yesButton")
    edit("忽略", "cancelButton")
    assert alias.label.text() == "未设置"
    edit("  新名称  ", "return")
    assert initial_values == ["", "未设置", "未设置"]
    assert alias.label.text() == "新名称"
    alias.setExpand(False)
    # 收起动画结束后再释放 Python 引用，避免下一用例处理遗留的 Qt 动画回调。
    qtbot.waitUntil(lambda: alias.view.isHidden() and alias.height() == collapsed, timeout=1500)
    assert not alias.isExpand
    host.close()
    host.deleteLater()
    qapp.sendPostedEvents(host, QEvent.DeferredDelete)


def test_startup_sample_renders_offscreen(qapp):
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage, QPainter

    guide = (PLUGIN / "references/components/startup-animation.md").read_text(encoding="utf-8")
    scope = {}
    exec(compile(guide.split("```python\n", 1)[1].split("```")[0], "startup-animation.md", "exec"), scope)
    duration = scope["DURATION_MS"]
    assert 1 <= duration <= 6000 and all(1 <= dim <= 1024 for dim in scope["SIZE"])
    frames = []
    for ms in (0, duration // 2, duration):
        frame = QImage(*scope["SIZE"], QImage.Format_ARGB32_Premultiplied)
        frame.fill(Qt.transparent)
        painter = QPainter(frame)
        try:
            scope["paint"](painter, ms)
        finally:
            painter.end()
        frames.append(frame)
    assert frames[0] == frames[-1]
    assert frames[0] != frames[1]
