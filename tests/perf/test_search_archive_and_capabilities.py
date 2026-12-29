"""独立测量稀疏能力声明、分块消息查找和归档校验的增量分配。"""

import gc
import tracemalloc
from statistics import median
from time import perf_counter

import orjson
import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.foundation.utils.utils import serialize_for_json
from plugins.qt_frontend.widgets.message_search import MessageSearchIndex, searchable_message_text

pytestmark = pytest.mark.perf


def _measure(label, run):
    samples = []
    for _ in range(6):
        gc.collect()
        start = perf_counter()
        result = run()
        samples.append(1000 * (perf_counter() - start))
        del result
    gc.collect()
    tracemalloc.start()
    try:
        result = run()
        held, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f"{label} median={median(samples[1:]):.3f}ms held={held / 1e6:.3f}MB peak={peak / 1e6:.3f}MB")
    return result


def test_sparse_capability_readers():
    # 复用同一消费方和共同声明，模拟许多相互独立的服务订阅。
    keys = [frozenset(("session.read", f"service.peer-{i}:run")) for i in range(3000)]

    def build():
        registry = CapabilityRegistry()
        return [registry.build_pool(plugin="consumer", host=None, surface="tool", declared=ids) for ids in keys]

    pools = _measure("3000 sparse service views", build)
    registry = pools[0]._registry
    assert len(registry._service_users) == len(keys) + 1
    registry.register("session.read", lambda _: "updated", surface="tool")
    assert all(pool["session.read"] == "updated" for pool in pools)
    registry.clear()


def test_mixed_message_scan():
    text = "中文🐾 LoG text 渲染器 " * 2048
    content = [{"text": text}, {"image": "not text"}, text] * 96
    message = {"role": "tool", "content": content}

    def scan(value):
        index = MessageSearchIndex("log")
        index.add_batch(0, [value])
        return len(index)

    old = _measure("joined scan", lambda: scan({"content": searchable_message_text(message)}))
    assert _measure("multipart scan", lambda: scan(message)) == old == 2048 * 192


def test_archive_list_validation():
    messages = [{"role": "assistant", "content": "会话测试" * 2048} for _ in range(1000)]

    def whole():
        orjson.dumps(messages)
        return messages

    assert _measure("whole validation", whole) is messages
    assert _measure("batch validation", lambda: serialize_for_json(messages)) is messages
