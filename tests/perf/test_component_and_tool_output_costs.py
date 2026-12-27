"""插件细项搜索、工具结果入库前处理和消息卡渲染。在同一台机器比较中位数，不设耗时门槛。"""

import json
import tracemalloc
from importlib import import_module
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, run, *, memory=False):
    expected = run()
    durations = []
    for _ in range(11):
        start = perf_counter_ns()
        actual = run()
        durations.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    info = f"{label} median_ms={median(durations):.4f}"
    if memory and not tracemalloc.is_tracing():
        tracemalloc.start()
        try:
            assert run() == expected
            info += f" peak_kib={tracemalloc.get_traced_memory()[1] / 1024:.1f}"
        finally:
            tracemalloc.stop()
    print(info)
    return expected


def test_component_search_index(monkeypatch):
    from plugins.extension_host import component_items as items

    monkeypatch.setattr(items, "_item_index_cache", None)
    root = Path(__file__).resolve().parents[2] / "plugins"

    def measure(components, label):
        folders = {}
        for path in sorted(root.glob("*/*")):
            if path.name in components and path.is_dir():
                folders.setdefault(path.parent, []).append(path.name)
        entries = [(p.name, p, names) for p, names in folders.items()]

        def cold():
            for parser in ("_py_labels", "_md_labels"):
                if fn := getattr(items, parser, None):
                    fn.cache_clear()
            return items.build_item_index(entries, force=True)

        first = _measure(label + " cold", cold)
        index = _measure(label, lambda: items.build_item_index(entries, force=True))
        assert index and first == index
        return index

    index = measure(items._PY_SUBDIRS, "python components")
    assert any(item.id == "tool_normalize" and item.label for item in index["system-context"]["context_tiers"])
    measure(items._MD_SUBDIRS, "markdown components")


def test_tool_component_index(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from plugins.extension_host import component_items as items
    from plugins.extension_host import dependencies

    monkeypatch.setattr(items, "_item_index_cache", None)
    plugins = [f"p{i}" for i in range(250)]
    entries = [(name, tmp_path / name, ["tools"]) for name in plugins]
    regs = [SimpleNamespace(name=f"{name}_t{n}", source=f"plugin:{name}") for name in plugins for n in range(20)]
    registry = SimpleNamespace(list=regs.copy)
    monkeypatch.setattr(dependencies, "schemas", SimpleNamespace(ensure_plugin_tools_loaded=lambda: None))
    monkeypatch.setattr(dependencies, "tools_registry", lambda: registry)
    index = _measure("250 tool plugins", lambda: items.build_item_index(entries, force=True))
    assert list(index) == plugins
    assert all(len(entry["tools"]) == 20 for entry in index.values())


def test_tool_ingest():
    from plugins.conversation_engine.core.context.pipeline import ContextPipeline
    from plugins.conversation_engine.core.context.view import ContextView

    normalize = import_module("plugins.system-context.context_tiers.tool_normalize")
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    output = import_module("plugins.system-context.context_tiers.codex_tool_output")
    log = "   成功 build succeeded, 0 errors  \r\n" * 15000
    sparse = (" " * 2200 + "value\n") + "trailing \n"

    def clean(text):
        normalize._norm_memo.clear()
        return normalize.normalize_text(text)

    try:
        assert _measure("build log", lambda: clean(log)) == "   成功 build succeeded, 0 errors\n" * 15000
        assert _measure("indentation", lambda: clean(sparse)) == " " * 2200 + "value\ntrailing\n"
    finally:
        normalize._norm_memo.clear()
    rows = [{"id": i, "path": f"src/mod-{i}.py", "text": "内容" * 20} for i in range(12000)]
    text = json.dumps(rows, ensure_ascii=False)
    assert _measure("short JSON fields", lambda: shape._load_json(text, 8000)) is None
    # 通过实际 pipeline 串联两层，包含分词统计和消息替换，不进行网络请求和文件持久化。
    chain = [normalize.ToolNormalizeTier(), shape.ToolResultShapeTier()]
    pipeline = ContextPipeline()
    msg = {"role": "tool", "name": "lookup", "tool_call_id": "result", "content": text + " \r\n"}

    def process():
        normalize._norm_memo.clear()
        view = ContextView([msg], stage="ingest")
        return pipeline.run(view, chain).messages[0]["content"]

    try:
        assert _measure("JSON normalize and shape", process) == text + "\n"
    finally:
        normalize._norm_memo.clear()
    clipped = _measure("log diagnostics", lambda: output.truncate_middle(log, 8192))
    assert "tokens truncated" in clipped


def test_tool_output_cards(qapp, monkeypatch):
    from plugins.qt_frontend.widgets import render_helpers as renderer
    from plugins.tool_runtime import toolkit
    from plugins.tool_runtime.toolkit.registry import ToolRegistry
    from plugins.tool_runtime.toolkit.tool_name_mapper import ToolNameMapper

    monkeypatch.setattr(toolkit, "_plugin_tools_loaded", True)
    monkeypatch.setattr(ToolNameMapper, "_alias_snapshot", None)
    monkeypatch.setattr(renderer, "_ICON_HTML_CACHE", {})
    monkeypatch.setattr(renderer, "_ICON_HTML_CACHE_VER", -1)
    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", registry)
    assert registry.register(
        "inspect_item",
        {"function": {"name": "inspect_item", "parameters": {"type": "object"}}},
        source="plugin:bench",
        danger="safe",
        render_mode="inline",
        preview=lambda args: args["path"],
    )
    output = "build > 成功 🦊\\n" * 80000

    def render(**options):
        return renderer.render_tool_block("probe", {"name": "生成"}, output, True, tool_call_id="probe-1", **options)

    assert "data-lazy-body" in _measure("collapsed", lambda: render(collapsed=True), memory=True)
    assert "data-copy" in _measure("expanded body", lambda: render(body_only=True), memory=True)
    assert "data-lazy-body" in _measure("auto collapse", render, memory=True)

    def inline():
        return [renderer.render_tool_block("inspect_item", {"path": f"{i}.py"}, "ok", True) for i in range(100)]

    assert "cm-collapsible" not in _measure("100 inline", inline)[0]
