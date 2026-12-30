"""隔离测量插件源码分析、流式正文落段和长会话快照合并。耗时仅作同机对照。"""

import ast
import tracemalloc
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import pytest

from drifox_zero.loaders import _ast_guard
from plugins.conversation_engine.core.conversation.message_merge import merge_worker_messages
from plugins.qt_frontend.widgets.render import block_render
from plugins.qt_frontend.widgets.render.blocks import RenderCtx

pytestmark = pytest.mark.perf


def _measure(label, run):
    expected = run()
    samples = []
    for _ in range(11):
        start = perf_counter_ns()
        result = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert result == expected
    print(f"{label} median={median(samples):.3f} ms")
    return expected


def test_plugin_sources():
    paths = sorted((Path(__file__).resolve().parents[2] / "plugins").glob("*/tools/*.py"))
    sources = [p.read_text(encoding="utf-8-sig") for p in paths]
    parsed = [ast.parse(text) for text in sources]
    expected = [_ast_guard.analyze_tree(tree, {"register"}) for tree in parsed]

    def analyze():
        return [_ast_guard.analyze_tree(tree, {"register"}, text) for tree, text in zip(parsed, sources, strict=True)]

    assert _measure(f"{len(paths)} tools files, AST", analyze) == expected
    assert (
        _measure(
            "parse + analyze",
            lambda: [_ast_guard.analyze_tree(ast.parse(text), {"register"}, text) for text in sources],
        )
        == expected
    )


def test_stream_segments(qapp):
    ctx = RenderCtx(streaming=True)
    paragraphs = [f"第 {i} 段。这里是回复正文，包含中文、English 和数字 {i * 13}。🦊\n\n" for i in range(500)]
    bullets = [f"- 统计文件 {i} 个\n- 分析项目 {i * 3} 项。\n\n" for i in range(500)]
    mixed = [f"第 {i} 段。**强调** 和 `value_{i}`，参见 [文档](https://example.org)。\n\n" for i in range(200)]
    for label, inputs in (("plain", paragraphs), ("list", bullets), ("inline", mixed)):
        result = _measure(
            f"{len(inputs)} {label}", lambda: [block_render._render_text_block(text, ctx, True, 0) for text in inputs]
        )
        assert all(html and count == 0 for html, count in result)


@pytest.mark.parametrize("size", [0, 16384])
def test_worker_merge(size):
    history = []
    for i in range(400):
        history.extend(
            [
                {"role": "user", "content": f"读取文件 {i}", "_turn_id": str(i)},
                {"role": "assistant", "tool_calls": [{"id": str(i), "function": {"name": "read", "arguments": "{}"}}]},
                {"role": "tool", "content": f"结果 {i} " + "x" * size, "tool_call_id": str(i)},
                {"role": "assistant", "content": f"答复 {i}"},
            ]
        )
    current = [dict(msg) for msg in history]
    current[-1]["elapsed"] = 1.5
    current.append({"role": "user", "content": "插话"})
    incoming = [*history, {"role": "assistant", "content": "结束"}]

    def merge():
        return merge_worker_messages(incoming, current)

    result = _measure(f"{len(history)} messages, tool size={size}", merge)
    assert result == [*current[:-1], incoming[-1], current[-1]]
    assert "elapsed" not in history[-1]
    tracemalloc.start()
    try:
        merge()
        print(f"merge peak={tracemalloc.get_traced_memory()[1] / 1024:.1f} KiB")
    finally:
        tracemalloc.stop()


def test_long_plain(qapp):
    ctx = RenderCtx(streaming=True)
    for prefix in ("", "- "):
        sep = "\n" if prefix else "\n\n"
        source = sep.join(f"{prefix}第 {i} 项，中文 English 123。  " for i in range(1500))
        expected = block_render._thread_markdown().reset().convert(source)
        assert _measure(f"plain {prefix!r}", lambda: block_render._convert(source, ctx)) == expected


def test_analysis_turnover(monkeypatch, tmp_path):
    guard = _ast_guard
    monkeypatch.setattr(guard, "_guard_cache", {})
    monkeypatch.setattr(
        guard, "_disk_cache_state", dict(guard._disk_cache_state, loaded=True, enabled=False, entries={})
    )
    monkeypatch.setattr(guard, "_schedule_flush", lambda: None)
    path = tmp_path / "entry.py"
    sources = [f"def register(registry):\n    return {i}\n" for i in range(480 + 12 * 3)]

    def load(source):
        return guard.guard_plugin_source(source, path, plugin_dir=tmp_path)[0].ok

    for source in sources[:480]:
        assert load(source)
    versions = iter(sources[480:])
    misses = 0
    analyze = guard._analyze_source

    def track(source, names):
        nonlocal misses
        misses += 1
        return analyze(source, names)

    monkeypatch.setattr(guard, "_analyze_source", track)

    def reload_batch():
        assert all(load(next(versions)) for _ in range(3))
        return sum(load(source) for source in sources[320:480])

    assert _measure("3 updates + 160 revisits", reload_batch) == 160
    print(f"retained analyses={len(guard._guard_cache)} misses={misses}")
    assert misses == len(sources) - 480
