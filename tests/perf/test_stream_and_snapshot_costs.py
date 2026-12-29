"""只计增量扫描与会话快照。时间仅作同机比较，分配量不包含原始消息。"""

import gc
import tracemalloc
from statistics import median
from time import perf_counter_ns

import pytest

from plugins.qt_frontend.widgets.card_render_core import _svg_stream_prefix
from plugins.qt_frontend.widgets.stream_scan import StreamScan
from plugins.session_storage.store import message_log
from plugins.session_storage.store.session_repository import SessionRepository

pytestmark = pytest.mark.perf
_MIB = 1024 * 1024


@pytest.mark.parametrize(
    ("opening", "row", "closing"),
    [
        ("<svg>\n", '<path d="M1 1L4 5" fill="#abc" />\n' * 8, "</svg>"),
        ("<svg>\n", "<svg><path/></svg>\n" * 10, "</svg>"),
        ("<svg>\n<!--", "<svg><path/></svg>\n" * 10, "--></svg>"),
        ('<svg label=">', "x" * 200, '"></svg>'),
    ],
    ids=["paths", "nested", "comment", "attribute"],
)
def test_stream_diagram_scan(qapp, opening, row, closing, request):
    source = "前言。\n\n" + opening + row * 1000
    prefix = len(source) - 1000 * len(row)
    samples = []
    for _ in range(6):
        state = StreamScan.initial()
        elapsed = 0
        for end in range(prefix, len(source) + 1, len(row)):
            text = source[:end]
            start = perf_counter_ns()
            state = state.advance(text)
            elapsed += perf_counter_ns() - start
        assert state.svg_cut == len(_svg_stream_prefix(source))
        assert state.advance(source + closing).svg_cut == len(source + closing)
        samples.append(elapsed / 1e6)
    print(f"{request.node.callspec.id} 1000 chunks median_ms={median(samples[1:]):.3f}")


@pytest.mark.parametrize("kind", ["light", "complex"])
def test_digest_snapshot_residency(kind):
    if kind == "light":
        messages = [{"role": "assistant", "content": f"答复{i}", "_turn_id": str(i)} for i in range(4096)]
        expected = [message_log.digest({**m, "diff": "补丁"}) for m in messages]
        reused: dict[int, bytes | None] = dict(enumerate(expected))
    else:
        messages = [
            {
                "role": "tool",
                "content": f"回复{i}",
                "arguments": {"list": [{"n": j, "file": str(j)} for j in range(500)]},
            }
            for i in range(200)
        ]
        expected = [message_log.digest(m) for m in messages]
        reused = {}
    cold, append = [], []
    tail = {"role": "user", "content": "追加"}
    extended = [*messages, tail]
    for _ in range(7):
        repo = SessionRepository(None)
        started = perf_counter_ns()
        first = repo._compute_digests("bench", messages, reused)
        middle = perf_counter_ns()
        second = repo._compute_digests("bench", extended, reused)
        end = perf_counter_ns()
        cold.append((middle - started) / 1e6)
        append.append((end - middle) / 1e6)
        assert first == expected and second == [*expected, message_log.digest(tail)]
    repo = SessionRepository(None)
    gc.collect()
    own_trace = not tracemalloc.is_tracing()
    if own_trace:
        tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        assert repo._compute_digests("bench", messages, reused) == expected
        retained = tracemalloc.get_traced_memory()[0] - before
    finally:
        if own_trace:
            tracemalloc.stop()
    print(
        f"{kind} cold_ms={median(cold[1:]):.3f} append_ms={median(append[1:]):.3f} "
        f"retained_mib={retained / _MIB:.3f}"
    )
    # 不能以关闭缓存换取低常驻值。旧版在本机两组均保留了 16 MiB 以上的分配。
    assert all(item is not None for item in repo._digest_snapshot["bench"][0])
    assert retained < 6 * _MIB
