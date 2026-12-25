"""真实工作台与消息底部面板的布局、折叠和输入对齐。"""

from importlib import import_module
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint

from tests.ui.test_history_first_paint import _reset_to_empty_session, _seed_history


@pytest.mark.ui
def test_reply_panels_and_session_composer(ui_app, qtbot, monkeypatch, ui_capture, tmp_path):
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    mw, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    from app.utils import app_state, theme_mode

    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "reply-state.json")
    monkeypatch.setattr(app_state, "_cache", {})
    prior_mode = theme_mode.current_mode()
    theme_mode.set_mode("dark", save=False)
    _reset_to_empty_session(mw)
    messages = [
        {"role": "user", "content": "开发单文件 FPS 游戏"},
        {
            "role": "assistant",
            "content": "工程和共享类型已创建，音效引擎由 build 并行实现。",
            "model_name": "k3.2-flash",
        },
    ]
    mw._switch_to_session_by_id(_seed_history(mw, messages, "开发单文件 FPS 游戏"))
    qtbot.waitUntil(lambda: bool(len(mw._batch_cards) > 1 and mw._batch_cards[1]))
    card = mw._batch_cards[1][0]
    qtbot.waitUntil(lambda: bool(card.viewer and card.is_layout_height_settled()))
    reg = UIPluginRegistry()
    with monkeypatch.context() as patch:
        patch.setattr(UIPluginRegistry, "get_instance", lambda: reg)
        reg.register_card_inline_panel(
            "core", "todo", import_module("plugins.system-core.ui.todo_panel").InlineTodoPanel, order=10
        )
        reg.register_card_inline_panel(
            "files",
            "file-changes",
            import_module("plugins.system-file-changes.ui.changes_panel").FileChangesPanel,
            title="更改",
            order=30,
        )
        reg.register_card_inline_panel(
            "agents", "subagent_run", import_module("plugins.system-subagent.ui.run_panel").SubAgentRunPanel, order=110
        )
        todo = card.ensure_inline_panel("todo")
        todo.update_todos(
            [
                dict(status="in_progress" if not i else "pending", content=t)
                for i, t in enumerate(
                    [
                        "搭建 Vite + TypeScript 工程与共享类型契约",
                        "初始化场景、相机和渲染循环",
                        "实现对象池与资源管理模块",
                        "搭建地图和碰撞检测",
                        "实现音效引擎",
                    ]
                )
            ]
        )
        files = card.ensure_inline_panel("file-changes")
        files.set_changes(
            [
                dict(path=name, additions=n, deletions=0)
                for name, n in zip(
                    (
                        "package.json",
                        "tsconfig.json",
                        "vite.config.ts",
                        "src/pool.ts",
                        "src/main.ts",
                        "index.html",
                        "src/types.ts",
                    ),
                    (22, 20, 20, 478, 209, 96, 284),
                )
            ],
            mw,
            "test",
        )
        panel = card.ensure_inline_panel("subagent_run")
        desc = "实现 Web Audio API 音效引擎，写入 src/audio.ts"
        panel.add_task("id", "build", desc, "deepseek-v4.1-flash", 197)
        panel.set_task_status("id", "正在输出")
        reg.register_card_inline_panel(
            "outputs",
            "artifacts",
            import_module("plugins.artifacts-manager.ui.artifact_panel").InlineArtifactPanel,
            order=20,
        )
        output = card.ensure_inline_panel("artifacts")
        output.update_items([{"path": "/tmp/game.html", "name": "game.html", "description": "可直接运行的单文件游戏"}])
    group = card._reply_panels
    qtbot.waitUntil(lambda: panel.isVisible() and group.height() == group.sizeHint().height())
    assert group.active == "subagent_run" and not todo.isVisible() and not files.isVisible()
    ui_capture(group, "actual-agents")
    group.tabs["todo"].click()
    qtbot.waitUntil(lambda: todo.isVisible() and not panel.isVisible())
    ui_capture(group, "actual-tasks")
    todo._more.click()
    assert todo._list_layout.itemAt(3).widget().isVisible()
    todo._more.click()
    group.tabs["artifacts"].click()
    qtbot.waitUntil(lambda: output.isVisible() and output._list_wrap.isVisible() and not todo.isVisible())
    assert output._header._options_btn.isVisible()
    ui_capture(group, "actual-artifacts")
    group.tabs["file-changes"].click()
    qtbot.waitUntil(lambda: files.isVisible() and not todo.isVisible())
    assert group.summary.isVisible() and "+1129" in group.summary.text()
    ui_capture(group, "actual-files")
    ui_capture(card, "actual-inline-files")
    group.flatten.click()
    qtbot.waitUntil(lambda: files.isVisible() and todo.isVisible() and panel.isVisible() and output.isVisible())
    ui_capture(group, "actual-flat")
    assert output.y() + group.pages["artifacts"].y() < group.pages["file-changes"].y()
    group.flatten.click()
    qtbot.waitUntil(lambda: files.isVisible() and not todo.isVisible() and not panel.isVisible())
    group.fold.click()
    qtbot.waitUntil(lambda: not files.isVisible())
    assert not group.summary.isVisible()
    assert group.tabs["subagent_run"].marker.isVisible()
    ui_capture(group, "actual-collapsed")
    ui_capture(card, "actual-inline-collapsed")
    panel.add_task("other", "review", "检查声音资源")
    assert group.active is None
    group.tabs["subagent_run"].click()
    qtbot.waitUntil(panel.isVisible)
    session = import_module("plugins.system-subagent.ui.session_card")
    facade = SimpleNamespace(
        thread_store=SimpleNamespace(find_turn=lambda *args: {"thread_id": "t"}), latest_task=lambda: {}
    )
    monkeypatch.setattr(session, "_current_facade", lambda: (facade, "test"))
    detail = session.SubAgentSessionCard()
    tm.workbench_panel.open_card_tab("test-detail", "子代理会话", detail)
    tm.set_workbench_visible(True, animate=False)
    try:
        detail.load(
            "id",
            "build",
            [{"type": "ai_response", "content": "正在生成枪声、换弹和弹壳落地的音效。"}],
            dict(
                task_description=desc,
                status="running",
                tool_call_count=2,
                elapsed_seconds=197,
                model_name="deepseek-v4.1-flash",
            ),
        )
        qtbot.waitUntil(lambda: detail._thread_controls.isVisible() and mw._input_card.isVisible())
        ui_capture(detail, "actual-session")
        ui_capture(tm, "actual-layout")
        assert group.width() >= group.flatten.geometry().right()

        def bottom(widget):
            return widget.mapTo(tm, QPoint(0, widget.height())).y()

        qtbot.waitUntil(lambda: abs(bottom(detail._thread_controls) - bottom(mw._bottom_toolbar_strip)) <= 1)
        assert (
            abs(detail._thread_controls.mapTo(tm, QPoint()).y() - mw._input_card_wrapper.mapTo(tm, QPoint()).y()) <= 1
        )
        # 很长的说明应在右侧正文中滚动，不能遮住底部输入区或随刷新重新弹出。
        long_task = "\n".join(f"{i}. {desc}" for i in range(80))
        panel._rows["id"].set_description(long_task)
        detail._summary["task_description"] = long_task
        detail._update_summary_bar()
        assert not panel._rows["id"].desc_label.toolTip() and not detail._brief.toolTip()
        detail._read_task.click()
        qtbot.waitUntil(lambda: detail._full_task.isVisible() and detail.scroll_area.verticalScrollBar().maximum() > 0)
        assert detail._full_task.text() == long_task and not detail._full_task.toolTip()
        assert abs(bottom(detail._thread_controls) - bottom(mw._bottom_toolbar_strip)) <= 1
        detail._read_task.click()
        qtbot.waitUntil(detail._brief.isVisible)
        panel.finish_task("other", success=False)
        group.fold.click()
        theme_mode.set_mode("light", save=False)
        qtbot.waitUntil(lambda: group.isVisible() and not panel.isVisible())
        assert not group.summary.isVisible() and group.tabs["subagent_run"].marker.isVisible()
        ui_capture(tm, "actual-inline-light")
    finally:
        tm.workbench_panel.close_card_tab("test-detail")
        tm.set_workbench_visible(False, animate=False)
        detail.deleteLater()
        theme_mode.set_mode(prior_mode, save=False)
