"""直接启动模板生成的 Node.js 后端，验证握手、分帧与业务返回值。"""

import json
import shutil
import subprocess

import pytest

from plugins.cli.stdio_template import node_template
from tools.eol_guard import write_text_keep_eol


def _run(tmp_path, data, requests, *, malformed=False):
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node.js")
    manifest, files, cid = node_template("sample", data=data)
    action = "summarize" if data else "ping"
    assert cid == f"service.sample:{action}"
    assert manifest["capabilities"] == [cid]
    assert set(manifest["service_contracts"]) == {cid}
    process = manifest["service_process"]
    assert process["actions"] == [action]
    assert process["stdio"] == {"runtime": "node", "entry": "main.mjs"}
    assert set(files) == {"services/main.mjs", "services/actions.mjs"}
    folder = tmp_path / "services"
    folder.mkdir()
    for path, content in files.items():
        write_text_keep_eol(tmp_path / path, content)
    result = subprocess.run(
        [node, process["stdio"]["entry"]],
        cwd=folder,
        input="".join(json.dumps(request) + "\n" for request in requests),
        capture_output=True,
        encoding="utf-8",
        check=not malformed,
        timeout=10,
    )
    if malformed:
        assert result.returncode != 0
    hello, *responses = map(json.loads, result.stdout.splitlines())
    assert hello == [0, True, [action]]
    return responses


def test_node_template_ping(tmp_path):
    requests = [
        [1, "@health", [], {}],
        [2, "constructor", [], {}],
        [3, "ping", [], {"unexpected": True}],
        [4, "ping", [], {}],
    ]
    assert _run(tmp_path, False, requests) == [
        [1, True, True],
        [2, False, "TypeError"],
        [3, False, "TypeError"],
        [4, True, "pong"],
    ]


def test_node_template_summarize(tmp_path):
    requests = [
        [1, "summarize", [[]], {}],
        [2, "summarize", [[1, "2"]], {}],
        [3, "summarize", [[1e308, 1e308]], {}],
        [4, "summarize", [[-5, 0.25, 4]], {}],
        [5, "summarize", [list(range(150000))], {}],
    ]
    assert _run(tmp_path, True, requests) == [
        [1, True, {"count": 0, "sum": 0, "min": None, "max": None}],
        [2, False, "TypeError"],
        [3, False, "RangeError"],
        [4, True, {"count": 3, "sum": -0.75, "min": -5, "max": 4}],
        [5, True, {"count": 150000, "sum": sum(range(150000)), "min": 0, "max": 149999}],
    ]


def test_node_template_bounds_frames(tmp_path):
    request = [1, "ping", [], {}]
    remaining = 4 * 1024 * 1024 - len(json.dumps([2, "ping", [""], {}]))
    exact = [2, "ping", ["x" * remaining], {}]
    oversized = [3, "ping", ["x" * (remaining + 1)], {}]
    assert _run(tmp_path, False, [request, exact, oversized], malformed=True) == [
        [1, True, "pong"],
        [2, True, "pong"],
    ]
