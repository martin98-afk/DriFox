"""固定内容、独立临时分发根。分开统计后台准备、主线程提交和事件循环最长停顿。"""

import sys
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from drifox_zero import distribution
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import live_source
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
def test_sparse_provider_replacement():
    registry = CapabilityRegistry()
    pools = [
        registry.build_pool(plugin=f"p{i}", surface="tool", host=None, declared={f"service.p{i}:get"})
        for i in range(4096)
    ]
    reader = registry.build_pool(plugin="active", surface="tool", host=None, declared={"session.read"})
    samples = []
    for version in range(51):
        start = perf_counter()
        registry.register("session.read", lambda _, *, v=version: v, surface="tool")
        samples.append((perf_counter() - start) * 1000)
        assert reader["session.read"] == version
    assert all(not pool._spec.stale for pool in pools)
    print(f"sparse 1/4097 p50_ms={median(samples):.4f} p95_ms={sorted(samples)[48]:.4f}")


@pytest.mark.perf
def test_large_module_save(tmp_path, monkeypatch, qapp):
    from plugins.extension_host.loaders import source_preflight, tool_preflight

    directory = tmp_path.resolve() / "plugins" / "example"
    entry, manifest = directory / "services/__init__.py", directory / ".drifox-plugin/plugin.json"
    for file in (entry, manifest):
        file.parent.mkdir(parents=True)
        file.touch()
    path = directory / "view.py"
    source = (Path(__file__).resolve().parents[2] / "plugins/qt_frontend/main_widget.py").read_text()
    write_text_keep_eol(path, source + "\nPROBE_VALUE = 0\n")
    # 只比较真实大文件的语法树。无需启动窗口，属性替换仍通过线上事务完成。
    module = types.ModuleType("plugins.example.view")
    module.__file__ = str(path)
    module.PROBE_VALUE = 0
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(distribution, "_root", tmp_path.resolve())
    monkeypatch.setattr(
        live_source, "bundled", lambda: {"example": {"reload_paths": {"view.py": []}, "system_services": {}}}
    )
    for key in ("_sources", "_retry", "_receipts", "_prepared"):
        monkeypatch.setattr(live_source, key, {})
    live_source.track("example", directory)
    commits, gaps, totals = [], [], []

    def prepare():
        try:
            live_source.prepare_changes("example", directory, [path], analyze=source_preflight.analyze)
        finally:
            tool_preflight.close_compiler()

    with ThreadPoolExecutor(max_workers=1) as executor:
        for i in range(1, 6):
            write_text_keep_eol(path, source + f"\nPROBE_VALUE = {i}\n")
            loop = QEventLoop()
            start = last = perf_counter()
            task = executor.submit(prepare)

            def beat():
                nonlocal last
                now = perf_counter()
                gaps.append((now - last) * 1000)
                last = now
                if task.done():
                    loop.quit()
                else:
                    QTimer.singleShot(1, beat)

            QTimer.singleShot(0, beat)
            loop.exec_()
            task.result()
            before = perf_counter()
            assert live_source.refresh("example", directory, [path], lambda: pytest.fail("unexpected reload"))
            end = perf_counter()
            commits.append((end - before) * 1000)
            totals.append((end - start) * 1000)
            gaps.append((end - last) * 1000)
            assert module.PROBE_VALUE == i
            assert live_source.reload_status("example")["prepared"] == 1
    print(f"large commit_ms={median(commits):.2f} max_gap_ms={max(gaps):.2f} total_ms={median(totals):.2f}")
