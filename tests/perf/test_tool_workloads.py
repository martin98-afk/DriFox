"""离线工具负载。只断言内容和顺序，用 -s 查看预热后中位耗时。"""

import json
import re
from importlib import import_module
from statistics import median
from time import perf_counter

import pytest

from plugins.assistant_hub.tools import tool_search_tools as search
from plugins.tool_runtime.toolkit import compact_tool_schemas
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tests.core.test_capability_learning import lab as lab
from tests.core.test_tool_selection import setup as selection_lab
from tests.plugins.test_local_ptc import invoke, worker as worker

pytestmark = pytest.mark.perf


def measure(label, operation, expected, repeat=1):
    assert operation() == expected
    samples = []
    for _ in range(9):
        start = perf_counter()
        for _ in range(repeat):
            assert operation() == expected
        samples.append((perf_counter() - start) * 1000 / repeat)
    print(f"{label} median_ms={median(samples):.4f}")


def test_batch_reads(worker, tmp_path):
    for i in range(96):
        (tmp_path / f"{i}.txt").write_bytes(f"row-{i}".encode())
    code = """
    const jobs=Array.from({length:96},(_,i)=>({path:i+'.txt'}));
    const rows=await tools.batch('read',jobs);
    emit(rows.map(r=>r.ok?r.text:r.error));
    """
    measure("batch96", lambda: json.loads(invoke(worker, code)), [f"row-{i}" for i in range(96)])


def test_single_schema_projection(monkeypatch):
    reg = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", reg)
    for i in range(1000):
        name = f"tool_{i}"
        fn = {"name": name, "parameters": {"type": "object"}}
        assert reg.register(name, {"type": "function", "function": fn}, danger="safe", source="plugin:test")
    schemas = [reg.get("tool_5").schema]
    measure("projection1000", lambda: compact_tool_schemas(schemas), schemas, 200)


def test_schema_page(monkeypatch):
    reg = ToolRegistry()
    params = {"type": "object", "properties": {"mode": {"enum": [f"option{i}" for i in range(50000)]}}}
    fn = {"name": "lookup", "parameters": params}
    assert reg.register("lookup", {"function": fn}, danger="safe", source="plugin:test")
    monkeypatch.setattr(search, "_tool_api", lambda kind: {"get": reg.get})

    def page():
        result = search._search_impl({}, tool_names=["lookup"], schema_path="/parameters/properties/mode/enum", page=2)
        assert result.success
        return "option12" in result.content and "option24" not in result.content and "page=3" in result.content

    measure("schema50000", page, True)


def test_sparse_search(tmp_path):
    ft = import_module("plugins.system-core.tools.file_tools")
    ctx = {"workdir": str(tmp_path)}
    body = b"def another(): pass\n" * 800
    for i in range(256):
        (tmp_path / f"{i:03}.py").write_bytes(body + (b"def target(): pass" if i % 64 == 0 else b""))
    for pattern in ("target", r"^def target\(", r"^\s*def target\w*\("):

        def find(pattern=pattern):
            result = ft._grep_impl(ctx, pattern=pattern)
            assert result.success and result.content.count("801:def target(): pass") == 4
            return list(result.data["refs"])

        measure("grep " + pattern, find, [f"{i:03}.py" for i in range(0, 256, 64)])


def test_two_step_discovery(selection_lab):
    """选择模型使用本地响应。若发现页缺参数，将两份定义合并在一次查询里取回。"""
    from drifox_zero.sdk import ToolResult

    state = selection_lab
    state.events.selection.task = "查询销售额，然后生成销售报告"
    state.add("sales_total", "查询销售额", lambda tool_ctx: ToolResult(True, content="173"))
    state.add("sales_report", "生成销售报告", lambda tool_ctx, amount: ToolResult(True, content=f"合计 {amount}"))
    state.reg.get("sales_report").schema["function"]["parameters"] = {
        "type": "object",
        "properties": {"amount": {"type": "string"}},
        "required": ["amount"],
    }
    state.responses = ['{"pick":[1,2]}']
    page = state.search("查询销售额", "生成销售报告", top_k=2)
    names = re.findall(r"\[工具\] (\w+)", page)
    assert names == ["sales_total", "sales_report"]
    definitions = re.findall(r"^参数定义 (.+)$", page, re.M)
    searches = 1
    if len(definitions) != len(names):
        more = state.call("tool_search", tool_names=names)
        assert more.success
        searches += 1
        definitions = re.findall(r"```json\n(.+)\n```", more.content)
    arguments = {}
    for name, schema in zip(names, definitions, strict=True):
        assert json.loads(schema) == state.reg.get(name).schema["function"]["parameters"]
        call = {"function": {"name": "tool_execute", "arguments": {"tool_name": name, "arguments": arguments}}}
        target = state.reg.resolve_forwarded_call(call)["function"]
        assert target["name"] == name
        result = state.call(name, **json.loads(target["arguments"]))
        assert result.success
        arguments = {"amount": result.content}
    assert arguments == {"amount": "合计 173"}
    print(f"tool_search={searches} selector_requests={len(state.inputs)}")
