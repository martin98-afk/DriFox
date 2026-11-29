"""通过真实插件入口、Qt 键盘和 WebEngine 验证终端。"""

import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QTimer
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QLabel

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
    # 宿主可为通用 QLabel 指定独立字体，终端目录名必须仍跟随系统设置。
    page.setStyleSheet('QLabel { font-family: "Courier New"; font-size: 9px; }')
    place_offscreen(page)
    group = page._stack.currentWidget()
    directory = group.findChild(QLabel, "terminalDirectory")
    assert directory.font().family() == group.selector.font().family() == "Arial"
    assert directory.font().pixelSize() == group.selector.font().pixelSize() == 15
    view = group.tabs.currentWidget()
    # 宿主字体是比例字体时 xterm 必须退回系统等宽字体，否则字符被撑开错位。
    from PyQt5.QtGui import QFontDatabase, QFontInfo
    fixed = QFontInfo(QFontDatabase.systemFont(QFontDatabase.FixedFont)).family()
    assert group.appearance["monospace"][-1] == fixed
    # 文件内容不出现在输入行，只有 shell 确实在目标目录执行命令才会命中。
    (tmp_path / "marker.txt").write_bytes(b"WORKBENCH-READY\n")
    qtbot.waitUntil(lambda: bool(terminal_text(view).strip()), timeout=15000)
    command = "type marker.txt" if sys.platform == "win32" else "cat marker.txt"
    QTest.keyClicks(view.focusProxy(), command)
    QTest.keyClick(view.focusProxy(), Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: "WORKBENCH-READY" in terminal_text(view), timeout=10000)

    # 从底部点轨道中央，再抓住滑块拖到顶端，直接检查实际可见的历史输出。
    (tmp_path / "marker.txt").write_bytes(b"".join(f"log-row-{i:03}\n".encode() for i in range(200)))
    target = view.focusProxy()
    QTest.keyClicks(target, command)
    QTest.keyClick(target, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: "log-row-199" in terminal_text(view))
    midpoint = QPoint(target.width() - 7, target.height() // 2)
    QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=midpoint)
    qtbot.waitUntil(lambda: "log-row-199" not in terminal_text(view) and "log-row-" in terminal_text(view))
    top = QPoint(midpoint.x(), 6)
    QTest.mousePress(target, Qt.MouseButton.LeftButton, pos=midpoint)
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(top),
        QPointF(target.mapToGlobal(top)),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(target, move)
    QTest.mouseRelease(target, Qt.MouseButton.LeftButton, pos=top)
    qtbot.waitUntil(lambda: "log-row-000" in terminal_text(view))

    ctx.update(font_family="Segoe UI", font_size=19, is_dark=False)
    page.refresh_theme()
    assert directory.font().pixelSize() == group.selector.font().pixelSize() == 19
    assert directory.font().family() == group.selector.font().family() == group.menu.font().family() == "Segoe UI"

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
