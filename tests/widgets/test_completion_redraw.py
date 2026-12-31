"""快速输入、回删、切换目录和刷新数据时的补全交互。"""

from plugins.qt_frontend.widgets.cards.floating import command_card
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import INITIAL_RENDER_COUNT, FileMentionCard


def test_command_query_reinterprets_type_tokens_and_refreshes_catalog(qtbot, monkeypatch):
    pins = set()
    monkeypatch.setattr(command_card, "get_pinned_keys", pins.copy)
    card = command_card.CommandCard()
    qtbot.addWidget(card)
    card._all_items = [
        dict(type="command", name="alpha", description="查询项目"),
        dict(type="agent", name="Gamma", description="查询历史"),
        dict(type="skill", name="beta", description="查询项目历史"),
    ]

    def names(query):
        card.load_items(query)
        return [entry["name"] for entry in card._filtered_items]

    assert names("#skx") == []
    assert names("#ski") == ["#skill"]  # 尚未写完时只补全分类，不展开分类下的条目。
    assert names("#skill 查") == ["beta"]
    assert names("#skill 查 #agent") == ["beta", "Gamma"]
    assert names("项目&历史|gamma") == ["beta", "Gamma"]
    assert names("查询&") == ["alpha", "beta", "Gamma"]
    pins.add("agent:Gamma")
    assert names("查询") == ["Gamma", "alpha", "beta"]
    card._all_items = [*card._all_items[:2], dict(type="skill", name="delta", description="查询项目历史")]
    assert names("查询项目") == ["alpha", "delta"]


def test_file_row_reuse_survives_empty_and_theme_refresh(qtbot, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_collect_session_items", lambda: [])
    card._file_cache = [
        dict(type="file", name=f"item{i}.py", path=f"/{i}", relative_path=f"dir/item{i}.py") for i in range(80)
    ]
    card.resize(620, 280)
    card.show()

    def search(query):
        card.load_items(query)
        card._flush_pending_filter()

    search("item")
    pool = set(card._item_widgets)
    assert len(pool) == INITIAL_RENDER_COUNT
    card.select_edge(first=False)
    search("nothing")
    assert len(card._item_widgets) == 1
    assert not any(w._selected or w._hint_label.text() for w in card._item_widgets)
    card.refresh_style()
    search("dir")
    assert set(card._item_widgets) == pool
    assert [row.item_data for row in card._item_widgets] == card._filtered_items[:INITIAL_RENDER_COUNT]
    assert [row.item_data["name"] for row in pool if row._selected] == ["item0.py"]
    assert all(not row._path_label._hl_query for row in pool)
    assert card._item_widgets[2]._desc_label._hl_query == "dir"
    with qtbot.waitSignal(card.fileSelected) as signal:
        card._item_widgets[2].clicked.emit()
    assert signal.args == ["/1"]


def test_hover_does_not_move_shortcuts_or_reflow_description(qapp, qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(command_card, "get_pinned_keys", set)
    row = command_card.CommandItemWidget(
        dict(type="command", name="history", shortcut="Ctrl+H", description="查询历史记录" * 20), ""
    )
    qtbot.addWidget(row)
    row.resize(480, 36)
    row.show()
    qapp.processEvents()
    qapp.sendEvent(row, QEvent(QEvent.Type.Leave))
    layout = row.layout()
    assert layout is not None
    layout.activate()
    previous = row._desc_label.geometry(), row._shortcut_label.geometry(), row._enter.geometry()
    qapp.sendEvent(row, QEvent(QEvent.Type.Enter))
    row.set_selected(True)
    layout.activate()
    assert row._pin_btn.isVisible()
    assert (row._desc_label.geometry(), row._shortcut_label.geometry(), row._enter.geometry()) == previous
    animation = row._selection_anim
    assert animation is not None
    animation.setCurrentTime(30)
    intermediate = row._enter.grab().toImage()
    animation.setCurrentTime(animation.duration())
    assert intermediate != row._enter.grab().toImage()
    assert row._enter.accessibleName() == "回车选择"
    row.set_selected(False, animate=False)
    assert not row._enter.text() and not row._enter.accessibleName()


def test_file_refine_only_repaints_changed_content(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating import file_mention_card

    row = file_mention_card.FileMentionItemWidget(dict(type="file", name="demo.py", relative_path="src/demo.py"), "dem")
    qtbot.addWidget(row)
    row.resize(480, 36)
    row.show()
    calls = []
    get_icon = file_mention_card.get_icon
    monkeypatch.setattr(file_mention_card, "get_icon", lambda name: calls.append(name) or get_icon(name))
    desc = row._desc_label
    layout = desc._update_elided
    monkeypatch.setattr(desc, "_update_elided", lambda: calls.append("layout") or layout())
    row.update_data(row.item_data, "demo")
    assert calls == []
    assert row._path_label._hl_query == "demo"
    row.refresh_theme()
    assert "read" in calls
    row.reuse(dict(type="dir", name="lib", relative_path="src/lib"), "src")
    assert "folder" in calls
    assert desc._hl_query == "src"
    row.set_selected(True, animate=False)
    assert row._hint_label.accessibleName() == "Tab 进入目录"
