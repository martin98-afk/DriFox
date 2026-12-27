"""用本地构造的目录比较后台模型刷新占用，排除网络和缓存文件读写。"""

import gc
import json
import tracemalloc
from statistics import median
from time import perf_counter, thread_time

import pytest

from plugins.conversation_engine.core.modelmeta import models_dev_sync as sync


@pytest.mark.perf
def test_catalog_conversion_peak(monkeypatch):
    providers = {f"服务商 {i}": f"p{i}" for i in range(40)}
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: providers)
    record = {
        "description": "本地模型" * 24,
        "limit": {"context": 8192, "output": 2048},
        "cost": {"input": 1.0, "output": 2.0},
        "modalities": {"input": ["text", "image"], "output": ["text"]},
        "reasoning_options": [{"type": "toggle"}],
    }
    raw = json.dumps(
        {pid: {"models": {f"{pid}/{i}": record for i in range(100)}} for pid in providers.values()},
        ensure_ascii=False,
    ).encode()

    def eager():
        return sync._parse_models_dev_data(sync._decode_provider_catalog(raw, set(providers.values())))

    def convert():
        return sync._parse_models_dev_data(raw)

    assert eager() == convert()
    modes = [("同时展开", eager), ("按需转换", convert)]
    times = {key: [] for key, _ in modes}
    cpu = {key: [] for key, _ in modes}
    for _ in range(10):
        modes.reverse()
        for key, run in modes:
            gc.collect()
            start, work = perf_counter(), thread_time()
            result = run()
            cpu[key].append((thread_time() - work) * 1000)
            times[key].append((perf_counter() - start) * 1000)
            del result
    for name, run in modes:
        gc.collect()
        tracemalloc.start()
        try:
            result = run()
            live, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        print(
            f"{name} P50 {median(times[name]):.2f} ms，线程 CPU {median(cpu[name]):.2f} ms，"
            f"峰值 {peak / 2**20:.2f} MiB，保留 {live / 2**20:.2f} MiB"
        )
        assert len(result[1]) == 4000
        del result
