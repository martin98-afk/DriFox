# -*- coding: utf-8 -*-
"""快捷键冲突汇总 / 作用域判定（shortcut-manager 插件纯函数）回归测试

Qt 的 QShortcutMap 对同窗口同键序列判 ambiguous，只发 activatedAmbiguously，
命令一律不触发。列表必须让用户看见冲突，否则现象只有「按了没反应」。
"""

import importlib.util
from pathlib import Path


def test_shortcut_directory_through_declared_reader(qapp, monkeypatch):
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.session_backend.core.commands.command_manager import CommandManager, CommandType

    ensure_registered("ui")
    manager = CommandManager()
    monkeypatch.setattr(CommandManager, "_instance", manager)
    monkeypatch.setattr(UIPluginRegistry.get_instance(), "get_ui_command_names", lambda: {"a"})
    for name in ("b", "a", "c"):
        manager.register(name, CommandType.FUNCTION, description=name)
    manager.register("a", CommandType.PROMPT, description="prompt", prompt_text="synthetic-private")
    pool = CapabilityRegistry.get_instance().build_pool(
        surface="ui", plugin="shortcut-manager", host=None, declared={"command.read"}
    )
    cards = _load_cards()
    monkeypatch.setattr(cards, "_caps", pool.get)
    rows = cards._load_all_items()
    assert [row["name"] for row in rows] == ["b", "c", "a"]
    assert rows[-1]["subtype"] == "ui_plugin"
    rows[-1]["name"] = "changed"
    api = pool["command.read"]()
    assert len(api["all"]()) == 4 and "synthetic-private" not in repr(api["all"]())
    assert api["bindings"]()[-1]["name"] == "a"
    assert "command.reload" not in pool and "reload" not in api and "execute" not in api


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


def test_shortcut_search_uses_sidebar_words_and_exact_modifiers(qtbot, monkeypatch):
    cards = _load_cards()
    card = cards.ShortcutManagerCard(embedded=True)
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_get_customized_names", lambda: set())
    monkeypatch.setattr(cards, "_display_keys", lambda value: {"Ctrl+N": "⌘N", "Ctrl+Shift+N": "⇧⌘N"}[value])
    card._all_commands = [
        {"name": "new", "description": "新建会话", "shortcut": "Ctrl+Shift+N"},
        {"name": "new-window", "description": "新建窗口", "shortcut": "Ctrl+N"},
    ]
    card._render_list()
    new, window = card._rows
    for query in ("新建对话", "新建 聊天", "Command + Shift + N", "⇧⌘N", "shift+ctrl+n"):
        card._search.setText(query)
        assert not new.isHidden() and window.isHidden()
    for query in ("Cmd+N", "Command + N", "⌘N", "Ctrl+N"):
        card._search.setText(query)
        assert new.isHidden() and not window.isHidden()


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


def test_restore_shortcuts_preserves_local_commands(qtbot, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from PyQt5.QtCore import Qt

    from tools.eol_guard import write_text_keep_eol

    cards = _load_cards()
    local = tmp_path / "user-custom" / "commands"
    defaults = tmp_path / "system" / "commands"
    local.mkdir(parents=True)
    defaults.mkdir(parents=True)
    builtin = "---\ndescription: 生成摘要\nshortcut: Ctrl+N\n---\n原始说明\n"
    personal = "---\ndescription: 生成摘要\nshortcut: Ctrl+K\n---\n用户自己写的正文\n"
    for name in ("personal", "changed", "copy"):
        source = builtin.replace("Ctrl+N", "Ctrl+K") if name == "copy" else personal
        write_text_keep_eol(local / f"{name}.md", source, default="\r\n")
        if name != "personal":
            write_text_keep_eol(defaults / f"{name}.md", builtin)

    manager = SimpleNamespace(
        is_initialized=lambda: True,
        get_plugin_dirs_named=lambda kind: [("system", defaults), ("user-custom", local)],
        get_command_files=lambda: list(local.glob("*.md")),
    )
    monkeypatch.setattr(cards, "extensions_manager", lambda: manager)
    monkeypatch.setattr(cards, "_get_user_custom_cmd_dir", lambda: local)
    monkeypatch.setattr(cards, "_ensure_user_custom_plugin", lambda: None)
    monkeypatch.setattr(cards, "_is_ui_plugin_command", lambda name: False)
    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    card = cards.ShortcutManagerCard(embedded=True)
    qtbot.addWidget(card)
    card._all_commands = [{"name": name, "shortcut": "Ctrl+K"} for name in ("personal", "changed", "copy")]
    card.resize(600, 360)
    card._render_list()
    card.show()
    qtbot.mouseClick(card._rows[0].edit_btn, Qt.LeftButton)
    qtbot.keyClick(card._capture_popup, Qt.Key_B, modifier=Qt.ControlModifier)
    assert "shortcut: Ctrl+B" in (local / "personal.md").read_text()
    for row in card._rows:
        qtbot.mouseClick(row.restore_btn, Qt.LeftButton)
    expected = personal.replace("shortcut: Ctrl+K\n", "").replace("\n", "\r\n")
    assert (local / "personal.md").read_bytes() == expected.encode()
    assert (local / "changed.md").read_text() == personal.replace("Ctrl+K", "Ctrl+N")
    assert not (local / "copy.md").exists()
    assert (defaults / "copy.md").read_text() == builtin


def test_shortcut_search_identifies_conflicts_and_customizations(qtbot, monkeypatch):
    cards = _load_cards()
    card = cards.ShortcutManagerCard(embedded=True)
    qtbot.addWidget(card)
    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    monkeypatch.setattr(card, "_get_customized_names", lambda: {"recent"})
    card._all_commands = [
        {"name": "new", "shortcut": "Ctrl+N"},
        {"name": "recent", "shortcut": "Ctrl+N"},
        {"name": "archive", "shortcut": "Ctrl+A"},
    ]
    card.resize(580, 280)
    card._render_list()
    card.show()
    first, second, other = card._rows
    for query in ("冲突", first._shortcut_lb.text()):
        card._search.setText(query)
        assert first.isVisible() and second.isVisible() and other.isHidden()
        assert "冲突" in first._shortcut_lb.text()
    card._search.setText("自定义")
    assert first.isHidden() and second.isVisible() and other.isHidden()


def test_cleanup_legacy_shortcut_only_removes_generated_template(monkeypatch, tmp_path):
    from tools.eol_guard import write_text_keep_eol

    cards = _load_cards()
    monkeypatch.setattr(cards, "_get_user_custom_cmd_dir", lambda: tmp_path)
    path = tmp_path / "custom__widget.md"
    template = cards._make_minimal_cmd_file("custom:widget", "测试", "Ctrl+C")
    write_text_keep_eol(path, template + "保留用户内容")
    cards._cleanup_legacy_shortcut_md("custom:widget")
    assert path.read_text().endswith("保留用户内容")
    write_text_keep_eol(path, template)
    cards._cleanup_legacy_shortcut_md("custom:widget")
    assert not path.exists()


def test_failed_ui_save_keeps_existing_fallback(monkeypatch, tmp_path):
    cards = _load_cards()
    monkeypatch.setattr(cards, "_get_user_custom_cmd_dir", lambda: tmp_path)
    monkeypatch.setattr(cards, "_ensure_user_custom_plugin", lambda: None)
    monkeypatch.setattr(cards, "_is_ui_plugin_command", lambda name: True)
    monkeypatch.setattr(cards, "_caps", lambda cap: lambda: {"save_shortcut": lambda *_: False})
    path = tmp_path / "ui.md"
    original = cards._make_minimal_cmd_file("ui", "示例", "F4").encode()
    path.write_bytes(original)
    assert cards.ShortcutManagerCard._save_custom_shortcut(None, "ui", "", "F8") is False
    assert path.read_bytes() == original


def test_invalid_command_header_cannot_claim_success(monkeypatch, tmp_path):
    cards = _load_cards()
    monkeypatch.setattr(cards, "_get_user_custom_cmd_dir", lambda: tmp_path)
    monkeypatch.setattr(cards, "_ensure_user_custom_plugin", lambda: None)
    monkeypatch.setattr(cards, "_is_ui_plugin_command", lambda name: False)
    path = tmp_path / "note.md"
    path.write_bytes(b"---\nunfinished: true\n")
    assert cards.ShortcutManagerCard._save_custom_shortcut(None, "note", "", "F8") is False
    assert path.read_bytes() == b"---\nunfinished: true\n"


def test_conflict_reassignment_rolls_back_md_if_json_cannot_commit(monkeypatch, tmp_path):
    cards = _load_cards()
    monkeypatch.setattr(cards, "_get_user_custom_cmd_dir", lambda: tmp_path)
    monkeypatch.setattr(cards, "_ensure_user_custom_plugin", lambda: None)
    monkeypatch.setattr(cards, "_is_ui_plugin_command", lambda name: name == "ui")
    monkeypatch.setattr(cards, "_caps", lambda cap: lambda: {"save_shortcuts": lambda *_: False})
    path = tmp_path / "custom.md"
    original = b"---\r\nshortcut: F4\r\n---\r\nuser text\n"
    path.write_bytes(original)
    assert not cards._save_bindings([("custom", "", ""), ("ui", "", "F4")])
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_confirmed_transfer_updates_markdown_and_ui_once(qtbot, monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock

    import drifox_zero.sdk as sdk
    from plugins.qt_frontend import ui_plugin_registry as registry

    cards = _load_cards()
    folder = tmp_path / "commands"
    folder.mkdir()
    path = folder / "local.md"
    path.write_bytes(b"---\r\nshortcut: Ctrl+K\r\ntype: function\r\n---\r\nbody\n")
    config = tmp_path / "shortcuts.json"
    config.write_bytes(b'{"before":"Ctrl+K", "other":"F9"}')
    from plugins.session_backend.core.commands import shortcuts as shortcut_store

    monkeypatch.setattr(shortcut_store, "_shortcuts_cache", None)
    monkeypatch.setattr(shortcut_store, "_get_ui_shortcuts_file", lambda: config)
    monkeypatch.setattr(cards, "_get_user_custom_cmd_dir", lambda: folder)
    monkeypatch.setattr(cards, "_ensure_user_custom_plugin", lambda: None)
    monkeypatch.setattr(cards, "_is_ui_plugin_command", lambda name: name != "local")
    reloaded = Mock()
    api = {"reload": reloaded, "save_shortcuts": registry.update_ui_command_shortcuts}
    monkeypatch.setattr(cards, "_caps", lambda cap: lambda: api)
    dialog = SimpleNamespace(confirmed=SimpleNamespace(connect=lambda fn: fn()), exec_=lambda: None)
    monkeypatch.setattr(sdk, "ConfirmDialog", lambda **kwargs: dialog)
    card = cards.ShortcutManagerCard(embedded=True)
    qtbot.addWidget(card)
    card._all_commands = [
        {"name": "local", "shortcut": "Ctrl+K"},
        {"name": "before", "shortcut": "Ctrl+K"},
        {"name": "after", "shortcut": ""},
    ]
    card._pending_cmd = "after"
    card._on_key_captured("Ctrl+K")
    reloaded.assert_called_once_with()
    assert path.read_bytes() == b"---\r\ntype: function\r\n---\r\nbody\n"
    assert json.loads(config.read_bytes()) == {"before": "", "other": "F9", "after": "Ctrl+K"}


def test_command_category_known_and_keyword_fallback():
    cards = _load_cards()
    assert cards._command_category({"name": "new"}) == "会话"
    assert cards._command_category({"name": "browser-new"}) == "浏览器"
    assert cards._command_category({"name": "custom-shot", "description": "截取屏幕区域"}) == "工具"
    assert cards._command_category({"name": "other-thing", "description": "未知用途"}) == "其他"


def test_category_filter_groups_sections_and_keeps_command_subtitle(qtbot, monkeypatch):
    cards = _load_cards()
    card = cards.ShortcutManagerCard(embedded=True)
    qtbot.addWidget(card)
    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    monkeypatch.setattr(card, "_get_customized_names", lambda: set())
    card._all_commands = [
        {"name": "new", "description": "新建会话", "shortcut": "Ctrl+N"},
        {"name": "settings", "description": "打开设置面板", "shortcut": ""},
        {"name": "browser", "description": "打开浏览器", "shortcut": ""},
        {"name": "browser-new", "description": "新建浏览器标签页", "shortcut": ""},
    ]
    card._render_list()
    assert list(card._category_buttons) == ["全部", "会话", "界面", "浏览器"]
    assert [row._cmd_name for row in card._layout_rows] == ["new", "settings", "browser", "browser-new"]
    assert card._section_headers["会话"].isVisibleTo(card)
    first = card._layout_rows[0]
    card._prepare_row(first)
    assert first.findChild(type(first._name_lb), "cmdRowName").text() == "新建会话"
    assert first.findChild(type(first._name_lb), "cmdRowCommand").text() == "/new"
    card._set_category("浏览器")
    assert [row._cmd_name for row in card._layout_rows if not row.isHidden()] == ["browser", "browser-new"]
    assert card._section_headers["浏览器"].isVisibleTo(card)
    assert not card._section_headers["会话"].isVisibleTo(card)
    assert card._count_lb.text() == "2 / 4 条"
    card._search.setText("开发者")
    assert card._empty.isVisibleTo(card)
    card._search.clear()
    card._set_category("全部")
    assert not card._empty.isVisibleTo(card)


def test_category_bar_wraps_on_narrow_width(qtbot, monkeypatch):
    cards = _load_cards()
    card = cards.ShortcutManagerCard(embedded=True)
    qtbot.addWidget(card)
    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    monkeypatch.setattr(card, "_get_customized_names", lambda: set())
    card._all_commands = [
        {"name": "new", "description": "新建会话"},
        {"name": "settings", "description": "打开设置面板"},
        {"name": "browser", "description": "打开浏览器"},
        {"name": "branch", "description": "新建分支窗口"},
        {"name": "subagents", "description": "打开子代理管理面板"},
        {"name": "todos", "description": "查看待办事项"},
        {"name": "mystery", "description": "未知用途命令"},
    ]
    card.resize(1000, 400)
    card.show()
    card._render_list()
    qtbot.wait(30)
    bar = card._category_bar
    wide_height = bar.height()
    assert wide_height == bar._ROW_HEIGHT + bar._MARGIN_BOTTOM
    card.resize(340, 400)
    qtbot.wait(30)
    narrow_height = bar.height()
    assert narrow_height > wide_height
    for button in card._category_buttons.values():
        assert button.geometry().right() < bar.width()
    assert card._count_lb.geometry().right() <= bar.width()
    card.resize(1000, 400)
    qtbot.wait(30)
    assert bar.height() == wide_height


def test_embedded_shortcuts_sticky_header_and_unified_font(qtbot, monkeypatch):
    """搜索框与分类筛选固定在顶部不参与滚动；内嵌页文字跟随全局 UI 字族而非回落宋体。"""
    from PyQt5.QtCore import QPoint, QRect
    from PyQt5.QtGui import QFontInfo

    cards = _load_cards()

    from importlib import import_module

    captured = {}

    def _record(action, **kwargs):
        if action == "register":
            captured.update(kwargs)

    import_module("plugins.shortcut-manager.ui").register_ui({"ui.slots": _record})
    assert captured["metadata"].get("fill_height") is True

    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    page = cards.ShortcutManagerPage()
    qtbot.addWidget(page)
    card = page._card
    monkeypatch.setattr(card, "_get_customized_names", lambda: set())
    card._all_commands = [
        {"name": f"new-{i}", "description": f"新建会话 {i}", "shortcut": f"Ctrl+{i:x}"}
        for i in range(60)
    ] + [{"name": "settings", "description": "打开设置", "shortcut": "Ctrl+,"}]
    card._context_provider = None
    page.resize(760, 380)
    page.show()
    card._render_list()

    bar = card._scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 400)

    def rel(widget, ancestor):
        return QRect(widget.mapTo(ancestor, QPoint(0, 0)), widget.size())

    inner_view = card._scroll.viewport()
    search_before = rel(card._search, card)
    category_before = rel(card._category_bar, card)
    header_before_y = rel(card._section_headers["会话"], inner_view).y()

    bar.setValue(bar.maximum())
    qtbot.wait(50)

    assert rel(card._search, card) == search_before
    assert rel(card._category_bar, card) == category_before
    assert rel(card._section_headers["会话"], inner_view).y() != header_before_y

    expected_family = cards._global_font_family()
    assert expected_family and expected_family not in ("SimSun", "宋体")
    first_row = card._rows[0]
    card._prepare_row(first_row)
    for widget in (
        card._search,
        card._count_lb,
        next(iter(card._category_buttons.values())),
        first_row._name_lb,
        first_row._shortcut_lb,
        first_row.findChild(type(first_row._name_lb), "cmdRowCommand"),
        card._section_headers["会话"],
    ):
        resolved = QFontInfo(widget.font()).family()
        assert widget.font().family() == expected_family, (
            widget.objectName(), widget.font().family(), resolved, expected_family,
        )
        # 非 offscreen 无字体目录时（resolved 为空说明是离屏字体库限制而非界面字体），额外核对真实匹配族
        if resolved:
            assert resolved == expected_family, (widget.objectName(), resolved, expected_family)
    pill_btn = next(iter(card._category_buttons.values()))
    assert pill_btn.width() < 140 and pill_btn.height() == 29, pill_btn.geometry()
    assert f"font-family: '{expected_family}'" in card._search.styleSheet()

    card._set_category("会话")
    assert bar.value() == 0
    assert rel(card._search, card) == search_before
    assert rel(card._category_bar, card) == category_before
