"""真实工作台与消息底部面板的布局、折叠和输入对齐。"""

from importlib import import_module
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint

from tests.ui.test_history_first_paint import _reset_to_empty_session, _seed_history


@pytest.mark.ui
def test_reply_panels_and_session_composer(ui_app, qtbot, monkeypatch, ui_capture, tmp_path, request):
    from PyQt5.QtWidgets import QLabel

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    mw, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    from plugins.foundation.utils import app_state
    from plugins.qt_frontend.utils import theme_mode
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "reply-state.json")
    monkeypatch.setattr(app_state, "_cache", {})
    # 窄窗口下成果行的最小高度低于自然高度，覆盖动画解除裁剪时的最后一帧。
    original_size = tm.size()
    request.addfinalizer(lambda: tm.resize(original_size))
    tm.resize(1080, 570)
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
    assert output._header._options_btn.isHidden()  # 仅一项时无需额外的排序行
    ui_capture(group, "actual-artifacts")
    group.tabs["file-changes"].click()
    qtbot.waitUntil(lambda: files.isVisible() and not group._heights)
    assert group.summary.isVisible() and "+1129" in group.summary.text()
    # 只有行数的摘要仍可展开查看列表，但缺少差异和快照时不应启动空任务。
    assert not files._operations() and files.more.isEnabled()
    assert not any(button.isEnabled() for button in (files.undo, files.diff, files.review))
    assert [key for key, tab in group.tabs.items() if tab._selection] == ["file-changes"]
    ui_capture(tm, "reply-selected-dark")
    ui_capture(group, "actual-files")
    ui_capture(card, "actual-inline-files")

    # 同一帧内四个页面一次提交，高度增长时回复底边和页脚不能跳。
    def geometry():
        return group.height(), card.mapTo(tm, QPoint(0, card.height())).y(), card.height() - card.sizeHint().height()

    start_height, bottom_y, _ = geometry()
    frames = []

    def record_frame():
        frames.append(geometry())

    group.heightChanged.connect(record_frame)
    group.flatten.click()
    qtbot.waitUntil(lambda: not group._heights)
    assert files.isVisible() and todo.isVisible() and panel.isVisible() and output.isVisible()
    assert any(start_height < h < group.height() for h, _, _ in frames)
    labels = [
        todo._running_wrap.findChild(QLabel, "taskContent"),
        todo._list_wrap.findChild(QLabel, "taskContent"),
        output.findChild(QLabel, "artifactName"),
        files.files.itemAtPosition(0, 0).widget()._name,
        panel._rows["id"].desc_label,
    ]
    starts = [label.mapTo(group, QPoint()).x() for label in labels]
    assert max(starts) - min(starts) <= 1, starts
    assert len({label.font().pixelSize() for label in labels}) == 1
    ui_capture(group, "actual-flat")
    assert output.y() + group.pages["artifacts"].y() < group.pages["file-changes"].y()
    group.flatten.click()
    qtbot.waitUntil(lambda: files.isVisible() and not todo.isVisible() and not panel.isVisible())
    group.heightChanged.disconnect(record_frame)
    assert all(abs(bottom - bottom_y) <= 1 and abs(error) <= 1 for _, bottom, error in frames), frames
    group.fold.click()
    qtbot.waitUntil(lambda: not files.isVisible())
    assert not group.summary.isVisible()
    assert group.tabs["subagent_run"].marker.isVisible()
    ui_capture(group, "actual-collapsed")
    ui_capture(card, "actual-inline-collapsed")
    panel.add_task("other", "review", "检查声音资源")
    assert group.active is None
    group.tabs["subagent_run"].click()
    qtbot.waitUntil(lambda: panel.isVisible() and not group._heights)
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
        panel._rows["id"].set_description(desc)
        group.flatten.click()
        qtbot.waitUntil(lambda: group.flat and not group._heights)
        assert all(tab._selection == 0 for tab in group.tabs.values())
        ui_capture(tm, "reply-flat-light")
        ui_capture(group, "actual-flat-light")
        tm.set_workbench_visible(False, animate=False)
        todo.update_todos([])
        output.update_artifacts(
            [
                dict(path="/tmp/index.html", description="断潮 · 离线游戏", size=232030),
                dict(path="/tmp/断潮-完整工程.zip", description="断潮 · 源码及成品", size=1524002),
            ]
        )
        files.set_changes(
            [
                dict(path=name, additions=n, deletions=0)
                for name, n in zip(
                    (
                        "package.json",
                        "vite.config.ts",
                        "index.html",
                        "src/a.ts",
                        "src/b.ts",
                        "src/c.ts",
                        "src/d.ts",
                        "src/e.ts",
                    ),
                    (19, 3, 1, 200, 30, 20, 50, 29),
                )
            ],
            mw,
            "test",
        )
        panel.clear()
        for seconds, task in zip(
            (260, 246, 228),
            (
                "独立实现原创现代军事FPS断潮的精美程序化三张地图，仅写入地图文件",
                "实现断潮FPS精美写实低多边形第一人称双手臂模型及射击动画",
                "实现断潮FPS精美专业军事HUD和首屏/暂停菜单，原创黑青色主题",
            ),
        ):
            panel.show_completed_task(
                str(seconds), "build", task, "deepseek/deepseek-v4.1-flash", elapsed_seconds=seconds, success=False
            )
        # 工作台关闭时会恢复先前的侧栏宽度。用实际面板宽度准备宽布局，
        # 避免共享主窗口中较宽的侧栏把这一步仍留在窄布局。
        qtbot.waitUntil(lambda: not tm.is_workbench_visible() and group.flat and not group._heights)
        if group.width() <= 650:
            tm.resize(tm.width() + 720 - group.width(), tm.height())
        qtbot.waitUntil(lambda: group.width() > 650 and group.flat and not group._heights)
        # 同一轮同时出现多项成果、变更操作、历史子代理。放大字体时也不能裁掉最后一行。
        qtbot.waitUntil(
            lambda: all(page.height() >= page.sizeHint().height() for page in group.pages.values() if page.isVisible())
        )
        assert output._list_cols == 1
        sizes = output.findChildren(QLabel, "artifactMeta")
        assert len(sizes) == 2 and all(label.width() >= label.sizeHint().width() for label in sizes)
        page = group.pages["file-changes"]
        for button in (files.more, files.review, files.undo, files.diff):
            assert button.mapTo(page, QPoint(0, button.height())).y() < page.height()
        file_font = files.files.itemAtPosition(0, 0).widget()._name.font().pixelSize()
        for row in panel._rows.values():
            # 宽面板已按当前设计展示模型名。描述、身份、模型三列必须可见且不重叠。
            assert row.desc_label.isVisible() and row.agent_label.isVisible() and row.model_label.isVisible()
            assert row.model_label.text() == "deepseek/deepseek-v4.1-flash"
            assert row.agent_label.geometry().right() < row.model_label.x()
            assert row.desc_label.font().pixelSize() == file_font
            assert row.desc_label.geometry().right() < row.agent_label.x()
        ui_capture(group, "actual-history")
    finally:
        tm.workbench_panel.close_card_tab("test-detail")
        tm.set_workbench_visible(False, animate=False)
        detail.deleteLater()
        theme_mode.set_mode(prior_mode, save=False)


@pytest.mark.ui
def test_mixed_file_change_rows(ui_app, qtbot, tmp_path):
    """纯统计、内嵌补丁和可还原快照共存时，操作只包含有依据的文件。"""
    module = import_module("plugins.system-file-changes.ui.changes_panel")
    host = ui_app["chat_window"]
    sid = host._current_session_id_for_extras()
    files = module.FileChangesPanel(host)
    qtbot.addWidget(files)
    summary = dict(path="summary.py", additions=3, deletions=0)
    patch = "--- inline.py\n+++ inline.py\n@@ -1 +1 @@\n-old\n+inline"
    inline = dict(path="inline.py", additions=1, deletions=1, inline_diff=patch)
    files.set_changes([summary], host, sid)
    files.set_changes([summary, inline], host, sid)
    assert files.diff.isEnabled() and files.review.isEnabled() and not files.undo.isEnabled()
    files._open_row_diff(summary)
    assert files._reports is None

    backup = tmp_path / "edit.bak"
    backup.write_bytes(b"old\n")
    backup.with_suffix(".after.bak").write_bytes(b"saved\n")
    op = dict(file_path=str(tmp_path / "saved.py"), backup_path=str(backup))
    saved = dict(path=op["file_path"], additions=1, deletions=1, operations=[op])
    files.set_changes([summary, inline, saved], host, sid)
    assert files.undo.isEnabled() and files._operations() == [op]
    task = module.compute_review_task(files.rows)
    assert task["file_count"] == 2 and "summary.py" not in task["task_description"]
    assert patch in task["task_description"] and "+saved" in task["task_description"]
    assert "operations" not in summary and "operations" not in inline
