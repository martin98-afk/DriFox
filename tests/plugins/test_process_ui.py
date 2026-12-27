"""独立 UI 入口、像素、输入、崩溃回退与卸载。"""

import json
import os
import time

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write

ENTRY = """
import os
from PyQt5.QtWidgets import QPushButton
from pathlib import Path
assert os.getpid() != {parent}
class Button(QPushButton):
    def __init__(self):
        super().__init__('hello')
        self.clicked.connect(self.click_proof)
    def click_proof(self):
        {effect}
def register_ui(registry):
    registry.register_window("test-remote", "example", Button)
    registry.register_floating_card("test-remote", "side", Button, "right")
"""


def wait_for(check):
    end = time.monotonic() + 10
    while not check():
        assert time.monotonic() < end
        QTest.qWait(20)


def test_process_ui(qapp, tmp_path):
    registry = UIPluginRegistry()
    name = "test-remote"
    manifest = tmp_path / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir()
    write(manifest, json.dumps({"ui_process":{"windows":[{"id":"example"}],"cards":[{"id":"side"}]}}))
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    marker = tmp_path / "clicked"
    good = ENTRY.format(parent=os.getpid(),effect=f"Path({str(marker)!r}).touch()")
    write(entry,good)
    widget = None
    try:
        assert registry.load_plugin(name,tmp_path)
        controller = registry._isolated_ui[name]
        assert "side" in registry._floating_cards
        widget = registry._windows["example"].widget_class()
        widget.resize(170,55)
        widget.show()
        wait_for(lambda: widget._frame is not None)
        assert widget._frame.width() == 170
        QTest.mouseClick(widget,Qt.LeftButton)
        wait_for(marker.exists)
        marker.unlink()
        write(entry,ENTRY.format(parent=os.getpid(),effect="os._exit(37)"))
        assert registry.reload_plugin(name,tmp_path)
        wait_for(lambda: widget._generation == 2)
        QTest.mouseClick(widget,Qt.LeftButton)
        wait_for(lambda: controller.snapshot()["generation"] == 1 and widget._generation == 1)
        assert not marker.exists()
        QTest.mouseClick(widget,Qt.LeftButton)
        wait_for(marker.exists)
        write(entry,good+"\ndef __drifox_health__(): return False\n")
        assert registry.reload_plugin(name,tmp_path)
        wait_for(lambda: not controller.snapshot()["pending"])
        assert controller.snapshot()["generation"] == 1
        write(manifest,"{}")
        assert not registry.reload_plugin(name,tmp_path)
    finally:
        if widget:
            widget.close()
        registry.unload_plugin(name)
    assert not controller.snapshot()["ready"]
