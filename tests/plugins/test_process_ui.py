"""独立 UI 入口、像素、输入、崩溃回退与卸载。"""

import json
import os
import time

from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QInputMethodEvent, QWheelEvent
from PyQt5.QtTest import QTest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write

ENTRY = """
import os
from PyQt5.QtWidgets import QPushButton
from pathlib import Path
assert os.getpid() != {parent}
class Button(QPushButton):
    def __init__(self, parent):
        super().__init__('hello', parent)
        self.clicked.connect(self.click_proof)
    def click_proof(self):
        {effect}
def register_ui(registry):
    registry["ui.slots"]("register", slot="window", entry_id="example", widget_class=Button)
    registry["ui.slots"]("register", slot="card:floating", entry_id="side", widget_class=Button, container="right")
"""


def wait_for(check):
    end = time.monotonic() + 10
    while not check():
        assert time.monotonic() < end
        QTest.qWait(20)


def test_lazy_card_from_relative_install_path(qtbot, tmp_path, monkeypatch):
    """源码启动使用 .drifox/plugins，安装后第一次打开才创建子进程。"""
    from pathlib import Path

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DRIFOX_DATA_DIR", ".drifox")
    registry = UIPluginRegistry()
    path = Path(".drifox/plugins/test-remote")
    manifest = path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    (tmp_path / ".drifox" / "test-flag").touch()
    layout = {"lazy": True, "cards": [{"id": "side", "container": "bottom"}]}
    write(manifest, json.dumps({"ui_process": layout}))
    entry = path / "ui/__init__.py"
    entry.parent.mkdir()
    marker = tmp_path / "clicked"
    write(
        entry,
        f"""
import os
from pathlib import Path
from PyQt5.QtWidgets import QPushButton, QWidget

assert (Path(os.environ["DRIFOX_DATA_DIR"]) / "test-flag").is_file()

class Card(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(600, 400)
        button = QPushButton("Test", self)
        button.setGeometry(400, 280, 100, 40)
        button.clicked.connect(lambda: Path({str(marker)!r}).touch())

def register_ui(registry):
    registry["ui.slots"]("register", slot="card:floating", entry_id="side", widget_class=Card, container="right")
""",
    )
    widget = None
    try:
        assert registry.load_plugin("test-remote", path)
        controller = registry._isolated_ui["test-remote"]
        assert not controller.snapshot()["pending"]
        widget = registry._floating_cards["side"].widget_class()
        widget.resize(300, 200)
        widget.show_card()
        wait_for(lambda: controller.snapshot()["error"] or widget._frame is not None)
        assert not controller.snapshot()["error"]
        assert widget._frame is not None and controller._current.process.pid != os.getpid()
        # 固定尺寸的子窗口被压缩为一半，点击代理上实际绘出的按钮中心。
        qtbot.mouseClick(widget, Qt.MouseButton.LeftButton, pos=QPoint(225, 150))
        wait_for(marker.exists)
    finally:
        if widget:
            widget.close()
        registry.unload_plugin("test-remote")


def test_new_ui_child_accepts_running_hosts_previous_config(tmp_path):
    """spawn 会从磁盘导入新入口，但发起启动的宿主可能还在用旧版参数。"""
    from drifox_zero.loaders.process_service import _Worker
    from plugins.qt_frontend.loaders.isolated_ui import _serve

    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    write(entry, ENTRY.format(parent=os.getpid(), effect="pass"))
    previous = ("test-remote", ("example", "side"), ())
    worker = _Worker(tmp_path, previous, 5, entry=_serve, component="ui")
    try:
        assert worker.call("health") is None
    finally:
        worker.close()


def test_process_ui(qapp, tmp_path):
    registry = UIPluginRegistry()
    name = "test-remote"
    manifest = tmp_path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir()
    write(manifest, json.dumps({"ui_process": {"windows": [{"id": "example"}], "cards": [{"id": "side"}]}}))
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    marker = tmp_path / "clicked"
    good = ENTRY.format(parent=os.getpid(), effect=f"Path({str(marker)!r}).touch()")
    write(entry, good)
    widget = None
    try:
        assert registry.load_plugin(name, tmp_path)
        controller = registry._isolated_ui[name]
        assert "side" in registry._floating_cards
        widget = registry._windows["example"].widget_class()
        widget.resize(170, 55)
        widget.show()
        wait_for(lambda: widget._frame is not None)
        assert widget._frame.width() == 170
        QTest.mouseClick(widget, Qt.LeftButton)
        wait_for(marker.exists)
        marker.unlink()
        QTest.keyClick(widget, Qt.Key_Space)
        wait_for(marker.exists)
        marker.unlink()
        # 等待下一帧前暂存的输入必须在切换时丢弃。
        widget._timer.stop()
        QTest.mouseClick(widget, Qt.LeftButton)
        widget._timer.stop()
        assert widget._events
        write(entry, ENTRY.format(parent=os.getpid(), effect="os._exit(37)"))
        assert registry.reload_plugin(name, tmp_path)
        # 不能等下一代就绪才清理。在途旧帧可能先返回并触发下一次输入分派。
        assert not widget._events
        wait_for(lambda: controller.snapshot()["generation"] == 2)
        widget._timer.start(20)
        wait_for(lambda: widget._generation == 2 and widget._frame is not None)
        assert not marker.exists() and not widget._events
        QTest.mouseClick(widget, Qt.LeftButton)
        wait_for(
            lambda: controller.snapshot()["generation"] == 1 and widget._generation == 1 and widget._frame is not None
        )
        assert not marker.exists()
        QTest.mouseClick(widget, Qt.LeftButton)
        wait_for(marker.exists)
        write(entry, good + "\ndef __drifox_health__(): return False\n")
        assert registry.reload_plugin(name, tmp_path)
        wait_for(lambda: not controller.snapshot()["pending"])
        assert controller.snapshot()["generation"] == 1
        assert controller.snapshot()["error"]
        write(entry, "def register_ui(")
        assert registry.reload_plugin(name, tmp_path)
        wait_for(lambda: not controller.snapshot()["pending"])
        assert controller.snapshot()["generation"] == 1
        marker.unlink()
        QTest.mouseClick(widget, Qt.LeftButton)
        wait_for(marker.exists)
        write(manifest, "{}")
        assert not registry.reload_plugin(name, tmp_path)
    finally:
        if widget:
            widget.close()
        registry.unload_plugin(name)
    assert not controller.snapshot()["ready"]


def test_remote_input_requires_visible_generation(qapp, tmp_path):
    registry = UIPluginRegistry()
    manifest = tmp_path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir()
    write(manifest, json.dumps({"ui_process": {"windows": [{"id": "input"}]}}))
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    receipt = tmp_path / "receipt"
    write(
        entry,
        f"""
from pathlib import Path
from PyQt5.QtWidgets import QLineEdit
class Input(QLineEdit):
    def wheelEvent(self, event):
        Path({str(receipt)!r}).write_bytes((self.text() + str(event.angleDelta().y())).encode())
def register_ui(registry):
    registry["ui.slots"]("register", slot="window", entry_id="input", widget_class=Input)
""",
    )
    widget = None
    try:
        assert registry.load_plugin("remote-input", tmp_path)
        widget = registry._windows["input"].widget_class()
        widget.resize(160, 40)
        widget.show()
        QTest.mouseClick(widget, Qt.LeftButton)
        assert not widget._events
        wait_for(lambda: widget._frame is not None)
        commit = QInputMethodEvent()
        commit.setCommitString("中文")
        qapp.sendEvent(widget, commit)
        wheel = QWheelEvent(
            QPointF(8, 8), QPointF(8, 8), QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False
        )
        qapp.sendEvent(widget, wheel)
        wait_for(receipt.exists)
        assert receipt.read_text(encoding="utf-8") == "中文-120"
    finally:
        if widget:
            widget.close()
        registry.unload_plugin("remote-input")


def test_ui_process_rejects_duplicate_ids_before_launch(qapp, tmp_path):
    registry = UIPluginRegistry()
    manifest = tmp_path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir()
    write(manifest, json.dumps({"ui_process": {"windows": [{"id": "same"}], "cards": [{"id": "same"}]}}))
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    write(entry, "raise AssertionError('must never enter host')")
    assert not registry.load_plugin("duplicate", tmp_path)
    assert not registry._isolated_ui
    assert "same" not in registry._windows
    assert "same" not in registry._floating_cards


def test_strict_ui_rejects_unisolated_before_import_and_allows_lazy_tabs(qapp, tmp_path, monkeypatch):
    registry = UIPluginRegistry()
    monkeypatch.setenv("DRIFOX_REQUIRE_ISOLATED_UI", "1")
    name = "remote-tab"
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    manifest = tmp_path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir()
    marker = tmp_path / "imported"
    write(manifest, "{}")
    write(
        entry,
        f"""from pathlib import Path
import os
Path({str(marker)!r}).touch()
def render(ctx):
    assert set(ctx) == {{"is_dark"}}
    return str(ctx["is_dark"]) + str(os.getpid())
def register_ui(registry):
    registry["ui.slots"]("register", slot="welcome:tab", entry_id="{name}", label="tab", render_func=render)
""",
    )
    assert not registry.load_plugin(name, tmp_path)
    assert not marker.exists()
    write(manifest, json.dumps({"ui_process": {"tabs": [{"id": name}], "lazy": True}}))
    try:
        assert registry.load_plugin(name, tmp_path)
        assert not marker.exists()
        render = registry.get_welcome_tabs()[name].render_func
        assert render({"is_dark": True, "session_id": "private"}) == "加载中…"
        wait_for(lambda: not render.jobs)
        child = registry._isolated_ui[name]._current.process
        assert child.pid != os.getpid()
        assert render({"is_dark": True}) == f"True{child.pid}"
    finally:
        registry.unload_plugin(name)


def test_ui_migration_is_transactional(qapp, tmp_path):
    registry = UIPluginRegistry()
    name = "test-state"
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    manifest = tmp_path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir()
    write(manifest, json.dumps({"ui_process": {"cards": [{"id": name}]}}))
    code = """
from PyQt5.QtWidgets import QPushButton
class Counter(QPushButton):
    LIVE_SCHEMA = 1
    def __init__(self):
        super().__init__('42')
    def dump_live(self):
        return self.text()
    def restore_live(self, version, data):
        self.setText(str(int(data) + 1))
        return version == 1
    def validate_live(self):
        return self.text() == '43'
def register_ui(registry):
    registry["ui.slots"]("register", slot="card:floating", entry_id='test-state', widget_class=Counter)
"""
    write(entry, code)
    try:
        assert registry.load_plugin(name, tmp_path)
        controller = registry._isolated_ui[name]
        wait_for(lambda: controller.snapshot()["ready"])
        for good in (False, True):
            candidate = code.replace("LIVE_SCHEMA = 1", "LIVE_SCHEMA = 2")
            write(entry, candidate if good else candidate.replace("'43'", "'44'"))
            assert registry.reload_plugin(name, tmp_path)
            wait_for(lambda: not controller.snapshot()["pending"])
            assert bool(controller.snapshot()["error"]) != good
            expected = [2, "43"] if good else [1, "42"]
            with controller._calls:
                assert controller._current.call("dump") == [{name: expected}]
    finally:
        registry.unload_plugin(name)
