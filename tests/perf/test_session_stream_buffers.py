"""会话未结束时，测量供新前端接管的正文和推理缓冲。"""

import tracemalloc
from statistics import median
from time import perf_counter

import pytest

from plugins.conversation_engine.core.conversation.runtime import SessionStream


@pytest.mark.perf
def test_live_buffer():
    stream = SessionStream()

    def generate():
        stream.clear()
        for i in range(60000):
            stream.append("reasoning" if i % 3 == 0 else "text", f"段{i}")

    samples = []
    for _ in range(5):
        start = perf_counter()
        generate()
        samples.append((perf_counter() - start) * 1000)
    stream.clear()
    tracemalloc.start()
    try:
        generate()
        retained = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    read = []
    snapshot = {}
    for _ in range(21):
        start = perf_counter()
        snapshot = stream.snapshot()
        read.append((perf_counter() - start) * 1000)
    assert snapshot["text"] == "".join(f"段{i}" for i in range(60000) if i % 3)
    assert snapshot["reasoning"] == "".join(f"段{i}" for i in range(0, 60000, 3))
    print(f"append_ms={median(samples):.2f} retained={retained} snapshot_ms={median(read):.3f}")
