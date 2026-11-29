"""通过真实插件入口、Qt 键盘和 WebEngine 验证终端。"""

import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QEventLoop, Qt, QTimer
from PyQt5.QtTest import QTest

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from tools.ui_driver import place_offscreen

pytestmark = pytest.mark.ui


def terminal_text(view):
    results = []
    loop = QEventLoop()
    view.page().toPlainText(lambda value: (results.append(value), loop.quit()))
    QTimer.singleShot(1000, loop.quit)
    loop.exec()
    return results[0] if results else None


def test_project_shell_keyboard_appearance_and_close(qtbot, tmp_path):
    registry = UIPluginRegistry()
    plugin = Path(__file__).resolve().parents[2] / "plugins" / "terminal"
    assert registry.load_plugin("terminal", plugin)
    info = next(info for info in registry.get_workbench_tabs() if info.page_id == "terminal")
    ctx = {"project_root": str(tmp_path), "window_id": "a", "font_size": 15, "font_family": "Arial"}
    page = info.widget_class(context={"context_provider": lambda: ctx})
    qtbot.addWidget(page)
    assert not page._groups
    page.resize(560, 340)
    place_offscreen(page)
    group = page._stack.currentWidget()
    view = group.tabs.currentWidget()
    # 文件内容不出现在输入行，只有 shell 确实在目标目录执行命令才会命中。
    (tmp_path / "marker.txt").write_bytes(b"WORKBENCH-READY\n")
    qtbot.waitUntil(lambda: bool(terminal_text(view).strip()), timeout=15000)
    command = "type marker.txt" if sys.platform == "win32" else "cat marker.txt"
    QTest.keyClicks(view.focusProxy(), command)
    QTest.keyClick(view.focusProxy(), Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: "WORKBENCH-READY" in terminal_text(view), timeout=10000)

    ctx.update(font_size=19, is_dark=False)
    page.refresh_theme()
    assert group.selector.font().pixelSize() == 19
    assert group.menu.font().family() == "Arial"

    group.add_button.click()
    assert group.tabs.count() == 2
    group.close_button.click()
    assert group.tabs.currentWidget() is view
    ctx["window_id"] = "b"
    page.refresh_data()
    assert page._stack.currentWidget() is not group
    ctx["window_id"] = "a"
    page.refresh_data()
    assert page._stack.currentWidget() is group

    # 热卸载使用 deleteLater()，不会给插件页发 closeEvent。
    from importlib import import_module

    bridge_type = import_module(info.widget_class.__module__).TerminalBridge
    session = view.findChild(bridge_type).session
    page.deleteLater()
    qtbot.waitUntil(lambda: not session.thread.is_alive(), timeout=5000)
    registry.unload_plugin("terminal")
