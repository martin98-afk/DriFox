"""固定回放插件事件、差异预览和工具日志。时间只用于同机比较。"""

from importlib import import_module
from statistics import median
from time import perf_counter_ns

import pytest

from drifox_zero import Context

pytestmark = pytest.mark.perf


def _measure(label, run, *, prepare=lambda: None):
    prepare()
    expected = run()
    samples = []
    for _ in range(9):
        prepare()
        start = perf_counter_ns()
        actual = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    print(f"{label} median_ms={median(samples):.3f}")
    return expected


def test_event_subscriptions():
    def mount():
        ctx = Context()
        try:
            for i in range(1024):
                ctx.on("change", lambda value=i: value, prepend=True)
            return ctx.emit("change")
        finally:
            ctx.dispose()

    assert _measure("prepend, emit and dispose 1024", mount) == list(reversed(range(1024)))
    ctx = Context()
    try:
        for i in range(32):
            ctx.on("tick", lambda value, n=i: value + n)
        rows = _measure("emit 500 x 32", lambda: [ctx.emit("tick", i) for i in range(500)])
        assert rows[-1] == list(range(499, 531))
    finally:
        ctx.dispose()


def test_diff_redraw(qapp):
    from plugins.qt_frontend.widgets.render_helpers import _render_diff_preview, invalidate_render_caches
    from tests.perf.test_diff_highlight_line_cache import _make_diff

    text = _make_diff(498)

    def render():
        return _render_diff_preview(text)

    def reset():
        invalidate_render_caches()

    try:
        cold = _measure("diff cold", render, prepare=reset)
        assert "word-del" in cold and "word-add" in cold
        assert _measure("diff redraw", render) == cold
    finally:
        reset()


def test_normalize_logs():
    tier = import_module("plugins.system-context.context_tiers.tool_normalize")
    samples = {
        "clean": ("INFO: 任务完成\n" * 14000, "INFO: 任务完成\n" * 14000),
        "ansi": ("\x1b[32mOK\x1b[0m: finished\n" * 7000, "OK: finished\n" * 7000),
        "crlf": ("file.txt   \r\n" * 12000, "file.txt\n" * 12000),
        "padding": ("\x00" + " " * 4096 + "done   \n", " " * 4096 + "done\n"),
    }
    try:
        for label, (source, expected) in samples.items():
            run = tier.normalize_text
            assert _measure(label, lambda text=source: run(text), prepare=tier._norm_memo.clear) == expected
    finally:
        tier._norm_memo.clear()
