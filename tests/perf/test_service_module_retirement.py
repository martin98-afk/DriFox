"""保持同一个已导入子包和一项服务，测量宿主模块数量对换代的影响。"""

import sys
from statistics import median, quantiles
from time import perf_counter
from types import ModuleType

import pytest

from drifox_zero import PluginManager
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
@pytest.mark.parametrize("peers", [0, 10000])
def test_service_reload_among_unrelated_modules(tmp_path, monkeypatch, peers):
    for i in range(peers):
        key = f"_unrelated_plugin_{i}"
        monkeypatch.setitem(sys.modules, key, ModuleType(key))
    root = tmp_path / "store"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"store","capabilities":["service.store:read"]}')
    entry = root / "services/__init__.py"
    child = entry.parent / "data/value.py"
    child.parent.mkdir(parents=True)
    write_text_keep_eol(entry, 'from .data.value import value\ndef apply(ctx): ctx.provide("read", lambda: value)\n')
    manager = PluginManager(tmp_path)
    samples = []
    try:
        for i in range(55):
            write_text_keep_eol(child, f"value = {i}\n")
            start = perf_counter()
            manager.reload("store")
            samples.append((perf_counter() - start) * 1000)
            assert manager.ctx["store:read"]() == i
        values = samples[5:]
        p95 = quantiles(values, n=100, method="inclusive")[94]
        print(f"reload peers={peers} p50_ms={median(values):.3f} p95_ms={p95:.3f}")
    finally:
        manager.close()
