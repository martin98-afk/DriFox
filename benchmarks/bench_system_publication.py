"""在独立进程中测量随包服务的首次装配、局部换代和文件保存。"""

from __future__ import annotations

import statistics
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtCore import QCoreApplication, QEventLoop, QTimer

import plugins  # noqa: F401  配置当前分发目录
from drifox_zero import distribution
from drifox_zero.capabilities import bootstrap
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import live_source, service_loader
from plugins.extension_host.loaders import source_preflight, tool_preflight
from tools.eol_guard import write_text_keep_eol


def _report(label, times):
    tail = statistics.quantiles(times, n=100, method="inclusive")[94]
    print(f"{label} median_ms={statistics.median(times):.3f} p95_ms={tail:.3f}")


def _wait(task, beats):
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(1)

    def sample():
        beats.append(perf_counter_ns())
        if task.done():
            loop.quit()

    timer.timeout.connect(sample)
    timer.start()
    loop.exec_()
    timer.stop()
    task.result()


def main():
    app = QCoreApplication([])
    start = perf_counter_ns()
    bootstrap.ensure_runtime()
    print(f"runtime_setup_ms={(perf_counter_ns() - start) / 1e6:.3f}")
    for surface in ("ui", "tool"):
        bootstrap.ensure_registered(surface)
    reg = CapabilityRegistry.get_instance()
    name = "conversation_engine"
    total = []
    for i in range(110):
        start = perf_counter_ns()
        assert bootstrap.reload_system(name)
        total.append((perf_counter_ns() - start) / 1e6)
        assert reg.has("service.conversation_engine:session_command", "runtime")
    _report("conversation_engine", total[10:])
    with tempfile.TemporaryDirectory() as tmp, patch.object(distribution, "_root", Path(tmp).resolve()):
        folder = distribution.root() / "plugins" / name
        entry = folder / "services/__init__.py"
        manifest = folder / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        entry.parent.mkdir()
        original = Path(__file__).resolve().parents[1] / "plugins" / name
        write_text_keep_eol(manifest, (original / ".drifox-plugin/plugin.json").read_text())
        source = (original / "services/__init__.py").read_text()
        source += "".join(f"\ndef row_{i}(): return {i}\n" for i in range(2500))
        write_text_keep_eol(entry, source)
        live_source.track(name, folder)
        plugin = SimpleNamespace(name=name, path=folder, is_system=True, has_component=lambda _: True)
        manager = SimpleNamespace(is_component_enabled=lambda *_: True)
        commit, total, gaps = [], [], []
        with ThreadPoolExecutor(max_workers=1) as worker:
            try:
                for i in range(36):
                    version = 2500 + i
                    write_text_keep_eol(entry, source.replace("return 2499", f"return {version}"))
                    start = perf_counter_ns()
                    beats = [start]
                    task = worker.submit(
                        live_source.prepare_changes, name, folder, [entry], analyze=source_preflight.analyze
                    )
                    _wait(task, beats)
                    ready = perf_counter_ns()
                    assert service_loader.reload_services(name, plugin, manager=manager, source_paths=(entry,))
                    end = perf_counter_ns()
                    app.processEvents()
                    beats.append(perf_counter_ns())
                    gaps.append(max(right - left for left, right in zip(beats, beats[1:])) / 1e6)
                    assert reg._service_modules[name].row_2499() == version
                    commit.append((end - ready) / 1e6)
                    total.append((end - start) / 1e6)
            finally:
                worker.submit(tool_preflight.close_compiler).result()
        _report("large_entry_commit", commit[6:])
        _report("large_entry_total", total[6:])
        _report("large_entry_max_gap", gaps[6:])


if __name__ == "__main__":
    main()
