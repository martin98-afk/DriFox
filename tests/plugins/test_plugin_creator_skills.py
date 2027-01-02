"""插件制作技能的可复制示例和宿主契约。"""

import ast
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
        ("check_skill_package.py", SKILLS / "ui-plugin-studio"),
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
    from drifox_zero import sdk
    from drifox_zero.capabilities.catalog import CATALOG
    from drifox_zero.kernel import KNOWN_COMPONENTS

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


def test_active_authoring_examples_use_published_interfaces():
    from drifox_zero import sdk

    public = {*sdk.__all__, "use", "sdk_stability"}
    for skill in (PLUGIN, UI):
        for path in (skill / "references").rglob("*.md"):
            document = path.read_text(encoding="utf-8")
            for block in re.findall(r"^```python[ \t]*\n(.*?)^```", document, re.M | re.S):
                # 有些代码块只展示方法体。单独检查导入语句，避免为运行示例而执行任意代码。
                assert not re.search(r"^\s*(?:from|import)\s+(?:app|plugins)\.", block, re.M), path
                for match in re.finditer(r"^\s*from drifox_zero\.sdk import (\([^)]*\)|[^\n]+)", block, re.M):
                    node = ast.parse(match[0].strip()).body[0]
                    missing = {item.name for item in node.names} - public
                    assert not missing, (path, missing)


EXAMPLES = sorted((PLUGIN / "examples").iterdir()) + sorted((UI / "examples").iterdir())


@pytest.mark.parametrize("example", [d for d in EXAMPLES if d.is_dir()], ids=lambda path: path.name)
def test_example_in_host(tmp_path, example, qapp, monkeypatch):
    from drifox_zero.capabilities import catalog

    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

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
        from plugins.qt_frontend.contracts.tool_result_view import prepare_result_view
        from plugins.tool_backend.loaders.plugin_tool_loader import _run_register
        from plugins.tool_backend.toolkit.registry import ToolRegistry

        registry = ToolRegistry()
        monkeypatch.setattr(ToolRegistry, "get_instance", lambda: registry)
        registered = _run_register(registry, name, root / "tools/example_tool.py", tmp_path, {})
        assert registered == {"example_text_stats"}
        tool = registry.get("example_text_stats")
        assert tool and tool.impl
        result = tool.impl(text="甲\n乙")
        assert result.success and result.content == "字符数 3，行数 2"
        block = {"type": "tool_result", "name": tool.name, "success": True, "result": result.content}
        prepare_result_view(block, None)
        assert block["_result_view"].items[0].text == result.content
    elif example.name == "config-schema-plugin":
        import im_services
        from drifox_zero.capabilities.bootstrap import ensure_registered
        from drifox_zero.capabilities.registry import CapabilityRegistry
        from drifox_zero.loaders.service_loader import _load, _Packages, _unload
        from im_services.core.platforms import platforms
        from im_services.gateway import GatewayService

        reg = CapabilityRegistry()
        monkeypatch.setattr(CapabilityRegistry, "get_instance", lambda: reg)
        ensure_registered("ui")
        im = PLUGIN.parents[2] / "system-im"
        im_manifest = json.loads((im / ".drifox-plugin/plugin.json").read_text())
        declarations = {name: manifest, "system-im": im_manifest}
        monkeypatch.setattr(reg, "resolve_declared", lambda plugin: frozenset(declarations[plugin]["capabilities"]))
        monkeypatch.setattr(GatewayService, "_instance", None)
        reg.register("plugin.config.read", lambda _: lambda k, default: False, surface="ui", owner="core:ui")
        ui = UIPluginRegistry()

        # 固定被检查的平台表，仍经生产服务加载器建立独立的服务作用域。
        im_info = PluginManager.get_instance()._scan_one_plugin_dir(im, "system", activate=False)
        monkeypatch.setattr(_Packages, "stage", staticmethod(lambda plugin, scope: im_services))

        def start_im():
            assert _load(reg, im_info)

        try:
            assert ui.load_plugin(name, root)
            assert platforms.get("example") is None
            start_im()
            assert ui.load_plugin("system-im", im)
            definition = platforms.get("example")
            assert definition and definition.source == f"plugin:{name}" and not definition.is_enabled()
            assert definition.adapter_factory().platform_id == "example"
            ui.unload_plugin("system-im")
            assert platforms.get("example") is definition
            _unload(reg, "system-im")
            assert platforms.get("example") is None
            start_im()
            assert platforms.get("example") is not None
            ui.unload_plugin(name)
            assert platforms.get("example") is None
        finally:
            ui.unload_plugin(name)
            ui.unload_plugin("system-im")
            _unload(reg, "system-im")
            reg.clear()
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
                window = ui.get_window_info(f"{name}:tool")
                assert window is not None
                widget = window.widget_class()
                widget.refresh_theme()
                widget.deleteLater()
            else:
                widget = ui.get_floating_cards()[name].widget_class()
                widget.deleteLater()
        finally:
            ui.unload_plugin(name)


def test_native_card_templates(qapp, qtbot):
    from drifox_zero.sdk import FormDialog, LineEdit
    from PyQt5.QtCore import QEvent, QTimer
    from PyQt5.QtWidgets import QWidget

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
    qapp.sendPostedEvents(host, QEvent.Type.DeferredDelete)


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
        width, height = scope["SIZE"]
        frame = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        frame.fill(Qt.GlobalColor.transparent)
        painter = QPainter(frame)
        try:
            scope["paint"](painter, ms)
        finally:
            painter.end()
        frames.append(frame)
    assert frames[0] == frames[-1]
    assert frames[0] != frames[1]


@pytest.mark.parametrize("position", ["left", "right", "bottom", "full", "completion", "window"])
@pytest.mark.parametrize("mode", ["native", "web"])
def test_scaffold_registers_at_requested_location(qapp, tmp_path, position, mode):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    name = f"note-{mode}-{position}"
    root = tmp_path / name
    title = """随手记 "试试" <b> '"""
    result = _run(UI / "scripts/scaffold_ui.py", root, "--title", title, "--ui", mode, "--position", position)
    assert result.returncode == 0, result.stderr
    check = _run(UI / "scripts/preview_ui.py", root, "--check-only")
    assert check.returncode == 0 and "静态检查" in check.stdout, check.stderr
    info = PluginManager.get_instance()._scan_one_plugin_dir(root, "user", activate=False)
    assert info and not info.load_blocked and not info.manifest_warnings
    assert info.manifest["capabilities"] == ["ui.slots"]
    assert info.manifest["frontends"] == ["pyqt5"]
    registry = UIPluginRegistry()
    try:
        assert registry.load_plugin(name, root)
        if position == "window":
            entry = registry.get_window_info(name)
        else:
            entry = registry.get_floating_cards()[name]
            assert entry.container == position
        assert entry is not None
        assert entry.plugin_name == name and entry.title == title
    finally:
        registry.unload_plugin(name)


def test_scaffold_protects_existing_code_and_checker_never_executes(tmp_path):
    script = UI / "scripts/scaffold_ui.py"
    args = ["--title", "我的插件", "--position", "left"]
    for name in ("system-test", "Bad Name", "command"):
        assert _run(script, tmp_path / name, *args).returncode != 0
        assert not (tmp_path / name).exists()
    root = tmp_path / "example-custom"
    assert _run(script, root, *args).returncode == 0
    source = root / "ui/__init__.py"
    code = "TITLE = 'test'\nraise RuntimeError('不能执行')\n\ndef register_ui(registry):\n    pass\n"
    write_text_keep_eol(source, code)
    assert _run(script, root, *args).returncode != 0
    assert source.read_text(encoding="utf-8") == code
    preview = UI / "scripts/preview_ui.py"
    assert _run(preview, root, "--check-only").returncode == 0
    assert _run(preview, root, "--out", root / "ui").returncode != 0
    write_text_keep_eol(source, "from . import bad_import\n")
    result = _run(preview, root, "--check-only")
    assert result.returncode != 0 and "bad_import" in result.stderr


@pytest.mark.parametrize(
    ("ready_at", "content_at", "error"),
    [(10.5, 17.0, ""), (None, None, "握手超时"), (10.5, None, "#root 为空")],
)
def test_web_preview_waits_for_cold_start_then_checks_content(monkeypatch, ready_at, content_at, error):
    from types import SimpleNamespace

    wait = runpy.run_path(str(UI / "scripts/preview_ui.py"))["wait_for_page"]
    elapsed = 0.0

    def query(script, callback):
        callback(content_at is not None and elapsed >= content_at)

    page = SimpleNamespace(runJavaScript=query)
    widget = SimpleNamespace(view=SimpleNamespace(page=lambda: page), _ready=False)

    def advance(ms):
        nonlocal elapsed
        elapsed += ms / 1000
        widget._ready = ready_at is not None and elapsed >= ready_at

    monkeypatch.setitem(wait.__globals__, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setitem(wait.__globals__, "wait_ms", advance)
    if error:
        with pytest.raises(RuntimeError, match=error):
            wait(widget)
    else:
        wait(widget)
        assert elapsed >= content_at
    assert elapsed < 25


@pytest.mark.parametrize(("mode", "position"), [("native", "completion"), ("web", "window")])
def test_preview_cli_real_render_and_revision_history(tmp_path, mode, position):
    from PyQt5.QtGui import QImage

    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if mode == "web" and servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    root = tmp_path / "example-ui"
    out = tmp_path / "images"
    result = _run(UI / "scripts/scaffold_ui.py", root, "--title", "灵感", "--ui", mode, "--position", position)
    assert result.returncode == 0, result.stderr
    for _ in range(2):
        result = _run(UI / "scripts/preview_ui.py", root, "--out", out)
        assert result.returncode == 0, result.stderr
    versions = sorted(out.glob("rev-*"))
    assert len(versions) == 2
    for folder in versions:
        assert json.loads((folder / "preview.json").read_bytes()) == {
            "plugin": root.name,
            "position": position,
            "key": root.name,
            "title": "灵感",
        }
        for size, w in (("wide", 760), ("narrow", 300)):
            image = QImage(str(folder / f"{size}.png"))
            assert image.width() == w
            assert image.height() == (220 if position == "completion" else 480)
            assert len({image.pixel(x, y) for x in range(0, 100, 2) for y in range(0, 80, 2)}) > 5


def test_offline_service_publish_consume_and_mock(tmp_path):
    kit = PLUGIN / "assets/offline_testkit"
    for plugin in ("data-store", "reader"):
        path = tmp_path / plugin / ".drifox-plugin/plugin.json"
        path.parent.mkdir(parents=True)
        write_text_keep_eol(
            path,
            json.dumps({"name": plugin, "api_version": 2, "capabilities": ["service.data-store:read"]}),
        )
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from plugin_testkit import CapabilityRegistry, make_context

cid = "service.data-store:read"
standalone = make_context("reader", surface="tool", values={cid: lambda: "mock"})
assert standalone["capabilities"][cid]() == "mock"
registry = CapabilityRegistry()
def pool(plugin):
    return make_context(plugin, surface="tool", values={}, registry=registry)["capabilities"]
events = []
handle = pool("reader").inject(cid, lambda ready: events.append(ready[cid]()))
assert handle.snapshot()["status"] == "waiting"
pool("data-store").provide(cid, lambda: "published")
assert events == ["published"]
registry.release_plugin("data-store")
assert handle.snapshot()["status"] == "waiting"
registry.clear()
assert handle.snapshot()["status"] == "disposed"
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(kit)], cwd=tmp_path, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr


def test_canonical_scaffold_and_static_preview(qapp, tmp_path):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    root = tmp_path / "canonical-card"
    out = _run(UI / "scripts/scaffold_ui.py", root, "--title", "规范目录",
               "--position", "right", "--canonical")
    assert out.returncode == 0, out.stderr
    assert (root / "ui/pyqt5/__init__.py").is_file()
    assert not (root / "ui/__init__.py").exists()
    check = _run(UI / "scripts/preview_ui.py", root, "--check-only")
    assert check.returncode == 0, check.stderr
    registry = UIPluginRegistry()
    try:
        assert registry.load_plugin(root.name, root)
        assert registry.get_floating_cards()[root.name].title == "规范目录"
    finally:
        registry.unload_plugin(root.name)
