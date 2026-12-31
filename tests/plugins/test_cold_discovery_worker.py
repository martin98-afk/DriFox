"""桌面发现阶段只在调用线程发布候选表，关闭启动壳不等磁盘。"""

import threading
import time

import pytest

from tests.plugins.test_plugin_discovery_cache import _Env, _make_plugin, _make_pm


def _manager(env, monkeypatch, safe):
    pm = _make_pm(env, monkeypatch)
    pm._safe_mode = safe
    monkeypatch.setattr(pm, "_prepare_mcp_imports", lambda: None)
    return pm


def _drain(steps):
    deadline = time.monotonic() + 10
    for delay in steps:
        assert time.monotonic() < deadline
        if delay:
            time.sleep(delay / 1000)


@pytest.mark.parametrize("safe", [False, True])
def test_cold_candidates_publish_on_caller(tmp_path, monkeypatch, safe):
    env = _Env(tmp_path)
    for name in ("b", "a"):
        _make_plugin(env.system, name)
    _make_plugin(env.data / "plugins", "a")
    pm = _manager(env, monkeypatch, safe)
    caller = threading.current_thread()
    scan = pm._scan_one_plugin_dir
    seen, published = [], []

    def record(*args, **kwargs):
        seen.append(threading.current_thread())
        assert not kwargs["activate"]
        return scan(*args, **kwargs)

    def publish(plugin):
        assert threading.current_thread() is caller
        published.append((plugin.name, plugin.plugin_type))

    monkeypatch.setattr(pm, "_scan_one_plugin_dir", record)
    monkeypatch.setattr(pm, "_activate_discovery", publish)
    _drain(pm.initialize_steps(env.data, background=True))
    assert seen and all(thread is not caller for thread in seen)
    assert published == [("a", "system" if safe else "user"), ("b", "system")]
    assert env.cache_file.exists() == (not safe)

    if not safe:
        fresh = _manager(env, monkeypatch, safe)
        monkeypatch.setattr(fresh, "_desktop_candidates", lambda *_: pytest.fail("缓存命中不应启动线程"))
        monkeypatch.setattr(fresh, "_activate_discovery", publish)
        _drain(fresh.initialize_steps(env.data, background=True))
        assert published[:2] == published[2:]


def test_closing_shell_during_slow_read_discards_candidates(tmp_path, monkeypatch):
    env = _Env(tmp_path)
    _make_plugin(env.system, "a")
    _make_plugin(env.system, "b")
    pm = _manager(env, monkeypatch, False)
    started, release = threading.Event(), threading.Event()
    calls = []
    scan = pm._scan_one_plugin_dir

    def slow(*args, **kwargs):
        calls.append(threading.current_thread())
        started.set()
        assert release.wait(5)
        return scan(*args, **kwargs)

    monkeypatch.setattr(pm, "_scan_one_plugin_dir", slow)
    steps = pm.initialize_steps(env.data, background=True)
    try:
        for delay in steps:
            if delay:
                break
        assert started.wait(3)
        assert next(steps) == 4
        steps.close()
        assert calls[0].is_alive()
    finally:
        release.set()
        if calls:
            calls[0].join(3)
    assert len(calls) == 1 and not calls[0].is_alive()
    assert not pm.is_initialized() and not pm._plugins and not env.cache_file.exists()


def test_no_worker_falls_back_to_sliced_discovery(tmp_path, monkeypatch):
    env = _Env(tmp_path)
    _make_plugin(env.system, "a")
    pm = _manager(env, monkeypatch, False)

    def fail(_self):
        raise RuntimeError("thread unavailable")

    monkeypatch.setattr(threading.Thread, "start", fail)
    _drain(pm.initialize_steps(env.data, background=True))
    assert list(pm._plugins) == ["a"]
