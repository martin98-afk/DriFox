"""独立客户端的同一份样例同时约束 TS 声明和 JS 实际发出的 JSON。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests/fixtures/gateway_contract.mjs"
SCHEMA = json.loads((ROOT / "plugins/frontend-gateway/session-v1.schema.json").read_text(encoding="utf-8"))


def test_gateway_dto():
    Draft202012Validator.check_schema(SCHEMA)
    validator = Draft202012Validator(SCHEMA)
    for method, params in [
        ("other", {}),
        ("session.events", {"session_id": "s", "wait_ms": 25001}),
        ("session.events", {"session_id": "s", "after": False}),
        ("session.state", {"session_id": "s", "query": "chat", "chat_tail": 121}),
        ("session.state", {"session_id": "s", "query": "private"}),
        ("session.command", {"action": "open", "model": {"api_key": "invalid"}}),
        ("session.command", {"action": "open", "messages": []}),
        ("session.command", {"action": "start", "text": "x", "attachments": [{"type": "text", "path": "invalid"}]}),
        ("session.command", {"action": "branch", "count": 1, "session_id": "s"}),
    ]:
        assert not validator.is_valid({"id": 1, "method": method, "params": params})
    batch = validator.evolve(schema={"$ref": "#/$defs/EventBatch"})
    assert not batch.is_valid({"events": [{"type": "session_changed", "seq": 1}], "resync": False})


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node.js")
def test_gateway_sdk_wire():
    sample = json.loads(subprocess.check_output(["node", str(SAMPLE)], timeout=15))
    validator = Draft202012Validator(SCHEMA)
    validator.evolve(schema={"$ref": "#/$defs/SnapshotEvent"}).validate(sample["value"])
    actions, queries = set(), set()
    for i, request in enumerate(sample["requests"], 1):
        validator.validate(request)
        assert request["id"] == i
        params = request["params"]
        if request["method"] == "session.command":
            actions.add(params["action"])
        elif request["method"] == "session.state":
            queries.add(params.get("query", "snapshot"))
        else:
            assert params == {"session_id": "synthetic", "after": 9, "wait_ms": 0}
    assert actions == set(SCHEMA["$defs"]["Protocol"]["properties"]["commands"]["items"]["enum"])
    assert queries == {"protocol", "sessions", "options", "snapshot", "chat", "excerpt", "status"}


@pytest.mark.skipif(not shutil.which("tsc"), reason="需要 TypeScript 编译器")
@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node.js")
def test_gateway_sdk_types(tmp_path):
    from tools.eol_guard import write_text_keep_eol

    # 将 SDK 的真实 JSON 作为字面量检查，防止 Request 联合类型漏掉已实现的命令。
    sample = json.loads(subprocess.check_output(["node", str(SAMPLE)], timeout=15))
    shutil.copyfile(ROOT / "plugins/frontend-gateway/client.d.mts", tmp_path / "client.d.mts")
    module = "./client.mjs"
    wire = tmp_path / "wire.mts"
    write_text_keep_eol(
        wire,
        f'import type {{ Request, SnapshotEvent }} from "{module}"\n'
        f"const requests: Request[] = {json.dumps(sample['requests'])}\n"
        f"const event: SnapshotEvent = {json.dumps(sample['value'])}\n",
    )
    subprocess.run(
        [
            "tsc",
            "--strict",
            "--noEmit",
            "--allowJs",
            "--checkJs",
            "--module",
            "NodeNext",
            "--target",
            "ES2022",
            str(SAMPLE),
            str(wire),
        ],
        check=True,
        timeout=45,
    )
