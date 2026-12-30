"""只允许显式选择的服务进入项目。实际跨语言组合另在无宿主的子进程中验证。"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from drifox_zero import ServiceProject
from drifox_zero.distribution import primary_surface
from drifox_zero.loaders.process_service import ServiceError
from drifox_zero.project import ServiceDependencyError, service_dependencies
from plugins.cli import plugin_dev
from tools.eol_guard import write_text_keep_eol as write

ROOT = Path(__file__).resolve().parents[2]
PULSE = ROOT / "drifox-zero/examples/pulse"


def plugin(path, source, deps=None, **extra):
    manifest = path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    spec = {
        "name": path.name,
        "version": "1.0.0",
        "api_version": 2,
        "components": {"services": True},
        "dependencies": {"plugins": deps or {}},
        "capabilities": [f"service.{path.name}:read"],
        **extra,
    }
    write(manifest, json.dumps(spec))
    entry = path / "services/__init__.py"
    entry.parent.mkdir(exist_ok=True)
    write(entry, source)
    return entry


def cli(capsys, *args, success=True):
    parser = argparse.ArgumentParser()
    plugin_dev.add_commands(parser.add_subparsers())
    code = plugin_dev.run(parser.parse_args(["plugin", *map(str, args), "--json"]))
    result = json.loads(capsys.readouterr().out)
    assert (not code) == result["ok"] == success, result
    return result


BASE = 'def apply(ctx): ctx.provide("read", lambda: 21)'
CLIENT = """
inject = ["service.base:read"]
def apply(ctx):
    f = ctx["base:read"]
    ctx.provide("read", lambda: f() * 2)
"""
WORKER = """
import json, sys
print('[0,true,["read"]]', flush=True)
for line in sys.stdin:
    seq, action, args, kwargs = json.loads(line)
    print(json.dumps([seq, True, True if action == "@health" else 23]), flush=True)
"""


def make_worker(path):
    spec = {"actions": ["read"], "stdio": {"runtime": "py", "entry": "__init__.py"}}
    return plugin(path, WORKER, service_process=spec)


async def test_project_ignores_neighbors_and_keeps_last_generation(tmp_path):
    base, client = tmp_path / "base", tmp_path / "client"
    entry = plugin(base, BASE)
    marker = tmp_path / "unexpected"
    plugin(tmp_path / "unused", f"from pathlib import Path\nPath({str(marker)!r}).touch()")
    deps = {"base": "^1.0.0", "unused": {"optional": True}}
    caps = ["service.client:read", "service.base:read"]
    plugin(client, CLIENT, deps, capabilities=caps)
    assert service_dependencies(client) == [base.resolve()]
    async with ServiceProject(client, surface=primary_surface()) as project:
        assert await project.call("read") == 42
        assert await project.reload() == ()
        with pytest.raises(ValueError):
            await project.call("base:read")
        write(entry, "def broken(")
        with pytest.raises(SyntaxError):
            await project.reload()
        assert await project.call("read") == 42
        write(entry, BASE.replace("21", "22"))
        assert await project.reload() == ("base",)
        assert await project.call("read") == 44
        plugin(client, CLIENT, {"base": "*", "unused": "*"}, capabilities=caps)
        with pytest.raises(ServiceDependencyError, match="集合"):
            await project.reload()
        assert await project.call("read") == 44
        previous = project.manager.ctx["client:read"]
    assert not marker.exists()
    with pytest.raises(PermissionError):
        previous()


def test_version_cycle_missing_and_symlink_are_reported_before_execution(tmp_path):
    base, client = tmp_path / "base", tmp_path / "client"
    plugin(client, CLIENT, {"base": ">=2.0"})
    with pytest.raises(ServiceDependencyError, match="client.*base"):
        service_dependencies(client)
    plugin(base, BASE)
    with pytest.raises(ServiceDependencyError, match="版本"):
        service_dependencies(client)
    plugin(client, CLIENT, {"base": "*"})
    plugin(base, BASE, {"client": "*"})
    with pytest.raises(ServiceDependencyError, match="循环"):
        service_dependencies(client)
    real = tmp_path / "real"
    base.rename(real)
    try:
        base.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("当前平台无法创建测试目录链接")
    with pytest.raises(ServiceDependencyError, match="链接"):
        service_dependencies(client)


async def test_local_runtime_permissions_do_not_mix_or_change_process_environment(tmp_path, monkeypatch):
    worker = tmp_path / "worker"
    entry = make_worker(worker)
    key = "DRIFOX_SERVICE_RUNTIMES"
    previous = json.dumps({str(worker.resolve()): {"py": sys.executable}})
    monkeypatch.setenv(key, previous)
    grants = {("worker", "py"): sys.executable}
    project = ServiceProject(worker, runtimes=grants, surface=primary_surface())
    grants.clear()
    async with project:
        assert await project.call("read") == 23
        for other in ({}, {("other", "py"): sys.executable}, {("worker", "wrong"): sys.executable}):
            with pytest.raises(ServiceError):
                async with ServiceProject(worker, runtimes=other, surface=primary_surface()):
                    pytest.fail("不得继承其他运行时授权")
        write(entry, WORKER.replace('["read"]', '["other"]'))
        with pytest.raises(ServiceError):
            await project.reload()
        assert await project.call("read") == 23
        write(entry, WORKER.replace("else 23", "else 27"))
        await project.reload()
        assert await project.call("read") == 27
        assert os.environ[key] == previous
    assert project.manager.ctx.closed


def test_run_and_test_resolve_diamond_in_order_and_report_failing_plugin(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("DRIFOX_SERVICE_RUNTIMES", raising=False)
    base = tmp_path / "base"
    worker = make_worker(base)
    for name in ("left", "right"):
        plugin(tmp_path / name, BASE, {"base": "*"})
    target = tmp_path / "report"
    plugin(target, BASE, {"left": "*", "right": "*"})
    options = ["--with-deps", "--runtime-for", f"base={sys.executable}"]
    checked = cli(capsys, "check", target, "--strict", "--with-deps")
    assert checked["checked_dependencies"] == ["base", "left", "right"]
    missing = cli(capsys, "run", target, "read", success=False)
    assert "--with-deps" in missing["hint"]
    denied = cli(capsys, "run", target, "read", "--with-deps", success=False)
    assert "--runtime-for base=" in denied["hint"]
    for option in (f"base={sys.executable}", f"unknown={sys.executable}"):
        assert not cli(capsys, "test", target, *options, "--runtime-for", option, success=False)["ok"]
    assert cli(capsys, "run", target, "read", *options)["result"] == 21
    assert cli(capsys, "test", target, *options)["dependencies"] == checked["checked_dependencies"]
    assert "DRIFOX_SERVICE_RUNTIMES" not in os.environ
    write(worker, WORKER.replace('["read"]', '["other"]'))
    for command in (["test", target], ["run", target, "read"]):
        assert cli(capsys, *command, *options, success=False)["dependency"] == "base"


def test_run_with_plugin_calls_only_target_and_preflights_every_source(tmp_path, capsys):
    base, client = tmp_path / "base", tmp_path / "client"
    entry = plugin(base, BASE)
    plugin(client, CLIENT, {"base": "*"}, capabilities=["service.client:read", "service.base:read"])
    assert cli(capsys, "run", client, "read", "--with-plugin", base)["result"] == 42
    marker = tmp_path / "unexpected"
    write(entry, f"from pathlib import Path\nPath({str(marker)!r}).touch()\n" + BASE)
    write(client / "services/__init__.py", "def invalid(")
    assert not cli(capsys, "run", client, "read", "--with-deps", success=False)["ok"]
    assert not marker.exists()


def test_generated_local_tool_and_sync_card_work_without_external_services(tmp_path, capsys):
    from plugins.tool_runtime.loaders.plugin_tool_loader import _run_register
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    tool = tmp_path / "word-count"
    cli(capsys, "init", tool, "--template", "tool")
    cli(capsys, "check", tool, "--strict")
    registry = ToolRegistry()
    assert _run_register(registry, tool.name, tool / "tools/entry.py", tmp_path, {}) == {"word_count"}
    assert registry.get("word_count").impl({}, text="零引擎").content == "3"
    service = tmp_path / "sync-demo"
    result = cli(capsys, "init", service, "--with-card")
    cli(capsys, "check", result["card"], "--strict")
    assert cli(capsys, "run", service, "ping")["result"] == "pong"


def test_swift_scaffold_and_real_custom_action(tmp_path, capsys):
    path = tmp_path / "swift-demo"
    result = cli(capsys, "init", path, "--template", "swift", "--action", "read_status", "--with-card")
    cli(capsys, "check", result["card"], "--strict")
    cli(capsys, "check", path, "--strict")
    if not (swift := shutil.which("swift")):
        pytest.skip("需要 Swift 解释器")
    assert cli(capsys, "run", path, "read_status", "--runtime", swift)["result"] == "pong"


def test_pulse_runs_without_host_and_supports_custom_data(tmp_path, node_for_template):
    if not (swift := shutil.which("swift")):
        pytest.skip("需要 Swift 解释器")
    script = """
import importlib.util, runpy, sys
sys.path.insert(0,sys.argv.pop(1))
assert importlib.util.find_spec("plugins") is None
sys.argv[0]=sys.argv.pop(1)
runpy.run_path(sys.argv[0],run_name="__main__")
assert "PyQt5" not in sys.modules
"""
    out = tmp_path / "pulse.html"

    def run(*extra):
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                script,
                ROOT / "drifox-zero",
                PULSE / "replay.py",
                "--node",
                node_for_template("typescript"),
                "--swift",
                swift,
                "--out",
                out,
                *extra,
            ],
            cwd=tmp_path,
            check=True,
            timeout=45,
        )
        return json.loads(out.read_text(encoding="utf-8").split('type="application/json">')[1].split("</script>")[0])

    demo = run()
    assert demo["quality"] == {"input": 7019, "invalid": 3, "accepted": 6997, "duplicates": 19}
    total = demo["series"][0]
    assert total["total"] == {"count": 6997, "p50": 250, "p95": 1097, "p99": 1611, "errors": 157}
    assert [(item["begin"], item["end"]) for item in total["incidents"]] == [(11, 16), (31, 34), (45, 51)]
    rows = tmp_path / "sample.jsonl"
    event = {"route": "/api", "ms": 401, "status": 200, "body": "private"}
    write(rows, "".join(json.dumps(dict(event, id=str(t), at=t)) + "\n" for t in (0, 60, 180, 0)) + "{bad\n")
    custom = run("--input", rows, "--p95", "400")
    assert custom["quality"] == {"input": 5, "invalid": 1, "accepted": 3, "duplicates": 1}
    assert [item["begin"] for item in custom["series"][0]["incidents"]] == [0, 3]
    assert "private" not in out.read_text(encoding="utf-8")
