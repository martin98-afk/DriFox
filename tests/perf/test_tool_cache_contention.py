"""独立工具读取缓存时，另一个工具正在编译。"""

import threading
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

import pytest

from plugins.extension_host.loaders import _code_cache


@pytest.mark.perf
def test_cached_tool_during_compile(monkeypatch):
    state = dict(loaded=True, enabled=True, dirty=False, scheduled=False, entries={})
    monkeypatch.setattr(_code_cache, "_state", state)
    cached = ("VALUE = 1", "ready.py")
    _code_cache.get_code(*cached)
    started, release = threading.Event(), threading.Event()

    def slow_compile(*args):
        started.set()
        release.wait(0.25)
        return compile(*args, dont_inherit=True)

    monkeypatch.setattr(_code_cache, "compile", slow_compile, raising=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_code_cache.get_code, "VALUE = 2", "other.py")
        try:
            assert started.wait(5)
            start = perf_counter()
            code, hit = _code_cache.get_code(*cached)
            elapsed = (perf_counter() - start) * 1000
            print(f"cached tool wait={elapsed:.3f} ms")
            assert hit and code.co_filename == cached[1]
            assert not future.done()
        finally:
            release.set()
        assert not future.result()[1]
