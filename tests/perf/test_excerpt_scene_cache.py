"""大批量搜索、历史帧回收和服务缓存巡检的同机对照。"""

import gc
import tracemalloc
from importlib import import_module
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace
from weakref import ref

import pytest

from drifox_zero.loaders import _service_code

pytestmark = pytest.mark.perf


def measure(label, run, repeat=1):
    samples = []
    for _ in range(9):
        start = perf_counter_ns()
        for _ in range(repeat):
            run()
        samples.append((perf_counter_ns() - start) / repeat / 1000)
    tracemalloc.start()
    try:
        run()
        print(label, "median_us", round(median(samples[2:]), 2), "peak_bytes", tracemalloc.get_traced_memory()[1])
    finally:
        tracemalloc.stop()


def test_search_excerpt():
    excerpt = import_module("plugins.system-context.context_tiers.tool_excerpt").excerpt
    text = "匹配文件: a.py\n" + "12:normal result\n" * 20000 + "13:ERROR late\n"
    assert excerpt(text, "grep", 16).endswith("20002 │ 13:ERROR late")
    measure("grep", lambda: excerpt(text, "grep", 16))


def test_cache_poll(monkeypatch):
    entries = {i: ("", None, float("inf")) for i in range(64)}
    monkeypatch.setattr(_service_code, "_cache", entries)
    measure("poll", _service_code.expire, 1000)
    assert len(entries) == 64


def test_scene_reclamation(qapp):
    from plugins.qt_frontend.widgets.history_frame import FrameStore
    from plugins.qt_frontend.widgets.session_scene import SceneStore

    class Slot:
        pass

    slot = Slot()
    gc.collect()
    enabled = gc.isenabled()
    gc.disable()
    try:
        refs = []
        for _ in range(100):
            frames, scenes = FrameStore(65536), SceneStore()
            frames.put(slot, SimpleNamespace(data=bytes(32768)))
            scenes.put(slot, SimpleNamespace(cost=1, resources=lambda: ()))
            refs.extend((ref(frames), ref(scenes)))
            del frames, scenes
        assert all(owner() is None for owner in refs)
    finally:
        if enabled:
            gc.enable()
        gc.collect()
    assert not any(owner() for owner in refs)


def test_watcher_catchup(tmp_path, monkeypatch):
    import zlib

    from drifox_zero.loaders import live_source
    from tools.eol_guard import write_text_keep_eol

    sources = {}
    for i in range(64):
        path = tmp_path / f"part{i}.py"
        write_text_keep_eol(path, "value = 1\n" * (125000 if i == 63 else 500))
        sources[path] = zlib.compress(path.read_bytes(), 1)
    monkeypatch.setattr(live_source, "_sources", sources)
    assert not live_source.missed_changes()
    measure("watch", live_source.missed_changes)
