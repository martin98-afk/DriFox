"""离线测量工具分发，基线和候选以相同脚本和合成参数运行，输出每次操作的中位微秒。"""

import json
import os
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import SimpleNamespace


def measure(action, expected, repeat):
    samples = []
    for _ in range(12):
        start = perf_counter_ns()
        for _ in range(repeat):
            result = action()
        samples.append((perf_counter_ns() - start) / repeat / 1000)
        if result != expected:
            raise RuntimeError("实测结果与预期不符")
    return round(median(samples[1:]), 3)


def run():
    from loguru import logger

    from plugins.tool_runtime import toolkit
    from plugins.tool_runtime.execution.nested_calls import NestedCalls
    from plugins.tool_runtime.execution.tool_call_parser import smart_parse_arguments
    from plugins.tool_runtime.execution.tool_executor import ToolExecutor
    from plugins.tool_runtime.toolkit.registry import ToolRegistry
    from plugins.tool_runtime.toolkit.usage_hint import build_usage_hint

    logger.remove()
    toolkit._plugin_tools_loaded = True
    registry = ToolRegistry.get_instance()
    tools = []
    with registry.notify_batch():
        for i in range(128):
            name = f"op_{i}"
            params = {
                "type": "object",
                "properties": {f"key{n}": {"type": "integer", "minimum": 1} for n in range(10)},
                "required": ["key0"],
            }
            schema = {"type": "function", "function": {"name": name, "parameters": params}}
            if not registry.register(
                name,
                schema,
                aliases=[f"Op{i}"],
                danger="safe",
                source="plugin:bench",
                impl=lambda tool_ctx, **kwargs: str(kwargs["key0"]),
                metadata={"legacy_services": ()},
            ):
                raise RuntimeError("工具未注册")
            tools.append({"function": {"name": name if i % 2 else f"Op{i}"}})

    executor = ToolExecutor(workdir=os.getcwd())
    hooks = SimpleNamespace(has_event_rules=lambda _: False, trigger_event=lambda *a, **kw: [])
    executor._backend = SimpleNamespace(hook_manager=hooks, session_manager=None)
    executor._get_context_usage_info = lambda _: (0, 0)
    executor._resolve_session_workdir = lambda _: "."
    metrics = {}
    for count in (13, 128):
        worker = SimpleNamespace(tools=tools[:count])
        bridge = NestedCalls(worker, "parent", SimpleNamespace(metadata={"nested_tools": {}}))
        metrics[f"visible_{count}_us"] = measure(bridge._visible, {f"op_{i}" for i in range(count)}, 200)

    def invoke():
        result = executor.execute("op_0", {"key0": 42})
        return result.success, result.content

    metrics["dispatch_us"] = measure(invoke, (True, "42"), 100)
    metrics["missing_hint_chars"] = len(build_usage_hint("op_0", ["key0"]))
    malformed = '{"payload":"' + "x" * 32768 + '",broken}'
    metrics["reject_32k_us"] = measure(lambda: smart_parse_arguments(malformed, "op_0"), None, 10)
    trailing = '{"key0":42,}'
    metrics["trailing_comma_recovered"] = smart_parse_arguments(trailing, "op_0") == {"key0": 42}
    metrics["truncated_rejected"] = smart_parse_arguments('{"path":"x","content":"partial', "write") is None
    print(json.dumps(metrics))


if __name__ == "__main__":
    with TemporaryDirectory() as data:
        os.environ.update(DRIFOX_DATA_DIR=data, QT_QPA_PLATFORM="offscreen")
        run()
