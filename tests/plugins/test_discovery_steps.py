"""桌面发现分步执行，配置卡和插件表在确定最终来源之后一起发布。"""

import pytest

from tests.plugins.test_plugin_discovery_cache import _Env, _make_plugin, _make_pm


@pytest.mark.parametrize("safe", [False, True])
def test_cancel_scan_and_restart_with_same_load_order(tmp_path, monkeypatch, safe):
    env = _Env(tmp_path)
    for name in ("z", "a", "m"):
        _make_plugin(env.system, name)
    _make_plugin(env.data / "plugins", "a")
    _make_plugin(env.data / "plugins", "custom")
    activated = []

    def manager():
        pm = _make_pm(env, monkeypatch)
        pm._safe_mode = safe
        monkeypatch.setattr(pm, "_prepare_mcp_imports", lambda: None)
        monkeypatch.setattr(pm, "_schedule_preload_plugin_tools", lambda: None)
        monkeypatch.setattr(pm, "_activate_discovery", lambda p: activated.append((p.name, p.plugin_type)))
        return pm

    pm = manager()
    seen = []
    scan = pm._scan_one_plugin_dir

    def track(path, *args, **kwargs):
        seen.append(path.name)
        return scan(path, *args, **kwargs)

    monkeypatch.setattr(pm, "_scan_one_plugin_dir", track)
    steps = pm.initialize_steps(env.data)
    while not seen:
        next(steps)
    assert seen == ["a"]
    steps.close()
    assert not pm.is_initialized() and not pm._plugins and not activated
    assert not env.cache_file.exists()

    for _ in pm.initialize_steps(env.data):
        assert not pm.is_initialized() and not pm._plugins and not activated
    assert pm.is_initialized()
    cold = list(activated)
    assert cold == (
        [("a", "system"), ("m", "system"), ("z", "system")]
        if safe
        else [("a", "user"), ("m", "system"), ("z", "system"), ("custom", "user")]
    )
    assert env.cache_file.exists() == (not safe)
    assert list(pm.initialize_steps(env.data)) == []

    activated.clear()
    fresh = manager()
    if not safe:
        monkeypatch.setattr(fresh, "_scan_one_plugin_dir", lambda *a, **k: pytest.fail("缓存命中后不应重扫"))
    list(fresh.initialize_steps(env.data))
    assert activated == cold
    assert list(fresh._plugins) == list(pm._plugins)


def test_cancel_cache_replay_does_not_publish_or_rewrite_candidates(tmp_path, monkeypatch):
    env = _Env(tmp_path)
    for name in ("a", "b", "c"):
        _make_plugin(env.system, name)
    activated = []

    def manager():
        pm = _make_pm(env, monkeypatch)
        pm._safe_mode = False
        monkeypatch.setattr(pm, "_prepare_mcp_imports", lambda: None)
        monkeypatch.setattr(pm, "_schedule_preload_plugin_tools", lambda: None)
        monkeypatch.setattr(pm, "_activate_discovery", lambda p: activated.append(p.name))
        return pm

    manager().initialize(env.data)
    snapshot = env.cache_file.read_bytes()
    activated.clear()
    fresh = manager()
    seen = []
    restore = fresh._plugin_info_from_cached

    def track(entry):
        seen.append(entry["name"])
        return restore(entry)

    monkeypatch.setattr(fresh, "_plugin_info_from_cached", track)
    steps = fresh.initialize_steps(env.data)
    while not seen:
        next(steps)
    assert seen == ["a"]
    steps.close()
    assert not fresh._plugins and not activated and not fresh.is_initialized()
    assert fresh._last_scan_signature is None
    assert env.cache_file.read_bytes() == snapshot

    _make_plugin(env.system, "d")
    calls = []
    scan = fresh._directory_signature_steps

    def count():
        calls.append(True)
        return scan()

    monkeypatch.setattr(fresh, "_directory_signature_steps", count)
    list(fresh.initialize_steps(env.data))
    assert activated == ["a", "b", "c", "d"] and len(calls) == 1


@pytest.mark.parametrize("safe", [False, True])
def test_desktop_tool_scan_has_a_single_driver(tmp_path, monkeypatch, safe):
    env = _Env(tmp_path)
    _make_plugin(env.system, "tool")
    scheduled = []

    def manager():
        pm = _make_pm(env, monkeypatch)
        pm._safe_mode = safe
        monkeypatch.setattr(pm, "_prepare_mcp_imports", lambda: None)
        monkeypatch.setattr(pm, "_schedule_preload_plugin_tools", lambda: scheduled.append(pm))
        return pm

    for _ in range(2):
        pm = manager()
        list(pm.initialize_steps(env.data))
        assert pm.is_initialized() and scheduled == []
    sync = manager()
    sync.initialize(env.data)
    assert scheduled == [sync]
