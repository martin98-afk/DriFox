"""工作台增量更新、页签身份及热重载回归。"""

from types import SimpleNamespace

import pytest
from PyQt5 import sip
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.workbench_panel import WorkbenchPanel


@pytest.fixture
def panel(qtbot):
    result = WorkbenchPanel()
    qtbot.addWidget(result)
    return result


def test_background_title_update_only_refreshes_its_button(panel, monkeypatch):
    docs = [QWidget() for _ in range(24)]
    with panel.batch_tab_updates():
        for i, doc in enumerate(docs):
            panel.open_card_tab(str(i), str(i), doc, activate=False)
    panel.set_current_tab_by_id("7")
    button = panel._tab_buttons[9]
    icon_calls = []
    original = panel._tab_icon

    def track(tab_id, *args):
        icon_calls.append(tab_id)
        return original(tab_id, *args)

    monkeypatch.setattr(panel, "_tab_icon", track)
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.green)
    icon = QIcon(pixmap)
    panel.open_card_tab("8", "新标题", docs[8], activate=False, icon=icon)
    assert panel._tab_labels[9] == button._label._full_text == "新标题"
    assert panel._tab_icons[9] == icon.cacheKey()
    assert panel.current_tab_id() == "7" and panel._stack.currentWidget() is docs[7]
    assert set(icon_calls) == {"8"}


@pytest.mark.parametrize("dispose", [False, True])
def test_replacing_current_card_without_activation_preserves_content_and_order(panel, dispose):
    old = QWidget()
    panel.open_card_tab("a", "甲", old)
    other = QWidget()
    panel.open_card_tab("b", "乙", other, activate=False)
    if dispose:
        sip.delete(old)
    replacement = QWidget()
    changed = []
    panel.current_tab_changed.connect(changed.append)
    panel.open_card_tab("a", "替换", replacement, activate=False)
    assert panel.current_tab_id() == "a"
    assert panel._stack.currentWidget() is replacement
    assert panel._stack.widget(1) is other and panel._tab_ids == ["a", "b"]
    assert not changed


def test_active_open_within_batch_targets_new_page(panel):
    with panel.batch_tab_updates():
        panel.open_card_tab("a", "甲", QWidget())
        panel.open_card_tab("b", "乙", QWidget())
        assert panel.current_tab_id() == "b"
    assert panel._tab_ids == ["a", "b"]
    assert panel._stack.currentWidget() is panel._card_tabs["b"]["widget"]
    assert [b._active for b in panel._tab_buttons] == [False, True]


@pytest.mark.parametrize("broken", [lambda **kw: None, lambda **kw: 1 / 0])
def test_failed_plugin_reload_leaves_no_ghost_tabs(panel, broken):
    info = SimpleNamespace(page_id="a", label="甲", widget_class=QWidget, plugin_name="sample", metadata={})
    panel.sync_plugin_pages([info])
    assert panel.open_plugin_page("a")
    other = QWidget()
    panel.open_card_tab("b", "乙", other, activate=False)
    info.widget_class = broken
    panel.sync_plugin_pages([info], force=True)
    assert panel._tab_order == panel._tab_ids == ["b"]
    assert panel.current_tab_id() == "b" and panel._stack.currentWidget() is other
    info.widget_class = QWidget
    assert panel.open_plugin_page("a")
    assert panel._tab_order == panel._tab_ids == ["b", "a"]
    assert panel._stack.widget(1) is panel.get_plugin_page("a")


def test_panel_destruction_unregisters_even_when_python_wrapper_survives(qapp, monkeypatch):
    from plugins.foundation.infra.ui_event_bus import UIEventBus
    from plugins.qt_frontend import dependencies

    bus = UIEventBus()
    monkeypatch.setattr(dependencies, "event_bus", lambda: bus)
    panel = WorkbenchPanel()
    assert sum(bus.subscriptions().values()) >= 3
    sip.delete(panel)
    assert not any(bus.subscriptions().values())


def test_background_child_follows_replaced_start_tab(panel):
    panel.open_card_tab("a", "甲", QWidget())
    start = panel.open_start_tab()
    panel.open_card_tab("b", "乙", QWidget(), activate=False)
    panel.open_card_tab("child", "子页", QWidget(), activate=False, opener_id=start)
    panel.open_card_tab("c", "丙", QWidget())
    panel.set_current_tab_by_id("child")
    panel.close_card_tab("child", user=True)
    assert panel.current_tab_id() == "c"


@pytest.mark.parametrize("activate", [True, False])
def test_reopen_externally_destroyed_plugin_keeps_position_and_selection(panel, activate):
    info = SimpleNamespace(page_id="a", label="甲", widget_class=QWidget, plugin_name="sample", metadata={})
    panel.sync_plugin_pages([info])
    assert panel.open_plugin_page("a")
    other = QWidget()
    panel.open_card_tab("b", "乙", other, activate=False)
    page = panel.get_plugin_page("a")
    sip.delete(page)
    assert panel.get_plugin_page("a") is None
    assert panel.open_plugin_page("a", activate=activate)
    assert panel._tab_order == panel._tab_ids == ["a", "b"]
    assert panel._stack.currentWidget() is panel.get_plugin_page("a") is not None
    assert panel._stack.widget(1) is other and panel._stack.count() == 2
