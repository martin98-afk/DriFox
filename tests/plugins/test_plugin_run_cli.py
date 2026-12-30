"""使用独立能力池和真实插件入口验证 run 及批处理输入边界。"""

import argparse
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.cli import plugin_run
from tools.eol_guard import write_text_keep_eol as write

SOURCE = """
def register_services(pool):
    total = 0

    async def collect(value):
        nonlocal total
        if not isinstance(value, int):
            raise ValueError(f"private body {value}")
        total += value
        return total

    pool.provide("service.demo:collect", collect)
    pool.provide("service.demo:ping", lambda: "pong")
"""


@pytest.fixture
def demo(tmp_path):
    path = tmp_path / "demo"
    manifest = path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    (path / "services").mkdir()
    write(
        manifest,
        json.dumps(
            dict(
                name="demo",
                api_version=2,
                components={"services": True},
                capabilities=["service.demo:collect", "service.demo:ping"],
            )
        ),
    )
    write(path / "services/__init__.py", SOURCE)
    return path


def invoke(path, *args):
    parser = argparse.ArgumentParser()
    plugin_run.add_run_command(parser.add_subparsers(dest="action"))
    return plugin_run.run(parser.parse_args(["run", str(path), *args]))


def test_run_invokes_only_target_export(demo, capsys):
    assert invoke(demo, "ping") == 0
    assert capsys.readouterr().out == "pong\n"
    assert invoke(demo, "collect", "--args", "[7]", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "result": 7}
    for action in ("service.demo:ping", "missing", "session.read"):
        assert invoke(demo, action, "--json") == 1
        assert json.loads(capsys.readouterr().out)["error"] == "LookupError"


def test_invalid_manifest_is_rejected_before_import(demo, capsys):
    marker = demo / "unexpected"
    write(demo / "services/__init__.py", f"from pathlib import Path\nPath({str(marker)!r}).touch()\n" + SOURCE)
    manifest = demo / ".drifox-plugin/plugin.json"
    write(manifest, json.dumps({**json.loads(manifest.read_bytes()), "api_version": 1234}))
    assert invoke(demo, "ping", "--json") == 1
    assert json.loads(capsys.readouterr().out)["stage"] == "check"
    assert not marker.exists()


def test_jsonl_flushes_each_row_and_stops_before_reading_next_failure(demo, monkeypatch):
    output = io.StringIO()

    class Stream(io.BytesIO):
        def readline(self, size=-1):
            assert size == 4 * 1024 * 1024 + 2
            assert len(output.getvalue().splitlines()) == self.getvalue()[: self.tell()].count(b"\n")
            return super().readline(size)

    stream = Stream(b'[2]\n[3]\r\n["secret"]\n[8]\n')
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stream))
    monkeypatch.setattr(sys, "stdout", output)
    assert invoke(demo, "collect", "--jsonl") == 1
    assert list(map(json.loads, output.getvalue().splitlines())) == [
        {"ok": True, "line": 1, "result": 2},
        {"ok": True, "line": 2, "result": 5},
        {"ok": False, "line": 3, "stage": "invoke", "error": "ValueError"},
    ]
    assert stream.read() == b"[8]\n"


@pytest.mark.parametrize("data", [b"{}", b"[NaN]", b"[1e999]", b"\xff", b"[] "])
def test_bad_row_and_oversize_never_reach_plugin(demo, monkeypatch, capsys, data):
    if data == b"[] ":
        data += b" " * (4 * 1024 * 1024)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data + b"\n")))
    assert invoke(demo, "ping", "--jsonl") == 1
    report = json.loads(capsys.readouterr().out)
    assert report["line"] == 1 and not report["ok"] and report["stage"] == "input"


def test_override_only_grants_one_directory_and_restores_environment(demo, monkeypatch):
    name = "DRIFOX_SERVICE_RUNTIMES"
    monkeypatch.setenv(name, "existing")
    with pytest.raises(ValueError), plugin_run.runtime_override(demo, sys.executable):
        pytest.fail()
    manifest = demo / ".drifox-plugin/plugin.json"
    spec = {"stdio": {"runtime": "py", "entry": "main.py"}}
    write(manifest, json.dumps({"service_process": spec}))
    with pytest.raises(PermissionError), plugin_run.runtime_override(demo, "python"):
        pytest.fail()
    assert os.environ[name] == "existing"
    with pytest.raises(RuntimeError), plugin_run.runtime_override(demo, sys.executable):
        assert json.loads(os.environ[name]) == {str(demo.resolve()): {"py": sys.executable}}
        raise RuntimeError
    assert os.environ[name] == "existing"
    monkeypatch.delenv(name)
    with plugin_run.runtime_override(demo, str(Path(sys.executable).resolve())):
        assert name in os.environ
    assert name not in os.environ


def test_override_preserves_runtime_for_dependencies(demo, monkeypatch):
    manifest = demo / ".drifox-plugin/plugin.json"
    write(manifest, json.dumps({"service_process": {"stdio": {"runtime": "py", "entry": "main.py"}}}))
    key = "DRIFOX_SERVICE_RUNTIMES"
    previous = json.dumps({"other": {"py": sys.executable}})
    monkeypatch.setenv(key, previous)
    with plugin_run.runtime_override(demo, sys.executable):
        assert json.loads(os.environ[key])["other"] == {"py": sys.executable}
    assert os.environ[key] == previous


def test_init_with_card_uses_a_sibling_and_prevents_overwrites(tmp_path):
    from plugins.cli import plugin_dev

    parser = argparse.ArgumentParser()
    plugin_dev.add_commands(parser.add_subparsers())
    path = tmp_path / "demo-node"
    args = parser.parse_args(["plugin", "init", str(path), "--template", "node", "--with-card"])
    report = plugin_dev._execute(args)
    card = tmp_path / "demo-node-card"
    assert report["card"] == str(card)
    assert (path / "services/actions.mjs").is_file() and (card / "ui/__init__.py").is_file()
    info = json.loads((card / ".drifox-plugin/plugin.json").read_bytes())
    assert info["capabilities"] == ["ui.slots", "task.background", "service.demo-node:ping"]
    path.rename(tmp_path / "old")
    with pytest.raises(ValueError):
        plugin_dev._execute(args)
    assert not path.exists()


@pytest.mark.parametrize("template", ["node", "data", "typescript", "typescript-data", "service", "process"])
def test_custom_action_scaffolds_matching_function_grants_and_caller(tmp_path, capsys, template, node_for_template):
    from plugins.cli import plugin_dev

    parser = argparse.ArgumentParser()
    plugin_dev.add_commands(parser.add_subparsers())
    path = tmp_path / "demo"
    extra = ["--with-card"] if template != "service" else []
    args = parser.parse_args(["plugin", "init", str(path), "--template", template, "--action", "get_data", *extra])
    assert plugin_dev.run(args) == 0
    assert "get_data" in capsys.readouterr().out.splitlines()[-1]
    info = json.loads((path / ".drifox-plugin/plugin.json").read_bytes())
    cid = "service.demo:get_data"
    assert info["capabilities"] == [cid]
    assert set(info["service_contracts"]) == {cid}
    if template != "service":
        assert info["service_process"]["actions"] == ["get_data"]
    if extra:
        card = tmp_path / "demo-card"
        assert cid in json.loads((card / ".drifox-plugin/plugin.json").read_bytes())["capabilities"]
        assert cid in (card / "ui/__init__.py").read_text()
    inputs = []
    if template.startswith("typescript"):
        assert not (path / ".mcp.json").exists()
        assert info["components"] == {"services": True}
        assert info["service_process"]["stdio"] == {"runtime": "node", "entry": "main.mjs"}
        source = (path / "services/actions.mts").read_text()
        assert "export function get_data(" in source and ":" in source
    if template in ("node", "data", "typescript", "typescript-data"):
        inputs.extend(["--runtime", node_for_template(template)])
    data = template in ("data", "typescript-data")
    if data:
        inputs.extend(["--args", "[[1,2,3]]"])
    assert invoke(path, "get_data", "--json", *inputs) == 0
    value = json.loads(capsys.readouterr().out)["result"]
    assert value == ({"count": 3, "sum": 6, "min": 1, "max": 3} if data else "pong")


@pytest.mark.parametrize(
    "template,action",
    [("node", "await"), ("service", "register_services"), ("process", "pool"), ("data", "x);"), ("native", "read")],
)
def test_invalid_action_fails_before_creating_files(tmp_path, template, action):
    from plugins.cli import plugin_dev

    path = tmp_path / "demo"
    with pytest.raises(ValueError):
        plugin_dev._execute(
            SimpleNamespace(action="init", path=path, service=None, template=template, service_action=action)
        )
    assert not path.exists()


def test_runtime_hint_does_not_authorize_an_implicit_node(tmp_path, monkeypatch, capsys):
    from plugins.cli import plugin_dev

    path = tmp_path / "demo"
    plugin_dev._create(path, "node")
    monkeypatch.delenv("DRIFOX_SERVICE_RUNTIMES", raising=False)
    assert invoke(path, "ping", "--json") == 1
    report = json.loads(capsys.readouterr().out)
    assert report["stage"] == "runtime" and "--runtime" in report["hint"]
    assert "DRIFOX_SERVICE_RUNTIMES" not in os.environ
