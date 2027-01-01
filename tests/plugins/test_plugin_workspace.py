"""安装包的制作资源在无源码、无开发环境的目录仍能生成并检查草稿。"""

import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from drifox_zero.kernel import KNOWN_COMPONENTS

from plugins.extension_host.managers.plugin_manager import PluginManager
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def deployed(tmp_path, monkeypatch):
    package = tmp_path / "发布包/plugins/system-skills"
    source = Path(__file__).resolve().parents[2] / "plugins/system-skills"
    shutil.copytree(source, package, ignore=shutil.ignore_patterns("__pycache__", "offline_testkit", "*.pyc"))
    empty = tmp_path / "空白工作区"
    empty.mkdir()
    monkeypatch.chdir(empty)
    return package


def test_surface_authoring_without_source(deployed, tmp_path):
    script = deployed / "skills/plugin-creator/scripts/workspace.py"
    source = """
import importlib.util,runpy,sys,json
from pathlib import Path
assert importlib.util.find_spec("drifox_zero") is None
run = runpy.run_path(sys.argv[1])["workspace"]
base = Path(sys.argv[2])
assert "ui.surfaces" in run(base,"guide",ui="surface")
run(base,"create","glow",ui="surface")
run(base,"check","glow",ui="surface")
draft=base/"plugin-drafts/glow"
assert json.loads((draft/".drifox-plugin/plugin.json").read_bytes())["capabilities"]==["ui.surfaces"]
entry=(draft/"ui/__init__.py").read_text()
assert "ui.surfaces" in entry and "findChild" not in entry and "import plugins" not in entry
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", source, str(script), str(tmp_path.resolve())], check=True)


def test_standalone_bundle_covers_host_components(deployed, tmp_path):
    script = deployed / "skills/plugin-creator/scripts/workspace.py"
    paths = runpy.run_path(str(script))["_PATHS"]
    assert set(paths) == KNOWN_COMPONENTS
    base = (tmp_path / "用户数据").resolve()
    # -I -S 隔离当前目录、环境变量及 site-packages，强制制作脚本只靠标准库和发布资源运行。
    code = """
import importlib.util,runpy,sys
from pathlib import Path
assert importlib.util.find_spec("drifox_zero") is None
module=runpy.run_path(sys.argv[1])
run=module["workspace"]
base=Path(sys.argv[2])
keys=sorted(module["_PATHS"])
if sys.argv[3]=="create":
    for key in keys:
        guide=run(base,"guide",components=[key])
        assert len(guide)>150
        for token in ("drifox-zero/drifox_zero/","plugins/system-","git clone","python tools/","drifox-plugins2"):
            assert token not in guide,(key,token)
    print(run(base,"create","all-kinds",keys,"混合组件",ui="web"))
else:
    print(run(base,"check","all-kinds"))
"""

    def isolated(action):
        return subprocess.run(
            [sys.executable, "-I", "-S", "-X", "utf8", "-c", code, str(script), str(base), action],
            timeout=30,
            check=True,
            capture_output=True,
            encoding="utf-8",
        ).stdout

    assert "ui/__init__.py" in isolated("create")
    root = base / "plugin-drafts/all-kinds"
    assert (root / "ui/view.js").is_file()
    with pytest.raises(ValueError, match="缺少"):
        runpy.run_path(str(script))["workspace"](base, "check", "all-kinds")
    # 验证静态入口和宿主发现，故意让 Python 模块在被导入时失败。
    for key, pattern in paths.items():
        path = root / pattern.replace("*", "all-kinds")
        if key == "ui":
            continue
        if key == "startup_animation":
            text = "def paint(painter, elapsed_ms): pass"
        elif key == "services":
            text = 'raise RuntimeError("检查不能导入草稿")\ndef apply(ctx): pass'
        elif path.suffix == ".py":
            text = 'raise RuntimeError("检查不能导入草稿")\ndef register(registry): pass'
        elif key == "mcp":
            text = json.dumps({"mcpServers": {"sample": {"command": "test", "enabled": False}}})
        elif key == "lsp":
            text = json.dumps({"sample": {"command": "test"}})
        elif key == "hooks":
            text = json.dumps({"SessionStart": "sample.py"})
        elif path.suffix == ".md":
            text = "---\nname: sample\ndescription: sample\n---\nsample"
        else:
            text = "name: sample\n"
        write(path, text)
    assert "尚未运行或安装" in isolated("check")
    info = PluginManager.get_instance()._scan_one_plugin_dir(root, "user", activate=False)
    assert info and not info.load_blocked and not info.manifest_warnings
    assert set(info.components) == KNOWN_COMPONENTS
    assert not (base / "plugins").exists() and not list(Path.cwd().iterdir())


def test_registration_guides_respect_entry_ownership(deployed, tmp_path, plugin_reload_host):
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.interaction_service import entries
    from plugins.runtime_bridge.registries.subagent_executor_registry import SubAgentExecutorRegistry

    run = runpy.run_path(str(deployed / "skills/plugin-creator/scripts/workspace.py"))["workspace"]
    keys = ["subagent_executors", "interaction_entries"]
    run(tmp_path, "create", "local-entries", keys)
    draft = tmp_path / "plugin-drafts/local-entries"
    for key in keys:
        guide = run(tmp_path, "guide", components=[key])
        write(draft / key / "example.py", guide.split("```python", 1)[1].split("```", 1)[0])
    path = draft / ".drifox-plugin/plugin.json"
    manifest = json.loads(path.read_bytes())
    manifest["capabilities"] = ["runtime.executor.register", "interaction.entry.register"]
    write(path, json.dumps(manifest))
    assert "尚未运行或安装" in run(tmp_path, "check", draft.name)

    before = entries.available()
    manager, _ = plugin_reload_host
    info = manager._scan_one_plugin_dir(draft, "user", activate=False)
    assert info and not info.load_blocked and set(info.components) == set(keys)
    manager._plugins[info.name] = info
    registry = SubAgentExecutorRegistry()
    loader = RuntimeComponentLoader("subagent_executors", registry)
    try:
        assert loader.scan_roots([draft.parent]) == {draft.name}
        assert registry.kinds() == ["local-echo"]
        # 普通插件可以提供执行器，启动入口仍由受信服务装配。
        assert entries.available() == before and draft.name not in before.values()
    finally:
        loader.unload_plugin(draft.name)
    assert not registry.kinds()


def test_workspace_real_tool_without_shell(deployed, tmp_path, monkeypatch):
    from drifox_zero import sdk

    from plugins.tool_backend.loaders.plugin_tool_loader import _run_register
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: registry)
    monkeypatch.setattr(sdk, "get_app_data_dir", lambda: tmp_path)
    assert _run_register(registry, "system-skills", deployed / "tools/plugin_workspace.py", tmp_path, {}) == {
        "plugin_workspace"
    }
    tool = registry.get("plugin_workspace")
    assert tool and tool.impl
    call = tool.impl
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("制作不启动外部进程"))
    assert "model_adapters" in call(action="guide").content
    desktop = {"components": ["ui"], "ui": "desktop"}
    guide = call(action="guide", **desktop).content
    assert "service.desktop-studio:layout" in guide and "#bottomContainer" in guide and "cover" in guide
    assert call(action="guide", ui="desktop").content == guide
    assert call(action="create", name="custom-desktop", ui="desktop").success
    assert call(action="create", name="explicit-desktop", **desktop).success
    draft = tmp_path / "plugin-drafts/custom-desktop"
    assert not list((draft / "ui").iterdir())
    assert json.loads((draft / ".drifox-plugin/plugin.json").read_bytes())["capabilities"] == []
    assert not call(action="check", name="custom-desktop").success
    assert not call(action="create", name="wrong-component", components=["tools"], ui="desktop").success
    frontend = call(action="guide", ui="frontend").content
    assert "session.command" in frontend and "session.state" in frontend and "session.events" in frontend
    assert "service.desktop-studio:layout" in frontend and "#bottomContainer" not in frontend
    assert call(action="guide", ui="frontend", components=["ui"]).content == frontend
    assert call(action="create", ui="frontend", name="custom-chat").success
    draft = tmp_path / "plugin-drafts/custom-chat"
    assert not list((draft / "ui").iterdir())
    manifest = json.loads((draft / ".drifox-plugin/plugin.json").read_bytes())
    assert manifest["components"] == {"ui": True} and manifest["capabilities"] == []
    check_chat = {"action": "check", "name": "custom-chat", "ui": "frontend"}
    write(draft / "ui/__init__.py", "def register_ui(registry): pass\n")
    missing = call(**check_chat)
    assert not missing.success and "session.command" in missing.error
    assert call(action="check", name="custom-chat").success
    manifest["capabilities"] = ["ui.slots", "service.desktop-studio:layout", "session.command", "session.state", "session.events"]
    write(draft / ".drifox-plugin/plugin.json", json.dumps(manifest))
    assert call(**check_chat).success
    assert not call(action="create", ui="frontend", name="no-chat", components=["tools"]).success
    guide = call(action="guide", components=["tools"]).content
    assert "register" in guide
    assert call(action="create", name="first-tool", components=["tools"]).success
    module = tmp_path / "plugin-drafts/first-tool/tools/my_tool.py"
    # 用工具实际返回的示例创建插件，再交给真实注册器运行，避免只检查目录形状。
    example = guide.split("```python", 1)[1].split("```", 1)[0]
    write(module, example)
    assert call(action="check", name="first-tool").success
    assert _run_register(registry, "first-tool", module, tmp_path, {}) == {"my_tool"}
    created = registry.get("my_tool")
    assert created and created.impl and created.impl(tool_ctx={}).content == "工具已运行"
    assert not call(action="create", name="../bad", components=["tools"]).success
    web = {"components": ["ui"], "ui": "web-list"}
    assert "emit_rows" in call(action="guide", **web).content
    assert call(action="create", name="task-list", **web).success
    assert call(action="check", name="task-list").success
    assert call(action="create", name="quick-note", components=["ui"]).success
    assert not call(action="create", name="quick-note", components=["tools"]).success
    assert "quick-note" in call(action="list").content
    assert call(action="check", name="quick-note").success
    path = tmp_path / "plugin-drafts/quick-note/ui/page.py"
    write(path, "def broken(:\n")
    result = call(action="check", name="quick-note")
    assert not result.success and "page.py" in (result.error or "")
    write(path, "from qfluentwidgets import Button\n")
    assert not call(action="check", name="quick-note").success
    path.unlink()
    path.symlink_to(deployed / "tools/plugin_workspace.py")
    assert not call(action="check", name="quick-note").success
    assert not (tmp_path / "plugins").exists()


def test_installed_creation_skills_resolve_from_bundle(deployed, monkeypatch):
    from plugins.foundation.utils.utils import load_skill

    manager = PluginManager()
    info = manager._scan_one_plugin_dir(deployed, "system", activate=False)
    assert info and info.has_component("skills") and info.has_component("tools")
    manager._plugins = {"system-skills": info}
    manager._initialized = True
    monkeypatch.setattr(PluginManager, "_instance", manager)
    monkeypatch.setattr(manager, "_get_enabled_set", lambda: {"system-skills"})
    monkeypatch.setattr(manager, "_get_disabled_components", set)
    for name in ("plugin-creator", "ui-plugin-creator", "ui-plugin-studio"):
        ok, body, root = load_skill(name)
        assert ok and Path(root) == (deployed / "skills" / name).resolve()
        assert "plugin_workspace" in body if name != "ui-plugin-studio" else "request.json" in body
        for term in ("git clone", "python scripts/", "--host-root", "--stage", "python ../plugin-creator"):
            assert term not in body



def test_atomic_layout_manifest_check(deployed, tmp_path):
    run = runpy.run_path(str(deployed / "skills/plugin-creator/scripts/workspace.py"))["workspace"]
    root = tmp_path / "user"
    run(root, "create", "pure-layout", ui="desktop")
    draft = root / "plugin-drafts/pure-layout"
    manifest = draft / ".drifox-plugin/plugin.json"
    data = json.loads(manifest.read_bytes())
    write(draft / "ui/__init__.py", "def register_ui(registry): registry.mount_layout([])\n")
    data["ui_atomic_layout"] = True
    for grants, worker in (([], False), (["service.desktop-studio:layout", "session.state"], False),
                           (["service.desktop-studio:layout"], True)):
        invalid = dict(data, capabilities=grants)
        if worker:
            invalid["ui_worker"] = {"actions": ["run"]}
        write(manifest, json.dumps(invalid))
        with pytest.raises(ValueError, match="事务布局"):
            run(root, "check", "pure-layout", ui="desktop")
    data["capabilities"] = ["service.desktop-studio:layout"]
    write(manifest, json.dumps(data))
    assert "尚未运行或安装" in run(root, "check", "pure-layout", ui="desktop")
