"""独立合成目录，测首次建索引、高区分度检索和大范围匹配，不依赖模型服务。"""

from statistics import median
from time import perf_counter

import os
import pytest

from plugins.tool_backend.toolkit.registry import ToolRegistry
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
    from plugins.tool_backend.toolkit.capability_index import CapabilityIndex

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

    from plugins.tool_backend.toolkit.capability_index import CapabilityIndex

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


@pytest.mark.perf
def test_selective_intersection_matches_full_scoring(monkeypatch):
    """相同目录和排序器，只关闭倒排表跳读，逐项核对候选次序与浮点分数。"""
    from plugins.tool_backend.toolkit.capability_index import CapabilityIndex

    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)

    def entries(kind, size):
        for i in range(size):
            text = "查询工单状态" if i % 2 else "归档状态"
            if i % 5011 == 1:
                text += " 发票 ZX900"
            yield kind, f"item_{i:05}", ("invoiceLookup",) if i == 7 else (), "", text

    local = CapabilityIndex(entries("tool", 30000))
    remote = CapabilityIndex(entries("mcp", 10000))
    original = CapabilityIndex._intersect
    visits = []

    def intersect(postings, positions):
        visits.append((len(postings), len(positions)))
        return original(postings, positions)

    def run(query, strict):
        relevance = {}
        order = local.rank(
            query, remote, strict=strict, relevance=relevance, feedback={("mcp", "item_00001"): 0.3}, use_dense=False
        )
        return order, relevance

    for query, strict in [
        ("查询 ZX900", True),
        ("ZX900 工单", True),
        ("查询发票", False),
        ("query invo", True),
        ("查询 missingword", True),
    ]:
        visits.clear()
        samples = [[], []]
        for i in range(10):
            results = {}
            for mode in (i % 2, 1 - i % 2):
                impl = intersect if mode else lambda postings, positions: postings
                monkeypatch.setattr(CapabilityIndex, "_intersect", staticmethod(impl))
                start = perf_counter()
                results[mode] = run(query, strict)
                samples[mode].append((perf_counter() - start) * 1000)
            assert results[0] == results[1]
        assert visits and all(size > 256 and count < 20 for size, count in visits)
        print(f"{query} scan_ms={median(samples[0]):.4f} selective_ms={median(samples[1]):.4f}")


@pytest.mark.perf
def test_exact_lookup_filters_only_matching_tools(monkeypatch):
    """别名热查只取原名，旧 MCP 适配器仍要遍历名称，但无需逐个进入角色过滤器。"""
    registry = ToolRegistry()
    api = {"get": registry.get, "version": registry.version, "list": registry.list}
    monkeypatch.setattr(search, "_tool_api", lambda kind: api)
    monkeypatch.setattr(search, "normalize_tool_name", lambda s: s)
    tools = []
    with registry.notify_batch():
        for i in range(10000):
            name = f"op_{i}"
            fn = {"name": name, "parameters": {"type": "object"}}
            assert registry.register(
                name, {"function": fn}, aliases=["alias_" + name], danger="safe", source="plugin:test"
            )
            tools.append({"function": {**fn, "name": "mcp__test__" + name}})

    class Service:
        def get_tool_schemas(self, **kw):
            return tools

    checked = []
    ctx = {"services": {"mcp": Service()}, "allow_deferred": lambda name: checked.append(name) or True}
    search._alias_index.cache_clear()
    try:
        for query in ("op_9999", "alias_op_9999", "mcp__test__op_9999"):
            times = []
            target = query.removeprefix("alias_")
            for _ in range(32):
                checked.clear()
                start = perf_counter()
                result = search._search_impl(ctx, tool_names=[query])
                times.append((perf_counter() - start) * 1000)
                assert result.success and f"## {target}\n" in result.content
                assert [n for n in checked if n != "mcp_manage"] == [target]
            print(f"{query} cold_ms={times[0]:.4f} warm_ms={median(times[1:]):.4f}")
        assert search._alias_index.cache_info().misses == 1
    finally:
        search._alias_index.cache_clear()


@pytest.mark.perf
def test_idle_index_memory(monkeypatch):
    """单独运行比较 5 万条元数据的空闲留存。RSS 仅记录，断言使用对象生存期。"""
    import time
    import weakref
    from types import SimpleNamespace

    import psutil

    from plugins.tool_backend.loaders import _deferred_tools as lazy
    from plugins.tool_backend.toolkit.capability_index import CapabilityIndex

    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    monkeypatch.setattr(lazy, "_IDLE_SECONDS", 0.3)
    process = psutil.Process()

    def rows():
        for i in range(50_000):
            yield SimpleNamespace(
                name=f"ticket_{i:06}", description="查询工单状态", schema={}, aliases=(), cn_name="", group="support"
            )

    cache = CapabilityIndex.local
    cache.cache_clear()
    try:
        before = process.memory_info().rss
        index = cache(rows, 1)
        assert len(index.keys) == 50_000 and cache(rows, 1) is index
        used = process.memory_info().rss
        ref = weakref.ref(index)
        del index
        # 其他用例可能已经排了 60 秒的定时器。仅本用例加速时钟后模拟相同的过期检查。
        time.sleep(0.6)
        if ref() is not None and hasattr(cache, "expire"):
            cache.expire(time.monotonic())
        idle = process.memory_info().rss
        print("RSS MiB before / used / idle", [round(n / 1048576, 2) for n in (before, used, idle)])
        if hasattr(cache, "expire"):
            assert ref() is None and not cache.cache_info().currsize
        else:
            assert ref() is not None  # 对照版本
    finally:
        cache.cache_clear()
