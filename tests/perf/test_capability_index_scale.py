"""独立合成目录，测首次建索引、高区分度检索和大范围匹配，不依赖模型服务。"""

from statistics import median
from time import perf_counter

import os
import pytest

from plugins.tool_runtime.toolkit.registry import ToolRegistry
from plugins.assistant_hub.tools import tool_search_tools as search


@pytest.mark.perf
@pytest.mark.parametrize("size", [100, 10_000, 100_000])
def test_discovery_scale(monkeypatch, size):
    # 测默认离线实现，独立于运行测试的机器是否配置可选模型。
    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    registry = ToolRegistry()
    api = {"get": registry.get, "version": registry.version, "list": registry.list}
    monkeypatch.setattr(search, "_tool_api", lambda kind: api)

    def register(name, desc):
        fn = {"name": name, "description": desc, "parameters": {"type": "object"}}
        assert registry.register(
            name, {"type": "function", "function": fn}, source="plugin:bench", danger="safe", aliases=["find_" + name]
        )

    with registry.notify_batch():
        for i in range(size - 1):
            register(f"ticket_{i:06}", "查询工单状态")
        register("invoiceLookup", "Find invoice by ID")

    def measure(query, repetitions):
        times = []
        for _ in range(repetitions):
            start = perf_counter()
            result = search._search_impl(mode="discover", queries=[query], top_k=3)
            times.append((perf_counter() - start) * 1000)
            assert result.success and len(result.content) <= 400
            if "发票" in query:
                assert "invoiceLookup" in result.content and "ticket_" not in result.content
            else:
                assert result.content.count("ticket_") == 3
        return median(times)

    search._local_index.cache_clear()
    try:
        cold = measure("请帮我查找发票", 1)
        selective = measure("请帮我查找发票", 25)
        broad = measure("查询工单状态", 5)
        assert search._local_index.cache_info().misses == 1
        print(f"{size} tools, cold {cold:.2f} ms, selective {selective:.3f} ms, broad {broad:.2f} ms")
    finally:
        search._local_index.cache_clear()


@pytest.mark.perf
@pytest.mark.skipif(not os.environ.get("DRIFOX_CAPABILITY_ENCODER"), reason="需要本地多语言句向量模型")
def test_multilingual_dense_retrieval():
    """需要本地 MiniLM 模型。仅凭默认词法和意图原型无法召回这些跨语言表达。"""
    from plugins.tool_runtime.toolkit.capability_index import CapabilityIndex

    rows = {
        "travel": "Find routes between two addresses and estimate travel time.",
        "fx": "Look up exchange rates and currency conversion.",
        "dining": "Search for nearby restaurants and book a table.",
        "rail": "Find train tickets, departure times and railway connections.",
        "budget": "Categorize expenses and calculate monthly budget.",
        "weather": "Weather forecast including precipitation probability, humidity and wind.",
        "support": "查询客户售后工单记录",
    }
    corpus = CapabilityIndex(("tool", key, (), "", desc) for key, desc in rows.items())
    empty = CapabilityIndex([])
    for query, target in [
        ("帮我看看今晚吃饭的地方", "dining"),
        ("人民币换欧元现在划算吗", "fx"),
        ("我想看看这个月钱都花到哪里去了", "budget"),
        ("帮我安排一下两地之间怎样走最快", "travel"),
    ]:
        assert corpus.rank(query, empty)[0] == ("tool", target)
    assert not corpus.rank("查询发票", empty)


@pytest.mark.perf
@pytest.mark.skipif(not os.environ.get("DRIFOX_CAPABILITY_ENCODER"), reason="需要本地多语言句向量模型")
def test_dense_build_in_background():
    from time import sleep

    from plugins.tool_runtime.toolkit.capability_index import CapabilityIndex

    corpus = CapabilityIndex(
        ("tool", f"test{i}", (), "", "Look up exchange rates and currency conversion." if i == 158 else "天气记录")
        for i in range(160)
    )
    empty = CapabilityIndex([])
    assert ("tool", "test159") in corpus.rank("test159", empty)
    deadline = perf_counter() + 30
    while corpus.dense.matrix is None and perf_counter() < deadline:
        sleep(0.02)
    assert corpus.rank("人民币换欧元现在划算吗", empty)[0] == ("tool", "test158")
