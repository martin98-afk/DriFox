"""命令卡片的技能分组只影响浏览，搜索、置顶和实际插入共享同一个技能身份。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.cards.floating import command_card as cards
from plugins.qt_frontend.widgets.cards.floating import command_skills as skills


@pytest.fixture
def menu(qtbot, monkeypatch):
    state = {}
    monkeypatch.setattr(cards, "base_state", SimpleNamespace(get=state.get, set=state.__setitem__))
    plugin = SimpleNamespace(
        manifest={"name": "paper", "display_name": {"zh": "中文论文"}, "description": "撰写和排版"},
        icon_config={"light": "icons/light/技能.svg", "dark": "icons/技能.svg"},
    )
    monkeypatch.setattr("plugins.extension_host.services.settings_ui._manager",
                        lambda: SimpleNamespace(is_initialized=lambda: True, get_plugin={"paper": plugin}.get))
    entries = [
        {"name": "docx", "plugin_name": "paper", "description": "规范参考文献", "short_description": "排版"},
        {"name": "paper", "plugin_name": "paper", "display_name": "写作", "description": "撰写正文"},
        {"name": "project", "description": "项目技能"},
        {"name": "single", "plugin_name": "solo"},
    ]
    registry = SimpleNamespace(
        get_ui_commands_version=lambda: 1,
        get_ui_command_names=lambda: {"open"},
        get_ui_commands=lambda: {"open": ("打开", None, "paper", False)},
    )
    manager = SimpleNamespace(
        get_all_commands=lambda: [
            {"name": "open", "type": "command", "description": "打开"},
            {"name": "docx", "type": "prompt", "description": "提示词"},
        ]
    )
    monkeypatch.setattr(cards, "UIPluginRegistry", SimpleNamespace(get_instance=lambda: registry))
    from plugins.session_backend.core.commands.builtin_commands import label_catalog

    monkeypatch.setattr(
        cards, "builtin_commands", SimpleNamespace(command_directory=manager.get_all_commands, label_catalog=label_catalog)
    )
    from plugins.extension_host.services import skill_catalog

    monkeypatch.setattr(skill_catalog, "base_resources", SimpleNamespace(get_local_skills=lambda **kw: entries))
    card = cards.CommandCard()
    qtbot.addWidget(card)
    card.resize(720, 340)
    card.show_card("")
    yield card, state, entries
    card.dismiss()


def _widget(card, index):
    return next(w for slot, w in card._slot_widgets.items() if card._virtual_slots[slot][1] == index)


def _names(card):
    return [row["name"] for row in card._filtered_items]


def test_browse_and_select_with_editor_keys(menu, qtbot):
    card, _, _ = menu
    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    editor.insertPlainText("/")
    editor._cancel_slash_throttle()
    editor.set_command_card(card)
    assert _names(card) == ["open", "paper", "project", "single", "docx"]
    assert card._filtered_items[1]["title"] == "中文论文"
    assert card._filtered_items[0]["icon_light"] == card._filtered_items[1]["icon_light"]
    qtbot.keyClick(editor, Qt.Key_PageDown)
    assert card._selected_index == 1
    qtbot.keyClick(editor, Qt.Key_Right)
    assert _names(card) == ["open", "paper", "docx", "paper", "project", "single", "docx"]
    assert card._group_starts == [0, 1, 6]
    assert _widget(card, 2)._icon.pixmap() is None
    assert _widget(card, 2)._desc_label._full_text == "排版"
    qtbot.keyClick(editor, Qt.Key_Down)
    qtbot.keyClick(editor, Qt.Key_Left)
    assert card._selected_index == 1
    qtbot.keyClick(editor, Qt.Key_Left)
    assert card.filtered_count == 5
    qtbot.keyClick(editor, Qt.Key_Tab)
    qtbot.keyClick(editor, Qt.Key_Down)
    qtbot.keyClick(editor, Qt.Key_Escape)
    assert card.is_card_visible and card.filtered_count == 5
    assert editor.toPlainText() == "/"
    qtbot.keyClick(editor, Qt.Key_Return)
    qtbot.keyClick(editor, Qt.Key_Down)
    qtbot.keyClick(editor, Qt.Key_Down)
    qtbot.keyClick(editor, Qt.Key_Return)
    assert editor.toPlainText() == "/paper "
    assert editor.pop_card_selected_type("paper") == "skill"


def test_group_click_pin_unpin_and_reload(menu, qtbot):
    card, state, entries = menu
    qtbot.mouseClick(_widget(card, 1), Qt.LeftButton)
    assert _widget(card, 1)._pin_btn.isHidden()
    _widget(card, 2)._pin_btn.click()
    assert state["command_pins"] == ["skill:docx"]
    assert _names(card) == ["docx", "open", "paper", "project", "single", "docx"]
    assert card._filtered_items[2]["type"] == "skill"
    assert not card._expanded_plugin
    assert _widget(card, 0)._pinned
    assert _widget(card, 0)._icon.pixmap() is not None
    card.show_card("#skill 中文论文")
    assert _names(card) == ["docx", "paper"]
    _widget(card, 0)._pin_btn.click()
    assert state["command_pins"] == []
    assert _names(card) == ["docx", "paper"]
    assert card._last_query == "#skill 中文论文"
    card.show_card("")
    card.select_group(1)
    card.select_current()
    entries.pop(0)
    card.refresh_if_visible()
    assert not card._expanded_plugin
    assert "skill_group" not in [row["type"] for row in card._filtered_items]
    assert _names(card) == ["open", "paper", "project", "single", "docx"]


def test_search_keeps_original_hits_and_call_names(menu, qtbot):
    card, _, _ = menu
    for query, names in [
        ("#skill", ["docx", "paper", "project", "single"]),
        ("#skill 参考文献", ["docx"]),
        ("#skill 排版", ["docx"]),
        ("#skill 写作", ["paper"]),
        ("paper", ["paper", "docx"]),
        ("中文论文&正文|project", ["project", "paper"]),
        ("type:skill|type:ui", ["open", "docx", "paper", "project", "single"]),
        ("docx-skill", ["docx"]),
    ]:
        card.load_items(query, incremental=True)
        assert _names(card) == names
        assert all("parent_group" not in row and row["type"] != "skill_group" for row in card._filtered_items)
        assert card._group_starts == card._collect_group_starts()
    with qtbot.waitSignal(card.commandSelected) as chosen:
        card.select_current()
    assert chosen.args == ["docx-skill", "skill"]


def test_theme_rebind_and_group_remains_in_view(menu, monkeypatch, qtbot):
    card, _, entries = menu
    entries.extend({"name": f"a-{i:02}"} for i in range(24))
    paths = []
    original = skills.plugin_icon
    monkeypatch.setattr(cards, "plugin_icon", lambda path: paths.append(path) or original(path))
    monkeypatch.setattr(cards, "is_light_theme", lambda: True)
    card.refresh_if_visible()
    qtbot.waitUntil(lambda: card._scroll_area.viewport().height() >= 2 * cards.ITEM_HEIGHT)
    card._selected_index = _names(card).index("paper")
    card._update_selection()
    card.select_current()
    pos = card._item_y(card._selected_index) - card._scroll_area.verticalScrollBar().value()
    assert 0 <= pos <= card._scroll_area.viewport().height() - 2 * cards.ITEM_HEIGHT
    assert paths[-1] == "icons/light/技能.svg"
    monkeypatch.setattr(cards, "is_light_theme", lambda: False)
    card.refresh_style()
    assert paths[-1] == "icons/技能.svg"
    assert len(card._item_pool) <= cards.VIRTUAL_POOL_SIZE


def test_pinned_sibling_does_not_replace_original_search_selection(menu, qtbot):
    card, state, _ = menu
    state["command_pins"] = ["skill:docx"]
    card.show_card("paper")
    assert _names(card) == ["docx", "paper"]
    assert _widget(card, 0)._pinned
    with qtbot.waitSignal(card.commandSelected) as chosen:
        card.select_current()
    assert chosen.args == ["paper", "skill"]


def test_skill_metadata_and_ungrouped_library(tmp_path, monkeypatch):
    from plugins.foundation.utils.utils import _parse_skill_dir
    from tools.eol_guard import write_text_keep_eol

    write_text_keep_eol(
        tmp_path / "SKILL.md",
        "---\nname: build\ndisplay_name: 构建\ndescription: 详细说明\nmetadata:\n  short-description: 简介\n---\n",
    )
    entry = _parse_skill_dir(tmp_path, "library", True)
    manifest = {
        "name": "library",
        "skill_menu": {"group": False, "items": {"build": {"category": "开发", "display_name": "旧名"}}},
    }
    monkeypatch.setattr(
        "plugins.extension_host.services.settings_ui._manager",
        lambda: SimpleNamespace(is_initialized=lambda: True,
                                get_plugin=lambda _: SimpleNamespace(manifest=manifest, icon_config=None)),
    )
    from plugins.extension_host.services import skill_catalog

    rows = [entry, {"name": "test", "plugin_name": "library"}]
    monkeypatch.setattr(skill_catalog, "base_resources", SimpleNamespace(get_local_skills=lambda **kw: rows))
    items = skills.command_catalog([], SimpleNamespace(get_ui_command_names=set))
    assert items[0]["title"] == "构建"
    assert items[0]["short_description"] == "简介"
    assert items[0]["description"] == "详细说明"
    assert items[0]["category"] == "开发"
    assert [row["type"] for row in skills.browse_skills(items, "")] == ["skill", "skill"]
