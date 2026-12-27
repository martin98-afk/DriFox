# -*- coding: utf-8 -*-
"""系统设置各分页按内容形态限制最大宽度，并在可用宽度更宽时水平居中。"""

import pytest

pytest.importorskip("PyQt5")

from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.cards.card_manager import CardManager, ContainerType, GLOBAL_WINDOW_ID
from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


@pytest.fixture()
def tm_with_settings(qtbot, qapp, monkeypatch):
    from plugins.qt_frontend.utils import window_drag_state

    monkeypatch.setattr(window_drag_state, "any_window_dragging", False)
    TabManagerWindow._instance = None
    CardManager.reset_instance()
    tm = TabManagerWindow.create_instance()
    tm.complete_construction()
    qtbot.addWidget(tm)
    tm.resize(1680, 960)
    tm.show()
    mgr = tm._card_manager
    card = LLMSettingsCard(tm)
    card.setVisible(False)
    mgr.register_card(GLOBAL_WINDOW_ID, ContainerType.TOP, "settings", card, system_card=True)
    tm._global_top_container.add_card("settings", card)
    card.closed.connect(lambda: mgr.hide_card("settings", GLOBAL_WINDOW_ID))
    try:
        yield tm, mgr, card
    finally:
        mgr.hide_card("settings", GLOBAL_WINDOW_ID)
        qapp.processEvents()
        TabManagerWindow._instance = None
        CardManager.reset_instance()


def _open_settings(tm, mgr, card, qapp):
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    assert card._fullwindow_mode is True


@pytest.mark.parametrize("window_width", [1680, 1200, 860])
def test_each_settings_tab_uses_its_max_width_and_centers(
    tm_with_settings, qtbot, qapp, window_width
):
    tm, mgr, card = tm_with_settings
    tm.resize(window_width, 960)
    qapp.processEvents()
    _open_settings(tm, mgr, card, qapp)

    # 基础骨架必须完整挂在滚动区内容节点下并铺满视口（防「左上角小方块」回归）
    body = card._body_layout.parentWidget()
    assert body.parentWidget() is card.content_widget
    assert card.content_layout.indexOf(body) != -1
    card.scroll_area.widget().resize(card.scroll_area.viewport().size())
    qapp.processEvents()
    assert body.width() >= card.scroll_area.viewport().width() - 8
    assert card._bar_layout.indexOf(card._page_title) != -1
    assert card._page_title.parentWidget() is card._page_bar
    pages_col_top = card._pages_column.mapTo(card, card._pages_column.rect().topLeft())
    assert pages_col_top.x() >= card._nav_frame.width()

    tabs = [
        "personal",
        "provider",
        "plugins",
        "appearance",
        "render",
        "context",
        "common",
        "security",
        "update",
    ]
    col = card._pages_column
    for tab in tabs:
        card._set_active_page(tab)
        qapp.processEvents()
        m = col.layout().contentsMargins()
        avail = col.width()
        used = avail - m.left() - m.right()
        expected = min(avail, card._page_max_width(tab))
        assert used == expected, (tab, avail, used, expected)
        assert m.left() == m.right()

        # 页标题与当前页面几何共享同一份限宽结果，左右对齐
        bar = card._page_bar.geometry()
        stack = card._pages_stack.geometry()
        assert bar.left() == stack.left() == m.left()
        assert bar.width() == stack.width() == expected


def test_plugin_tab_uses_default_max_width(tm_with_settings, qapp):
    tm, mgr, card = tm_with_settings
    _open_settings(tm, mgr, card, qapp)
    from plugins.qt_frontend.ui_plugin_registry import SettingsTabInfo

    class DummyPage(QWidget):
        pass

    key = "tab:demo:settings"
    info = SettingsTabInfo(
        title="演示设置",
        icon=None,
        widget_class=DummyPage,
        plugin_name="demo",
        tab_id="settings",
    )
    card._plugin_tab_infos[key] = info
    card._nav_buttons[key] = card._nav_buttons["personal"]
    card._ensure_page_container(key)
    card._current_tab = key
    card._sync_page_column_width()
    qapp.processEvents()
    col = card._pages_column
    m = col.layout().contentsMargins()
    assert col.width() - m.left() - m.right() == min(
        col.width(), card._DEFAULT_PAGE_MAX_WIDTH
    )
    assert card._page_max_width("context") > card._page_max_width("render")
