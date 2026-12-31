"""插件编译与定时刷盘交错时，不丢条目或阻塞已命中的读取。"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

from plugins.extension_host.loaders import _code_cache as cache


def test_compile_does_not_hold_lock_across_release(monkeypatch, tmp_path):
    state = dict(loaded=False, enabled=True, dirty=False, scheduled=False, entries={})
    path = tmp_path / "tools.json"
    monkeypatch.setattr(cache, "_state", state)
    monkeypatch.setattr(cache, "_cache_path", lambda: path)
    cache.get_code("a = 1", "ready.py")
    entered = threading.Event()
    release = threading.Event()

    def slow(*args):
        entered.set()
        assert release.wait(5)
        return compile(*args)

    monkeypatch.setattr(cache, "compile", slow, raising=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(cache.get_code, "b = 2", "pending.py")
        try:
            assert entered.wait(5)
            assert pool.submit(cache.get_code, "a = 1", "ready.py").result(timeout=3)[1]
            cache._finish_batch()
            assert not state["loaded"]
        finally:
            release.set()
        assert not pending.result(timeout=5)[1]
    cache._finish_batch()
    assert len(json.loads(path.read_bytes())["entries"]) == 2
    assert cache.get_code("b = 2", "pending.py")[1]
    assert cache.get_code("a = 1", "ready.py")[1]


def test_encoder_handles_chunk_boundaries_and_empty_values(monkeypatch, tmp_path):
    path = tmp_path / "cache.json"
    monkeypatch.setattr(cache, "_cache_path", lambda: path)
    entries = {"工具": "A" * (128 * 1024 - 1) + '"\\中\n', "empty": ""}
    assert cache._write_entries(entries)
    assert json.loads(path.read_bytes())["entries"] == entries
