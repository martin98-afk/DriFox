"""主题热更新，检查目录扫描耗时和连续编辑后缓存的版本数量。"""

import gc
import tracemalloc
from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.utils.theme_manager import ThemeManager
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


@pytest.fixture
def isolated_theme_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_EPHEMERAL_THEME_CACHE", "1")
    monkeypatch.setattr(ThemeManager, "_yaml_agg_cache", {})
    monkeypatch.setattr(ThemeManager, "_yaml_agg_loaded", True)
    monkeypatch.setattr(ThemeManager, "_yaml_versions", {}, raising=False)
    monkeypatch.setattr(ThemeManager, "_yaml_agg_dirty", set())
    ThemeManager._parse_yaml_cached.cache_clear()
    try:
        yield tmp_path
    finally:
        ThemeManager._parse_yaml_cached.cache_clear()


def test_theme_revisions(isolated_theme_cache):
    path = isolated_theme_cache / "current.yaml"
    write_text_keep_eol(path, "id: demo\nname: " + "x" * 16384)
    size = path.stat().st_size
    parse = ThemeManager._parse_yaml_cached
    assert parse(str(path), 1, size)["id"] == "demo"
    tracemalloc.start()
    try:
        for version in range(2, 302):
            assert len(parse(str(path), version, size)["name"]) == 16384
        gc.collect()
        used = tracemalloc.get_traced_memory()[0]
        print(f"300 revisions: {used / 1e6:.3f} MB, persistent entries={len(ThemeManager._load_yaml_agg())}")
        assert len(ThemeManager._load_yaml_agg()) == 1
        assert used < 1_000_000
    finally:
        tracemalloc.stop()


def test_scan_and_load(isolated_theme_cache, monkeypatch):
    root = isolated_theme_cache
    for i in range(120):
        folder = root / str(i)
        folder.mkdir()
        write_text_keep_eol(folder / f"{i}.yaml", f"id: theme-{i}\nname: 主题{i}\n")
    times = []
    for _ in range(12):
        monkeypatch.setattr(ThemeManager, "_instance", None)
        manager = ThemeManager()
        monkeypatch.setattr(manager, "_theme_source_dirs", lambda: [root])
        start = perf_counter()
        themes = manager.list_themes()
        times.append((perf_counter() - start) * 1000)
        assert themes == {f"theme-{i}": f"主题{i}" for i in range(120)}
    print(f"120 themes: median={median(times[2:]):.3f} ms")
