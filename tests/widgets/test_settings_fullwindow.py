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


def _workbench_left(tm):
    frame = tm._workbench_frame
    return frame.mapTo(tm, frame.rect().topLeft()).x()


def test_settings_fullwindow_opens_without_overlay_slide(tm_with_settings, qapp):
    """整窗设置打开时覆盖层直切：宿主铺满对话区，滑动动画白跑。"""
    tm, mgr, card, other = tm_with_settings
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    assert tm._settings_fullwindow_active is True
    assert tm._content_stack.currentIndex() == 1
    assert tm._content_stack.slide_in_progress() is False


def test_settings_fullwindow_yields_to_workbench(tm_with_settings, qapp):
    """设置页不覆盖右侧工作台：展开时宿主让出工作台窗格，收起后恢复全宽。"""
    tm, mgr, card, other = tm_with_settings
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    host = tm._settings_fullwindow_host
    assert host.width() == tm.width()
    # 整窗设置期间标题栏工作台开关必须可见（否则工作台展开后收不回去）
    assert not tm.titleBar._workbench_btn.isHidden()

    tm.set_workbench_visible(True, animate=False, persist=False, auto=False)
    qapp.processEvents()
    left = _workbench_left(tm)
    assert left > 0
    assert host.width() == left
    assert host.geometry().right() < left
    assert not tm.titleBar._workbench_btn.isHidden()
    assert not tm.titleBar._wb_full_btn.isHidden()

    tm.set_workbench_visible(False, animate=False, persist=False, auto=False)
    qapp.processEvents()
    assert host.width() == tm.width()


def test_settings_fullwindow_host_stable_during_workbench_anim(tm_with_settings, qtbot, qapp):
    """工作台展开/收起动画期间宿主不逐帧改宽度（避免设置页逐帧重排），落定后贴合。"""
    from PyQt5.QtCore import QEvent, QObject, QVariantAnimation

    class _ResizeCounter(QObject):
        def __init__(self):
            super().__init__()
            self.count = 0

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Resize:
                self.count += 1
            return False

    tm, mgr, card, other = tm_with_settings
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    host = tm._settings_fullwindow_host
    counter = _ResizeCounter()
    host.installEventFilter(counter)

    tm.set_workbench_visible(True, animate=True, persist=False, auto=False)
    qtbot.waitUntil(
        lambda: tm._wb_anim is None or tm._wb_anim.state() != QVariantAnimation.Running,
        timeout=1500,
    )
    qapp.processEvents()
    assert counter.count <= 2
    assert host.width() == _workbench_left(tm)

    counter.count = 0
    tm.set_workbench_visible(False, animate=True, persist=False, auto=False)
    qtbot.waitUntil(
        lambda: tm._wb_anim is None or tm._wb_anim.state() != QVariantAnimation.Running,
        timeout=1500,
    )
    qapp.processEvents()
    assert counter.count <= 2
    assert host.width() == tm.width()
    host.removeEventFilter(counter)


def test_settings_fullwindow_hides_during_workbench_fullscreen(tm_with_settings, qtbot, qapp):
    """工作台撑满时设置页让位隐藏，退出撑满后恢复让位显示。"""
    tm, mgr, card, other = tm_with_settings
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    tm.set_workbench_visible(True, animate=False, persist=False, auto=False)
    qapp.processEvents()
    host = tm._settings_fullwindow_host
    left = _workbench_left(tm)

    tm.set_workbench_fullscreen(True)
    qapp.processEvents()
    assert host.isHidden()

    tm.set_workbench_fullscreen(False)
    qtbot.waitUntil(
        lambda: not host.isHidden() and host.width() == _workbench_left(tm), timeout=1000
    )
    assert host.width() == _workbench_left(tm)


def test_provider_inline_survives_workbench_fullscreen_roundtrip(tm_with_settings, qtbot, qapp, monkeypatch):
    """供应商添加/表单态在工作台撑满→退出撑满后保持，真正关闭重开才重置。

    回归：撑满时只 hide 宿主 _settings_fullwindow_host，card 自身未 hide；
    退出撑满 host.show() 连带触发 card.showEvent，不应按「重开设置卡」清表单。
    """
    from PyQt5.QtCore import Qt

    tm, mgr, card, _other = tm_with_settings
    monkeypatch.setattr(card, "_ensure_hot_reload_connected", lambda: None)
    monkeypatch.setattr(card, "_schedule_idle_prefetch", lambda: None)
    monkeypatch.setattr(card.llmProviderCard, "_refresh_items", lambda: None)
    monkeypatch.setattr(card.providerWebSection, "call_js", lambda *a, **k: None)

    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    assert tm._settings_fullwindow_active is True

    card.show_provider_wall()  # 进入「添加供应商」供应商墙
    assert card.is_provider_inline_active() is True
    assert card._provider_view_request == "wall"

    tm.set_workbench_visible(True, animate=False, persist=False, auto=False)
    qapp.processEvents()
    assert card.is_provider_inline_active() is True, "仅打开右侧工作台不应关闭添加状态"

    tm.set_workbench_fullscreen(True)
    qapp.processEvents()
    assert tm._settings_fullwindow_host.isHidden()
    assert card.testAttribute(Qt.WA_WState_Hidden) is False

    tm.set_workbench_fullscreen(False)
    qtbot.waitUntil(lambda: not tm._settings_fullwindow_host.isHidden(), timeout=1000)
    qapp.processEvents()
    assert card.isHidden() is False
    assert card.is_provider_inline_active() is True, "退出工作台撑满后供应商添加状态应保持"
    assert card._provider_view_request == "wall"

    # 真正关闭设置卡后（在撑满态或未撑满态）再重开：原有清理语义保留，回到供应商列表
    mgr.hide_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    tm.set_workbench_fullscreen(True)
    qapp.processEvents()
    mgr.show_card("settings", GLOBAL_WINDOW_ID)  # 撑满未退出时重开设置（宿主仍让位隐藏）
    qapp.processEvents()
    assert card._provider_view_request == "list"
    tm.set_workbench_fullscreen(False)
    qtbot.waitUntil(lambda: card.isHidden() is False, timeout=1000)
    qapp.processEvents()
    assert mgr.is_card_visible("settings", GLOBAL_WINDOW_ID) is True
    assert card.is_provider_inline_active() is False, "真正关闭设置卡后重新打开应回到供应商列表"
