"""补全退格、快速改词和命令参数列表的连续交互。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.conversation_engine.core.commands.command_manager import CommandManager, CommandParameter, CommandType
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.cards.floating.command_card import ITEM_HEIGHT, CommandCard, ValueItemWidget
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard


def test_revisit_uses_only_finished_results_from_current_tree(qtbot, monkeypatch, tmp_path):
    card = FileMentionCard()
    qtbot.addWidget(card)
    root = str(tmp_path)
    card.set_root_dir(root)
    card._cache_dirty = False
    card._file_cache = [
        dict(type="file", name=f"model_{i:05}.py", path=f"/{i}", relative_path=f"src/model_{i:05}.py")
        for i in range(9000)
    ]
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_collect_session_items", lambda: [])
    score = card._score_item
    visits = []

    def counted(item, query, fuzzy=None):
        visits.append(query)
        return score(item, query, fuzzy)

    def filter_files(query):
        card.show_card(root, query)
        card._flush_pending_filter()
        return [item["name"] for item in card._filtered_items if item["type"] == "file"]

    monkeypatch.setattr(card, "_score_item", counted)
    original = filter_files("model_008")
    assert original[0] == "model_00800.py"
    assert filter_files("model_00800") == ["model_00800.py"]
    visits.clear()
    assert filter_files("model_008") == original
    assert visits == []
    assert filter_files("model_00801") == ["model_00801.py"]
    assert len(visits) <= len(original)

    # 不完整的第一片不能进缓存，切回旧查询后再完整筛选一次。
    card.show_card(root, "odel")
    assert card._filter_timer.isActive()
    assert filter_files("model_008") == original
    assert len(filter_files("odel")) == len(card._file_cache)
    # 同长度的文件清单就地修改并重新排序，不能继续用旧条目。
    card._file_cache[800] = dict(type="file", name="other", path="/other", relative_path="other")
    card._sort_file_cache()
    assert "model_00800.py" not in filter_files("model_008")


def test_search_history_is_bounded_and_invalidated_on_workspace_change(qtbot, monkeypatch, tmp_path):
    from plugins.qt_frontend.widgets.cards.floating import file_mention_card

    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(file_mention_card, "MAX_SCAN_ITEMS", 12)
    card._file_cache = [
        dict(type="file", name=f"model_{i}.py", path=f"/{i}", relative_path=f"src/model_{i}.py") for i in range(10)
    ]
    for query in ("model", "model_1", "model_2", "model_3", "model_4", "model_5", "model_6", ".py"):
        card._search_files(query)
        assert len(card._file_searches) <= 4
        assert sum(len(entry.raw) for entry in card._file_searches.values()) <= 12
    card.set_root_dir(str(tmp_path))
    assert not card._file_searches


@pytest.fixture
def model_card(qtbot, qapp):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(620, 480)
    card = CommandCard()
    QVBoxLayout(host).addWidget(card)
    host.show()
    commands = CommandManager.get_instance()
    name = "test-model-continuity"
    assert not commands.has_command(name)
    commands.register(
        name,
        CommandType.FUNCTION,
        description="选择模型",
        parameters=[CommandParameter(name="--model=", param_type="value", description="选择模型")],
    )
    try:
        options = [f"本地模型/model-{i:04d}" for i in range(1500)]
        card.show_command_detail(name, "command", {"model_options": options})
        card.select_current()
        qapp.processEvents()
        assert card._value_selection_mode
        yield host, card
    finally:
        card.dismiss()
        commands.unregister(name)


def test_resize_during_direct_parameter_completion_keeps_visible(model_card, qapp):
    host, card = model_card
    assert not card._filtered_items
    host.resize(470, 450)
    qapp.processEvents()
    qapp.processEvents()
    assert card.height() >= 7 * ITEM_HEIGHT
    assert not card.grab().isNull()


def test_scroll_rebinds_only_rows_outside_overlap(model_card, monkeypatch):
    _, card = model_card
    bindings = []
    bind = ValueItemWidget.bind

    def counted(self, entry, selected):
        bindings.append(entry)
        bind(self, entry, selected)

    bar = card._detail_value_scroll.verticalScrollBar()
    bar.setValue(20 * ITEM_HEIGHT)
    rows = list(card._value_widgets)
    monkeypatch.setattr(ValueItemWidget, "bind", counted)
    bar.setValue(21 * ITEM_HEIGHT)
    assert len(bindings) == 1
    assert card._value_widgets[:-1] == rows[1:]
    bar.setValue(19 * ITEM_HEIGHT)
    assert len(bindings) == 3
    assert card._value_widgets[1:] == rows[:-1]
    card._refresh_value_list("1499")
    assert card._value_widgets[0].y() == 0
    card._refresh_value_list("")
    for index, row in enumerate(card._value_widgets):
        assert row.y() == index * ITEM_HEIGHT
        assert row.value == f"本地模型/model-{index:04d}"


def test_arrow_feedback_survives_viewport_shift_and_reversal(model_card, monkeypatch):
    _, card = model_card
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    for _ in range(9):
        card.select_next()
    selected = next(row for row in card._value_widgets if row._selected)
    assert selected.value.endswith("0009") and selected._tab_hint.accessibleName() == "Tab 选择"
    selected._selection_anim.setCurrentTime(40)
    level = selected._selection_level
    assert 0 < level < 1
    geometry = selected._text_label.geometry()
    card.select_prev()
    assert not selected._tab_hint.text() and selected._selection_level == level
    assert selected._text_label.geometry() == geometry
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    card.select_next()
    assert selected._selection_level == 1 and not selected._selection_anim.state()
    card._detail_value_scroll.verticalScrollBar().setValue(100 * ITEM_HEIGHT)
    assert not any(row._tab_hint.text() or row._selection_level for row in card._value_widgets)
    assert card._selected_value_entry()[0].endswith("0009")


def test_long_value_retains_both_ends_and_confirms_in_full(model_card, qapp, qtbot):
    host, card = model_card
    host.resize(360, 420)
    value = "model/" + "component-" * 12 + "128k"
    card._set_value_entries([value])
    qapp.processEvents()
    row = card._value_widgets[0]
    shown = row._text_label.text()
    assert shown.startswith("model/") and shown.endswith("128k") and len(shown) < len(value)
    assert row._text_label.geometry().right() < row._tab_hint.x()
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit._command_card_ref = card
    assert row._tab_hint.text() == "Tab"
    with qtbot.waitSignal(card.parameterValueSelected) as chosen:
        qtbot.keyClick(edit, Qt.Key.Key_Tab)
    assert chosen.args == [value]
