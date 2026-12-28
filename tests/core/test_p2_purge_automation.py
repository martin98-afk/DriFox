# -*- coding: utf-8 -*-
"""P2-3：purge 缺省自动化（T8.1 行 18 口径）。

三用例：标识符目录热重载后 importlib 取到新代码 / 声明照常 /
voice-input 类目录名不触发。
"""
import importlib
import sys
import types

from plugins.extension_host.host import PluginHostService

resolve = PluginHostService._resolve_purge_prefixes
purge = PluginHostService._purge_module_prefixes


def test_identifier_dir_purge_picks_new_code(tmp_path, monkeypatch):
    """合法标识符目录名：隐式 purge 后 importlib 取到磁盘新代码。"""
    (tmp_path / "goodplug.py").write_text("VERSION = 'new'\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    # 预塞旧模块对象（模拟 importlib 手动注册的滞留旧代码）
    stale = types.ModuleType("goodplug")
    stale.VERSION = "old"
    sys.modules["goodplug"] = stale

    assert resolve("goodplug", []) == ["goodplug"]
    purged = purge(["goodplug"])
    assert "goodplug" in purged
    mod = importlib.import_module("goodplug")  # 回到磁盘最新代码
    assert mod.VERSION == "new"


def test_declared_prefixes_still_work():
    """显式声明 module_prefixes 照常；非法标识符目录名不追加自动前缀。"""
    assert resolve("any-dir", ["assistant_hub_core"]) == ["assistant_hub_core"]
    assert resolve("voice-input", ["assistant_hub_core"]) == ["assistant_hub_core"]


def test_hyphen_dir_not_triggered():
    """voice-input 类目录名（含连字符，非标识符）不触发自动 purge。"""
    assert resolve("voice-input", []) == []
    assert resolve("my plug", []) == []


def test_purge_with_plugin_dir_spares_same_name_host_package(tmp_path, monkeypatch):
    """插件名与宿主包同名（如插件目录 openai）：带归属目录时只清插件自己的模块。

    裸前缀匹配会把宿主正在用的同名包一起摘掉（2026-11-28 实测：安装 openai
    插件清了宿主 1037 个 openai.* 模块，缓存异常类随之失效）。
    """
    plug_root = tmp_path / "plug"
    plug_root.mkdir()
    host_dir = tmp_path / "site-packages"
    host_dir.mkdir()

    host_mod = types.ModuleType("shared_mod")
    host_mod.__file__ = str(host_dir / "shared_mod.py")
    monkeypatch.setitem(sys.modules, "shared_mod", host_mod)

    assert purge(["shared_mod"], plugin_dir=str(plug_root)) == []
    assert sys.modules.get("shared_mod") is host_mod

    plugin_mod = types.ModuleType("shared_mod")
    plugin_mod.__file__ = str(plug_root / "shared_mod.py")
    monkeypatch.setitem(sys.modules, "shared_mod", plugin_mod)

    assert purge(["shared_mod"], plugin_dir=str(plug_root)) == ["shared_mod"]
    assert "shared_mod" not in sys.modules


def test_purge_resolves_unrelated_package_once_and_checks_links(tmp_path, monkeypatch):
    """目录归属只在本轮复用。链接指向插件内或插件外都按最终路径判定。"""
    import os
    from pathlib import Path

    root, package = tmp_path / "plugin", tmp_path / "sdk"
    root.mkdir()
    package.mkdir()
    links = {package / "in.py": root / "owned.py", root / "out.py": package / "host.py"}
    paths = [package / f"part{i}.py" for i in range(10)] + list(links)
    for i, path in enumerate(paths):
        module = types.ModuleType(f"prefix_probe_{i}")
        module.__file__ = str(path)
        monkeypatch.setitem(sys.modules, module.__name__, module)
    calls = []
    original = Path.resolve

    def resolve_path(path, *args, **kwargs):
        calls.append(path)
        return original(links.get(path, path), *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_path)
    monkeypatch.setattr(os.path, "islink", lambda path: Path(path) in links)
    assert purge(["prefix_probe_"], root) == ["prefix_probe_10"]
    assert calls.count(package) == 1
    assert package / "part0.py" not in calls
    assert purge(["prefix_probe_"], root) == []
    assert calls.count(package) == 2
