"""侧栏键盘操作、批量导入和模型排序的交互回归。"""

from unittest.mock import patch

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtWidgets import QScrollArea

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget
from plugins.qt_frontend.widgets.tab_panel import TabItem, TabPanel, UIPluginRow


@pytest.fixture
def editor(qtbot):
    viewport = QScrollArea()
    qtbot.addWidget(viewport)
    viewport.resize(860, 445)
    viewport.setWidgetResizable(True)
    editor = ModelListEditorWidget(["current"])
    viewport.setWidget(editor)
    viewport.show()
    yield editor


def test_bulk_prepend_is_one_insert_and_keeps_mounted_row(editor, qtbot):
    view = editor.listWidget
    original = editor._row_of("current")
    changes = []
    view.model().rowsInserted.connect(lambda parent, first, last: changes.append((first, last)))
    names = [f"model-{i:04}" for i in range(600)]
    editor.set_candidate_models(names)
    editor.candidate_add_all.click()
    assert changes == [(0, 599)]
    assert editor.get_models() == [*names, "current"]
    assert view.itemWidget(view.item(600)) is original
    assert view.item(0).text() == ""
    assert view.item(0).data(Qt.ItemDataRole.UserRole) == names[0]
    qtbot.waitUntil(lambda: editor._row_of(names[0]) is not None)
    assert editor._row_of(names[-1]) is None


def test_sort_preserves_selection_filter_and_empty_display_role(editor, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    editor.set_models(["Zulu", "Beta", "alpha", "ALPHA", "zulu"])
    view = editor.listWidget
    current = view.item(1)
    view.setCurrentItem(current)
    editor.searchEdit.setText("a")
    name = editor._header_cols["name"]
    qtbot.keyClick(name, Qt.Key.Key_Return)
    assert editor.get_models() == ["alpha", "ALPHA", "Beta", "Zulu", "zulu"]
    assert view.currentItem() is current and current.isSelected()
    assert all(view.item(i).isHidden() == (i >= 3) for i in range(5))
    assert all(not view.item(i).text() for i in range(5))
    assert name._motion.state() and "升序" in name.accessibleName()
    name._motion.setCurrentTime(40)
    mid = name._level
    assert 0 < mid < 1
    editor._header_cols["enabled"].click()
    assert name._level == pytest.approx(mid)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    qtbot.keyClick(name, Qt.Key.Key_Space)
    assert name._level == 1 and not name._motion.state()
    assert editor._header_cols["enabled"]._level == 0
    assert editor.get_models()[-1] == "zulu"


def test_price_sort_defers_lookup_and_can_change_column(editor, monkeypatch, qtbot):
    checked = []

    def caps(name):
        checked.append(name)
        return {"cost": {"input": int(name) if name.isdecimal() else None, "output": -1}}

    names = [str(i) for i in range(300, 0, -1)]
    editor.set_models(names)
    monkeypatch.setattr(editor, "_caps_for", caps)
    price = editor._header_cols["input"]
    price.click()
    assert editor._price_timer.isActive() and not checked
    assert price._progress == 0
    editor._header_cols["name"].click()
    assert not editor._price_timer.isActive() and price._progress is None
    assert editor.get_models() == sorted(names)
    price.click()
    with patch("plugins.qt_frontend.widgets.model_list_edit_dialog.perf_counter", side_effect=[0, 1]):
        editor._sort_rows()
    assert len(checked) == 8 and 0 < price._progress < 1
    editor._remove_names(["5", "73"])
    checked.clear()
    qtbot.waitUntil(lambda: not editor._price_timer.isActive())
    assert editor.get_models() == [str(i) for i in range(1, 301) if i not in (5, 73)]
    assert price._progress is None and not price.accessibleDescription()
    checked.clear()
    price.click()
    assert editor._price_timer.isActive()
    with patch("plugins.qt_frontend.widgets.model_list_edit_dialog.perf_counter", side_effect=[0, 1]):
        editor._sort_rows()
    assert len(checked) == 8
    # 点击后立即保存，不应拿到原来的升序。
    assert editor.get_models()[0] == "300"
    assert len(checked) == len(set(checked)) == 298
    assert not editor._price_timer.isActive()
    price.click()
    editor.set_models(["different"])
    assert not editor._price_timer.isActive()
    assert editor.get_models() == ["different"] and not editor._sort_col


def test_sidebar_keyboard_scrolls_before_opening_and_respects_visual_order(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        panel = TabPanel()
    qtbot.addWidget(panel)
    panel.resize(310, 420)
    panel.set_mode("list", persist=False)
    panel.show()
    panel.begin_batch_add()
    for i in range(25):
        panel.add_tab(f"会话 {i}")
    panel.add_tab("成员", team_id="team")
    panel.end_batch_add()
    panel.set_active_index(0)
    first, last = panel._items[0], panel._items[24]
    group = panel._team_groups["team"]
    opened = []
    panel.tabSelected.connect(opened.append)
    assert isinstance(first, TabItem) and isinstance(last, TabItem)
    bar = panel._scroll_area.verticalScrollBar()
    assert bar is not None
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    first.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.keyClick(first, Qt.Key.Key_End)
    qtbot.waitUntil(lambda: last.hasFocus() and not last.visibleRegion().isEmpty())
    assert last._keyboard_focus and last._tint_alpha == last._HOVER_ALPHA
    assert not opened
    qtbot.keyClick(last, Qt.Key.Key_Return)
    assert opened == [24]
    qtbot.keyClick(last, Qt.Key.Key_Home)
    assert group.hasFocus() and not group.visibleRegion().isEmpty()
    qtbot.keyClick(group, Qt.Key.Key_Space)
    assert opened == [24, 25]
    qtbot.keyClick(group, Qt.Key.Key_Down)
    assert first.hasFocus()
    panel.update_tab_title(0, "新标题")
    assert first.accessibleName() == "新标题"
    with qtbot.waitSignal(panel.newTabRequested):
        qtbot.keyClick(panel._new_chat_row, Qt.Key.Key_Return)


def test_plugin_keyboard_ignores_repeat(qtbot):
    row = UIPluginRow("主页")
    qtbot.addWidget(row)
    events = []
    row.clicked.connect(lambda: events.append(1))
    row.set_title("插件")
    assert row.accessibleName() == "插件"
    qtbot.keyClick(row, Qt.Key.Key_Return)
    row.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "", True))
    assert events == [1]
