"""同一组插件和回归用例在 Zero 及 DriFox 两个入口上可互换。"""

import argparse
import json

import pytest
from drifox_zero.dev import cli

from plugins.cli import plugin_dev
from tools.eol_guard import write_text_keep_eol as write


def test_frontend_and_typescript_are_interchangeable(tmp_path, capsys, node_for_template):
    parser = argparse.ArgumentParser()
    plugin_dev.add_commands(parser.add_subparsers())
    node = node_for_template("typescript-data")

    def execute(host, *words):
        args = [*map(str, words), "--json"]
        code = plugin_dev.run(parser.parse_args(["plugin", *args])) if host else cli.main(args)
        result = json.loads(capsys.readouterr().out)
        assert not code and result["ok"], result
        return result

    data = tmp_path / "numbers"
    pipeline = tmp_path / "pipeline"
    screen = tmp_path / "screen"
    execute(True, "init", data, "--template", "typescript-data")
    execute(False, "init", pipeline, "--use", "numbers:summarize")
    execute(True, "init", screen, "--template", "frontend", "--use", "pipeline:run")
    cases = tmp_path / "cases.json"
    expected = {"count": 3, "min": 1, "max": 8, "sum": 12}
    write(cases, json.dumps([{"operation": "request", "args": [[1, 3, 8]], "expect": expected}]))
    for host in (False, True):
        options = ("--with-deps", "--runtime-for", f"numbers={node}")
        assert execute(host, "check", screen, "--strict", "--with-deps")["checked_dependencies"] == [
            "numbers",
            "pipeline",
        ]
        result = execute(host, "test", screen, "--cases", cases, *options)
        assert result["cases"] == 1
        assert execute(host, "run", screen, "--args", "[[1,3,8]]", *options)["result"] == expected


@pytest.mark.parametrize("name", ["unknown-runtime", "ruby"])
def test_use_path_does_not_authorize_custom_executables(tmp_path, monkeypatch, capsys, name):
    from drifox_zero.dev import create_service

    path = tmp_path / "demo"
    create_service(path, "node")
    manifest = path / ".drifox-plugin/plugin.json"
    data = json.loads(manifest.read_bytes())
    data["service_process"]["stdio"]["runtime"] = name
    write(manifest, json.dumps(data))
    monkeypatch.delenv("DRIFOX_SERVICE_RUNTIMES", raising=False)
    assert cli.main(["run", str(path), "--use-path", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["stage"] == "runtime"
