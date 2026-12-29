"""独立工具读取缓存时，另一个工具正在编译。"""

import base64
import marshal
import threading
import tracemalloc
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


@pytest.mark.perf
def test_decode_peak(monkeypatch):
    entries: dict[str, str] = {}
    state = dict(loaded=True, enabled=True, dirty=False, scheduled=False, entries=entries)
    monkeypatch.setattr(_code_cache, "_state", state)
    source, name = "PAYLOAD = " + repr("x" * 4_000_000), "payload.py"
    expected, hit = _code_cache.get_code(source, name)
    assert not hit
    raw = entries[_code_cache._key(source, name)]

    def peak(decode):
        tracemalloc.start()
        try:
            code, hit = decode()
            assert hit and code == expected
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    old = peak(lambda: (marshal.loads(base64.b64decode(raw)), True))
    current = peak(lambda: _code_cache.get_code(source, name))
    print(f"code cache decode peak: old={old / 1e6:.3f} MB current={current / 1e6:.3f} MB")
    assert current < old
