"""通过真实插件入口、Qt 键盘和 Servo 验证终端。"""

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
    from app.widgets.servo_view import ServoView

    web = view if isinstance(view, ServoView) else view.findChild(ServoView)
    web.runJavaScript("document.body?.innerText || ''", lambda value: (results.append(value or ""), loop.quit()))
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

    fixed = QFontInfo(QFontDatabase.systemFont(QFontDatabase.FixedFont))
    assert group.appearance["monospace"][-1] == (fixed.family() if fixed.fixedPitch() else "monospace")
    # 文件内容不出现在输入行，只有 shell 确实在目标目录执行命令才会命中。
    (tmp_path / "marker.txt").write_bytes(b"WORKBENCH-READY\n")
    qtbot.waitUntil(lambda: bool(terminal_text(view).strip()), timeout=15000)
    command = "type marker.txt" if sys.platform == "win32" else "cat marker.txt"
    QTest.keyClicks(view, command)
    QTest.keyClick(view, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: "WORKBENCH-READY" in terminal_text(view), timeout=10000)

    # 从底部点轨道中央，再抓住滑块拖到顶端，直接检查实际可见的历史输出。
    (tmp_path / "marker.txt").write_bytes(b"".join(f"log-row-{i:03}\n".encode() for i in range(200)))
    target = view.focusProxy() or view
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


@pytest.mark.skipif(sys.platform != "win32", reason="验证 PowerShell / ConPTY 的实际窗口列数")
def test_narrow_terminal_help_and_resize(qtbot, tmp_path):
    import shutil

    if not shutil.which("uv"):
        pytest.skip("需要 uv 的真实帮助输出")
    registry = UIPluginRegistry()
    plugin = Path(__file__).resolve().parents[2] / "plugins" / "terminal"
    assert registry.load_plugin("terminal", plugin)
    info = next(info for info in registry.get_workbench_tabs() if info.page_id == "terminal")
    page = info.widget_class(context={"project_root": str(tmp_path), "font_family": "Consolas", "font_size": 16})
    qtbot.addWidget(page)
    page.resize(370, 1100)
    place_offscreen(page)
    view = page._stack.currentWidget().tabs.currentWidget()
    target = view.focusProxy() or view

    def run(command):
        QTest.keyClicks(target, command)
        QTest.keyClick(target, Qt.Key.Key_Return)

    try:
        qtbot.waitUntil(lambda: bool((terminal_text(view) or "").strip()), timeout=15000)
        run("$Host.UI.RawUI.WindowSize.Width > narrow.txt")
        narrow = tmp_path / "narrow.txt"

        def columns(path):
            raw = path.read_bytes() if path.exists() else b""
            value = raw.decode("utf-16" if raw.startswith(b"\xff\xfe") else "utf-8-sig").strip()
            return int(value) if value.isdecimal() else 0

        qtbot.waitUntil(lambda: columns(narrow) > 0)
        assert columns(narrow) == 60
        run("uv --help")
        qtbot.waitUntil(lambda: "Use quiet output" in (terminal_text(view) or ""), timeout=10000)
        page.resize(900, 720)
        wide = tmp_path / "wide.txt"
        run("while ($Host.UI.RawUI.WindowSize.Width -le 60) { Start-Sleep -Milliseconds 50 }; "
            "$Host.UI.RawUI.WindowSize.Width > wide.txt")
        qtbot.waitUntil(lambda: columns(wide) > 60)
    finally:
        page.deleteLater()
        registry.unload_plugin("terminal")


def test_background_task_from_tool_to_terminal(qtbot, tmp_path, monkeypatch):
    from app.plugins.loaders.plugin_tool_loader import load_plugin_tools
    from app.tools.registry import ToolRegistry
    from tools.eol_guard import write_text_keep_eol

    plugins = Path(__file__).resolve().parents[2] / "plugins"
    tools = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: tools)
    load_plugin_tools(registry=tools, plugin_roots=[plugins])
    entry = tools.get("background_task")
    assert entry and entry.source == "plugin:terminal"
    subdir = tmp_path / "child"
    subdir.mkdir()
    write_text_keep_eol(
        subdir / "demo.py",
        (
            "import sys, time\n"
            "from pathlib import Path\n"
            "print('first output', flush=True)\n"
            "print('answer=' + input(), flush=True)\n"
            "print('last output', file=sys.stderr)\n"
            "while not Path('finish').exists(): time.sleep(0.02)\n"
            "sys.exit(7)\n"
        ),
    )
    command = f'"{sys.executable}" -u demo.py'
    denied = entry.impl({"workdir": tmp_path, "capabilities": {}}, action="start", command=command)
    assert not denied.success and "process.policy" in denied.error
    result = entry.impl({"workdir": tmp_path, "team_window_id": "a"}, action="start", command=command, cwd="child")
    assert result.success, result.error
    from drifox_terminal.tasks import manager

    (task,) = manager.tasks_for_window("a")
    assert not manager.tasks_for_window("b")
    other = {"workdir": tmp_path, "window_id": "b"}
    assert task.task_id not in entry.impl(other, action="list").content
    for action in ("logs", "stop"):
        assert not entry.impl(other, action=action, task_id=task.task_id).success

    registry = UIPluginRegistry()
    assert registry.load_plugin("terminal", plugins / "terminal")
    info = next(info for info in registry.get_workbench_tabs() if info.page_id == "terminal")
    from types import SimpleNamespace
    from PyQt5.QtWidgets import QWidget
    from app.widgets.tab_manager_window import TabManagerWindow
    from app.widgets.workbench_panel import WorkbenchPanel

    active = {"window_id": "a", "font_size": 15}

    class ChatTab(QWidget):
        def _build_ui_context(self):
            return {**active, "project_root": str(tmp_path), "window_id": self._window_id, "main_widget": self}

    chats = {}
    for window_id in ("a", "b"):
        chat = ChatTab()
        chat._window_id = window_id
        qtbot.addWidget(chat)
        chats[window_id] = chat
    host = SimpleNamespace(_window_id="global", get_current_window=lambda: chats[active["window_id"]])
    host._build_ui_context = lambda: TabManagerWindow._build_ui_context(host)
    panel = SimpleNamespace(_host_window=lambda: host)
    context = WorkbenchPanel._build_page_context(panel, "terminal")
    assert context["window_id"] == "a" and context["main_widget"] is chats["a"]
    page = info.widget_class(context=context)
    qtbot.addWidget(page)
    page.resize(680, 380)
    place_offscreen(page)
    group = page._stack.currentWidget()
    group.close_button.click()
    assert group.selector.isEnabled()

    def open_record():
        group._populate_menu()
        action = next(action for action in group.menu.actions() if action.data() == task.task_id)
        assert task.task_id in action.toolTip() and task.task_id not in action.text()
        assert str(Path(sys.executable).parent) not in action.text()
        assert "运行中" in action.text()
        action.trigger()
        return group.tabs.currentWidget()

    assert entry.metadata["preview_target"]({"action": "start"}, result.content) == task.task_id
    try:
        from app.widgets.markdown_block_viewer import ToolCardWidget
        from app.widgets.render_helpers import render_tool_block

        monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
        monkeypatch.setattr(registry, "open_workbench_page", lambda page_id: page if page_id == "terminal" else None)
        args = {"action": "start", "description": "运行测试"}
        html = render_tool_block("background_task", args, result.content, True, collapsed=True)
        assert f'data-preview-target="{task.task_id}"' in html

        import json

        card = ToolCardWidget({"name": "background_task", "result": result.content, "args_raw": json.dumps(args)})
        qtbot.addWidget(card)
        place_offscreen(card)
        QTest.mouseClick(card._name_label, Qt.MouseButton.LeftButton, pos=QPoint(8, card._name_label.height() // 2))
        view = group.tabs.currentWidget()
        assert view.windowTitle() == task.task_id
        assert open_record() is view

        def shows_first_output():
            record = terminal_text(view) or ""
            assert "first output" in record, (record, manager.get_logs(task.task_id, window_id="a"))

        qtbot.waitUntil(shows_first_output, timeout=10000)
        prompt = view.findChild(QLabel, "terminalCommand")
        assert "demo.py" in prompt.text()
        page.setStyleSheet('QLabel {font-family: "Arial"; font-size: 9px; color: black;}')
        for dark, size in ((True, 15), (False, 19)):
            active.update(is_dark=dark, font_size=size)
            page.refresh_theme()
            assert prompt.font().family() == group.appearance["monospace"][0]
            assert prompt.font().pixelSize() == size - 1
            assert prompt.palette().color(prompt.foregroundRole()).name() == group.appearance["foreground"]
        assert open_record() is view
        active["window_id"] = "b"
        page.refresh_data()
        other_group = page._stack.currentWidget()
        other_group._populate_menu()
        assert not any(action.data() == task.task_id for action in other_group.menu.actions())
        page.show_task(task.task_id)
        assert not other_group.task_views
        page.hide()
        active["window_id"] = "a"
        page.show_task(task.task_id)
        assert page._stack.currentWidget() is group
        assert group.tabs.currentWidget() is view
        page.show()
        group.close_button.click()
        assert task.status == "running"
        view = open_record()
        qtbot.waitUntil(lambda: "first output" in (terminal_text(view) or ""))
        target = view.focusProxy() or view
        QTest.keyClicks(target, "ok")
        QTest.keyClick(target, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: "answer=ok" in (terminal_text(view) or ""))
        group.menu.popup(group.selector.mapToGlobal(QPoint(0, group.selector.height())))
        current_action = next(action for action in group.menu.actions() if action.data() == task.task_id)
        assert "运行中" in current_action.text()
        (subdir / "finish").touch()
        qtbot.waitUntil(lambda: "已退出" in current_action.text(), timeout=10000)
        group.menu.hide()
        qtbot.waitUntil(lambda: "退出码 7" in (terminal_text(view) or ""), timeout=10000)
        record = terminal_text(view)
        assert "answer=ok" in record, (record, task.tail(50))
        assert "first output" in record, (record, task.tail(50))
        assert (
            record.index("first output")
            < record.index("answer=ok")
            < record.index("last output")
            < record.index("退出码 7")
        )
        group.close_button.click()
        assert not group.task_views
        assert manager.get(task.task_id, "a") is None
        assert task._record.closed
        group._populate_menu()
        assert not any(action.data() == task.task_id for action in group.menu.actions())
    finally:
        if task.status == "running":
            manager.stop(task.task_id, "a")
        page.deleteLater()
        registry.unload_plugin("terminal")
