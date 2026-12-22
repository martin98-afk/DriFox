# -*- coding: utf-8 -*-
"""整窗系统设置卡片：全局卡片宿主接管、侧栏宽度、标题顶距与左下角返回按钮。"""

import pytest

pytest.importorskip("PyQt5")

from PyQt5.QtWidgets import QWidget

from app.utils.design_tokens import Colors
from app.widgets.cards.card_manager import CardManager, ContainerType, GLOBAL_WINDOW_ID
from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard
from app.widgets.tab_manager_window import TabManagerWindow


def test_settings_card_fullwindow_layout_and_back_button(qtbot, qapp):
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1000, 700)
    card.show()
    qapp.processEvents()

    assert card._nav_frame.width() <= LLMSettingsCard._NAV_WIDTH_MAX
    card.set_fullwindow_mode(True)
    qapp.processEvents()

    assert card._nav_frame.width() >= LLMSettingsCard._FULLWINDOW_NAV_WIDTH
    assert card._bar_layout.contentsMargins().top() <= 16
    assert card.title_label.isHidden() and card.close_btn.isHidden()
    assert not card._nav_back_btn.isHidden()
    assert Colors.TEXT_ACCENT in card._nav_frame.styleSheet()

    closed = []
    card.closed.connect(lambda: closed.append(1))
    card._nav_back_btn.click()
    assert closed == [1]
    assert card.isHidden()

    card.set_fullwindow_mode(False)
    assert card._nav_frame.width() <= LLMSettingsCard._NAV_WIDTH_MAX
    assert not card.title_label.isHidden()


@pytest.fixture()
def tm_with_settings(qtbot, qapp):
    TabManagerWindow._instance = None
    CardManager.reset_instance()
    tm = TabManagerWindow.create_instance()
    tm.complete_construction()
    qtbot.addWidget(tm)
    tm.show()
    mgr = tm._card_manager
    card = LLMSettingsCard(tm)
    card.setVisible(False)
    mgr.register_card(GLOBAL_WINDOW_ID, ContainerType.TOP, "settings", card, system_card=True)
    tm._global_top_container.add_card("settings", card)
    card.closed.connect(lambda: mgr.hide_card("settings", GLOBAL_WINDOW_ID))
    other = QWidget(tm)
    other.hide()
    mgr.register_card(GLOBAL_WINDOW_ID, ContainerType.TOP, "provider_edit", other, system_card=True)
    tm._global_top_container.add_card("provider_edit", other)
    try:
        yield tm, mgr, card, other
    finally:
        mgr.hide_card("settings", GLOBAL_WINDOW_ID)
        mgr.hide_card("provider_edit", GLOBAL_WINDOW_ID)
        qapp.processEvents()
        TabManagerWindow._instance = None
        CardManager.reset_instance()


def test_settings_fullwindow_enters_swaps_and_returns(tm_with_settings, qtbot, qapp):
    tm, mgr, card, other = tm_with_settings
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    assert tm._settings_fullwindow_active is True
    assert card.parentWidget() is tm._settings_fullwindow_host
    assert not tm._settings_fullwindow_host.isHidden()
    assert tm.titleBar._fullwindow_mode is True
    assert card._fullwindow_mode is True
    assert tm._content_stack.currentIndex() == 1

    # 系统卡互斥切换到其它全局卡：退出整窗并回到覆盖层
    mgr.show_card("provider_edit", GLOBAL_WINDOW_ID)
    qtbot.waitUntil(lambda: not tm._settings_fullwindow_active, timeout=1000)
    qapp.processEvents()
    assert tm._settings_fullwindow_host.isHidden()
    assert tm.titleBar._fullwindow_mode is False
    assert card._fullwindow_mode is False
    assert card in tm._global_top_container._cards.values()
    assert tm._content_stack.currentIndex() == 1

    # 再打开设置：重新整窗；点左下角返回关闭卡片并恢复对话视图
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qtbot.waitUntil(lambda: tm._settings_fullwindow_active, timeout=1000)
    card._nav_back_btn.click()
    qtbot.waitUntil(lambda: not tm._settings_fullwindow_active, timeout=1000)
    qapp.processEvents()
    assert card.isHidden()
    assert tm._settings_fullwindow_host.isHidden()
    assert tm.titleBar._fullwindow_mode is False
    assert tm._content_stack.currentIndex() == 0
