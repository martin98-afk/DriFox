"""Compare Servo multi tab host count, resident memory, and cold load time."""

import json
import time

import psutil
from PyQt5 import sip
from PyQt5.QtWidgets import QGridLayout, QWidget
import pytest

from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


def _measure_mode(qtbot, mode, tabs=4):
    owner = QWidget()
    owner.resize(960, 640)
    layout = QGridLayout(owner)
    layout.setContentsMargins(0, 0, 0, 0)
    shared_owner = QWidget(owner) if mode == "shared" else None
    views = []
    processes = set()
    started_at = {}
    loaded_at = {}
    for index in range(tabs):
        view = ServoView(owner, transparent=True, chat_owner=shared_owner)
        view.resize(480, 320)
        layout.addWidget(view, index // 2, index % 2)
        view.loadFinished.connect(lambda ok, i=index: loaded_at.setdefault(i, time.perf_counter()))
        views.append(view)
    qtbot.addWidget(owner)
    owner.show()

    try:
        for index, view in enumerate(views):
            started_at[index] = time.perf_counter()
            view.setHtml(
                f"<body style='margin:0;background:rgb({index * 40},40,80)'>tab {index}</body>"
            )
        qtbot.waitUntil(lambda: len(loaded_at) == tabs, timeout=60000)
        qtbot.wait(300)
        processes = {view._process for view in views}
        host_pids = {int(process.processId()) for process in processes}
        trees = []
        for pid in host_pids:
            process = psutil.Process(pid)
            tree = [process, *process.children(recursive=True)]
            trees.extend(item for item in tree if item.is_running())
        tree_rss = sum(process.memory_info().rss for process in trees) / (1024 * 1024)
        host_rss = sum(psutil.Process(pid).memory_info().rss for pid in host_pids) / (1024 * 1024)
        cold_start_ms = {
            "median": round(sorted((loaded_at[i] - started_at[i]) * 1000 for i in range(tabs))[tabs // 2], 1),
            "max": round(max((loaded_at[i] - started_at[i]) * 1000 for i in range(tabs)), 1),
        }
        return {
            "mode": mode,
            "tabs": tabs,
            "host_processes": len(host_pids),
            "process_tree_count": len(trees),
            "host_rss_mb": round(host_rss, 1),
            "process_tree_rss_mb": round(tree_rss, 1),
            "cold_start_ms": cold_start_ms,
        }
    finally:
        for view in views:
            view.shutdownRenderer()
        qtbot.waitUntil(
            lambda: all(
                sip.isdeleted(process) or process.state() == process.NotRunning for process in processes
            ),
            timeout=10000,
        )
        owner.close()


def test_four_tab_host_memory_and_cold_start(qtbot):
    isolated = _measure_mode(qtbot, "isolated")
    shared = _measure_mode(qtbot, "shared")

    print("SERVO_MULTITAB_METRICS=" + json.dumps({"isolated": isolated, "shared": shared}))
    assert isolated["host_processes"] == 4
    assert shared["host_processes"] == 1
    assert all(result["cold_start_ms"]["max"] > 0 for result in (isolated, shared))
