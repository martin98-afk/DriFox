"""可单独复测的本地负载，不依赖真实网络或用户插件。"""

import gc
import time
import tracemalloc
from statistics import median

import pytest
from markdown import Markdown

from plugins.conversation_engine.core.modelmeta import models_dev_sync as sync
from plugins.qt_frontend.widgets.card_markdown import new_card_markdown
from tests.plugins.test_plugin_discovery_cache import _Env, _make_plugin, _make_pm
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def test_cold_discovery_caller_time(tmp_path, monkeypatch):
    results = {False: [], True: []}
    gaps = {False: [], True: []}
    for run in range(3):
        for background, samples in results.items():
            # 每轮换路径，避免复用工具入口的进程内版本缓存。
            env = _Env(tmp_path / f"{run}-{background}")
            for i in range(6):
                tools = _make_plugin(env.system, f"sample-{i}") / "tools"
                tools.mkdir()
                write_text_keep_eol(tools / "tool.py", "x = 1\n" * 8000 + "def register(registry): pass\n")
            pm = _make_pm(env, monkeypatch)
            pm._safe_mode = False
            steps = pm._desktop_candidates(background)
            longest = 0.0
            started = time.perf_counter()
            previous = started
            longest_gap = 0.0
            while True:
                begin = time.perf_counter()
                try:
                    delay = next(steps)
                except StopIteration as stop:
                    plugins = stop.value
                    delay = None
                else:
                    plugins = None
                end = time.perf_counter()
                longest = max(longest, end - begin)
                longest_gap = max(longest_gap, end - previous)
                previous = end
                if plugins is not None:
                    assert len(plugins) == 6 and all(item.has_component("tools") for item in plugins)
                    break
                if delay:
                    time.sleep(delay / 1000)
                assert time.perf_counter() - started < 30
            samples.append(longest * 1000)
            gaps[background].append(longest_gap * 1000)
    print(f"6 plugins, median longest next() {median(results[False]):.2f} -> {median(results[True]):.2f} ms")
    print(f"including timer and thread waits {median(gaps[False]):.2f} -> {median(gaps[True]):.2f} ms")


def test_stale_catalog_residency(tmp_path):
    path = tmp_path / "catalog.json"
    models = {
        f"模型-{i}": {
            "context_limit": 32000,
            "cost": {"input": 3.0, "output": 3.0},
            "note": "一段较长的说明文本" * 30,
            "supports_vision": True,
        }
        for i in range(4000)
    }
    sync._save_cache(
        {
            "model_capabilities": models,
            "model_capabilities_partitioned": {"p": models},
            "provider_models": {"p": list(models)},
        },
        path,
    )
    if tracemalloc.is_tracing():
        pytest.skip("已有全局内存跟踪，不能重置调用者的峰值")
    stats = []
    for prepare in (lambda: sync._load_cache(path), lambda: sync._cache_for_refresh(path, False)):
        prepare()
        gc.collect()
        tracemalloc.start()
        try:
            snapshot = prepare()
            stats.append(tracemalloc.get_traced_memory())
        finally:
            tracemalloc.stop()
        assert snapshot is not None
        del snapshot
    print(f"{path.stat().st_size} B catalog, (retained, peak) {stats[0]} -> {stats[1]} B")
    assert stats[1][0] < stats[0][0]


def test_mixed_link_cost():
    text = "说明 **要点**、[文档](https://example.org/a_b) 和 `f(x)`。" * 350
    reference = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html")
    parser = new_card_markdown()
    expected = reference.reset().convert(text)
    assert parser.reset().convert(text) == expected
    medians = []
    for converter in (reference, parser):
        samples = []
        for _ in range(5):
            start = time.perf_counter()
            result = converter.reset().convert(text)
            samples.append((time.perf_counter() - start) * 1000)
            assert result == expected
        medians.append(median(samples))
    print(f"350 mixed links, median {medians[0]:.2f} -> {medians[1]:.2f} ms")
