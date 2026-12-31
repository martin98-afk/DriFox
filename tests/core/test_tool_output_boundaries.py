"""首尾切片须保留原行边界和省略提示，目录提示不得改写工具定义。"""

import pytest

from plugins.context_pipeline.core.context.tool_prune import _prune_line_indexed
from plugins.tool_backend.toolkit import tool_loading
from tests.core.test_tool_loading import _config, _schemas


@pytest.mark.parametrize("final", ["", "\n", "\n\n"])
@pytest.mark.parametrize("head,tail", [(0, 0), (0, 8), (12, 0), (1, 1), (12, 8), (28, 16), (90, 90)])
def test_pruned_lines_match_split_and_join(final, head, tail):
    text = "目录: x\r\n" + "空\n\n文件.py\r\n" * 10 + final
    lines = text.split("\n")
    total = len(lines)
    avg = max(1.0, len(text) / total)
    # 显式关闭一侧时不能泄漏该侧内容。正预算仍保留最少 3 条头部和 2 条尾部。
    first = max(3, int(head / avg)) if head else 0
    last = max(2, int(tail / avg)) if tail else 0
    result = _prune_line_indexed(text, head, tail)
    if first + last >= total:
        assert result is None
    else:
        assert result is not None
        assert result.startswith("\n".join(lines[:first]) + "\n...[")
        assert result.endswith("]...\n" + "\n".join(lines[total - last :]))
        assert f"共 {total} 行，已省略中间第 {first + 1}-{total - last} 行" in result


def test_full_mode_and_multiline_catalog():
    tools = _schemas("tool_search", "tool_execute", "mcp_manage", "probe")
    raw = "\n   " + "长" * 23 + "  abc\n第二行"
    tools[-1]["function"]["description"] = raw
    projected = tool_loading.project_tools(tools, _config())
    # 按需工具只能通过显式检索披露，目录与原始描述不能混入请求。
    assert projected == tools[:-1]
    assert all("probe" not in row["function"]["description"] for row in projected)
    assert tools[-1]["function"]["description"] == raw
    full = tool_loading.project_tools(tools, _config("full"))
    assert full == tools and full is not tools
    assert full[-1]["function"]["description"] == raw
