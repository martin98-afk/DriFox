"""浏览器旧数据迁移应遵守实例隔离，保留普通升级路径。"""

import importlib.util
from pathlib import Path


def test_browser_migrates_only_current_instance(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("browser_paths", Path(__file__).parents[1] / "services/paths.py")
    assert spec and spec.loader
    paths = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(paths)
    home = tmp_path / "home"
    home.mkdir()
    (home / "browser.db").write_bytes(b"home")
    monkeypatch.setattr(paths, "LEGACY_DATA_DIR", home)

    isolated = tmp_path / "isolated"
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(isolated))
    target = isolated / "plugin_data/system-browser"
    target.mkdir(parents=True)
    paths._migrate_legacy(target)
    assert not list(target.iterdir())
    own = isolated / "plugins/browser/data"
    own.mkdir(parents=True)
    (own / "browser.db").write_bytes(b"own")
    paths._migrate_legacy(target)
    assert (target / "browser.db").read_bytes() == b"own"
    assert (own / "browser.db").read_bytes() == b"own"

    monkeypatch.delenv("DRIFOX_DATA_DIR")
    ordinary = tmp_path / "ordinary"
    ordinary.mkdir()
    paths._migrate_legacy(ordinary)
    assert (ordinary / "browser.db").read_bytes() == b"home"
    assert (home / "browser.db").read_bytes() == b"home"
