"""只计时同步处理，不访问外部模型。先预热并检查每次回放结果，耗时只作同机比较。"""

from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.perf


def _measure(label, run):
    expected = run()
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        actual = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    print(f"{label} median_ms={median(samples):.3f}")
    return expected


def test_plugin_snapshot(monkeypatch):
    from plugins.conversation_engine import dependencies
    from plugins.conversation_engine.core.hooks import hook_manager

    entries = []
    for index in range(1000):
        function = {
            "description": f"查询记录 {index}",
            "parameters": {
                "type": "object",
                "properties": {f"key_{k}": {"type": "string", "description": f"字段 {k}"} for k in range(6)},
                "required": ["key_0"],
            },
        }
        entries.append(SimpleNamespace(name=f"lookup_{index}", schema={"function": function}))
    registry = SimpleNamespace(list=entries.copy)
    manager = SimpleNamespace(get_mcp_servers=lambda: [{"name": "local"}])
    monkeypatch.setattr(dependencies, "tools_registry", lambda: registry)
    monkeypatch.setattr(dependencies, "extensions_manager", lambda: manager)
    monkeypatch.setattr(hook_manager, "_plugin_snapshot_tools", None)
    monkeypatch.setattr(hook_manager, "_plugin_snapshot_mcp", None)
    diff = hook_manager._compute_plugin_snapshot_diff
    assert _measure("plugin snapshot 1000", diff) is None
    entries[-1].schema["function"]["parameters"]["properties"]["key_2"]["type"] = "object"
    updated = diff()
    assert updated is not None and updated["tools_updated"] == ["lookup_999"]


def test_tool_previews(qapp):
    from plugins.qt_frontend.widgets import render_helpers

    rows = [{"path": f"src/组件_{i}.py", "description": "检查当前版本并输出报告"} for i in range(5000)]
    args = {"items": rows}
    preview = _measure("preview 5000 items", lambda: render_helpers._format_args_preview(args))
    assert preview.startswith('items=[{"path":"src/组件_0.py"') and preview.endswith("...")
    table = _measure("table 5000 items", lambda: render_helpers._format_unified_table(args))
    assert "src/组件_0.py" in table and "src/组件_4999.py" not in table
    text = "step " * 120000
    result = _measure("plain argument 600k", lambda: render_helpers._format_unified_table({"script": text}))
    assert text[:200] + "..." in result
    small = {"file_path": "D:/文档/工作.py", "offset": 23, "limit": 500}
    short = _measure("preview 3 small arguments", lambda: render_helpers._format_args_preview(small))
    assert short == "offset=23; limit=500; file_path=D:/文档/工作.py"


def test_referenced_history():
    from plugins.conversation_engine.core.context.session_reference import condense_history_session

    command = "读取文件   并检查状态\n" * 5000
    history = [
        {"role": "assistant", "tool_calls": [{"function": {"name": "shell", "arguments": {"command": command}}}]}
    ] * 32
    result = _measure("reference 32 long commands", lambda: condense_history_session({"messages": history}))
    assert result.count(" ".join(command.split())[:60] + " …") == len(history)
    parts = [{"type": "text", "text": "正常的回复正文 " * 100} for _ in range(800)]
    messages = [{"role": "assistant", "content": parts}] * 6
    excerpt = _measure("reference multipart", lambda: condense_history_session({"messages": messages}))
    assert excerpt.count("助手: ") == 5
    pairs = [{"role": "user", "content": "短问题"}, {"role": "assistant", "content": "简短回答"}] * 15
    short = _measure("reference 15 short pairs", lambda: condense_history_session({"messages": pairs}))
    assert short == "\n\n".join(["用户: 短问题", "助手: 简短回答"] * 15)
