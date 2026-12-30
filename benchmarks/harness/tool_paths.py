"""本地工具热路径。临时源码和独立注册表，校验返回内容后统计中位耗时。"""

import json
from importlib import import_module
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from plugins.tool_backend.toolkit import compact_tool_schemas
from plugins.tool_backend.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol


def measure(name, task, check, repeat=1):
    samples = []
    for _ in range(12):
        start = perf_counter_ns()
        for _ in range(repeat):
            result = task()
        elapsed = (perf_counter_ns() - start) / repeat / 1e6
        if not check(result):
            raise RuntimeError(f"{name} 验收失败")
        samples.append(elapsed)
    print(json.dumps({"case": name, "median_ms": round(median(samples[1:]), 6)}))


def main():
    ft = import_module("plugins.system-core.tools.file_tools")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        ctx = {"workdir": tmp, "session_id": "bench"}
        source = "".join(f"def op_{i}():\n    return {i}\n" for i in range(2500))
        write_text_keep_eol(root / "ops.py", source)
        write_text_keep_eol(root / "log.txt", "steady\n" * 150000 + "target_id=47\n" + "steady\n" * 150000)
        for i in range(300):
            write_text_keep_eol(root / f"part{i:03}.py", f"key = {i}\n" * 100)

        def lookup():
            outline = ft._read_impl(ctx, path="ops.py", mode="outline")
            body = ft._read_impl(ctx, path="ops.py", mode="symbols", symbols=["op_2499"])
            return outline, body

        def verify(pair):
            outline, body = pair
            return (
                outline.success
                and "4999-5000 op_2499" in outline.content
                and body.success
                and body.data["ref"]
                and body.content.endswith("return 2499")
            )

        measure("outline_symbols", lookup, verify)
        measure(
            "sparse_grep",
            lambda: ft._grep_impl(ctx, path="log.txt", pattern="target_id"),
            lambda r: r.success and "150001:target_id=47" in r.content and r.data["refs"]["log.txt"],
        )
        measure(
            "tree_grep",
            lambda: ft._grep_impl(ctx, include="part*.py", pattern="key = 299"),
            lambda r: r.success and r.content.count(":key = 299") == 100 and r.data["refs"]["part299.py"],
        )
        measure(
            "anchored_tree_grep",
            lambda: ft._grep_impl(ctx, include="part*.py", pattern="^key = 299$"),
            lambda r: r.success and r.content.count(":key = 299") == 100 and r.data["refs"]["part299.py"],
        )
        measure(
            "late_page",
            lambda: ft._read_impl(ctx, path="log.txt", startline=150001, endline=150010),
            lambda r: r.success and r.data["next_startline"] == 150011 and r.data["text"].startswith("target_id=47"),
        )

    registry = ToolRegistry.get_instance()
    for size in (100, 10000):
        with registry.notify_batch():
            for i in range(len(registry.list()), size):
                name = f"op_{i}"
                schema = {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
                if not registry.register(name, schema, source="plugin:bench", danger="safe"):
                    raise RuntimeError("注册失败")
        single = [registry.get("op_0").schema]
        measure(f"compact_one_of_{size}", lambda: compact_tool_schemas(single), lambda result: result == single, 100)
        subset = [registry.get(f"op_{i}").schema for i in range(13)]
        measure(f"compact_13_of_{size}", lambda: compact_tool_schemas(subset), lambda result: result == subset, 100)


if __name__ == "__main__":
    main()
