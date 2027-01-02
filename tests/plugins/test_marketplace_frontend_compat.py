"""Frontend declarations remain a DriFox application-level compatibility gate."""

import json
import sys
from pathlib import Path

import pytest

from plugins.foundation.utils.frontend_compat import evaluate

MARKET = Path(__file__).resolve().parents[2] / "plugins" / "plugin-marketplace"
if str(MARKET) not in sys.path:
    sys.path.insert(0, str(MARKET))


@pytest.mark.parametrize(("manifest", "target", "allowed", "partial", "load_ui"), [
    ({"components": {"tools": True}}, "swiftui", True, False, False),
    ({"components": {"ui": True}}, "pyqt5", True, False, True),
    ({"components": {"ui": True}}, "electron", False, False, False),
    ({"components": {"ui": True}}, "pyqt6", False, False, False),
    ({"components": {"ui": True}}, "pyside6", False, False, False),
    ({"components": {"ui": True}, "frontends": ["qt"]}, "pyqt5", False, False, False),
    ({"components": {"ui": True}, "frontends": ["pyqt6"]}, "pyqt5", False, False, False),
    ({"components": {"ui": True}, "frontends": ["pyside6"]}, "pyqt5", False, False, False),
    ({"components": {"ui": True}, "frontends": ["pyqt5", "swiftui"]}, "swiftui", True, False, True),
    ({"components": {"ui": True}, "frontends": ["electron"]}, "pyqt5", False, False, False),
    ({"components": {"ui": True, "tools": True}, "frontends": ["electron"]}, "pyqt5", True, True, False),
    ({"frontends": ["electron"]}, "pyqt5", False, False, False),
    ({"components": {"ui": True, "tools": True}, "frontends": []}, "pyqt5", False, False, False),
    ({"frontends": "pyqt5"}, "pyqt5", False, False, False),
    ({"frontends": [None]}, "pyqt5", False, False, False),
    ({"components": {"themes": True}}, "swiftui", True, False, False),
    ({"components": {"startup_animation": True}, "frontends": ["pyqt5"]}, "pyqt5", False, False, False),
])
def test_compatibility(manifest, target, allowed, partial, load_ui):
    result = evaluate(manifest, target)
    assert (result["frontend_ok"], result["frontend_partial"], result["load_ui"]) == (allowed, partial, load_ui)


def _installer(tmp_path):
    from ui import installer as inst
    obj = inst.PluginInstaller.__new__(inst.PluginInstaller)
    obj._plugins_dir = tmp_path / "plugins"
    obj._cache_dir = tmp_path / "cache"
    obj._inst_map_cache = None
    obj._inst_map_ts = 0.0
    obj._status_map_cache = None
    obj._status_map_ts = 0.0
    obj._manifest_cache = {}
    return obj


@pytest.mark.parametrize("method", ["install", "update", "install_with_dependencies"])
def test_unsupported_index_rejects_before_any_io(tmp_path, method):
    obj = _installer(tmp_path)
    assert getattr(obj, method)({"name": "different-ui", "frontends": ["swiftui"]}) is False
    assert "swiftui" in obj.last_error
    assert not obj._plugins_dir.exists()
    assert not obj._cache_dir.exists()


def test_downloaded_manifest_rejects_stale_index_and_keeps_old(tmp_path, monkeypatch):
    obj = _installer(tmp_path)
    target = obj._plugins_dir / "demo"
    target.mkdir(parents=True)
    (target / "old.txt").write_text("old", encoding="utf8")

    def fake_clone(url, subpath, ref, cache_dir, extra_args=None):
        md = cache_dir / ".drifox-plugin"
        md.mkdir(parents=True, exist_ok=True)
        (md / "plugin.json").write_text(json.dumps({
            "name": "demo", "version": "2.0.0", "frontends": ["swiftui"],
            "components": {"ui": True},
        }), encoding="utf8")

    monkeypatch.setattr(obj, "_sparse_clone", fake_clone)
    assert obj.update({
        "name": "demo", "version": "2.0.0",
        "source": {"source": "github", "repo": "owner/demo"},
        "frontends": ["pyqt5"],
    }) is False
    assert "swiftui" in obj.last_error
    assert (target / "old.txt").read_text() == "old"


def test_qt_registry_skips_incompatible_mixed_ui(tmp_path):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    path = tmp_path / "mixed-frontend-demo"
    (path / ".drifox-plugin").mkdir(parents=True)
    (path / ".drifox-plugin/plugin.json").write_text(json.dumps({
        "name": "mixed-frontend-demo", "frontends": ["swiftui"],
        "components": {"ui": True, "tools": True},
    }), encoding="utf8")
    (path / "ui").mkdir()
    (path / "ui/__init__.py").write_text("raise AssertionError('wrong renderer executed')", encoding="utf8")
    reg = UIPluginRegistry.get_instance()
    try:
        assert reg.load_plugin("mixed-frontend-demo", path) is True
        assert not reg.is_loaded("mixed-frontend-demo")
    finally:
        reg.unload_plugin("mixed-frontend-demo")


def test_generator_preserves_optional_multi_frontend_field():
    from tools.generate_marketplace import build_plugin_entry
    manifest = {"name": "demo", "description": "demo", "version": "1.0"}
    assert "frontends" not in build_plugin_entry(Path("demo"), manifest)
    manifest["frontends"] = ["pyqt5", "swiftui"]
    assert build_plugin_entry(Path("demo"), manifest)["frontends"] == ["pyqt5", "swiftui"]


def test_all_bundled_ui_manifests_match_marketplace_index():
    root = Path(__file__).resolve().parents[2]
    index = json.loads((root / "marketplace.json").read_bytes())
    entries = {row["name"]: row for row in index["plugins"]}
    for filename in (root / "plugins").glob("*/.drifox-plugin/plugin.json"):
        manifest = json.loads(filename.read_bytes())
        ui = manifest.get("components", {}).get("ui") is True or bool(
            manifest.get("ui_process") or manifest.get("ui_worker")
        )
        if ui:
            assert manifest["frontends"] == ["pyqt5"], filename
            assert entries[manifest["name"]]["frontends"] == ["pyqt5"], filename
            assert evaluate(manifest, "pyqt5")["load_ui"], filename
            assert not evaluate(manifest, "pyqt6")["load_ui"], filename
        else:
            assert "frontends" not in manifest, filename

def test_canonical_pyqt5_layout_preferred_and_recovers(qapp, tmp_path):
    import shutil
    from plugins.extension_host.managers.plugin_manager import _detect_components
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    root = tmp_path / "presentation-layout"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"name": root.name, "api_version": 2,
                                    "components": {"ui": True}, "frontends": ["pyqt5"],
                                    "capabilities": ["ui.slots"]}))
    ui = root / "ui"
    ui.mkdir()
    legacy = ui / "__init__.py"
    code = (
        "from PyQt5.QtWidgets import QWidget\n"
        "def register_ui(registry):\n"
        "    registry['ui.slots']('register', slot='card:floating', entry_id='layout-probe', "
        "widget_class=QWidget, container='right', title=TITLE)\n"
    )
    legacy.write_text("TITLE = 'legacy'\n" + code)
    reg = UIPluginRegistry()
    canonical = ui / "pyqt5"
    try:
        assert _detect_components(root)["ui"]
        assert reg.load_plugin(root.name, root)
        assert reg.get_floating_cards()["layout-probe"].title == "legacy"
        canonical.mkdir()
        assert not reg.reload_plugin(root.name, root)
        assert reg.get_floating_cards()["layout-probe"].title == "legacy"
        (canonical / "__init__.py").write_text("TITLE = 'canonical'\n" + code)
        assert _detect_components(root)["ui"]
        assert reg.reload_plugin(root.name, root)
        assert reg.get_floating_cards()["layout-probe"].title == "canonical"
        (ui / "electron").mkdir()
        (ui / "electron/__init__.py").write_text("raise AssertionError('foreign UI must not execute')\n")
        (canonical / "__init__.py").write_text("def syntax(\n")
        assert not reg.reload_plugin(root.name, root)
        assert reg.get_floating_cards()["layout-probe"].title == "canonical"
        (canonical / "__init__.py").write_text("TITLE = 'repaired'\n" + code)
        assert reg.reload_plugin(root.name, root)
        assert reg.get_floating_cards()["layout-probe"].title == "repaired"
        shutil.rmtree(canonical)
        assert reg.reload_plugin(root.name, root)
        assert reg.get_floating_cards()["layout-probe"].title == "legacy"
    finally:
        reg.unload_plugin(root.name)


def test_canonical_only_detected(tmp_path):
    from plugins.extension_host.managers.plugin_manager import _detect_components
    root = tmp_path / "canonical-only"
    entry = root / "ui/pyqt5/__init__.py"
    entry.parent.mkdir(parents=True)
    entry.write_text("def register_ui(registry): pass\n")
    assert _detect_components(root) == {"ui": True}
