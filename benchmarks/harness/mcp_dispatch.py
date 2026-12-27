"""本地 MCP 目录基准。真实查询与嵌套审批目标解析，无网络连接和工具副作用。"""

import json
import threading
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from plugins.assistant_hub.tools import tool_search_tools as search
from plugins.tool_runtime.execution.tool_executor import ToolExecutor
from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager, MCPServerConnection
from plugins.tool_runtime.toolkit.registry import ToolRegistry


def measure(label, count, operation, verify, repeats):
    times = []
    result = None
    for _ in range(13):
        start = perf_counter_ns()
        for _ in range(repeats):
            result = operation()
        elapsed = (perf_counter_ns() - start) / repeats / 1e6
        if not verify(result):
            raise AssertionError(f"{label} 返回值不符")
        times.append(elapsed)
    print(json.dumps(dict(case=label, size=count, median_ms=round(median(times[2:]), 6))))


def main():
    registry = ToolRegistry()
    schema = {"type": "function", "function": {"name": "local", "parameters": {"type": "object"}}}
    if not registry.register("local", schema, danger="safe", source="plugin:bench"):
        raise RuntimeError("本地工具注册失败")
    mgr = MCPClientManager.__new__(MCPClientManager)
    mgr._lock = threading.Lock()
    mgr._ephemeral = set()
    mgr._connected = True
    executor = ToolExecutor.__new__(ToolExecutor)
    executor._builtin_tools = cast(Any, SimpleNamespace(_mcp_manager=mgr))
    with patch.object(ToolRegistry, "_instance", registry), patch.object(search, "_tool_api", return_value={}):
        for size in (100, 10000):
            tools = [
                SimpleNamespace(name=f"lookup_{i}", description=f"entry {i}", inputSchema={"type": "object"})
                for i in range(size)
            ]
            conn = MCPServerConnection("docs", {"enabled": True})
            conn.session = cast(Any, object())

            def refresh():
                conn.tools = tools
                return conn.tools

            measure("refresh", size, refresh, lambda r: len(r) == size and r[-1] is tools[-1], 5)
            mgr._connections = {"docs": conn}
            name = f"mcp__docs__{tools[-1].name}"
            ctx = {"services": {"mcp": mgr}}
            repeats = 20 if size == 100 else 2
            measure(
                "search_exact",
                size,
                lambda: search._search_impl(ctx, tool_names=[name]),
                lambda r: r.success and f"## {name}" in r.content and "Parameters:" in r.content,
                repeats,
            )
            measure(
                "nested_target",
                size,
                lambda: mgr.nested_target(name),
                lambda r: r[0]["name"] == name and r[1][1] is conn.session and r[1][2] is tools[-1],
                repeats,
            )
            measure(
                "recover",
                size,
                lambda: executor._try_recover_mcp_prefix(tools[-1].name),
                lambda r: r == name,
                repeats,
            )
            measure("local", size, lambda: executor._try_recover_mcp_prefix("local"), lambda r: r is None, 100)


if __name__ == "__main__":
    main()
