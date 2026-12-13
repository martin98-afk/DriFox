"""临时验证：收起动画会缩回 chip。"""

import sys
from pathlib import Path

import pytest

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from tools.ui_driver import place_offscreen

pytestmark = pytest.mark.ui


def test_collapse_animation(qtbot, tmp_path, monkeypatch):
    from app.plugins.loaders.plugin_tool_loader import load_plugin_tools
    from app.tools.registry import ToolRegistry

    plugins = Path(__file__).resolve().parents[2] / "plugins"
    tools = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: tools)
    load_plugin_tools(registry=tools, plugin_roots=[plugins])
    entry = tools.get("background_task")
    (tmp_path / "hold.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    result = entry.impl({"workdir": tmp_path, "team_window_id": "a"}, action="start", command=f'"{sys.executable}" -u hold.py')
    assert result.success, result.error
    from drifox_terminal.tasks import manager

    (task,) = manager.tasks_for_window("a")

    registry = UIPluginRegistry()
    assert registry.load_plugin("terminal", plugins / "terminal")
    info = next(info for info in registry.get_workbench_tabs() if info.page_id == "terminal")
    ctx = {"project_root": str(tmp_path), "window_id": "a", "font_size": 15, "font_family": "Arial"}
    page = info.widget_class(context={"context_provider": lambda: ctx})
    qtbot.addWidget(page)
    page.resize(680, 520)
    place_offscreen(page)
    group = page._stack.currentWidget()
    try:
        qtbot.waitUntil(lambda: group.tasks_button.isVisible(), timeout=5000)
        group.tasks_button.click()
        qtbot.waitUntil(lambda: group.task_panel.isVisible(), timeout=5000)
        qtbot.wait(500)
        full = group.task_panel.geometry()
        group.hide_task_panel()
        qtbot.wait(80)
        mid = group.task_panel.geometry()
        assert mid != full, (full, mid)
        assert mid.width() < full.width(), (full, mid)
        qtbot.waitUntil(lambda: not group.task_panel.isVisible(), timeout=5000)
    finally:
        manager.stop(task.task_id, "a")
        page.deleteLater()
        registry.unload_plugin("terminal")
