"""实际窗口里的工具控制和快捷键管理，覆盖中间帧和键盘交互。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import QPoint, QRect, Qt
from PyQt5.QtWidgets import QLabel, QScrollArea

from plugins.qt_frontend.utils.design_tokens import Animations

pytestmark = pytest.mark.ui


def test_tool_disclosure(ui_app, qtbot, ui_capture, monkeypatch):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    # 其他插件测试可能已卸载全部工具。为此组提供独立的固定数据。
    from plugins.tool_backend.toolkit.registry import ToolRegistry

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
        from plugins.qt_frontend.utils import theme_mode
        from plugins.qt_frontend.utils.theme_manager import theme_manager

        initial_mode = theme_mode.current_mode()
        initial_style = card.styleSheet()
        try:
            # 自动模式也可能已经在显示深色，需要相对实际配色做一次切换。
            theme_mode.set_mode("dark" if theme_manager.is_light_theme() else "light", save=False)
            qtbot.waitUntil(lambda: card.styleSheet() != initial_style)
            assert card._groups["操作回归"] is group
            ui_capture(frame, "tool-alternate")
        finally:
            theme_mode.set_mode(initial_mode, save=False)
            qtbot.waitUntil(lambda: card.styleSheet() == initial_style)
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
        # 原地换组应沿用未改动的控件。改名且提升为危险操作时必须更新提示。
        original_switch = card._toggle_widgets[names[-1]]

        def replace_last(danger):
            registry.unregister(names[-1])
            registry.register(
                names[-1],
                schema={"type": "object"},
                impl=lambda: None,
                source="plugin:test-panel",
                group="操作回归目标",
                danger=danger,
                cn_name="示例操作 3" if danger == "safe" else "更新后的操作",
            )
            card.show_content()

        replace_last("safe")
        target = card._groups["操作回归目标"]
        assert not target.expanded and target.names == names[-1:]
        assert card._toggle_widgets[names[-1]] is original_switch
        assert original_switch.parentWidget().parentWidget() is target.body
        replace_last("dangerous")
        changed = card._toggle_widgets[names[-1]]
        assert target.expanded and changed is not original_switch
        assert changed.parentWidget().findChild(QLabel, "dangerousTool").text() == "⚠ 更新后的操作"
        assert group.names == names[:-1]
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


def test_shortcuts_jump_during_load(ui_app, qtbot, monkeypatch):
    cards = import_module("plugins.shortcut-manager.ui.cards")
    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    page = cards.ShortcutManagerPage()
    card = page._card
    monkeypatch.setattr(card, "_get_customized_names", lambda: set())
    card._all_commands = [{"name": f"command-{i:03}", "description": f"描述 {i}"} for i in range(160)]
    host = QScrollArea()
    qtbot.addWidget(host)
    host.setWidgetResizable(True)
    host.setWidget(page)
    host.resize(640, 420)
    host.show()
    card._render_list()
    assert card._rows[0].ready and not card._rows[-1].ready
    card._search.setText("command-142")
    assert card._edit_hint.isVisible() and card._rows[142].ready
    qtbot.keyClick(card._search, Qt.Key.Key_Down)
    assert host.focusWidget() is card._rows[142].edit_btn
    card._search.clear()
    assert page.reveal_setting("/command-099").ready
    host.hide()
    assert not card._fill_timer.isActive()
    card._all_commands.pop(98)
    card._render_list()
    assert not card._fill_timer.isActive()
    host.show()
    def rel(w, ancestor):
        return QRect(w.mapTo(ancestor, QPoint(0, 0)), w.size())

    inner_view = card._scroll.viewport()
    bar = card._scroll.verticalScrollBar()
    outer_bar = host.verticalScrollBar()
    search_rect = rel(card._search, card)
    category_rect = rel(card._category_bar, card)
    qtbot.waitUntil(lambda: bar.maximum() > 1500)
    assert outer_bar.maximum() == 0

    # 从搜索框按 Up，焦点落到列表底部行，内层滚动条滚到底；搜索框、分类条和外层滚动区都不动。
    card._search.setFocus()
    qtbot.keyClick(card._search, Qt.Key.Key_Up)
    assert host.focusWidget() is card._rows[-1].edit_btn
    qtbot.waitUntil(lambda: bar.value() > 0)
    qtbot.waitUntil(lambda: card._rows[-1].ready)
    assert rel(card._search, card) == search_rect
    assert rel(card._category_bar, card) == category_rect
    assert outer_bar.value() == 0 and outer_bar.maximum() == 0

    # 直接跳到接近末尾的内层滚动位置，未实例化的尾部行立即补建。
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: card._rows[-1].ready)
    qtbot.waitUntil(lambda: not card._pending_rows)
    assert all(row.ready for row in card._rows)
    assert card._rows[98]._cmd_name == "command-099"
    assert rel(card._search, card) == search_rect
    assert rel(card._category_bar, card) == category_rect
    assert inner_view.height() > 0

