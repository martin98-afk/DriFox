"""真实注册、差异预览和历史检索入口。计时仅供同机比较，断言检查输出。"""

from statistics import median
from time import perf_counter_ns

import pytest

from tests.core.test_storage_engine_fast_paths import history as history
from tests.core.test_storage_engine_fast_paths import msg, put

pytestmark = pytest.mark.perf


def _measure(label, run):
    result = run()
    samples = []
    for _ in range(9):
        start = perf_counter_ns()
        result = run()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(samples):.3f}")
    return result


def test_plugin_registration():
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    schemas = {}
    for i in range(500):
        name = f"lookup_{i}"
        params = {
            "type": "object",
            "properties": {
                f"field_{k}": {"type": "string", "description": f"字段 {i} / {k}", "enum": ["on", "off"]}
                for k in range(8)
            },
            "required": ["field_0"],
        }
        schemas[name] = {"type": "function", "function": {"name": name, "parameters": params}}

    def register():
        registry = ToolRegistry()
        with registry.notify_batch():
            for name, schema in schemas.items():
                assert registry.register(name, schema, source="plugin:bench", danger="safe")
        return registry

    registry = _measure("register 500 tools", register)
    assert registry.schemas() == list(schemas.values())
    before = registry.snapshot()

    def reload():
        return registry.replace_plugin_tools("bench", before, before, None)

    assert _measure("publish 500 tools", reload) == before


def test_review_large_patch(qapp):
    from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator

    patch = "--- a/demo.py\n+++ b/demo.py\n" + "".join(
        f"@@ -{i},3 +{i},3 @@ test\n context\n-    old({i})\n+    new({i})\n end\n" for i in range(1, 20001, 4)
    )
    html = _measure("review 25000 lines", lambda: DiffHtmlGenerator.generate_html_report(patch, light=False))
    assert "new(19997)" in html and "old(1)" in html


def test_inline_diff(qapp):
    from plugins.qt_frontend.widgets.render_helpers import _render_diff_preview

    patch = "--- a/demo.py\n+++ b/demo.py\n@@ -1,245 +1,245 @@\n" + "".join(
        f"-    row_{i} = transform(value, mode='slow')\n+    row_{i} = transform(value, mode='fast')\n"
        for i in range(245)
    )
    expected = _render_diff_preview(patch)
    assert _measure("repeat 245 edits", lambda: _render_diff_preview(patch)) == expected
    assert "word-del" in expected and "word-add" in expected


@pytest.mark.parametrize("count", [3, 160])
def test_older_search_hits(history, count):
    # 让不同数量的命中都远离最新消息，避免只测到尾部探测。
    early = [msg(f"release checklist {i}") for i in range(count)]
    tail = [msg(f"unrelated followup {i}") for i in range(4000)]
    put(history, "old", early + tail)

    def run():
        return history.search_session_content("checklist", session_ids=["old"])

    hits = _measure(f"search {count} matches before 4000 messages", run)
    assert len(hits) == 1 and hits[0]["message_index"] == count - 1


def test_authorized_plugin_overview(monkeypatch):
    from plugins.tool_runtime.toolkit.capability_overview import overview
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", registry)
    tools = [{"name": f"tool_{i}", "description": f"读取文件 {i} 的内容"} for i in range(5000)]
    with registry.notify_batch():
        for i, fn in enumerate(tools):
            registry.register(fn["name"], {}, source="plugin:bench", danger="safe", group=f"操作组{i % 10}")
    summary = _measure("overview 5000 grouped", lambda: overview(tools, (), ()))
    assert all(f"操作组{i}" in summary for i in range(10))
    registry.clear()
    assert "读取文件的内容" in _measure("overview 5000 descriptions", lambda: overview(tools, (), ()))


@pytest.mark.parametrize("count", [20, 160])
def test_repeated_search_candidates(history, count):
    # 索引能命中所有三元组，但真实正文没有连续的完整短语。
    repeated = [msg(f"abc bcd cde def {i}") for i in range(count)]
    put(history, "duplicates", [msg("abcdef")] + repeated * (4000 // count))
    hits = _measure(
        f"verify 4000 candidates ({count} distinct)",
        lambda: history.search_session_content("abcdef", session_ids=["duplicates"]),
    )
    assert len(hits) == 1 and hits[0]["message_index"] == 0
