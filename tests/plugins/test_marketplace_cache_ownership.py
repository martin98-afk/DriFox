"""市场更新、禁用时只能摘除目标插件自己目录里的纯 Python 模块。"""

import importlib
import sys
from importlib.machinery import ExtensionFileLoader
from pathlib import Path
from types import ModuleType

import pytest

from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def installer(tmp_path, monkeypatch):
    module = importlib.import_module("plugins.plugin-marketplace.ui.installer")
    monkeypatch.setattr(module, "_drifox_dir", lambda: tmp_path)
    return module.PluginInstaller


def _module(monkeypatch, key, path):
    mod = ModuleType(key)
    mod.__file__ = str(path)
    monkeypatch.setitem(sys.modules, key, mod)
    return mod


def test_purge_uses_exact_directory_and_preserves_similarly_named_plugins(installer, tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    target = root / "probe-a"
    target.mkdir(parents=True)
    (tmp_path / "plugins-disabled/probe-a").mkdir(parents=True)
    owned = _module(monkeypatch, "probe_dep_xyz", target / "deps/helper.py")
    disabled = _module(monkeypatch, "probe_disabled_xyz", tmp_path / "plugins-disabled/probe-a/ui/page.py")
    other = [
        _module(monkeypatch, "ui_plugin_probe_a.shared", root / "probe_a/ui/shared.py"),
        _module(monkeypatch, "drifox_rt_gateways_probe_a_other_main", root / "probe_a_other/gateways/main.py"),
        _module(monkeypatch, "probe_extra_xyz", root / "probe-a-plus/deps/ext.py"),
        _module(monkeypatch, "probe_native_xyz", target / "deps/ext.so"),
    ]
    other[-1].__loader__ = ExtensionFileLoader(other[-1].__name__, other[-1].__file__)
    installer._purge_plugin_module_cache("probe-a")
    assert owned.__name__ not in sys.modules and disabled.__name__ not in sys.modules
    assert all(sys.modules.get(mod.__name__) is mod for mod in other)


def test_purge_skips_redirected_cache_and_module(installer, tmp_path, monkeypatch):
    outside = tmp_path / "other"
    cache = outside / "__pycache__"
    cache.mkdir(parents=True)
    marker = cache / "keep.txt"
    write(marker, "keep")
    target = tmp_path / "plugins/probe"
    target.mkdir(parents=True)
    try:
        (target / "ui").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("当前平台无法创建测试目录链接")
    mod = _module(monkeypatch, "ui_plugin_probe.page", target / "ui/page.py")
    installer._purge_plugin_module_cache("probe")
    assert sys.modules.get(mod.__name__) is mod
    assert marker.read_text() == "keep"


@pytest.mark.parametrize("name", ["file-tree", "system-cleaner", "agent_trace", "assistant_hub"])
def test_builtin_registration_leaves_another_ui_package_intact(name, qapp, monkeypatch):
    from app.plugins.capabilities.registry import CapabilityRegistry
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry()
    caps = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    root = Path(__file__).resolve().parents[2] / "plugins" / name
    # 宿主会为重名实例分配独立包，插件也不能自行按历史包名删除模块。
    key = "ui_plugin_" + name.replace("-", "_")
    original = _module(monkeypatch, key, root.parent / "other/ui/__init__.py")
    child = _module(monkeypatch, key + ".survivor", root.parent / "other/ui/survivor.py")
    try:
        assert registry.load_plugin(name, root)
        assert registry.reload_plugin(name, root)
    finally:
        registry.unload_plugin(name)
        caps.clear()
    assert sys.modules.get(key) is original
    assert sys.modules.get(child.__name__) is child
