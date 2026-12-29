"""实际窗口里的工具控制和快捷键管理，覆盖中间帧和键盘交互。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QScrollArea

from plugins.qt_frontend.utils.design_tokens import Animations

pytestmark = pytest.mark.ui


def test_tool_disclosure(ui_app, qtbot, ui_capture, monkeypatch):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    # 其他插件测试可能已卸载全部工具。为此组提供独立的固定数据。
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    registry = ToolRegistry.get_instance()
    names = [f"panel_motion_{i}" for i in range(4)]
    for i, name in enumerate(names):
        registry.register(
            name,
            schema={"type": "object"},
            impl=lambda: None,
            source="plugin:test-panel",
            group="操作回归",
            danger="dangerous" if i == 0 else "safe",
            cn_name=f"示例操作 {i}",
        )
    chat._toggle_tool_control_card()
    frame = chat._tool_control_card
    card = frame._card
    try:
        qtbot.waitUntil(lambda: card.isVisible() and frame.height() >= 120)
        group = card._groups["操作回归"]
        arrow = group.header.disclosure
        assert group.expanded and group.body.isVisible() and arrow._progress == 1
        ui_capture(frame, "tool-panel")
        original = group.body.height()
        toggles = frame.get_toggles()
        monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
        qtbot.mouseClick(group.header, Qt.MouseButton.LeftButton)
        motion = group.motion._anim
        motion.setCurrentTime(motion.duration() // 2)
        ui_app["app"].processEvents()
        middle = group.body.height()
        assert 0 < middle < original and 0 < arrow._progress < 1
        qtbot.keyClick(arrow, Qt.Key.Key_Return)
        assert abs(group.body.maximumHeight() - middle) <= 1
        qtbot.waitUntil(lambda: not group.motion.toggling)
        assert group.expanded and arrow._progress == 1
        assert group.body.maximumHeight() == 16777215
        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        qtbot.keyClick(arrow, Qt.Key.Key_Space)
        assert group.body.isHidden() and not motion.state() and arrow._progress == 0
        frame.refresh_style()
        assert not group.expanded and group.names == names
        assert frame.get_toggles() == toggles
        ui_capture(frame, "tool-folded")
        qtbot.keyClick(arrow, Qt.Key.Key_Return)
        assert group.body.isVisible() and not motion.state() and arrow._progress == 1
    finally:
        chat._toggle_tool_control_card()
        registry.unregister_by_source("plugin:test-panel")


def test_keyboard_filter_and_conflict_refresh(ui_app, qtbot, ui_capture, monkeypatch):
    cards = import_module("plugins.shortcut-manager.ui.cards")
    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    card = cards.ShortcutManagerCard(embedded=True)
    monkeypatch.setattr(card, "_get_customized_names", lambda: {"recent"})
    commands = [
        {"name": "new", "shortcut": "Ctrl+N", "description": "新建会话"},
        {"name": "recent", "shortcut": "Ctrl+N", "description": "打开最近的项目"},
        {"name": "toggle-window", "shortcut": "Ctrl+L", "description": "显示或隐藏窗口"},
        {"name": "new-window", "description": "新建窗口"},
    ]
    card._all_commands = commands
    card._render_list()
    host = QScrollArea()
    qtbot.addWidget(host)
    host.setWidgetResizable(True)
    host.setWidget(card)
    host.resize(620, 370)
    host.show()
    field = card._search
    field.setFocus()
    ui_capture(host, "shortcuts")
    field.setText("new")
    qtbot.keyClick(field, Qt.Key.Key_Down)
    first, second, other, last = card._rows
    assert host.focusWidget() is first.edit_btn
    qtbot.keyClick(first.edit_btn, Qt.Key.Key_Down)
    assert host.focusWidget() is last.edit_btn
    commands[0]["shortcut"] = "Ctrl+K"
    card._render_list(field.text())
    assert host.focusWidget() is last.edit_btn and field.text() == "new"
    assert card._rows[2:] == [other, last]
    assert card._rows[0] is not first and card._rows[1] is not second
    assert first.isHidden() and second.isHidden()
    assert all("冲突" not in row._shortcut_lb.text() for row in card._rows)
    qtbot.keyClick(last.edit_btn, Qt.Key.Key_Up)
    assert host.focusWidget() is card._rows[0].edit_btn
    qtbot.keyClick(card._rows[0].edit_btn, Qt.Key.Key_Return)
    assert card._pending_cmd == "new"
    qtbot.keyClick(card._capture_popup, Qt.Key.Key_Escape)
    qtbot.keyClick(card._rows[0].edit_btn, Qt.Key.Key_Escape)
    assert host.focusWidget() is field and field.text() == "new"
    qtbot.keyClick(field, Qt.Key.Key_Escape)
    assert all(row.isVisible() for row in card._rows)
