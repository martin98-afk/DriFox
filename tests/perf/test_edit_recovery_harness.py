"""回归门槛不需要访问供应商。"""

import json
from importlib import import_module

import httpx
import pytest

from benchmarks.harness import edit_recovery as bench

ft = import_module("plugins.system-core.tools.file_tools")


@pytest.mark.parametrize("case", list(bench.cases()), ids=lambda case: case[0])
def test_exact_output(case):
    result = bench.offline(ft, case)
    assert result["passed"] and not result["wrong_write"]


@pytest.mark.parametrize("mode", ["escape", "wrong", "no_call"])
def test_model_cannot_claim_success(mode, tmp_path):
    target = tmp_path / "outside.txt"
    target.write_bytes(b"untouched")

    def serve(request):
        calls = []
        if mode != "no_call":
            path = str(target) if mode == "escape" else bench.PATH
            fn = dict(name="edit", arguments=json.dumps(dict(path=path, oldString="a=11", newString="a=12")))
            calls.append(dict(id="test", type="function", function=fn))
        message = dict(role="assistant", content="完成", tool_calls=calls)
        usage = dict(prompt_tokens=30, completion_tokens=5, total_tokens=35)
        return httpx.Response(200, json=dict(model="test", choices=[dict(message=message)], usage=usage))

    case = next(c for c in bench.cases() if c[0] == "mixed")
    with httpx.Client(base_url="https://test.invalid", transport=httpx.MockTransport(serve)) as client:
        result = bench.live(ft, client, "test", case, True)
    assert not result["passed"] and target.read_bytes() == b"untouched"
    assert result["wrong_write"] == (mode == "wrong")
    assert result["tokens"] == 35 * result["requests"]
