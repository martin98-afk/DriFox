"""插件依赖、代码渲染、工具输出和长会话搜索。只报告同机中位数，不用墙钟时间作断言。"""

from statistics import median
from time import perf_counter_ns

import pytest

from tests.core.test_storage_engine_fast_paths import history as history
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def _measure(label, action):
    expected = action()
    samples = []
    for _ in range(11):
        start = perf_counter_ns()
        actual = action()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    print(f"{label} median_ms={median(samples):.3f}")
    return expected


def test_vendor_dependencies(tmp_path):
    from drifox_zero import deps_loader

    root = tmp_path / "deps"
    platform = root / deps_loader.current_platform_key()
    platform.mkdir(parents=True)
    for i in range(120):
        parent = platform if i % 2 else root
        (parent / f"vendor_{i}").mkdir()
        info = parent / f"vendor_{i}-2.0.dist-info"
        info.mkdir()
        write_text_keep_eol(info / "METADATA", "Version: 2.0\n")
    manifest = {"dependencies": {"pip": {"default": [f"vendor-{i}>=2" for i in range(6)]}}}
    assert _measure("deps_paths", lambda: deps_loader.deps_paths(tmp_path)) == [platform, root]
    assert _measure("missing_pip_deps", lambda: deps_loader.missing_pip_deps(tmp_path, manifest)) == []


def test_paired_preview(qapp):
    from plugins.qt_frontend.utils import diff_highlight
    from plugins.qt_frontend.widgets.render_helpers import _render_diff_preview

    changes = ["--- a/task.py", "+++ b/task.py", "@@ -1,200 +1,200 @@"]
    for i in range(200):
        changes.extend((f"-    result_{i} = load(path_{i}, {i})", f"+    result_{i} = read(path_{i}, {i}, raw=True)"))
    patch = "\n".join(changes)

    def render():
        return _render_diff_preview(patch)

    def first_render():
        diff_highlight._highlight_code_line_cached.cache_clear()
        return render()

    try:
        html = _measure("diff cold", first_render)
        assert html.count('class="word-del"') == 400
        assert _measure("diff warm", render) == html
    finally:
        diff_highlight._highlight_code_line_cached.cache_clear()


@pytest.mark.parametrize("count", (2, 192, 800))
def test_older_matches(history, count):
    from tests.core.test_storage_engine_fast_paths import msg, put

    prefix = [msg(f"marker {i}") for i in range(count)]
    tail = [msg(f"later {i}") for i in range(4000)]
    put(history, "old", prefix + tail)
    engine = history._session_store

    def search():
        return engine.search_session_content("marker", session_ids=["old"], limit=1)

    hits = _measure(f"search {count} older matches", search)
    assert hits is not None and [hit["message_index"] for hit in hits] == [count - 1]


def test_code_blocks(qapp):
    from plugins.qt_frontend.capabilities.web_markdown import markdown_html
    from plugins.qt_frontend.widgets import markdown_block_viewer as blocks

    snippets = [f"def f_{i}(x):\n    return x < {i}  # 条件\n" for i in range(32)]
    document = "\n\n".join(f"```python\n{code}```" for code in snippets)

    def native():
        blocks._CODE_HIGHLIGHT_CACHE.clear()
        return [blocks._highlight_inner_cached(code, "python") for code in snippets]

    try:
        assert all(_measure("Qt 32 snippets", native))
        assert _measure("Web 32 snippets", lambda: markdown_html(document)).count("data-copy-code") == 32
    finally:
        blocks._CODE_HIGHLIGHT_CACHE.clear()


def test_shape_tool_json():
    import json
    from importlib import import_module

    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    rows = [{"id": i, "name": f"文件 {i}", "ok": i % 2 == 0} for i in range(2500)]
    source = json.dumps({"payload": "x" * 12000, "rows": rows}, ensure_ascii=False)

    def project():
        return shape.shape_json_with_save(source, lambda _: "log.txt")

    result = _measure("shape 2500 rows with one long value", project)
    assert result is not None
    parsed = json.loads(result)
    assert parsed["rows"] == rows and "log.txt" in parsed["payload"]


@pytest.mark.parametrize(
    "line", ("[INFO] 04:32:19.2 Reading group 89744923 85492 1234 workspace\n", "    normal item\n")
)
def test_tool_log(line):
    from importlib import import_module

    mod = import_module("plugins.system-context.context_tiers.codex_tool_output")
    text = line * 12000 + "ERROR could not read file\n" + line * 12000
    result = _measure(f"log {len(text)} chars", lambda: mod.truncate_middle(text, 10000))
    assert "12001 │ ERROR could not read file" in result


def test_persisted_preview(tmp_path):
    from plugins.tool_runtime.execution.tool_result_persister import ToolResultPersister

    store = ToolResultPersister("preview", app_data_root=tmp_path)
    source = "    工作日志 一二三四五六七八九十\n" * 100000

    def preview():
        return store._render_persisted_block(len(source), "result.txt", source)

    result = _measure("plain log preview", preview)
    assert source.encode("utf-8")[:2000].decode("utf-8", "replace") in result
