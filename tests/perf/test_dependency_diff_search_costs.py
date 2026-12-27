"""固定输入，计时不包括数据准备。用 -s 查看中位数，不设跨机时限。"""

from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, run):
    expected = run()
    samples = []
    for _ in range(11):
        start = perf_counter_ns()
        actual = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    print(f"{label} median_ms={median(samples):.3f}")
    return expected


@pytest.mark.parametrize("count", (8, 1024))
def test_set_dependencies(count):
    from drifox_zero.capabilities.injection import _Handle
    from drifox_zero.capabilities.registry import CapabilityRegistry

    reg = CapabilityRegistry()
    ids = tuple(f"service.files:part{i}" for i in range(count * 2))
    pool = reg.build_pool(plugin="editor", declared=ids, surface="tool", host=None)
    required, extra = ids[:count], ids[count:]
    optional = (*extra, *required[::2])

    def cycle():
        handle = pool.inject(required, lambda ready: pytest.fail("未发布"), optional=optional)
        assert isinstance(handle, _Handle)
        handle.reconfigure(pool, extra, optional=ids)
        state = handle.snapshot()
        handle()
        return state

    try:
        state = _measure(f"inject + reconfigure {count}+{count}", cycle)
        assert tuple(state["required"]) == extra and tuple(state["optional"]) == required
        assert state["status"] == "waiting" and not reg._effects
    finally:
        reg.clear()


def test_diff_rows(qapp):
    from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator

    patch = "".join(
        f"--- a/{i}.txt\n+++ b/{i}.txt\n@@ -1,10000 +1,10000 @@\n" + "-旧内容\n+新内容\n" * 10000 for i in range(3)
    )
    files = _measure("parse diff 60000 changes", lambda: DiffHtmlGenerator._parse_diff(patch))
    assert len(files) == 3 and all(item["additions"] == item["deletions"] == 10000 for item in files)
    html = _measure("review HTML", lambda: DiffHtmlGenerator.generate_html_report(patch, light=False))
    assert "<output>1</output>" in html and "2.txt" in html


def test_broad_rank(monkeypatch):
    from plugins.tool_runtime.toolkit.capability_index import CapabilityIndex

    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    local = CapabilityIndex(("tool", f"ticket_{i}", (), "client", f"查询工单状态 记录 {i % 80}") for i in range(12000))
    remote = CapabilityIndex([("mcp", "lookup", (), "", "search ticket")])

    def search():
        relevance = {}
        order = local.rank("查询工单状态", remote, relevance=relevance)
        return order, relevance

    order, relevance = _measure("12000 tools + MCP", search)
    assert len(order) == len(relevance) == 12001
    assert [key for key in order if key[0] == "tool"] == local.keys


def test_stream_arguments(monkeypatch):
    from tests.plugins.test_stream_sink_content_batch import _Ctx, _load

    mod = _load()
    sink = mod.OpenAIChatStreamSink()
    # 保持相同进度帧和分包，避免计时抖动改变预览负载。
    monkeypatch.setattr(mod, "should_emit_progress", lambda previous, size, *_: not previous or size - previous >= 8192)
    piece = "附加内容🦊abcdefghijk"
    events = [
        mod.StreamEvent(type="tool_call_begin", tool_call_id="a", name="write", index=0),
        mod.StreamEvent(type="tool_args_delta", index=0, text='{"path":"文件","content":"'),
        *[mod.StreamEvent(type="tool_args_delta", index=0, text=piece)] * 6000,
        mod.StreamEvent(type="tool_args_delta", index=0, text='"}'),
        mod.StreamEvent(type="finish", finish_reason="tool_calls"),
    ]

    def run():
        ctx = _Ctx()
        assert sink.consume(events, ctx) == (True, False)
        return ctx.current_tool_calls["a"]["function"]["arguments"], ctx.emitted

    raw, signals = _measure("6000 tool argument deltas", run)
    assert raw == '{"path":"文件","content":"' + piece * 6000 + '"}'
    assert signals[-1][1][-1]["_args_len"] == len(raw)
