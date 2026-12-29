"""同机比较长消息处理和事件链的短时内存占用。"""

import gc
import tracemalloc
from statistics import median
from timeit import repeat

import pytest

from drifox_zero import Context

pytestmark = pytest.mark.perf


def _measure(label, run, expected):
    assert run() == expected
    ms = median(repeat(run, number=3, repeat=7)) * 1000 / 3
    gc.collect()
    gc.disable()
    tracemalloc.start()
    try:
        assert run() == expected
        print(f"{label} {ms:.4f} ms, peak {tracemalloc.get_traced_memory()[1]} bytes")
    finally:
        tracemalloc.stop()
        gc.enable()
        gc.collect()


def test_large_messages(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _normalize_table_blocks
    from plugins.session_storage.utils.session_preview import get_reply_preview

    source = "```sh\n" + "cat input | grep -v pattern\n" * 20000 + "```"
    _measure("table", lambda: _normalize_table_blocks(source), source)
    plain = "输出结果  继续处理\n" * 20000
    _measure("preview", lambda: get_reply_preview(plain), ("输出结果 继续处理 " * 10) + "...")


@pytest.mark.parametrize("subscribed", [False, True])
def test_cascade_payloads(subscribed):
    ctx = Context()
    if subscribed:
        ctx.on("run", lambda data, proceed: proceed())

    def burst():
        for _ in range(256):
            ctx.cascade("run", bytearray(16384), int)

    try:
        _measure(f"cascade {subscribed}", burst, None)
    finally:
        ctx.dispose()
