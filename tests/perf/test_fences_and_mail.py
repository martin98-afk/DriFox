"""试载退订、代码围栏和长回信处理的离屏基准，耗时仅作同机比较。"""

import tracemalloc
from statistics import median
from time import perf_counter_ns

import pytest

from drifox_zero import Context

pytestmark = pytest.mark.perf


def _measure(label, run, expected):
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        actual = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    tracemalloc.start()
    try:
        assert run() == expected
        print(f"{label} median_ms={median(samples[2:]):.3f} peak_bytes={tracemalloc.get_traced_memory()[1]}")
    finally:
        tracemalloc.stop()


def test_large_fences(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _extract_fenced_code, _extract_formulas

    block = "```sh\n" + "if test $value < limit; then echo $value; fi\n" * 20000 + "```"
    message = "示例\n" + block + "\n结束"
    _measure("protect", lambda: _extract_fenced_code(message), ([block], "示例\n\x00F0\x00\n结束"))
    _measure("formula", lambda: _extract_formulas(message), message)


def test_trial_unsubscribe_cost():
    ctx = Context()
    try:
        with ctx._registration() as pending:
            tracemalloc.start()
            try:
                for _ in range(4096):
                    ctx.on("chunk", lambda: 1)()
                assert not pending
                print(f"trial retained_bytes={tracemalloc.get_traced_memory()[0]}")
            finally:
                tracemalloc.stop()
        assert ctx.emit("chunk") == []
    finally:
        ctx.dispose()


def test_long_mail(qapp):
    from plugins.conversation_engine.core.conversation.subagent_quote import extract_quote_meta, visible_reply

    code = "if a < b: print(a)\n" * 20000
    _measure("mail code", lambda: visible_reply(code), code)
    assert visible_reply("a<THINK>hidden</THINK>b") == "ab"
    assert visible_reply("`<think>keep</think>`<think>hidden") == "`<think>keep</think>`"
    body = "输出\n" * 20000
    msg = {"_hook_event": "SubAgentFinished", "content": "子代理任务完成 (thread_id=a, turn_id=b)\n" + body}
    _measure("legacy mail", lambda: extract_quote_meta(msg)["body"], body.strip())
