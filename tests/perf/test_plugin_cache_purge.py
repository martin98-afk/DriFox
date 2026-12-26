"""同一市场目录下移除一个插件，核对无关纯 Python 模块保持可用。"""

import importlib
import sys
from statistics import median, quantiles
from time import perf_counter
from types import ModuleType

import pytest


@pytest.mark.perf
def test_marketplace_cache_purge(tmp_path, monkeypatch):
    installer = importlib.import_module("plugins.plugin-marketplace.ui.installer")
    monkeypatch.setattr(installer, "_drifox_dir", lambda: tmp_path)
    root = tmp_path / "plugins"
    folder = root / "probe"
    folder.mkdir(parents=True)
    other = {}
    for i in range(2000):
        name = f"__cache_bench_unrelated_{i}"
        module = ModuleType(name)
        module.__file__ = str(root / "other" / f"part{i}.py")
        monkeypatch.setitem(sys.modules, name, module)
        other[name] = module

    target = ModuleType("__cache_bench_target")
    target.__file__ = str(folder / "deps" / "client.py")
    timings = []
    for _ in range(26):
        monkeypatch.setitem(sys.modules, target.__name__, target)
        start = perf_counter()
        installer.PluginInstaller._purge_plugin_module_cache("probe")
        timings.append((perf_counter() - start) * 1000)
        assert target.__name__ not in sys.modules
        assert all(sys.modules.get(name) is module for name, module in other.items())
    p95 = quantiles(timings[1:], n=100, method="inclusive")[94]
    print(f"marketplace-purge p50_ms={median(timings[1:]):.3f} p95_ms={p95:.3f}")
