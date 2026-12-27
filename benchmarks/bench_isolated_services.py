"""用相同的慢入口比较 Qt 主线程返回、插件就绪和最长事件间隔。"""

import json
import statistics
import tempfile
import time
from pathlib import Path

from PyQt5.QtCore import QCoreApplication, QEventLoop, QTimer

from drifox_zero import PluginManager
from tools.eol_guard import write_text_keep_eol as write

ENTRY = """
import os
import time
time.sleep(0.25)
def register_services(pool):
    pool.provide("service.worker:pid", os.getpid)
"""


def measure(isolated):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        manifest = root / "worker/.drifox-plugin/plugin.json"
        entry = root / "worker/services/__init__.py"
        manifest.parent.mkdir(parents=True)
        entry.parent.mkdir()
        options: dict = dict(name="worker", capabilities=["service.worker:pid"])
        if isolated:
            options["service_process"] = dict(actions=["pid"])
        write(manifest, json.dumps(options))
        manager = PluginManager(root)
        durations = []
        try:
            for i in range(6):
                write(entry, ENTRY + f"\nREVISION = {i}\n")
                loop = QEventLoop()
                beats = []
                started = []
                returned = []

                def tick():
                    now = time.perf_counter()
                    beats.append(now)
                    if len(beats) == 2:
                        started.append(now)
                        if i:
                            manager.reload_changed("worker")
                        else:
                            manager.start()
                        returned.append(time.perf_counter())
                    elif started:
                        scope = manager.ctx.registry._service_scopes["worker"]
                        if not isolated or not scope.snapshot()["process"]["pending"] or now - started[0] > 10:
                            loop.quit()

                timer = QTimer()
                timer.timeout.connect(tick)
                timer.start(1)
                loop.exec_()
                timer.stop()
                if isolated:
                    status = manager.ctx.registry._service_scopes["worker"].snapshot()["process"]
                    assert status["generation"] == i + 1 and not status["error"], status
                durations.append(
                    (
                        (returned[0] - started[0]) * 1000,
                        (beats[-1] - started[0]) * 1000,
                        max(b - a for a, b in zip(beats, beats[1:])) * 1000,
                    )
                )
        finally:
            manager.close()
    print("isolated" if isolated else "in_process", "return_ms, ready_ms, max_gap_ms")
    print("cold", *(round(x, 3) for x in durations[0]))
    print("reload_median", *(round(statistics.median(xs), 3) for xs in zip(*durations[1:])))


if __name__ == "__main__":
    app = QCoreApplication([])
    measure(False)
    measure(True)
