"""开发命令使用独立分发入口和临时用户目录，不能借用 pytest 的桌面注册表。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from drifox_zero.testing import PluginTestRuntime
from tools.eol_guard import write_text_keep_eol as write

ROOT = Path(__file__).resolve().parents[2]


def run(tmp_path, *args, code=0):
    env = dict(
        os.environ,
        DRIFOX_DATA_DIR=str(tmp_path / "data"),
        QT_QPA_PLATFORM="offscreen",
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring",
    )
    result = subprocess.run([sys.executable, *args], env=env, cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert result.returncode == code, (result.stdout, result.stderr[-2500:])
    return result


def cli(tmp_path, *args, code=0):
    result = run(tmp_path, "cli.py", "plugin", *args, "--json", code=code)
    data = json.loads(result.stdout)
    assert data["ok"] is (code == 0)
    return data


def plugin(path, source, **fields):
    entry = path / "services/__init__.py"
    manifest = path / ".drifox-plugin/plugin.json"
    entry.parent.mkdir(parents=True)
    manifest.parent.mkdir()
    data = {"name": path.name, "api_version": 2, "components": {"services": True}, "capabilities": [], **fields}
    write(manifest, json.dumps(data))
    write(entry, source)
    return entry


def test_sdk_probe_before_configuration_and_real_headless_reload(tmp_path):
    plugin(
        tmp_path / "data/plugins/dev-probe",
        'def apply(ctx): ctx.provide("ping", lambda: "ok")\n',
        capabilities=["service.dev-probe:ping"],
    )
    result = run(
        tmp_path,
        "-c",
        """
import sys
from drifox_zero import configure, sdk
from drifox_zero.testing import PluginTestRuntime
assert "LiveObject" in dir(sdk)
assert not hasattr(sdk, "pool_for")
assert "drifox_zero.application" not in sys.modules
configure(".", mode="cli")
assert sdk.sdk_stability("pool_for") == "stable"
assert "pool_for" in sdk.__all__
from drifox_zero.capabilities import catalog
from drifox_zero.contracts.manifest_schema import validate_manifest
from drifox_zero.kernel import KNOWN_COMPONENTS
assert not catalog.unknown_declared(["window.list", "window.*"])
assert catalog.unknown_declared(["window.lits"]) == ["window.lits"]
assert not catalog.get("window.list")
assert "window.list" not in catalog.expand(["window.*", "*"])
assert "ui" not in KNOWN_COMPONENTS
assert not validate_manifest({"name": "dev", "reload_paths": {"core": ["ui", "services"]}})[1]
from plugins.cli.dependencies import extensions_manager, plugin_host
host = plugin_host()
try:
    host.start_runtime()
    changes = host._reload_single_plugin("dev-probe", "services")
    assert changes["services"] and changes.keys() == KNOWN_COMPONENTS
    state = extensions_manager().runtime_snapshot("dev-probe")
    assert state["state"] == "active" and not state["issues"], state
    changes = host.reload_plugin_subsystems(force_full=True)
    assert changes.keys() == KNOWN_COMPONENTS, changes
    assert "PyQt5" not in sys.modules
finally:
    host.stop()
""",
    )
    assert "未知能力 ID" not in result.stderr
    assert "忽略无效的共享源码" not in result.stderr


def test_development_cycle_and_protected_destinations(tmp_path):
    path = tmp_path / "src/hello-demo"
    link = tmp_path / "data/plugins/hello-demo"
    cid = cli(tmp_path, "init", path)["service"]
    cli(tmp_path, "init", path, code=1)
    assert cli(tmp_path, "check", path, "--strict")["files"] == 1
    assert cli(tmp_path, "test", path)["services"] == [cid]
    if os.name == "nt":
        pytest.skip("无开发者模式的 Windows 用户可能无法创建符号链接")
    cli(tmp_path, "link", path)
    assert link.is_symlink() and link.samefile(path)
    assert cli(tmp_path, "inspect", cid)["source"] == "user"
    assert cli(tmp_path, "capabilities", "--include-user", "--owner", path.name)["count"] == 1
    assert cli(tmp_path, "capabilities", "--owner", path.name)["count"] == 0
    cli(tmp_path, "link", path)
    cli(tmp_path, "unlink", tmp_path / "other/hello-demo", code=1)
    assert link.is_symlink()
    cli(tmp_path, "unlink", path)
    assert not link.exists() and path.is_dir()
    cli(tmp_path, "inspect", cid, code=1)
    link.mkdir()
    cli(tmp_path, "link", path, code=1)
    cli(tmp_path, "unlink", path, code=1)
    assert link.is_dir()
    cli(tmp_path, "init", tmp_path / "src/cli")
    cli(tmp_path, "link", tmp_path / "src/cli", code=1)
    assert not (link.parent / "cli").exists()


def test_check_never_imports_and_reports_typo_syntax_and_future_api(tmp_path):
    path = tmp_path / "bad"
    marker = tmp_path / "unexpected"
    entry = plugin(
        path,
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\ndef apply(ctx): pass\n",
        capabilities=["session.commad"],
        api_version=999,
    )
    report = cli(tmp_path, "check", path, code=1)
    assert not marker.exists()
    assert any("session.command" in message for message in report["errors"])
    assert any("api_version" in message for message in report["errors"])
    write(entry, "def broken(\n")
    report = cli(tmp_path, "check", path, code=1)
    assert any("services/__init__.py:1" in error for error in report["errors"])


def test_failed_smoke_test_hides_exception_payload_and_locates_failure(tmp_path):
    path = tmp_path / "faulty"
    entry = plugin(path, 'def register_services(pool):\n    raise ValueError("private-payload")\n')
    report = cli(tmp_path, "test", path, code=1)
    assert report["error"] == "ValueError"
    assert report["location"].replace("\\\\", "/") == "services/__init__.py:2"
    assert "private-payload" not in str(report)
    write(entry, 'def register_services(pool):\n    pool["session.command"]("open")\n')
    denied = cli(tmp_path, "test", path, code=1)
    assert (denied["reason"], denied["capability"]) == ("undeclared", "session.command")


def test_required_publication_and_statically_checked_tools(tmp_path):
    path = tmp_path / "faulty"
    cid = "service.faulty:ping"
    plugin(path, "def apply(ctx): pass", capabilities=[cid], service_contracts={cid: {"signature": "()"}})
    report = cli(tmp_path, "test", path, code=1)
    assert cid in report["errors"][0]
    (path / "tools").mkdir()
    write(path / "tools/entry.py", "from drifox_zero.sdk import MissingSymbol\n")
    report = cli(tmp_path, "check", path, code=1)
    assert "MissingSymbol" in report["errors"][0]


def test_contract_matches_provider_and_types_do_not_treat_declarations_as_registration(tmp_path):
    from plugins.session_backend.capabilities.session import session_state

    cid = "service.frontend-gateway:serve"
    plugin(tmp_path / "data/plugins/reader", "raise RuntimeError()", capabilities=[cid])
    plugin(tmp_path / "data/plugins/wild", "raise RuntimeError()", capabilities=["*"])
    info = cli(tmp_path, "inspect", cid)
    users = [item["name"] for item in info["declared_by"] if item["source"] == "user"]
    assert users == ["reader"] and info["kind"] == "service"
    assert info["contract"]["signature"].startswith("(*, port")
    declared = cli(tmp_path, "inspect", "session.command")
    protocol = session_state(None, None)(query="protocol")
    assert isinstance(protocol, dict) and isinstance(protocol["commands"], list)
    assert declared["contract"]["version"] == protocol["version"]
    assert declared["contract"]["actions"] == protocol["commands"]
    assert set(declared["contract"]["examples"]) == set(protocol["commands"])
    state = cli(tmp_path, "inspect", "session.state")["contract"]
    assert "excerpt" in state["queries"] and set(state["examples"]) == set(state["queries"])
    desktop = cli(tmp_path, "capabilities", "window.list", "--surface", "ui")
    assert desktop["items"][0]["modes"] == ["desktop", "ui-preview", "zero-desktop"]
    python = run(tmp_path, "cli.py", "plugin", "types").stdout
    compile(python, "generated.py", "exec")
    typescript = run(tmp_path, "cli.py", "plugin", "types", "--lang", "typescript").stdout
    for item in [*protocol["commands"], *state["queries"]]:
        assert json.dumps(item) in python and json.dumps(item) in typescript
    for value in (cid, "session.command", "SessionCommandAction", "SessionStateQuery", "pool_for"):
        assert value in python and value in typescript


def test_local_runtime_health_rollback_and_revoke_handles(tmp_path):
    source = 'def apply(ctx): ctx.provide("ping", lambda: 1)\ndef __drifox_health__(): return True\n'
    path = tmp_path / "only"
    entry = plugin(path, source, capabilities=["service.only:ping"])
    plugin(tmp_path / "sibling", "raise AssertionError()")
    with PluginTestRuntime(path) as runtime:
        old = runtime["only:ping"]
        assert old() == 1
        write(entry, source.replace("True", "False"))
        with pytest.raises(RuntimeError):
            runtime.reload()
        assert old() == 1
        write(entry, source.replace("lambda: 1", "lambda: 2"))
        runtime.reload()
        with pytest.raises(PermissionError):
            old()
        new = runtime["only:ping"]
        assert new() == 2
    with pytest.raises(PermissionError):
        new()
    assert not runtime.services


def test_real_gateway_waits_for_required_dependencies_and_accepts_explicit_doubles(tmp_path):
    path = ROOT / "plugins/frontend-gateway"
    required = ["session.command", "session.state", "session.events"]
    result = cli(tmp_path, "test", path, code=1)
    assert result["bindings"][0]["missing"] == required
    with PluginTestRuntime(path, values=dict.fromkeys(required, lambda: None)) as runtime:
        assert runtime.bindings[0]["status"] == "active"
        assert runtime.services == runtime.reload() == ["service.frontend-gateway:serve"]


def test_process_template_checks_real_child_and_rejects_bad_options(tmp_path):
    path = tmp_path / "cold"
    cid = cli(tmp_path, "init", path, "--template", "process")["service"]
    cli(tmp_path, "check", path, "--strict")
    result = cli(tmp_path, "test", path)
    assert result["services"] == [cid]
    assert result["process"]["generation"] == 2 and result["process"]["starts"] == 1
    entry = path / "services/__init__.py"
    write(entry, entry.read_text() + '\ndef __drifox_health__(): raise ValueError("private-payload")\n')
    error = cli(tmp_path, "test", path, code=1)
    assert error["stage"] == "load" and "private-payload" not in str(error)
    manifest = path / ".drifox-plugin/plugin.json"
    data = json.loads(manifest.read_bytes())
    data["service_process"]["lazy"] = 1
    write(manifest, json.dumps(data))
    assert "lazy" in str(cli(tmp_path, "check", path, "--strict", code=1)["errors"])


def test_preview_is_offscreen_and_does_not_install(tmp_path):
    path = tmp_path / "demo-card"
    cli(tmp_path, "init", path, "--template", "native")
    cli(tmp_path, "check", path, "--strict")
    cli(tmp_path, "preview", path, "--out", path / "images", code=1)
    report = cli(tmp_path, "preview", path, "--out", tmp_path / "images")
    images = [Path(filename) for filename in report["screenshots"]]
    assert {img.name for img in images} == {"narrow.png", "wide.png"}
    assert all(img.read_bytes().startswith(b"\x89PNG") for img in images)
    assert not (tmp_path / "data/plugins/demo-card").exists()


def test_explicit_sibling_smoke_reloads_provider_and_ignores_neighbors(tmp_path):
    base = tmp_path / "base"
    app = tmp_path / "client"
    plugin(base, 'def apply(ctx): ctx.provide("ping", lambda: 5)', capabilities=["service.base:ping"])
    plugin(
        app,
        'def apply(ctx): ctx.provide("run", lambda: ctx["base:ping"]())',
        capabilities=["service.base:ping", "service.client:run"],
        dependencies={"plugins": {"base": "*"}},
    )
    plugin(tmp_path / "sibling", "raise AssertionError()")
    cli(tmp_path, "test", app, code=1)
    report = cli(tmp_path, "test", app, "--strict", "--with-plugin", base)
    assert report["dependencies"] == ["base"] and report["services"] == ["service.client:run"]
    with PluginTestRuntime(app, dependencies=[base]) as runtime:
        run = runtime["client:run"]
        assert run() == 5
        write(base / "services/__init__.py", 'def apply(ctx): ctx.provide("ping", lambda: 10)')
        runtime.reload_dependencies()
        assert runtime["client:run"]() == 10
    with pytest.raises(ValueError):
        PluginTestRuntime(app, dependencies=[tmp_path])


def test_invalid_dependency_is_rejected_before_any_import(tmp_path):
    base = tmp_path / "base"
    app = tmp_path / "consumer"
    marker = tmp_path / "imported"
    plugin(
        base,
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\ndef apply(ctx): pass",
        capabilities=["session.missing"],
    )
    plugin(app, "def apply(ctx): pass")
    report = cli(tmp_path, "test", app, "--with-plugin", base, code=1)
    assert report["name"] == base.name and not marker.exists()


def test_generated_tool_activates_service_only_on_first_call(plugin_reload_host, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.tool_backend.loaders import plugin_tool_loader as tools
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    pm, host = plugin_reload_host
    root = pm._app_data_dir / "plugins"
    host._agent_manager = None
    service = root / "example-provider"
    client = root / "example-reader"
    cli(tmp_path, "init", client, "--template", "tool", "--service", "*", code=1)
    assert not client.exists()
    cid = cli(tmp_path, "init", service, "--template", "process")["service"]
    name = cli(tmp_path, "init", client, "--template", "tool", "--service", cid)["tool"]
    cli(tmp_path, "check", client, "--strict")
    registry = CapabilityRegistry()
    tool_registry = ToolRegistry()
    watcher = tools.PluginToolWatcher(tool_registry, roots=[root])
    monkeypatch.setattr(tools, "ensure_plugin_tool_watcher", lambda: watcher)
    monkeypatch.setattr(CapabilityRegistry, "_instance", registry)
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve._resolve_host", lambda *args: None)
    try:
        assert host._do_single_reload(service.name, "services")["services"]
        assert host._do_single_reload(client.name, "tools")["tools"]
        worker = getattr(registry._service_scopes[service.name], "worker", None)
        assert worker is not None and worker._settled.wait(5)
        assert not worker.snapshot()["starts"]
        action = tool_registry.get(name)
        assert action is not None and action.impl is not None and action.danger == "dangerous"
        with ThreadPoolExecutor(1) as executor:
            first = executor.submit(action.impl, {}).result(8)
            assert first.success and json.loads(first.content) == "pong", (
                first.error,
                registry.dependency_snapshot(service.name),
            )
            entry = service / "services/__init__.py"
            write(entry, entry.read_text().replace("pong", "updated"))
            assert host._do_single_reload(service.name, "services")["services"]
            assert worker._settled.wait(5)
            latest = executor.submit(action.impl, {}).result(8)
            assert latest.success and json.loads(latest.content) == "updated", latest.error
            watcher.unload_plugin(client.name)
            assert not executor.submit(action.impl, {}).result(8).success
    finally:
        watcher.unload_plugin(client.name)
        registry.clear()



def test_typescript_mcp_scaffold_actual_stdio_roundtrip(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is unavailable")
    version = subprocess.check_output([node, "--version"], text=True).strip()
    if int(version.split(".")[0].removeprefix("v")) < 24:
        pytest.skip("TypeScript template requires Node 24 or newer")
    path = tmp_path / "typescript-demo"
    result = cli(tmp_path, "init", path, "--template", "mcp-typescript")
    assert result["mcp"] == "typescript-demo"
    cli(tmp_path, "check", path, "--strict")
    config = json.loads((path / ".mcp.json").read_text())
    server = config["mcpServers"]["typescript-demo"]
    assert server["enabled"] is False
    assert server["args"] == ["${CLAUDE_PLUGIN_ROOT}/server.mts"]
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ping", "arguments": {}}},
    ]
    completed = subprocess.run(
        [node, str(path / "server.mts")], text=True, capture_output=True, timeout=15,
        input="".join(json.dumps(message) + "\n" for message in messages),
    )
    assert completed.returncode == 0, completed.stderr
    replies = [json.loads(line) for line in completed.stdout.splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2, 3]
    assert replies[0]["result"]["protocolVersion"] == "2025-11-25"
    assert replies[1]["result"]["tools"][0]["name"] == "ping"
    assert replies[2]["result"]["content"][0]["text"] == "pong"


def test_typescript_mcp_config_check_is_static(tmp_path):
    path = tmp_path / "mcp-check"
    cli(tmp_path, "init", path, "--template", "mcp-typescript")
    config = path / ".mcp.json"
    write(config, "{invalid")
    result = cli(tmp_path, "check", path, "--strict", code=1)
    assert any(".mcp.json:1:" in s for s in result["errors"])
    write(config, json.dumps({"mcpServers": {"bad-url": {"type": "http", "url": ""},
                                           "wrong": {"type": "stdio", "command": "node",
                                                     "args": ["${PLUGIN_ROOT}/server.mts"], "enabled": "false"}}}))
    result = cli(tmp_path, "check", path, "--strict", code=1)
    assert any(".url" in s for s in result["errors"])
    assert any("CLAUDE_PLUGIN_ROOT" in s for s in result["errors"])
    assert any(".enabled" in s for s in result["errors"])
