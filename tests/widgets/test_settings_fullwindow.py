# -*- coding: utf-8 -*-
"""整窗系统设置卡片：全局卡片宿主接管、侧栏宽度、标题顶距与左下角返回按钮。"""

import pytest

pytest.importorskip("PyQt5")

from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Colors
from plugins.qt_frontend.widgets.cards.card_manager import CardManager, ContainerType, GLOBAL_WINDOW_ID
from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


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
    assert not card._nav_brand.isHidden() and not card._nav_brand_title.isHidden()
    assert not card._nav_brand_logo.pixmap().isNull()
    # 品牌行占位不挤动导航内容（原 46px 顶留白 = 上距 4 + 行高 37 + 间距 5）
    assert card._nav_title.mapTo(card._nav_frame, QPoint(0, 0)).y() == 46
    assert Colors.TEXT_ACCENT in card._nav_frame.styleSheet()

    closed = []
    card.closed.connect(lambda: closed.append(1))
    card._nav_back_btn.click()
    assert closed == [1]
    assert card.isHidden()

    card.set_fullwindow_mode(False)
    assert card._nav_frame.width() <= LLMSettingsCard._NAV_WIDTH_MAX
    assert not card.title_label.isHidden()
    assert card._nav_brand.isHidden()


@pytest.fixture()
def tm_with_settings(qtbot, qapp, monkeypatch):
    from plugins.qt_frontend.utils import window_drag_state
    from plugins.qt_frontend.widgets.cards import global_card_controller

    # 控制器绑定当前主窗，不能把已销毁的设置宿主留给后续完整窗口用例。
    monkeypatch.setattr(global_card_controller, "_controller", None)
    # 临时主窗销毁时可能仍有未到期的 moveEvent 防抖，不能污染后一条用例。
    monkeypatch.setattr(window_drag_state, "any_window_dragging", False)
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


def test_settings_fullwindow_brand_matches_main_window_position(tm_with_settings, qapp):
    """设置页左上角品牌（icon + DriFox 名字）与主窗口同坐标，不随整窗切换移动。"""
    tm, mgr, card, _other = tm_with_settings
    bar = tm.titleBar
    main_logo = bar._brand_logo.mapTo(tm, QPoint(0, 0))
    main_title = bar._brand_title.mapTo(tm, QPoint(0, 0))

    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    assert tm._settings_fullwindow_active is True
    assert card._nav_brand.isVisible() and card._nav_brand_title.isVisible()
    assert card._nav_brand_logo.mapTo(tm, QPoint(0, 0)) == main_logo
    assert card._nav_brand_title.mapTo(tm, QPoint(0, 0)) == main_title
    assert card._nav_brand_logo.size() == bar._brand_logo.size()
    assert card._nav_brand_title.font().family() == bar._brand_title.font().family()


def test_settings_nav_brand_clears_mac_traffic_lights(monkeypatch):
    """macOS 上图标放在 66px 交通灯留白之后，与主窗口标题栏品牌同起点。"""
    import sys

    from plugins.qt_frontend.widgets.custom_title_bar import CustomTitleBar

    monkeypatch.setattr(sys, "platform", "darwin")
    holder = LLMSettingsCard.__new__(LLMSettingsCard)
    parent = QWidget()
    row = LLMSettingsCard._build_nav_brand(holder, parent)
    margins = row.layout().contentsMargins()
    assert margins.left() == CustomTitleBar.MAC_TRAFFIC_LIGHT_PAD + 10 == 76
    assert margins.top() == 5
    assert row.layout().spacing() == 7
    assert holder._nav_brand_logo.size().width() == 20
    parent.deleteLater()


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


def test_settings_reopen_keeps_host_and_shows_once(tm_with_settings, qapp):
    from PyQt5.QtCore import QEvent, QObject

    tm, mgr, card, _ = tm_with_settings
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    events = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            events.append(event.type())
            return False

    watch = Watch(card)
    card.installEventFilter(watch)
    for _ in range(3):
        mgr.hide_card("settings", GLOBAL_WINDOW_ID)
        qapp.processEvents()
        assert card.isHidden() and tm._settings_fullwindow_host.isHidden()
        mgr.show_card("settings", GLOBAL_WINDOW_ID)
        qapp.processEvents()
        assert card.isVisible() and tm._settings_fullwindow_active
    assert events.count(QEvent.ParentChange) == 0
    assert events.count(QEvent.Show) == events.count(QEvent.Hide) == 3


def test_inactive_provider_refresh_is_coalesced(qtbot, qapp, monkeypatch):
    revisions = []

    def schema(card, *, include_wall):
        revisions.append(len(revisions) + 1)
        return {"sections": [{"rows": [{"key": "providers", "revision": revisions[-1]}]}]}

    monkeypatch.setattr(LLMSettingsCard, "_provider_schema", schema)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.show()
    qapp.processEvents()
    assert not revisions
    for _ in range(3):
        card.llmProviderCard._refresh_items()
    card._set_active_page("provider")
    assert revisions == [1]
    card._set_active_page("personal")
    for _ in range(3):
        card.llmProviderCard._refresh_items()
    assert revisions == [1]
    card._set_active_page("provider")
    assert revisions == [1, 2]
    assert card.providerWebSection._schema["sections"][0]["rows"][0]["revision"] == 2


def test_provider_wall_ready_before_first_display(qtbot, monkeypatch):
    visits = []

    def wall(self):
        visits.append("wall")
        return [{"key": "custom", "items": []}]

    monkeypatch.setattr(LLMSettingsCard, "_provider_wall_groups", wall)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.show()
    card._set_active_page("provider")
    assert not visits
    page = card.providerWebSection

    def show(view):
        if view == "wall":
            assert page._schema["sections"][0]["rows"][0]["wall_groups"][0]["key"] == "custom"
            visits.append("visible")

    monkeypatch.setattr(card, "_call_provider_view", show)
    card.show_provider_wall()
    card.show_provider_list()
    card.show_provider_wall()
    assert visits == ["wall", "visible", "visible"]


@pytest.mark.parametrize("leave", ["stay", "list", "hide"])
def test_open_wall_while_registry_is_loading(leave, qtbot, monkeypatch):
    from threading import Event, get_ident

    from plugins.model_backend.registries.provider_registry import ProviderRegistry

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.show()
    card._set_active_page("provider")
    bridge = card.llmProviderCard
    entered, finish = Event(), Event()
    main_thread = get_ident()
    worker_threads = []
    calls = []

    class ColdRegistry:
        def is_ready(self):
            return finish.is_set()

        def ensure_loaded(self):
            worker_threads.append(get_ident())
            entered.set()
            finish.wait(3)

        def all(self):
            return []

    registry = ColdRegistry()
    monkeypatch.setattr(ProviderRegistry, "get_instance", lambda: registry)

    def wall():
        calls.append(get_ident())
        return [{"key": "custom", "items": []}]

    monkeypatch.setattr(card, "_provider_wall_groups", wall)
    try:
        bridge._warm_icons()
        qtbot.waitUntil(entered.is_set)
        assert worker_threads != [main_thread]
        card.show_provider_wall()
        assert card.is_provider_inline_active() and not calls
        if leave == "list":
            card.show_provider_list()
        elif leave == "hide":
            card.hide()
    finally:
        finish.set()
    qtbot.waitUntil(lambda: not bridge._warming_registry)
    assert len(worker_threads) == 1
    if leave != "stay":
        assert not calls
        if leave == "hide":
            card.show()
        assert not card.is_provider_inline_active()
        card.show_provider_wall()
    assert calls == [main_thread]


def test_settings_cold_open_mounts_once_and_can_be_rebuilt(tm_with_settings, qapp, qtbot):
    from plugins.qt_frontend.utils import window_drag_state
    from plugins.qt_frontend.widgets.cards.global_card_controller import GlobalCardController

    tm, manager, old, _ = tm_with_settings
    container = tm._global_top_container
    manager.unregister_card("settings", GLOBAL_WINDOW_ID)
    container.remove_card("settings")
    old.deleteLater()
    controller = GlobalCardController(tm, container)
    host = tm._settings_fullwindow_host
    qtbot.waitUntil(lambda: not window_drag_state.any_window_dragging)
    for _ in range(2):
        controller.ensure_settings_popup()
        card = controller._settings_popup
        assert card.parentWidget() is host
        assert host.layout().count() == 1
        assert container._cards["settings"] is card
        assert card.isHidden()
        manager.show_card("settings", GLOBAL_WINDOW_ID)
        qapp.processEvents()
        assert card.isVisible() and tm._settings_fullwindow_active
        manager.hide_card("settings", GLOBAL_WINDOW_ID)
        qapp.processEvents()
        controller.invalidate_settings_popup()
        assert host.layout().count() == 0
        assert "settings" not in container._cards


def test_settings_request_during_drag_opens_last_requested_page(tm_with_settings, qtbot, monkeypatch):
    from plugins.qt_frontend.utils import window_drag_state
    from plugins.qt_frontend.widgets.cards.global_card_controller import GlobalCardController

    tm, manager, old, _ = tm_with_settings
    container = tm._global_top_container
    manager.unregister_card("settings", GLOBAL_WINDOW_ID)
    container.remove_card("settings")
    old.deleteLater()
    controller = GlobalCardController(tm, container)
    tm._window_dragging_timer.stop()
    monkeypatch.setattr(window_drag_state, "any_window_dragging", True)
    controller.open_settings("personal")
    controller.open_settings("appearance")
    qtbot.wait(65)
    assert controller._settings_popup is None
    window_drag_state.any_window_dragging = False
    qtbot.waitUntil(lambda: controller._settings_popup is not None and controller._settings_popup.isVisible())
    assert controller._settings_popup._current_tab == "appearance"
    assert not controller._settings_request_timer.isActive()
    assert tm._settings_fullwindow_host.layout().count() == 1


def test_settings_reveal_from_bottom_left_and_reverse(tm_with_settings, qtbot, qapp, monkeypatch):
    from PyQt5.QtCore import QPoint

    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, manager, card, _ = tm_with_settings
    host = tm._settings_fullwindow_host
    manager.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    anim = host._reveal
    assert card.graphicsEffect() is None
    assert anim.state() == anim.Running
    anim.setCurrentTime(anim.duration() // 3)
    visible = card.mask().boundingRect()
    assert visible.bottomLeft() == card.rect().bottomLeft()
    assert 0 < visible.width() < card.width() and 0 < visible.height() < card.height()
    assert tm._content_area.isVisible() and not tm._content_stack.slide_in_progress()
    assert tm.childAt(QPoint(host.width() - 10, 70)) is host  # 未展开区不能点穿
    qtbot.waitUntil(lambda: anim.state() == anim.Stopped)
    assert card.mask().isEmpty() and not tm._content_area.isVisible()

    card._nav_back_btn.click()
    assert anim.state() == anim.Running and tm._content_area.isVisible()
    anim.setCurrentTime(anim.duration() // 2)
    visible = card.mask().boundingRect()
    assert visible.bottomLeft() == card.rect().bottomLeft()
    assert 0 < visible.width() < card.width() and 0 < visible.height() < card.height()
    qtbot.waitUntil(lambda: host.isHidden())
    assert card.mask().isEmpty()
    assert not tm._content_stack.slide_in_progress() and tm._content_stack.currentIndex() == 0


def test_settings_reverse_during_open_and_interrupt_with_other_card(tm_with_settings, qapp, monkeypatch):
    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, manager, card, other = tm_with_settings
    manager.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    anim = tm._settings_fullwindow_host._reveal
    anim.setCurrentTime(anim.duration() // 3)
    before = card.mask()
    card._nav_back_btn.click()
    assert card.mask() == before and anim.endValue() == 0
    manager.show_card("provider_edit", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    assert anim.state() == anim.Stopped and card.mask().isEmpty()
    assert other.isVisible() and not tm._content_area.isVisible()
    assert tm._content_stack.currentIndex() == 1


def test_settings_no_motion_and_lazy_provider(tm_with_settings, qapp, monkeypatch):
    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    tm, manager, card, _ = tm_with_settings
    manager.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    assert card.providerWebSection._view is None
    assert card.mask().isEmpty() and not tm._content_area.isVisible()
    card._set_active_page("provider")
    assert card.providerWebSection._view is not None
    card._nav_back_btn.click()
    qapp.processEvents()
    assert tm._settings_fullwindow_host.isHidden() and tm._content_area.isVisible()


def test_settings_workbench_edge_tracks_actual_frame_and_leaves_handle(tm_with_settings, qtbot, qapp, monkeypatch):
    from PyQt5.QtCore import QPoint

    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, manager, card, _ = tm_with_settings
    tm.resize(1240, 800)
    manager.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    host = tm._settings_fullwindow_host
    for opening in (True, False, True):
        tm.set_workbench_visible(opening, animate=True, persist=False, auto=False)
        anim = tm._wb_anim
        for part in (1, 2, 3):
            anim.setCurrentTime(anim.duration() * part // 4)
            qapp.processEvents()
            left = _workbench_left(tm)
            edge = host.mask().boundingRect().width() if not host.mask().isEmpty() else host.width()
            assert 0 <= left - edge <= tm._splitter.handleWidth()
        qtbot.waitUntil(lambda: anim.state() == anim.Stopped)
        assert host.width() == (_workbench_left(tm) if opening else tm.width())
    handle = tm._splitter_right_handle
    assert tm.childAt(handle.mapTo(tm, QPoint(handle.width() // 2, 120))) is handle


def test_settings_mask_tracks_a_second_layout_in_the_same_workbench_frame(tm_with_settings, qapp, monkeypatch):
    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, manager, _, _ = tm_with_settings
    tm.resize(1240, 800)
    manager.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    tm.set_workbench_visible(True, animate=True, persist=False, auto=False)
    anim = tm._wb_anim
    anim.setCurrentTime(anim.duration() // 2)
    assert anim.state() == anim.Running
    host = tm._settings_fullwindow_host
    before = _workbench_left(tm)
    left, chat, workbench = tm._splitter.sizes()
    # 标题栏或相邻面板在同一帧再次重排，分隔条的真实位置不再等于动画刚写入的值。
    tm._splitter.setSizes([left, chat + 18, workbench - 18])
    current = _workbench_left(tm)
    assert current > before + tm._splitter.handleWidth()
    assert host.mask().boundingRect().right() + 1 == current - tm._splitter.handleWidth()
    anim.setCurrentTime(anim.duration())


def test_toggle_settings_while_returning_keeps_current_progress(tm_with_settings, qtbot, qapp, monkeypatch):
    from plugins.qt_frontend.utils.motion import Animations
    from plugins.qt_frontend.widgets.cards.global_card_controller import GlobalCardController

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, manager, card, _ = tm_with_settings
    controller = GlobalCardController(tm, tm._global_top_container)
    controller._settings_popup = card
    manager.show_card("settings", GLOBAL_WINDOW_ID)
    qapp.processEvents()
    host = tm._settings_fullwindow_host
    anim = host._reveal
    qtbot.waitUntil(lambda: anim.state() == anim.Stopped)
    controller.toggle_settings()
    assert host.closing
    anim.setCurrentTime(anim.duration() // 3)
    before = card.mask()
    controller.toggle_settings()
    assert not host.closing and card.mask() == before
    qtbot.waitUntil(lambda: anim.state() == anim.Stopped)
    assert tm._settings_fullwindow_active and card.isVisible()
    assert card.mask().isEmpty() and not tm._content_area.isVisible()


def test_plugin_page_retries_without_blank_or_duplicate_widgets(qtbot, monkeypatch):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QLabel, QPushButton

    from plugins.qt_frontend.ui_plugin_registry import SettingsTabInfo, UIPluginRegistry

    class TestPage(QWidget):
        broken = True

        def __init__(self, parent):
            if self.broken:
                raise FileNotFoundError("/private/path/missing.json")
            super().__init__(parent)

    key = "tab:trial:workshop"
    tabs = [SettingsTabInfo("trial", "workshop", "测试工坊", TestPage)]
    monkeypatch.setattr(UIPluginRegistry.get_instance(), "get_settings_tabs", lambda: tabs)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(980, 650)
    card.show()
    card._sync_plugin_tabs()
    card._set_active_page(key)
    layout = card._page_layouts[key]
    qtbot.waitUntil(lambda: layout.count() > 0, timeout=1500)

    def retry():
        assert key not in card._page_ready and key not in card._plugin_tab_pages
        assert layout.count() == 1
        panel = layout.itemAt(0).widget()
        assert all("/private/" not in label.text() for label in panel.findChildren(QLabel))
        button = panel.findChild(QPushButton)
        qtbot.waitUntil(button.isVisible)
        assert button.text() == "重新加载"
        qtbot.mouseClick(button, Qt.LeftButton)

    retry()
    TestPage.broken = False
    retry()
    assert key in card._page_ready
    assert isinstance(card._plugin_tab_pages[key], TestPage)
    assert layout.itemAt(0).widget() is card._plugin_tab_pages[key]
    assert layout.count() == 2  # 页面和底部伸缩空间
    tabs.clear()
    card._sync_plugin_tabs()
    assert key not in card._page_layouts and key not in card._plugin_tab_pages
