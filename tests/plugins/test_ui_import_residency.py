"""插件目录换名或移除后，导入器不应无限保留每个已退出的目录清单。"""

import sys
from importlib.machinery import FileFinder, PathFinder

from tests.plugins.test_ui_package_ownership import make, ui  # noqa: F401


def test_retired_ui_directory_cache(tmp_path, ui):
    reg, _ = ui
    keys = []
    for i in range(12):
        name = f"cache-owner-{i}"
        root = make(tmp_path / name, "original")
        assert reg.load_plugin(name, root)
        folders = [str(root / "ui"), str(root / "ui/nested")]
        assert all(isinstance(sys.path_importer_cache.get(key), FileFinder) for key in folders)
        keys.extend(folders)
        reg.unload_plugin(name)
    retained = sum(key in sys.path_importer_cache for key in keys)
    print(f"retained_importers={retained}/{len(keys)}")
    assert not retained


def test_unload_preserves_foreign_importers(tmp_path, ui, monkeypatch):
    reg, _ = ui
    root = make(tmp_path, "original")
    folder = str(root / "ui")
    nested = str(root / "ui/nested")
    monkeypatch.setattr(sys, "path_importer_cache", sys.path_importer_cache.copy())
    PathFinder.find_spec("nested", [folder])
    existing = sys.path_importer_cache[folder]
    assert reg.load_plugin("foreign-importers", root)
    replacement = FileFinder(nested)
    monkeypatch.setitem(sys.path_importer_cache, nested, replacement)
    reg.unload_plugin("foreign-importers")
    assert sys.path_importer_cache[folder] is existing
    assert sys.path_importer_cache[nested] is replacement
