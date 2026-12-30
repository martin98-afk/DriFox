"""源码基线、聊天页面导航和工具输出。只测 Python 分配，不含输入和 Qt 原生缓冲。"""

import gc
import re
import sys
import tracemalloc
from importlib import import_module
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _memory(run):
    if tracemalloc.is_tracing():
        pytest.skip("已有内存跟踪器")
    gc.collect()
    tracemalloc.start()
    try:
        result = run()
        gc.collect()
        return result, *tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()


def _timed(name, run, count=9):
    samples = []
    for _ in range(count):
        start = perf_counter_ns()
        result = run()
        samples.append((perf_counter_ns() - start) / 1e6)
    output, _, peak = _memory(run)
    assert result == output
    print(f"{name} median_ms={median(samples[2:]):.4f} peak_bytes={peak}")
    return result


def test_cold_sources():
    from drifox_zero.distribution import bundled, root
    from drifox_zero.loaders._source_snapshot import SnapshotStore, pack_source, unpack_source

    paths = set()
    for name, manifest in bundled().items():
        directory = root() / "plugins" / name
        for item in (*manifest.get("reload_paths", {}), "services"):
            base = directory / item
            for path in base.rglob("*.py") if base.is_dir() else (base,):
                if (
                    path.suffix == ".py"
                    and path.is_file()
                    and not path.is_symlink()
                    and path.resolve().is_relative_to(directory)
                ):
                    paths.add(path)
    sources = {path: path.read_bytes() for path in sorted(paths)}
    assert sources

    def scan():
        stores = {name: SnapshotStore() for name in bundled()}
        return [
            stores[path.relative_to(root() / "plugins").parts[0]].store(pack_source(raw))
            for path, raw in sources.items()
        ]

    packed, before, _ = _memory(lambda: list(map(pack_source, sources.values())))
    stored, after, _ = _memory(scan)
    for raw, small, saved in zip(sources.values(), packed, stored, strict=True):
        assert unpack_source(saved) == unpack_source(small) == raw
    print(f"{len(sources)} 份源码，常驻分配 {before} → {after} B")
    assert after < before


def test_template_navigation(qapp):
    from plugins.qt_frontend.widgets.render.web_skeleton import WebSkeleton, navigation_html
    from tests.widgets.test_block_render_v2_live import _build_skeleton_html

    original = _build_skeleton_html()
    doc = WebSkeleton(original)
    assert doc.script_url and doc.inline_html == original
    page = doc.page_html
    start = original.index("<script>", original.index('<div id="content-placeholder"></div>'))
    script = original[start + len("<script>") : original.rindex("</script>")].encode()
    before = sys.getsizeof(script) + sys.getsizeof(page)
    print(f"真实消息模板 {before} → {doc.payload_bytes} B")
    assert doc.payload_bytes < before
    token = '<base href="file:///"><script>window.token="示例"</script>'

    def assemble():
        head = re.search(r"<head\b[^>]*>", page, re.IGNORECASE)
        assert head
        return (page[: head.end()] + token + page[head.end() :]).encode()

    assert _timed("原导航", assemble, 51) == _timed("模板导航", lambda: navigation_html(doc, token), 51)


def test_large_outputs(tmp_path):
    from plugins.tool_runtime.execution.tool_result_persister import ToolResultPersister, _command_failure_preview

    norm = import_module("plugins.system-context.context_tiers.tool_normalize")
    plain = "completed 1234567\r\n" * 65000

    def normalize():
        norm._norm_memo.clear()
        return norm.normalize_text(plain)

    baseline = _timed("原控制码清洗", lambda: norm._CTRL_RE.sub("", plain.replace("\r", "")))
    assert _timed("ASCII 清洗", normalize) == baseline
    norm._norm_memo.clear()
    text = "Command failed\nTraceback\n" + "中文行 12345678\n" * 110000
    assert "Traceback" in _timed("含报错日志", lambda: _command_failure_preview(text, "out"))
    text = "first\n" + "normal item 1234567\n" * 110000
    assert "first\n" in _timed("无报错日志", lambda: _command_failure_preview(text, "out"), 5)
    store = ToolResultPersister("new", app_data_root=tmp_path)
    output = "🦊xyz你好" * 440000
    path, _, peak = _memory(lambda: store._persist({"tool_call_id": "job"}, output))
    expected, _, full_peak = _memory(lambda: store._try_format_content(output).encode())
    assert Path(path).read_bytes() == expected
    print(f"大段工具输出 {len(expected)} B，整段格式化峰值 {full_peak} B，分块写入峰值 {peak} B")
    assert peak < len(expected) // 2
