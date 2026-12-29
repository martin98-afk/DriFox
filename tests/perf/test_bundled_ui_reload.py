"""按真实界面模块的大小，测量批量编辑期间 Qt 线程最长连续占用。"""

import sys
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, Qt, QTimer

from drifox_zero import distribution
from drifox_zero.loaders import _reload_groups, live_source
from plugins.extension_host.loaders import batch_preflight, tool_preflight
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
@pytest.mark.parametrize("retry", [False, True])
def test_bundled_ui_batch(tmp_path, monkeypatch, qapp, retry):
    root = tmp_path.resolve() / "plugins" / "example"
    for path in (root / "services/__init__.py", root / ".drifox-plugin/plugin.json"):
        path.parent.mkdir(parents=True)
        path.touch()
    template = Path(__file__).resolve().parents[2] / "plugins/qt_frontend"
    files = {
        root / name: (template / name).read_text(encoding="utf-8")
        for name in ("main_widget.py", "widgets/card_viewers.py")
    }
    main, viewer = files
    if retry:
        files[main] += '\ndef probe_import(): return __import__("sys")\n'
    modules = []
    for path, source in files.items():
        path.parent.mkdir(exist_ok=True)
        write_text_keep_eol(path, source + "\nPROBE_VALUE = 0\n")
        # 只比较真实源码，不执行两份界面模块的初始化。
        module = types.ModuleType("plugins.example." + ".".join(path.relative_to(root).with_suffix("").parts))
        module.__file__ = str(path)
        vars(module)["PROBE_VALUE"] = 0
        monkeypatch.setitem(sys.modules, module.__name__, module)
        modules.append(module)
    manifest = {
        "system_services": {},
        "reload_paths": {p.relative_to(root).as_posix(): [] for p in files},
        "reload_independent_modules": True,
    }
    monkeypatch.setattr(distribution, "_root", tmp_path.resolve())
    for owner in (distribution, live_source):
        monkeypatch.setattr(owner, "bundled", lambda: {"example": manifest})
    for key in ("_sources", "_prepared", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, key, {})
    live_source.track("example", root)
    monkeypatch.setattr(_reload_groups, "_dependencies", {})
    host_scans = []
    scan = _reload_groups.scan_imports

    def track_scan(source, package):
        host_scans.append(package)
        return scan(source, package)

    monkeypatch.setattr(_reload_groups, "scan_imports", track_scan)
    pending = (main,) if retry else tuple(files)
    jobs = {"services": {str(p) for p in pending}}
    gaps, commits, prepared, totals = [], [], [], []
    with ThreadPoolExecutor(1) as worker:
        try:
            for version in range(1, 4):
                for path, source in files.items():
                    write_text_keep_eol(path, source + f"\nPROBE_VALUE = {version}\n")
                if retry:
                    live_source._retry[root] = live_source._Pending([{viewer}])
                loop = QEventLoop()
                ticks = [perf_counter()]
                task = worker.submit(batch_preflight.prepare, "example", root, jobs)

                def beat():
                    ticks.append(perf_counter())
                    if task.done():
                        loop.quit()

                timer = QTimer()
                timer.setTimerType(Qt.TimerType.PreciseTimer)
                timer.timeout.connect(beat)
                timer.start(8)
                loop.exec_()
                timer.stop()
                task.result()
                start = perf_counter()
                assert live_source.refresh("example", root, pending)
                end = perf_counter()
                commits.append((end - start) * 1000)
                ticks.append(end)
                gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
                totals.append((end - ticks[0]) * 1000)
                assert [module.PROBE_VALUE for module in modules] == [version, version]
                prepared.append(live_source.reload_status("example")["prepared"])
        finally:
            worker.submit(tool_preflight.close_compiler).result()
    print(
        f"retry={retry} prepared={prepared} commit_ms={median(commits):.2f} max_gap_ms={max(gaps):.2f} "
        f"total_ms={median(totals):.2f}"
    )
    assert prepared == [len(files)] * 3
    assert not host_scans
