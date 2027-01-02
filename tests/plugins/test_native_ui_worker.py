"""原生卡片直接接收 Qt 输入。计算只能在所属视图的独立业务进程执行。"""

import json
import os
import threading
import time

import pytest
from PyQt5.QtCore import QEvent, QPointF, Qt, QTimer
from PyQt5.QtGui import QMouseEvent

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write

ENTRY = """
import os
from PyQt5.QtWidgets import QWidget
from PyQt5.QtCore import QPoint

class Panel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(1200, 780)
        self.moves = []
        self.received = []
        self.pid = os.getpid()

    def bind_worker(self, port):
        self.port = port
        port.submit("run", "start", self.received.append)

    def mouseMoveEvent(self, e):
        self.moves.append(e.pos())

def register_ui(registry):
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id="panel",
        widget_class=Panel,
        container="bottom",
        title="原生",
    )
"""

WORKER = """
import os
import time
from .helper import PID

def run(value):
    if value == 'exit':
        os._exit(23)
    if value == 'hang':
        time.sleep(8)
    if value == 'error':
        raise ValueError('rejected')
    if value == 'slow':
        time.sleep(0.15)
    return [PID, value]
"""


@pytest.fixture(params=["legacy", "canonical"])
def native(tmp_path, qtbot, request):
    path = tmp_path / "test-native"
    manifest = path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, json.dumps({"ui_worker": {"actions": ["run"], "timeout_ms": 1200}}))
    ui = path / "ui" / "pyqt5" if request.param == "canonical" else path / "ui"
    ui.mkdir(parents=True)
    write(ui / "__init__.py", ENTRY)
    write(ui / "worker.py", WORKER)
    write(ui / "helper.py", "import os\nPID = os.getpid()\n")
    registry = UIPluginRegistry()
    assert registry.load_plugin(path.name, path)
    try:
        yield registry, path
    finally:
        registry.unload_plugin(path.name)


def panel(native, qtbot):
    registry, path = native
    widget = registry._floating_cards["panel"].widget_class()
    qtbot.addWidget(widget)
    widget.show()
    assert hasattr(widget, "port")
    qtbot.waitUntil(lambda: bool(widget.received), timeout=5000)
    return widget


def test_native_render_and_worker_ownership(native, qtbot, qapp):
    widget = panel(native, qtbot)
    other = panel(native, qtbot)
    assert widget.pid == os.getpid() != widget.received[0][0] != other.received[0][0]
    assert not hasattr(widget, "_frame")
    frame = widget.grab()
    assert frame.width() == widget.width() * widget.devicePixelRatioF()
    for i in range(120):
        p = QPointF(1000 + i, 750)
        event = QMouseEvent(
            QEvent.Type.MouseMove, p, Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier
        )
        qapp.sendEvent(widget, event)
    assert [point.x() for point in widget.moves] == list(range(1000, 1120))
    threads = []
    assert widget.port.submit("run", "slow", lambda result: threads.append(threading.current_thread()))
    for i in range(80):
        assert widget.port.submit("run", i, widget.received.append, replace=True)
    assert not widget.port.submit("unknown", None, widget.received.append)
    qtbot.waitUntil(lambda: len(widget.received) == 2)
    assert widget.received[-1][1] == 79 and threads == [threading.main_thread()]


@pytest.mark.parametrize("failure", ["error", "exit", "hang", "callback"])
def test_worker_failure_is_local(native, qtbot, failure):
    widget = panel(native, qtbot)
    beats = []
    timer = QTimer(widget)
    timer.timeout.connect(lambda: beats.append(time.monotonic()))
    timer.start(10)

    def reply(value):
        if failure == "callback":
            raise ValueError("invalid view data")
        widget.received.append(value)

    assert widget.port.submit("run", failure, reply)
    assert widget.port.submit("run", "never-replay", widget.received.append)
    qtbot.waitUntil(lambda: bool(widget.port.error), timeout=4500)
    assert len(widget.received) == 1
    if failure == "hang":
        assert len(beats) > 20
    assert panel(native, qtbot).received[0][1] == "start"


def test_unloading_during_command_discards_reply(native, qtbot):
    widget = panel(native, qtbot)
    proc = widget.port.supervisor._current.process
    assert widget.port.submit("run", "slow", widget.received.append)
    registry, path = native
    assert registry.unload_plugin(path.name)
    assert not widget.port.submit("run", "after", widget.received.append)
    qtbot.waitUntil(lambda: not proc.is_alive(), timeout=3000)
    assert len(widget.received) == 1


def test_native_worker_invalid_reload_keeps_old_view(native, qtbot):
    registry, path = native
    widget = panel(native, qtbot)
    current = registry._native_views[path.name]
    write(path / ".drifox-plugin/plugin.json", json.dumps({"ui_worker": {"actions": ["health"]}}))
    assert not registry.reload_plugin(path.name, path)
    assert registry._native_views[path.name] is current
    assert widget.port.submit("run", "still available", widget.received.append)
    qtbot.waitUntil(lambda: len(widget.received) == 2)
    assert widget.received[-1][1] == "still available"


def test_plain_card_stays_native_and_strict_does_not_import_worker_ui(plugin_reload_host, tmp_path, monkeypatch):
    manager, _ = plugin_reload_host
    root = tmp_path / "test-native"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, json.dumps({"name": root.name, "version": "1.0.0"}))
    ui = root / "ui"
    ui.mkdir()
    write(ui / "__init__.py", 'def register_ui(r):\n    r["ui.slots"]("register",slot="window",entry_id="sample",widget_class=Example)\n')
    monkeypatch.delenv("DRIFOX_REQUIRE_ISOLATED_UI", raising=False)
    discovered = manager._scan_one_plugin_dir(root, "user", activate=False)
    assert discovered.has_component("ui") and "ui_process" not in discovered.manifest
    marker = tmp_path / "executed"
    write(ui / "__init__.py", f"from pathlib import Path\nPath({str(marker)!r}).touch()\n" + ENTRY)
    write(ui / "worker.py", WORKER)
    write(manifest, json.dumps({"name": root.name, "ui_worker": {"actions": ["run"]}}))
    (root / "services").mkdir()
    write(root / "services/__init__.py", "raise RuntimeError('unreachable')")
    isolated = manager._scan_one_plugin_dir(root, "user", activate=False)
    assert isolated.components == {"ui": True}
    monkeypatch.setenv("DRIFOX_REQUIRE_ISOLATED_UI", "1")
    assert not UIPluginRegistry().load_plugin(root.name, root)
    assert not marker.exists()


def test_stale_registry_and_widget_destruction(native, qtbot):
    registry, path = native
    registry.unload_plugin(path.name)
    del registry._native_views
    assert registry.reload_plugin(path.name, path)
    widget = panel(native, qtbot)
    port = widget.port
    widget.deleteLater()
    qtbot.waitUntil(lambda: port.closed)
    assert not registry._native_views[path.name].ports
