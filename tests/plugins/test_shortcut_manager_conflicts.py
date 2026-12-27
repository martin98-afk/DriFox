# -*- coding: utf-8 -*-
"""快捷键冲突汇总 / 作用域判定（shortcut-manager 插件纯函数）回归测试

Qt 的 QShortcutMap 对同窗口同键序列判 ambiguous，只发 activatedAmbiguously，
命令一律不触发。列表必须让用户看见冲突，否则现象只有「按了没反应」。
"""

import importlib.util
from pathlib import Path


def _load_cards():
    """按文件路径加载插件模块（插件目录不在包搜索路径内）"""
    path = Path(__file__).resolve().parents[2] / "plugins" / "shortcut-manager" / "ui" / "cards.py"
    spec = importlib.util.spec_from_file_location("sm_cards_under_test", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_collect_conflict_names_marks_all_owners():
    cards = _load_cards()
    cmds = [
        {"name": "a", "shortcut": "Ctrl+K"},
        {"name": "b", "shortcut": "ctrl+k"},
        {"name": "c", "shortcut": "Ctrl+L"},
        {"name": "d", "shortcut": ""},
    ]
    assert cards._collect_conflict_names(cmds) == {"a", "b"}


def test_collect_conflict_names_empty_when_unique():
    cards = _load_cards()
    cmds = [{"name": "a", "shortcut": "Ctrl+K"}, {"name": "b", "shortcut": "Ctrl+L"}]
    assert cards._collect_conflict_names(cmds) == set()


def test_collect_conflict_names_ignores_empty_shortcuts():
    cards = _load_cards()
    cmds = [{"name": "a", "shortcut": ""}, {"name": "b", "shortcut": ""}]
    assert cards._collect_conflict_names(cmds) == set()


def test_find_conflicts_is_case_insensitive():
    cards = _load_cards()
    cmds = [
        {"name": "a", "shortcut": "Alt+Q"},
        {"name": "b", "shortcut": "alt+q"},
    ]
    found = cards._find_conflicts("ALT+Q", cmds, exclude_cmd="a")
    assert [c["name"] for c in found] == ["b"]


def test_find_conflicts_excludes_self():
    cards = _load_cards()
    cmds = [{"name": "a", "shortcut": "Ctrl+K"}]
    assert cards._find_conflicts("Ctrl+K", cmds, exclude_cmd="a") == []


def test_is_single_key():
    cards = _load_cards()
    assert cards._is_single_key("Q") is True
    assert cards._is_single_key("Ctrl+Q") is False
    assert cards._is_single_key("F5") is True
    assert cards._is_single_key("") is False


def test_global_scope_commands_matches_tray_hotkey():
    """全局热键命令表必须与 tray_manager 实际读取的命令名一致"""
    cards = _load_cards()
    tray_src = (Path(__file__).resolve().parents[2] / "plugins" / "qt_frontend" / "tray_manager.py").read_text(encoding="utf-8")
    for name in cards._GLOBAL_SCOPE_COMMANDS:
        assert f'get_command("{name}")' in tray_src, f"tray_manager 未读取 {name} 的快捷键"


def test_shortcut_capture_and_lookup_use_same_sequence(qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QKeySequence

    cards = _load_cards()
    popup = cards._KeyCapturePopup()
    qtbot.addWidget(popup)
    with qtbot.waitSignal(popup.key_captured) as captured:
        qtbot.keyClick(popup, Qt.Key_N, modifier=Qt.ControlModifier | Qt.ShiftModifier)
    assert captured.args == ["Ctrl+Shift+N"]
    native = QKeySequence(captured.args[0]).toString(QKeySequence.NativeText)
    commands = [{"name": "new", "shortcut": native}, {"name": "another", "shortcut": "Shift+Ctrl+N"}]
    assert cards._collect_conflict_names(commands) == {"new", "another"}
    assert cards._find_conflicts(captured.args[0], commands, exclude_cmd="another") == commands[:1]


def test_shortcut_filter_preserves_rows_and_matches_displayed_text(qtbot, monkeypatch):
    cards = _load_cards()
    card = cards.ShortcutManagerCard(embedded=True)
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_get_customized_names", lambda: set())
    card._all_commands = [
        {"name": "new", "description": "新建会话", "shortcut": "Ctrl+Shift+N"},
        {"name": "clear", "description": "清空会话", "shortcut": ""},
    ]
    card._render_list()
    first, second = card._rows
    for query in ("/new", "新建", "ctrl + shift + n", first._shortcut_lb.text()):
        card._search.setText(query)
        assert not first.isHidden() and second.isHidden() and card._empty.isHidden()
    card._search.setText("no match")
    assert not card._empty.isHidden()
    card._search.clear()
    assert card._rows == [first, second]
    assert not first.isHidden() and not second.isHidden()


def test_shortcut_search_edits_only_unique_match_and_escape_cancels(qtbot, monkeypatch):
    from PyQt5.QtCore import QPoint, QRect, Qt

    cards = _load_cards()
    card = cards.ShortcutManagerCard(embedded=True)
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_get_customized_names", lambda: set())
    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    card._all_commands = [
        {"name": "new", "description": "新建会话", "shortcut": "Ctrl+N"},
        {"name": "new-window", "description": "新建窗口", "shortcut": ""},
    ]
    card.resize(550, 360)
    card._render_list()
    card.show()
    field = card._search
    field.setText("/new")
    qtbot.keyClick(field, Qt.Key_Return)
    assert card._capture_popup is None and not card._edit_hint.isVisible()
    field.setText("Ctrl + N")
    qtbot.waitUntil(card._edit_hint.isVisible)
    qtbot.keyClick(field, Qt.Key_Return)
    popup = card._capture_popup
    assert popup.isVisible() and card._pending_cmd == "new"
    assert "/new" in popup._hint.text() and "Esc" in popup._esc.text()
    assert QRect(card.mapToGlobal(QPoint()), card.size()).contains(popup.geometry())
    qtbot.keyClick(popup, Qt.Key_Escape)
    assert card._capture_popup is None and not card._pending_cmd
    assert field.text() == "Ctrl + N"
    qtbot.keyClick(field, Qt.Key_Escape)
    assert not field.text() and all(row.isVisible() for row in card._rows)
    qtbot.mouseClick(card._rows[1].edit_btn, Qt.LeftButton)
    assert card._pending_cmd == "new-window"
    card._capture_popup.close()
    assert not card._pending_cmd and card._capture_popup is None
