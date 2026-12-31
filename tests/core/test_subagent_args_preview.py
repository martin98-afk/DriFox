"""多文件工具参数预览不能改变执行入参，长度按原始 JSON 字符数计。"""

import orjson
import pytest

from plugins.runtime_bridge.execution.delegation import _LOG_ARGS_PREVIEW_CHARS, SubAgentExecutor, _cap_args_tree


@pytest.mark.parametrize("size", [1500, 3001, 150000])
def test_multiedit_log_keeps_input_and_exact_json_preview(size):
    task = SubAgentExecutor("log", "build", "preview", {}, None)
    value = ('a"\x00\n\t\\\r🐾中文' * (size // 10 + 1))[:size]
    args = {"edits": [{"content": value, "file": f"{i}.py"} for i in range(5)]}
    payload = {"args": args}
    raw = orjson.dumps(args).decode()
    preview = orjson.dumps(_cap_args_tree(args, _LOG_ARGS_PREVIEW_CHARS)).decode()
    task._add_log("tool_call", "multi_edit", payload)
    assert task._logs[-1]["args"] == {
        "_truncated": True,
        "_original_len": len(raw),
        "_preview": preview[:_LOG_ARGS_PREVIEW_CHARS],
    }
    assert payload["args"] is args
    assert orjson.dumps(args).decode() == raw
