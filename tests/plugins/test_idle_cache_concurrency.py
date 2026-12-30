"""插件检索在并发首次调用、切换版本和回收时的资源生命周期。"""

import weakref
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest

from plugins.tool_runtime.loaders import _deferred_tools as lazy


def test_cold_calls_build_one_resource_per_version(monkeypatch):
    monkeypatch.setattr(lazy, "_track", lambda item: None)
    ready = Barrier(8)
    started, release = Event(), Event()
    calls = []

    @lazy.IdleCache
    def load(version):
        calls.append(version)
        started.set()
        assert release.wait(5)
        return object()

    def query():
        ready.wait(5)
        return load(1)

    with ThreadPoolExecutor(8) as pool:
        jobs = [pool.submit(query) for _ in range(8)]
        try:
            assert started.wait(5)
            # 等其余线程也拿到同一份任务，避免把串行的热命中误当成并发。
            for _ in range(200):
                if load.cache_info().hits == 7:
                    break
                release.wait(0.005)
            assert load.cache_info().hits == 7
        finally:
            release.set()
        assert len({id(task.result()) for task in jobs}) == 1
        assert calls == [1]


@pytest.mark.parametrize("clear", [False, True])
def test_new_version_does_not_wait_for_or_get_replaced_by_old_build(monkeypatch, clear):
    monkeypatch.setattr(lazy, "_track", lambda item: None)
    started, release = Event(), Event()

    @lazy.IdleCache
    def load(version):
        if not started.is_set():
            started.set()
            assert release.wait(5)
        return object()

    with ThreadPoolExecutor(2) as pool:
        old = pool.submit(load, 1)
        try:
            assert started.wait(5)
            if clear:
                load.cache_clear()
            version = 1 if clear else 2
            current = pool.submit(load, version).result(timeout=3)
        finally:
            release.set()
        assert old.result() is not current
        assert load(version) is current


def test_failed_build_can_retry_and_expiry_releases_value_and_key(monkeypatch):
    monkeypatch.setattr(lazy, "_track", lambda item: None)

    class Resource:
        pass

    failed = False

    @lazy.IdleCache
    def load(key):
        nonlocal failed
        if not failed:
            failed = True
            raise ValueError("first")
        return Resource()

    key = Resource()
    with pytest.raises(ValueError, match="first"):
        load(key)
    value_ref, key_ref = weakref.ref(load(key)), weakref.ref(key)
    del key
    assert value_ref() is not None and key_ref() is not None
    load.cache_clear()
    assert value_ref() is None and key_ref() is None
