"""独立引擎目录重扫与监听事件定向更新对照。交替计时，写文件和结果核验不计时。"""

import json
from statistics import median, quantiles
from time import perf_counter_ns

import pytest

from drifox_zero import PluginManager
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
def test_directory_event_batch(tmp_path):
    entries = {}
    for i in range(160):
        folder = tmp_path / f"p{i}"
        manifest = folder / ".drifox-plugin/plugin.json"
        entry = folder / "services/__init__.py"
        manifest.parent.mkdir(parents=True)
        entry.parent.mkdir()
        info = {"name": folder.name, "capabilities": [f"service.{folder.name}:read"]}
        write_text_keep_eol(manifest, json.dumps(info))
        write_text_keep_eol(entry, 'def apply(ctx): ctx.provide("read", lambda: 10)')
        entries[folder.name] = entry
    manager = PluginManager(tmp_path)
    names = tuple(entries)[:4]
    try:
        ctx = manager.start()
        unrelated = ctx["p159:read"]
        version = 10
        for changed in (False, True):
            samples = {"scan": [], "targeted": []}
            for iteration in range(28):
                for mode in reversed(samples) if iteration % 2 else samples:
                    version += int(changed)
                    for name in names:
                        write_text_keep_eol(entries[name], f'def apply(ctx): ctx.provide("read", lambda: {version})')
                    updated = None
                    start = perf_counter_ns()
                    if mode == "scan":
                        manager.start()
                    else:
                        updated = manager.reload_changed(names * 2)
                    elapsed = (perf_counter_ns() - start) / 1e6
                    if mode == "targeted":
                        assert updated == (names if changed else ())
                    assert unrelated() == 10 and all(ctx[f"{name}:read"]() == version for name in names)
                    if iteration >= 3:
                        samples[mode].append(elapsed)
            for mode, times in samples.items():
                p95 = quantiles(times, n=100, method="inclusive")[94]
                print(f"directory 4/160 {changed=} {mode} p50_ms={median(times):.3f} p95_ms={p95:.3f}")
    finally:
        manager.close()
