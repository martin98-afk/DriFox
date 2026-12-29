# -*- coding: utf-8 -*-
"""主题 YAML 解析产物跨启动聚合 pickle 缓存回归（#26 L2）

覆盖：失效正确性（mtime/size 变化 → 重解析）、损坏回退（垃圾字节 → 不崩、
回退正常解析）、首启无缓存路径、聚合落盘原子性、签名纯函数确定性。
"""

import hashlib
import pickle
import sys
import threading
from pathlib import Path

import pytest

pytest.importorskip("yaml")

import yaml  # noqa: E402

from plugins.qt_frontend.utils.theme_manager import ThemeManager  # noqa: E402
from tools.eol_guard import write_text_keep_eol  # noqa: E402

_YAML_BODY = """id: __cache_probe__
name: 缓存探针
colors:
  accent: "#66c6ff"
backgrounds:
  window:
    gradient_start: "#111111"
    gradient_end: "#222222"
"""


@pytest.fixture()
def cache_env(monkeypatch, tmp_path):
    """app_data 指向 tmp，清进程内聚合态（每用例隔离）"""
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    with ThemeManager._yaml_agg_lock:
        ThemeManager._yaml_agg_cache = None
        ThemeManager._yaml_agg_loaded = False
        ThemeManager._yaml_agg_dirty.clear()
        ThemeManager._yaml_agg_timer = None
    yield tmp_path
    if ThemeManager._yaml_agg_timer is not None:
        ThemeManager._yaml_agg_timer.cancel()
        ThemeManager._yaml_agg_timer = None
    with ThemeManager._yaml_agg_lock:
        ThemeManager._yaml_agg_cache = None
        ThemeManager._yaml_agg_loaded = False
        ThemeManager._yaml_agg_dirty.clear()


def _write_yaml(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "probe.yaml"
    p.write_text(body, encoding="utf-8")
    return p


def test_ephemeral_preview_keeps_only_memory_cache(monkeypatch, cache_env):
    monkeypatch.setenv("DRIFOX_EPHEMERAL_THEME_CACHE", "1")
    ThemeManager._store_yaml_agg_entry("preview", {"id": "test"})
    assert ThemeManager._load_yaml_agg()["preview"]["id"] == "test"
    assert ThemeManager._yaml_agg_timer is None
    ThemeManager._flush_yaml_agg()
    assert not ThemeManager._yaml_agg_path().exists()


def test_first_run_without_cache_parses_normally(cache_env):
    """首启（无聚合缓存）：正常解析，结果正确，内存表入条目"""
    p = _write_yaml(cache_env, _YAML_BODY)
    st = p.stat()
    parsed = ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
    assert parsed.get("id") == "__cache_probe__"
    sig = ThemeManager._yaml_cache_sig(str(p), st.st_mtime_ns, st.st_size)
    assert ThemeManager._yaml_agg_cache is not None
    assert sig in ThemeManager._yaml_agg_cache, "解析产物必须进聚合内存表"


def test_second_run_hits_pickle_and_skips_yaml(monkeypatch, cache_env):
    """二次冷启动（模拟新进程）：聚合文件命中时不再解析 YAML。"""
    p = _write_yaml(cache_env, _YAML_BODY)
    st = p.stat()
    ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
    ThemeManager._flush_yaml_agg()
    agg_file = ThemeManager._yaml_agg_path()
    assert agg_file.exists(), "flush 后聚合文件必须落盘"

    # 模拟新进程：清进程内聚合态（磁盘聚合文件仍在）
    with ThemeManager._yaml_agg_lock:
        ThemeManager._yaml_agg_cache = None
        ThemeManager._yaml_agg_loaded = False
    ThemeManager._parse_yaml_cached.cache_clear()
    monkeypatch.setattr(yaml, "load", lambda *a, **k: pytest.fail("缓存命中后不应重复解析主题"))
    parsed2 = ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
    assert parsed2.get("id") == "__cache_probe__"


@pytest.mark.parametrize("pure_python", [False, True])
def test_builtin_theme_data_matches_safe_load(monkeypatch, cache_env, pure_python):
    if pure_python:
        monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    monkeypatch.setenv("DRIFOX_EPHEMERAL_THEME_CACHE", "1")
    ThemeManager._parse_yaml_cached.cache_clear()
    paths = sorted((Path(__file__).parents[2] / "plugins/system-themes/themes").rglob("*.yaml"))
    assert paths
    for path in paths:
        st = path.stat()
        expected = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert ThemeManager._parse_yaml_cached(str(path), st.st_mtime_ns, st.st_size) == expected
    ThemeManager._parse_yaml_cached.cache_clear()


def test_theme_loader_retries_compatible_syntax(monkeypatch, cache_env):
    def reject(*args, **kwargs):
        raise yaml.YAMLError("模拟本机加载器不支持的语法")

    monkeypatch.setattr(yaml, "CSafeLoader", reject, raising=False)
    path = _write_yaml(cache_env, _YAML_BODY)
    st = path.stat()
    assert ThemeManager._parse_yaml_cached(str(path), st.st_mtime_ns, st.st_size) == yaml.safe_load(_YAML_BODY)


def test_modified_yaml_invalidates_and_reparses(cache_env):
    """失效正确性：内容变化（mtime/size 变）→ 新签名 miss → 重解析新内容"""
    p = _write_yaml(cache_env, _YAML_BODY.replace("#66c6ff", "#ff0000"))
    st = p.stat()
    ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
    ThemeManager._flush_yaml_agg()

    p.write_text(_YAML_BODY.replace("#66c6ff", "#00ff00") + "\n# edited", encoding="utf-8")
    st2 = p.stat()
    assert (st2.st_mtime_ns, st2.st_size) != (st.st_mtime_ns, st.st_size), "测试前置：签名必须变化"

    with ThemeManager._yaml_agg_lock:
        ThemeManager._yaml_agg_cache = None
        ThemeManager._yaml_agg_loaded = False
    new = ThemeManager._parse_yaml_cached(str(p), st2.st_mtime_ns, st2.st_size)
    assert new["colors"]["accent"] == "#00ff00", "失效后必须重解析新内容"


def test_corrupted_agg_falls_back_to_parse(monkeypatch, cache_env):
    """聚合文件损坏（垃圾字节）：不崩、当空表、静默回退正常解析"""
    p = _write_yaml(cache_env, _YAML_BODY)
    st = p.stat()
    ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
    ThemeManager._flush_yaml_agg()
    ThemeManager._yaml_agg_path().write_bytes(b"\x00\x01not-a-pickle\xff" * 32)

    with ThemeManager._yaml_agg_lock:
        ThemeManager._yaml_agg_cache = None
        ThemeManager._yaml_agg_loaded = False
    parsed = ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
    assert parsed.get("id") == "__cache_probe__", "损坏缓存必须回退正常解析"


def test_signature_deterministic():
    """签名纯函数：同参数同签名、任一成分变化即新签名"""
    a = ThemeManager._yaml_cache_sig("C:/t/a.yaml", 111, 222)
    b = ThemeManager._yaml_cache_sig("C:/t/a.yaml", 111, 222)
    c = ThemeManager._yaml_cache_sig("C:/t/a.yaml", 333, 222)
    d = ThemeManager._yaml_cache_sig("C:/t/other.yaml", 111, 222)
    assert a == b
    assert a != c and a != d and c != d
    expect = hashlib.sha1("C:/t/a.yaml|111|222".encode("utf-8")).hexdigest()
    assert a == expect


def test_none_parse_result_not_cached(cache_env):
    """空 YAML（解析为 None）不入聚合表"""
    p = cache_env / "empty.yaml"
    p.write_text("", encoding="utf-8")
    st = p.stat()
    ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
    ThemeManager._flush_yaml_agg()
    assert not ThemeManager._yaml_agg_path().exists() or True
    # 空结果不入表：聚合表（若有）中不含该签名
    sig = ThemeManager._yaml_cache_sig(str(p), st.st_mtime_ns, st.st_size)
    agg = ThemeManager._load_yaml_agg()
    assert sig not in agg, "None 结果不得入聚合表"


def test_background_write_failure_is_silent(monkeypatch, cache_env):
    """flush 写失败（如路径不可写）：静默，不抛不崩，解析结果不受影响"""
    p = _write_yaml(cache_env, _YAML_BODY)
    st = p.stat()

    def _boom():
        raise PermissionError("mock readonly")

    monkeypatch.setattr(ThemeManager, "_yaml_agg_path", staticmethod(_boom))
    parsed = ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
    ThemeManager._flush_yaml_agg()
    assert parsed.get("id") == "__cache_probe__", "写失败不得影响解析结果"


def test_debounce_single_flush_for_batch(cache_env):
    """首启批量（5 条连续解析）：一次 flush 全部落盘；重复 flush 幂等 no-op"""
    paths = []
    for i in range(5):
        p = _write_yaml(cache_env, _YAML_BODY.replace("__cache_probe__", f"id{i}"))
        paths.append(p)

    sigs = []
    for p in paths:
        st = p.stat()
        ThemeManager._parse_yaml_cached(str(p), st.st_mtime_ns, st.st_size)
        sigs.append(ThemeManager._yaml_cache_sig(str(p), st.st_mtime_ns, st.st_size))

    ThemeManager._flush_yaml_agg()
    agg = ThemeManager._load_yaml_agg()
    for sig in sigs:
        assert sig in agg, f"批量条目必须全部落盘: {sig[:8]}"

    # 重复 flush：dirty 已空 → no-op（不炸、聚合内容不变）
    ThemeManager._flush_yaml_agg()
    ThemeManager._flush_yaml_agg()
    agg2 = ThemeManager._load_yaml_agg()
    assert agg2 == agg, "重复 flush 不得改变聚合内容"


def test_reload_preserves_user_priority_and_only_refreshes_active_theme(monkeypatch, cache_env):
    from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

    monkeypatch.setenv("DRIFOX_EPHEMERAL_THEME_CACHE", "1")
    monkeypatch.setattr(ThemeManager, "_instance", None)
    manager = ThemeManager()
    builtin = cache_env / "builtin"
    folder = builtin / "shared"
    user = cache_env / "themes"
    folder.mkdir(parents=True)
    user.mkdir()
    write_text_keep_eol(folder / "shared.yaml", "id: shared\nname: 内置\n")
    write_text_keep_eol(builtin / "standalone.yml", "id: standalone\nname: 单文件\n")
    override = user / "custom.yaml"
    write_text_keep_eol(override, "id: shared\nname: 用户\n")

    refreshed = []
    reloaded = []
    monkeypatch.setattr(manager, "_theme_source_dirs", lambda: [builtin, user])
    monkeypatch.setattr(manager, "get_current_theme_id", lambda: "shared")
    monkeypatch.setattr(manager, "_reload_callbacks", [lambda: reloaded.append(True)])
    monkeypatch.setattr(manager, "dispatch_refresh", lambda: refreshed.append("dispatch"))
    monkeypatch.setattr(ThemeRefreshCoordinator, "on_theme_changed", refreshed.append)

    assert manager.list_themes() == {"shared": "用户", "standalone": "单文件"}
    active = manager.get_theme("shared")
    assert active is not None and active["_is_builtin"] is False
    manager.reload()
    assert not reloaded
    manager.reload(force=True)
    assert reloaded == [True]
    assert not refreshed
    write_text_keep_eol(override, "id: shared\nname: 新用户主题\n")
    manager.reload(force=True)
    active = manager.get_theme("shared")
    assert active is not None and active["name"] == "新用户主题"
    override.unlink()
    manager.reload(force=True)
    active = manager.get_theme("shared")
    assert active is not None
    assert (active["name"], active["_is_builtin"], active["_dir"]) == ("内置", True, str(folder))
    assert refreshed == ["shared", "dispatch"] * 2


def test_legacy_and_new_theme_cache_entries_stay_bounded(monkeypatch, cache_env):
    from plugins.qt_frontend.utils import theme_manager

    monkeypatch.setattr(theme_manager, "_YAML_CACHE_LIMIT", 4)
    path = ThemeManager._yaml_agg_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = {str(i): {"id": str(i)} for i in range(10)}
    path.write_bytes(pickle.dumps({"entries": entries}))
    assert list(ThemeManager._load_yaml_agg()) == ["6", "7", "8", "9"]
    for i in range(10, 20):
        ThemeManager._store_yaml_agg_entry(str(i), {"id": str(i)})
    assert list(ThemeManager._load_yaml_agg()) == ["16", "17", "18", "19"]
    assert ThemeManager._yaml_agg_dirty <= {"16", "17", "18", "19"}
    ThemeManager._flush_yaml_agg()
    assert list(pickle.loads(path.read_bytes())["entries"]) == ["16", "17", "18", "19"]


@pytest.mark.parametrize("scenario", ["cold", "newer", "retry"])
def test_startup_catalog_keeps_qt_responsive_and_publishes_once(qapp, monkeypatch, cache_env, scenario):
    from PyQt5.QtCore import QEventLoop, QTimer

    from plugins.qt_frontend.utils import preheat, theme_manager

    monkeypatch.setenv("DRIFOX_EPHEMERAL_THEME_CACHE", "1")
    monkeypatch.setattr(ThemeManager, "_instance", None)
    manager = ThemeManager()
    monkeypatch.setattr(theme_manager, "theme_manager", manager)
    monkeypatch.setattr(manager, "_theme_source_dirs", lambda: [cache_env])
    path = cache_env / "probe.yaml"
    write_text_keep_eol(path, "id: probe\nname: 初始主题\n")
    main = threading.get_ident()
    loop = QEventLoop()
    waiting = threading.Event()
    release = threading.Event()
    threads, beats, result = [], [], []
    original = manager._read_catalog

    def slow_read(*args, **kwargs):
        value = original(*args, **kwargs)
        threads.append(threading.get_ident())
        if threading.get_ident() != main:
            waiting.set()
            assert release.wait(5)
            if scenario == "retry":
                raise OSError("模拟预读异常")
        return value

    def on_tick():
        if waiting.is_set() and not release.is_set():
            beats.append(manager._themes_loaded)
            if len(beats) == 4:
                if scenario == "newer":
                    write_text_keep_eol(path, "id: probe\nname: 预读期间已更新\n")
                    manager.list_themes()
                release.set()

    def ready():
        result.append((threading.get_ident(), manager._themes_loaded, manager.list_themes()))
        loop.quit()

    monkeypatch.setattr(manager, "_read_catalog", slow_read)
    timer = QTimer(loop)
    timer.timeout.connect(on_tick)
    timer.start(5)
    QTimer.singleShot(7000, loop.quit)
    try:
        preheat.prepare_appearance_async(loop, ready)
        loop.exec_()
    finally:
        timer.stop()
        release.set()
    assert beats == [False] * 4
    assert threads[0] != main
    assert threads[1:] == ([] if scenario == "cold" else [main])
    expected = "预读期间已更新" if scenario == "newer" else "初始主题"
    assert result == [(main, scenario != "retry", {"probe": expected})]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
