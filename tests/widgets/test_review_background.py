"""文件更改插件的后台计算、会话归属与按钮回归。"""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtWidgets import QWidget

from tools.eol_guard import write_text_keep_eol

ui = import_module("plugins.system-file-changes.ui")
panel_module = import_module("plugins.system-file-changes.ui.changes_panel")
snapshots = import_module("plugins.system-file-changes.ui.snapshots")


def operation(path, backup, old, new):
    write_text_keep_eol(backup, old)
    write_text_keep_eol(backup.with_suffix(".after.bak"), new)
    return {"file_path": str(path), "backup_path": str(backup), "tool_name": "edit"}


@pytest.fixture
def rows(tmp_path):
    ops = [operation(tmp_path / "a.py", tmp_path / "one.bak", "old\n", "middle\n")]
    ops.extend(operation(tmp_path / name, tmp_path / f"{name}.bak", "", "new\n") for name in ["b", "c", "d"])
    ops.append(operation(tmp_path / "a.py", tmp_path / "last.bak", "middle\n", "last\nline\n"))
    write_text_keep_eol(tmp_path / "a.py", "later round\n")
    return snapshots.compute_file_changes(ops)


def test_snapshot_scope(rows):
    assert [(r["additions"], r["deletions"]) for r in rows] == [(2, 1), (1, 0), (1, 0), (1, 0)]
    task = snapshots.compute_review_task(rows)
    assert task["kind"] == "ok" and task["file_count"] == 4
    assert "+last" in task["task_description"] and "-old" in task["task_description"]
    assert "later round" not in task["task_description"] and "middle" not in task["task_description"]
    assert snapshots.compute_review_task([])["kind"] == "no_diff"


@pytest.mark.parametrize("switch_session", [False, True])
def test_review_button_dispatches_once_to_own_session(qtbot, rows, tmp_path, monkeypatch, switch_session):
    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    host._current_session_id_for_extras = lambda: "original"
    host._resolve_model_config_by_query = Mock(return_value={})
    service = Mock()
    monkeypatch.setattr(panel_module, "pool_for", lambda *a, **kw: {"subagent.run": service})
    monkeypatch.setattr(panel_module.InfoBar, "success", Mock())
    panel = ui.FileChangesPanel(host)
    panel.set_changes(rows, host, "original")
    assert panel.files.itemAtPosition(2, 0) and panel.files.itemAtPosition(3, 0) is None
    assert panel.panel_summary()["description"] == "4 个文件，新增 5 行，删除 1 行"
    panel.more.click()
    assert panel.files.itemAtPosition(3, 0) is not None
    panel.more.click()
    assert panel.files.itemAtPosition(2, 0) and panel.files.itemAtPosition(3, 0) is None
    # 后台回调会校验当前窗口。独立面板测试显式绑定到自己的宿主。
    active = QWidget(host)
    active.get_current_window = lambda: host
    monkeypatch.setattr(panel_module.TabManagerWindow, "get_instance", lambda: active)
    viewer = Mock()
    monkeypatch.setattr("plugins.qt_frontend.widgets.ui_helpers.show_diff_viewer", viewer)
    panel.diff.click()
    qtbot.waitUntil(lambda: viewer.call_count == 1)
    viewer.assert_called_once()
    assert "later round" not in viewer.call_args.args[1]
    with qtbot.waitSignal(panel.reviewReady):
        panel.review.click()
        panel.review.click()
        assert not panel.review.isEnabled()
        if switch_session:
            host._current_session_id_for_extras = lambda: "next"
    qtbot.waitUntil(panel.review.isEnabled)
    if switch_session:
        service.execute_task.assert_not_called()
    else:
        service.execute_task.assert_called_once()
        args = service.execute_task.call_args.kwargs
        assert args["agent_name"] == "code-reviewer" and args["session_id"] == "original"
        assert "+last" in args["task_description"]


def test_plugin_events_coalesce_and_unload(qtbot, rows, monkeypatch, tmp_path):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from drifox_zero.sdk import UIEventBus
    from plugins.qt_frontend.widgets.message_card import MessageCard

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
    bus = UIEventBus()
    monkeypatch.setattr(UIEventBus, "get_instance", lambda: bus)
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    ui.register_ui(UIEntry(registry, "system-file-changes"))
    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    host.session_manager = SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="s"))
    host._current_session_id_for_extras = lambda: "s"
    recorder = Mock()
    recorder.get_operations_for_preview.side_effect = lambda sid, call: rows[int(call)]["operations"]
    host._window_id = "test-review"
    monkeypatch.setattr("plugins.tool_backend.execution.file_changes.executor_for", lambda scope: SimpleNamespace(file_recorder=recorder))
    card = MessageCard("assistant", parent=host)
    try:
        assert not registry.get_footer_actions()
        for call in ("0", "1", "0", "2", "3"):
            bus.publish("assistant_card.tool_result", host=host, card=card, tool_call_id=call, tool_name="edit")
        qtbot.waitUntil(
            lambda: (
                card.get_inline_panel("file-changes") is not None
                and len(card.get_inline_panel("file-changes").rows) == 4
            )
        )
        assert card._assistant_bubble.layout().indexOf(card.get_inline_panel("file-changes").parentWidget()) >= 0
    finally:
        ui.unload_ui(registry)
        bus.unsubscribe_plugin("system-file-changes")
    assert card.get_inline_panel("file-changes") is None


def test_card_stream_and_history_without_snapshots(qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry
    from drifox_zero.sdk import UIEventBus

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
    bus = UIEventBus()
    monkeypatch.setattr(UIEventBus, "get_instance", lambda: bus)
    ui.register_ui(UIEntry(registry, "system-file-changes"))
    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    host._current_session_id_for_extras = lambda: "s"
    # 本用例是独立窗口，之前用例遗留的标签页不能参与差异报告的当前窗口判断。
    monkeypatch.setattr("plugins.qt_frontend.widgets.tab_manager_window.TabManagerWindow._instance", None)
    card = MessageCard("assistant", parent=host)
    history = MessageCard("assistant", parent=host)
    patch = "--- a.py\n+++ a.py\n@@ -1 +1 @@\n-old\n+first"
    messages = [
        dict(role="tool", name="edit", tool_call_id=key, success=ok, diff=diff)
        for key, ok, diff in [
            ("a", True, patch),
            ("b", False, patch),
            ("c", True, patch.replace("-old\n+first", "-first\n+second")),
        ]
    ]
    try:
        for msg in [*messages, messages[-1]]:
            bus.publish(
                "assistant_card.tool_result",
                host=host,
                card=card,
                session_id="s",
                tool_call_id=msg["tool_call_id"],
                tool_name=msg["name"],
                result=msg,
            )
        bus.publish("assistant_card.restored", host=host, card=history, session_id="s", messages=messages)
        qtbot.waitUntil(lambda: not ui._controller.busy)
        panel = card.get_inline_panel("file-changes")
        restored = history.get_inline_panel("file-changes")
        assert restored.rows == panel.rows and restored.parentWidget().collapsed
        assert [(r["path"], r["additions"], r["deletions"]) for r in panel.rows] == [("a.py", 2, 2)]
        assert not panel.undo.isEnabled() and not panel._operations()
        assert "+second" in snapshots.compute_review_task(panel.rows)["task_description"]
        viewer = Mock()
        monkeypatch.setattr("plugins.qt_frontend.widgets.ui_helpers.show_diff_viewer", viewer)
        panel.view_changes()
        qtbot.waitUntil(lambda: viewer.call_count == 1)
        assert "second" in viewer.call_args.args[1]
    finally:
        ui.unload_ui(registry)
        bus.unsubscribe_plugin("system-file-changes")


def test_message_diff_does_not_revive_reverted_edits(tmp_path):
    path = tmp_path / "note"
    ops = [
        dict(operation(path, tmp_path / "one.bak", "old", "new"), call_id="a"),
        dict(operation(path, tmp_path / "two.bak", "new", "old"), call_id="b"),
    ]
    changes = snapshots.compute_file_changes(ops)
    patch = "--- note\n+++ note\n@@ -1 +1 @@\n-old\n+new"
    snapshots.append_message_diffs(changes, ops, {"a": patch, "b": patch})
    assert not changes


def test_panel_width_and_manual_disclosure(qtbot, rows, tmp_path):
    from PyQt5.QtCore import Qt

    host = QWidget()
    host._get_current_workdir = lambda: tmp_path
    qtbot.addWidget(host)
    from plugins.qt_frontend.widgets.inline_disclosure import InlinePanelSection

    panel = ui.FileChangesPanel(host)
    section = InlinePanelSection(panel, "更改", "差异对比", collapsed=True, parent=host)
    host.show()
    panel.set_changes(rows, host, "s")
    assert panel.isHidden()
    summary = section.header._extra_label
    assert summary.isVisible()
    assert section.header.disclosure.x() == summary.geometry().right() + 1 + section.header.layout().spacing()
    assert "+5</span>" in summary.text() and "−1</span>" in summary.text()
    qtbot.keyClick(section.header.disclosure, Qt.Key_Return)
    qtbot.waitUntil(lambda: panel.isVisible() and panel.maximumHeight() > 10000)
    for width, style in [
        (600, Qt.ToolButtonTextBesideIcon),
        (172, Qt.ToolButtonIconOnly),
        (600, Qt.ToolButtonTextBesideIcon),
    ]:
        section.resize(width, panel.sizeHint().height())
        qtbot.waitUntil(lambda: panel.diff.toolButtonStyle() == style)
        assert panel.review.accessibleName() == "审查"
        for button in (panel.undo, panel.diff, panel.review):
            assert button.isVisible() and button.geometry().right() < panel.width()
    qtbot.mouseClick(section.header, Qt.LeftButton)
    panel.set_changes(rows[:2], host, "s")
    qtbot.waitUntil(panel.isHidden)
    assert summary.text().startswith("2 个文件") and "+3</span>" in summary.text() and "−1</span>" in summary.text()


def test_file_row_uses_available_width_at_large_font(qtbot, tmp_path):
    from PyQt5.QtWidgets import QVBoxLayout

    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    panel = ui.FileChangesPanel(host)
    QVBoxLayout(host).addWidget(panel)
    filename = "drifox_workspace_changes_display_probe.md"
    path = tmp_path / "private" / "tmp" / filename
    panel.set_changes([dict(path=str(path), additions=12345, deletions=6789, operations=[])], host, "s")
    host.resize(820, 200)
    host.show()
    row = panel.files.itemAtPosition(0, 0).widget()
    name, directory = row._name, row._directory
    # 单行行控件：目录与文件名同一行，统计与箭头同行右对齐
    qtbot.waitUntil(lambda: name.isVisible() and bool(directory.text()))
    assert directory.width() > 0
    assert abs(directory.geometry().center().y() - name.geometry().center().y()) <= 2
    # 宽行下文件名必须拿到可读宽度（不被目录挤成「Au…ua」）
    assert name.width() > 100
    wide_name_w = name.width()

    # 窄行：两者都可以省略，但目录不得塌成 0（statistics 列也不得越界）
    host.resize(300, 200)
    qtbot.waitUntil(lambda: "…" in name.text() or "…" in directory.text())
    assert directory.width() > 0
    assert name.width() <= wide_name_w
    for stat in (row._added, row._removed):
        assert stat.width() >= stat.fontMetrics().horizontalAdvance(stat.text())
        assert stat.geometry().right() < panel.width()
    # 放宽必须恢复（防省略棘轮）
    host.resize(820, 200)
    qtbot.waitUntil(lambda: name.width() == wide_name_w)


def test_row_without_directory_keeps_stats_right_aligned(qtbot, tmp_path):
    """根目录下的文件没有父目录：统计列必须仍在行末，不得散到中间。"""
    from PyQt5.QtWidgets import QVBoxLayout

    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    panel = ui.FileChangesPanel(host)
    QVBoxLayout(host).addWidget(panel)
    panel.set_changes(
        [
            dict(path=str(tmp_path / "probe_dir.py"), additions=47, deletions=0, operations=[]),
            dict(path=str(tmp_path / "pkg" / "mod.py"), additions=3, deletions=1, operations=[]),
        ],
        host,
        "s",
    )
    host.resize(900, 200)
    host.show()
    root_row = panel.files.itemAtPosition(0, 0).widget()
    nested_row = panel.files.itemAtPosition(1, 0).widget()
    qtbot.waitUntil(lambda: root_row._name.isVisible() and nested_row._directory.width() > 0)
    assert not root_row._directory.isVisible()
    # 无目录行的统计列仍要贴住行末，且与有目录行右对齐
    assert root_row._chevron.geometry().right() == nested_row._chevron.geometry().right()
    assert root_row._added.geometry().left() > root_row._name.geometry().right() + 100


def test_row_click_opens_single_file_diff(qtbot, rows, tmp_path, monkeypatch):
    """整行点击只打开该文件的差异，页脚按钮仍是全量合并差异。"""
    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    host._current_session_id_for_extras = lambda: "s"
    panel = ui.FileChangesPanel(host)
    panel.set_changes(rows, host, "s")
    # 后台回调会校验当前窗口。独立面板测试显式绑定到自己的宿主。
    active = QWidget(host)
    active.get_current_window = lambda: host
    monkeypatch.setattr(panel_module.TabManagerWindow, "get_instance", lambda: active)
    viewer = Mock()
    monkeypatch.setattr("plugins.qt_frontend.widgets.ui_helpers.show_diff_viewer", viewer)

    row = panel.files.itemAtPosition(1, 0).widget()
    row.activated.emit(row._change)
    qtbot.waitUntil(lambda: viewer.call_count == 1)
    single = viewer.call_args.args[1]
    assert viewer.call_args.kwargs["title"] == Path(row._change["path"]).name
    panel.diff.click()
    qtbot.waitUntil(lambda: viewer.call_count == 2)
    assert len(viewer.call_args.args[1]) > len(single)


def test_restore_uses_card_call_ids_when_batch_empty(qtbot, rows, tmp_path, monkeypatch):
    """热重载补回：当前回合 batch 为空时仍要按卡片记录的工具调用补齐。"""
    recorder = Mock()
    recorder.get_operations_for_preview.side_effect = lambda sid, call: rows[int(call)]["operations"] if call.isdigit() else []
    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    host._current_session_id_for_extras = lambda: "s"
    host.session_manager = SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="s"))
    host._window_id = "test-review"
    monkeypatch.setattr("plugins.tool_backend.execution.file_changes.executor_for", lambda scope: SimpleNamespace(file_recorder=recorder))

    card = ui.FileChangesPanel(host)  # 占位，仅为保持 host 生命周期语义
    card.deleteLater()

    card = ui.FileChangesPanel(host)  # 占位，仅为保持 host 生命周期语义
    card.deleteLater()

    class _FakeCard(QWidget):
        role = "assistant"
        _tool_call_order = {"0": 0, "1": 1, "2": 2, "3": 3}

        def ensure_inline_panel(self, panel_id, collapsed=False):
            self.panel = ui.FileChangesPanel(host)
            return self.panel

        def get_inline_panel(self, panel_id):
            return getattr(self, "panel", None)

        def remove_inline_panel(self, panel_id):
            self.panel = None

    fake = _FakeCard(host)
    ctl = ui.ChangesController()
    host._message_batch = [[]]  # 流式中的当前回合：batch 仍空
    host._batch_cards = [[fake]]
    monkeypatch.setattr("plugins.qt_frontend.window_registry.alive_window_instances", lambda: [host])
    ctl.restore_open_cards()
    qtbot.waitUntil(lambda: getattr(fake, "panel", None) is not None)
    assert len(fake.panel.rows) > 0
    ctl.close()


def test_background_session_collects_on_kept_card(qtbot, rows, tmp_path, monkeypatch):
    """后台会话（窗口当前是别的会话）的工具结果也要收集并挂到驻留卡片。"""
    recorder = Mock()
    recorder.get_operations_for_preview.side_effect = lambda sid, call: rows[int(call)]["operations"] if call.isdigit() else []
    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: str(tmp_path / "front-workdir")
    host._current_session_id_for_extras = lambda: "front"
    host.session_manager = SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="front"))
    host._window_id = "test-review"
    monkeypatch.setattr("plugins.tool_backend.execution.file_changes.executor_for", lambda scope: SimpleNamespace(file_recorder=recorder))
    monkeypatch.setattr(snapshots, "session_directory", lambda scope, sid: str(tmp_path))

    class _FakeCard(QWidget):
        role = "assistant"
        _tool_call_order = {"0": 0, "1": 1, "2": 2, "3": 3}

        def ensure_inline_panel(self, panel_id, collapsed=False):
            self.panel = ui.FileChangesPanel(host)
            return self.panel

        def get_inline_panel(self, panel_id):
            return getattr(self, "panel", None)

        def remove_inline_panel(self, panel_id):
            self.panel = None

    card = _FakeCard(host)
    host._kept_session_tabs = {"bg": {"running": True, "active_card": card}}
    ctl = ui.ChangesController()
    try:
        ctl.on_card({"host": host, "card": card, "tool_call_id": "3", "tool_name": "edit", "session_id": "bg"})
        qtbot.waitUntil(lambda: getattr(card, "panel", None) is not None)
        assert len(card.panel.rows) == 4
        assert card.panel.session_id == "bg"
        # 后台会话按自己的 workdir 渲染（不是窗口当前会话的目录）
        assert card.panel._session_workdir() == str(tmp_path)
    finally:
        ctl.close()


def test_background_tool_result_emits_event_for_kept_card(qapp):
    """主窗口把后台会话工具结果转发为卡片事件（仅运行中驻留卡片）。"""
    from plugins.foundation.infra.ui_event_bus import UIEventBus
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    card = object()
    win._kept_session_tabs = {"bg": {"running": True, "active_card": card}}
    bus = UIEventBus.get_instance()
    got = []

    def _on_event(payload):
        got.append(payload)

    bus.subscribe("assistant_card.tool_result", _on_event)
    try:
        win._on_background_tool_result("bg", "call-1", "edit")
        assert len(got) == 1
        assert got[0]["card"] is card and got[0]["host"] is win
        assert got[0]["session_id"] == "bg"
        assert got[0]["tool_call_id"] == "call-1" and got[0]["tool_name"] == "edit"
        # 非运行驻留 / 无驻留卡片不发事件
        win._kept_session_tabs = {"bg": {"running": False, "active_card": card}, "other": {"running": True}}
        win._on_background_tool_result("bg", "call-2", "edit")
        win._on_background_tool_result("other", "call-3", "edit")
        assert len(got) == 1
    finally:
        bus.unsubscribe("assistant_card.tool_result", _on_event)


def test_review_only_uses_write_receipts_for_this_card(qtbot, rows, tmp_path, monkeypatch):
    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    host._current_session_id_for_extras = lambda: "original"
    host._resolve_model_config_by_query = Mock(return_value={})
    service = Mock()
    receipts = Mock(return_value={"matched": 1, "verified": 1})
    pool = {"subagent.run": service, "service.fox-runtime:receipts": receipts}
    monkeypatch.setattr(panel_module, "pool_for", lambda *a, **kw: pool)
    monkeypatch.setattr(panel_module.InfoBar, "success", Mock())
    rows[0]["operations"][0]["call_id"] = "here"
    panel = ui.FileChangesPanel(host)
    panel.set_changes(rows, host, "original")
    assert "回读核验" in panel.review.toolTip()
    with qtbot.waitSignal(panel.reviewReady):
        panel.review.click()
    qtbot.waitUntil(panel.review.isEnabled)
    receipts.assert_called_with("original", ["here"])
    assert "独立审查" in service.execute_task.call_args.kwargs["task_description"]
    pool.pop("service.fox-runtime:receipts")
    panel.set_changes(rows, host, "original")
    assert "Fox" not in panel.review.toolTip()
