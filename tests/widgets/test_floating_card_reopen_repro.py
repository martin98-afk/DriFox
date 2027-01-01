# -*- coding: utf-8 -*-
"""回归：UI 插件浮动卡（full/left）关后重开

原始故障：侧栏点击开卡 → 点卡片 X 关闭 → 再点侧栏 → 无反应（2026-11 定位修复）。
本文件已转为正式回归：记账状态、真卡开关循环、dock 展开链与 gauge 动画回收。
"""

from importlib import import_module
from pathlib import Path

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt, pyqtSignal
from PyQt5.QtGui import QHoverEvent, QMouseEvent
from PyQt5.QtTest import QSignalSpy
from PyQt5.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.cards.card_dock_handle import CardDockHandle
from plugins.qt_frontend.widgets.cards.card_manager import GLOBAL_WINDOW_ID, CardManager
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


class _ClosedStub(QWidget):
    """带 closed 信号的最小桩卡（对齐 FloatingCardWidget 契约）"""

    closed = pyqtSignal()


def _load_real_cleaner_card():
    """以包形式加载真 SystemCleanerCard（包名对齐主程序加载器前缀）"""
    import importlib
    import sys
    import types

    pkg_name = "ui_plugin_system_cleaner"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(Path(__file__).resolve().parents[2] / "plugins" / "system-cleaner" / "ui")]
        sys.modules[pkg_name] = pkg
    cards = importlib.import_module(f"{pkg_name}.cards")
    return cards.SystemCleanerCard


@pytest.fixture(scope="module", autouse=True)
def shell(qapp):
    from plugins.qt_frontend.tray_manager import TrayManager

    # 使用同一个完整外壳，避免每个用例都拆建一棵仍有动画在跑的控件树。
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(TabManagerWindow, "_instance", None)
        patch.setattr(CardManager, "_instance", None)
        patch.setattr(UIPluginRegistry, "_instance", None)
        patch.setattr(TrayManager.get_instance(), "_tab_manager_window", None)
        tm = TabManagerWindow.create_instance()
        tm.complete_construction()
        tm.show()
        _pump()
        yield tm
        tm._windows = []
        tm.hide()
        UIPluginRegistry.get_instance().reset()
        CardManager.get_instance().unregister_window(GLOBAL_WINDOW_ID)
        tm.deleteLater()


@pytest.fixture(autouse=True)
def reset_state(shell):
    yield
    UIPluginRegistry.get_instance().unload_plugin("test-plugin")
    _pump()


def _make_env(container: str, card_id: str, card_type=_ClosedStub):
    tm = TabManagerWindow.get_instance()
    assert tm is not None
    # 宿主用 sip.isdeleted 检查当前视图，非 QObject 桩会跳过工作台页签记忆。
    chat = QWidget()
    chat._window_id = "winA"
    tm._windows = [chat]
    tm._tab_panel._active_index = 0
    reg = UIPluginRegistry.get_instance()
    reg._active_tab_scope = "winA"
    reg.register_floating_card("test-plugin", card_id, card_type, container, title="Repro")
    return tm, reg


def _pump(n: int = 3):
    for _ in range(n):
        QApplication.processEvents()


def _close_like_user_x(widget):
    """模拟用户点卡片 X：_on_close 契约 = 隐藏 + closed 信号"""
    widget.setVisible(False)
    widget.closed.emit()


@pytest.mark.parametrize("container", ["full", "left"])
def test_close_then_reopen_floating_card(qtbot, container):
    """开 → 关（等 120ms 去抖过期）→ 再开：复刻真机点击节奏"""
    card_id = f"reopen-{container}"
    tm, reg = _make_env(container, card_id)
    cm = CardManager.get_instance()

    # 第一次打开
    reg.toggle_floating_card(card_id)
    qtbot.wait(200)
    widget = reg.get_floating_card_widget(card_id)
    assert widget is not None
    assert cm.is_card_visible(card_id, GLOBAL_WINDOW_ID), f"[{container}] 第一次打开失败"
    assert widget.isVisible(), f"[{container}] 第一次打开 widget 不可见"

    # 模拟用户点 X：widget 隐藏 + closed 信号 → registry lambda → hide_card
    _close_like_user_x(widget)
    qtbot.wait(200)  # ★ 等 120ms 关闭去抖 timer fire（真机两次点击间隔 ~500ms）
    assert not cm.is_card_visible(card_id, GLOBAL_WINDOW_ID), f"[{container}] 关闭后记账未清"

    # 第二次打开（复现点）
    reg.toggle_floating_card(card_id)
    qtbot.wait(200)
    assert cm.is_card_visible(card_id, GLOBAL_WINDOW_ID), f"[{container}] 第二次记账不可见"
    assert widget.isVisible(), f"[{container}] 第二次打开 widget 不可见（用户视角：打不开）"


@pytest.mark.parametrize("container", ["full", "left"])
def test_real_cleaner_card_close_reopen(qtbot, container, monkeypatch):
    """真 SystemCleanerCard：开 → 点 X 关 → 再开"""
    SystemCleanerCard = _load_real_cleaner_card()
    monkeypatch.setattr(SystemCleanerCard, "_async_scan", lambda self: None)
    card_id = f"real-cleaner-{container}"
    tm, reg = _make_env(container, card_id, SystemCleanerCard)
    cm = CardManager.get_instance()

    reg.toggle_floating_card(card_id)
    _pump()
    widget = reg.get_floating_card_widget(card_id)
    assert widget is not None
    assert isinstance(widget, SystemCleanerCard)
    assert widget.isVisible(), f"[{container}] 真卡第一次打开不可见"

    widget._on_close()
    _pump()
    assert not cm.is_card_visible(card_id, GLOBAL_WINDOW_ID)

    reg.toggle_floating_card(card_id)
    _pump()
    assert widget.isVisible(), f"[{container}] 真卡第二次打开不可见（用户视角：打不开）"


@pytest.mark.parametrize("container", ["full", "left"])
def test_move_then_close_then_reopen(qtbot, container):
    """右键改位置（move）→ 开 → 关 → 再开：move 复用实例后的生命周期"""
    card_id = f"move-reopen-{container}"
    tm, reg = _make_env("top", card_id)
    cm = CardManager.get_instance()

    # 先开一次（top 初始方位），再 move 到目标方位（保留实例）
    reg.toggle_floating_card(card_id)
    _pump()
    before = reg.get_floating_card_widget(card_id)
    assert reg.move_floating_card(card_id, container) is True
    _pump()
    widget = reg.get_floating_card_widget(card_id)
    assert widget is before and widget is not None
    assert widget.isVisible(), f"[{container}] move 后卡片不可见"

    # 点 X 关闭
    _close_like_user_x(widget)
    _pump()
    assert not cm.is_card_visible(card_id, GLOBAL_WINDOW_ID)

    # 再开（复现点）
    reg.toggle_floating_card(card_id)
    _pump()
    widget2 = reg.get_floating_card_widget(card_id)
    assert widget2 is not None
    assert widget2.isVisible(), f"[{container}] move 后关闭再开不可见（用户视角：打不开）"


@pytest.mark.parametrize("container", ["full", "left"])
def test_plugin_reload_then_reopen(qtbot, container):
    """插件热重载（unload+register）→ 再开：旧实例销毁后记账是否残留"""
    card_id = f"reload-reopen-{container}"
    tm, reg = _make_env(container, card_id)
    cm = CardManager.get_instance()

    reg.toggle_floating_card(card_id)
    _pump()
    assert reg.get_floating_card_widget(card_id).isVisible()

    # 模拟热重载：unload 清实例缓存（对齐 unload_plugin 的清理面），再重新注册
    reg.unload_plugin("test-plugin")
    _pump()
    reg.register_floating_card("test-plugin", card_id, _ClosedStub, container, title="Repro")
    _pump()

    # 重载后第一次点侧栏（对应用户视角的「第二次打开」）
    reg.toggle_floating_card(card_id)
    _pump()
    widget = reg.get_floating_card_widget(card_id)
    assert widget is not None, f"[{container}] 重载后实例未创建"
    assert widget.isVisible(), f"[{container}] 重载后打开不可见（用户视角：打不开）"


@pytest.mark.parametrize("container", ["full", "left"])
def test_reopen_with_sibling_card_mutex(qtbot, container):
    """同容器有其他卡共存（互斥）：开 A → 开 B（A 被互斥藏）→ 关 B → 再开 A"""
    card_a = f"mutex-a-{container}"
    card_b = f"mutex-b-{container}"
    tm, reg = _make_env(container, card_a)
    cm = CardManager.get_instance()
    reg.register_floating_card("test-plugin", card_b, _ClosedStub, container, title="ReproB")

    reg.toggle_floating_card(card_a)
    _pump()
    wa = reg.get_floating_card_widget(card_a)
    assert wa.isVisible(), f"[{container}] A 首开不可见"

    # 开 B（同容器互斥应藏 A）
    reg.toggle_floating_card(card_b)
    _pump()
    wb = reg.get_floating_card_widget(card_b)
    assert wb.isVisible(), f"[{container}] B 开不可见"

    # 关 B
    _close_like_user_x(wb)
    _pump()

    # 再开 A（复现点）
    reg.toggle_floating_card(card_a)
    _pump()
    assert wa.isVisible(), f"[{container}] 互斥交互后 A 再开不可见（用户视角：打不开）"


def test_full_card_tab_switch_then_reopen(qtbot):
    """full 卡：开 → 切标签页 B 再切回 → 关 → 再开"""
    card_id = "tabswitch-full"
    tm, reg = _make_env("full", card_id)
    cm = CardManager.get_instance()

    reg.toggle_floating_card(card_id)
    _pump()
    widget = reg.get_floating_card_widget(card_id)
    assert widget.isVisible()

    # 切到 B 再切回（对齐 _on_tab_selected 顺序）
    tm._tab_panel._active_index = 1
    tm._sync_overlay_cards_to_active_window()
    reg.sync_floating_cards_to_tab("winB")
    _pump()
    tm._tab_panel._active_index = 0
    tm._sync_overlay_cards_to_active_window()
    reg.sync_floating_cards_to_tab("winA")
    _pump()
    assert widget.isVisible(), "切回后应恢复显示"

    # 关 → 再开（复现点）
    _close_like_user_x(widget)
    _pump()
    reg.toggle_floating_card(card_id)
    _pump()
    assert widget.isVisible(), "tab 切换后关闭再开不可见（用户视角：打不开）"


def test_dock_card_opens_while_overlay_page_active(qtbot):
    """左侧卡已移入侧栏，在整页卡前台打开它，正文和当前整页卡均应保持原位。"""
    card_full = "overlay-page-full"
    card_left = "overlay-page-left"
    tm, reg = _make_env("full", card_full)
    cm = CardManager.get_instance()
    reg.register_floating_card("test-plugin", card_left, _ClosedStub, "left", title="Left")

    # 1. 开 full 卡：覆盖层页应在前台（对话页被 hide）
    reg.toggle_floating_card(card_full)
    _pump()
    stack = tm._content_stack
    assert stack.currentIndex() == 1, "full 卡打开后覆盖层页应在前台"

    # 2. 侧栏独立展开，避免整页卡被短暂切回对话再切回来。
    switches = QSignalSpy(stack.currentChanged)
    reg.toggle_floating_card(card_left)
    qtbot.wait(300)  # 等容器展开动画/重试链
    assert len(switches) == 0 and stack.currentIndex() == 1, "打开左侧卡不应中断正在查看的整页卡"
    widget = reg.get_floating_card_widget(card_left)
    assert widget is not None
    assert widget.isVisible(), "left 卡应真实可见（父链完整）"
    cont = tm._left_card_container
    assert cont.width() > 0, f"left 容器应有展开宽度，实际 {cont.width()}"


def test_gauge_ratio_survives_deleted_anim(qtbot):
    """回归（2026-11-02 排查）：旧扫掠动画 deleteLater 回收后再次 set_ratio 不炸

    故障链：set_ratio 的旧动画 finished→deleteLater 后 C++ 对象已销毁但
    self._anim 引用残留 → 下次 show_card 调 set_ratio 时 stop() 抛
    RuntimeError → show_card 中断 → 卡片永远打不开。
    """
    from PyQt5 import sip

    SystemCleanerCard = _load_real_cleaner_card()
    card = SystemCleanerCard()
    qtbot.addWidget(card)

    card._gauge.set_ratio(0.65)
    old_anim = card._gauge._anim
    assert old_anim is not None

    sip.delete(old_anim)  # 模拟 finished→deleteLater 已回收 C++ 对象

    # 修复前：此处抛 RuntimeError（wrapped C/C++ object ... deleted）
    card._gauge.set_ratio(0.65)
    assert card._gauge._anim is not old_anim
    assert card._gauge._anim is not None


class _EditorCard(_ClosedStub):
    heightChanged = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.editor = QLineEdit(self)
        QVBoxLayout(self).addWidget(self.editor)
        self.opens = 0

    def show_card(self):
        self.opens += 1
        self.editor.clear()
        self.show()

    def hide_card(self):
        self.editor.clear()
        self.hide()


def test_move_live_editor_across_docks_and_workbench(qtbot):
    cid = "live-move"
    tm, reg = _make_env("left", cid, _EditorCard)
    reg.toggle_floating_card(cid)
    card = reg.get_floating_card_widget(cid)
    assert isinstance(card, _EditorCard)
    card.editor.setText("尚未保存的内容")
    card.editor.setSelection(2, 2)
    for side in ("bottom", "full", "right", "left", "right", "bottom", "left"):
        assert reg.move_floating_card(cid, side)
        qtbot.wait(180)
        assert reg.get_floating_card_widget(cid) is card
        assert card.isVisible(), side
        assert card.opens == 1
        assert card.editor.text() == "尚未保存的内容"
        assert card.editor.selectedText() == "保存"
        assert any(cid in items for items in tm._replace_open.values()) == (side == "full")
        assert tm.workbench_panel.has_card_tab(cid) == (side == "right")
        assert tm._card_manager.is_card_visible(cid, GLOBAL_WINDOW_ID) == (side != "right")
        assert card.receivers(card.closed) == 1
        assert card.receivers(card.heightChanged) == (0 if side == "right" else 1)
    _close_like_user_x(card)
    assert not tm._card_manager.is_card_visible(cid, GLOBAL_WINDOW_ID)
    reg.toggle_floating_card(cid)
    assert card.opens == 2
    assert reg.move_floating_card(cid, "right")
    _close_like_user_x(card)
    assert not tm.workbench_panel.has_card_tab(cid)
    tm.set_workbench_visible(False)


def _hover(card, y):
    pos = QPointF(card.width() // 2, y)
    QApplication.sendEvent(card, QHoverEvent(QEvent.Type.HoverMove, pos, QPointF()))


def test_grip_only_appears_near_top_and_above_late_web_content(qtbot):
    tm, reg = _make_env("full", "hover-grip")
    reg.toggle_floating_card("hover-grip")
    card = reg.get_floating_card_widget("hover-grip")
    assert isinstance(card, QWidget)
    qtbot.waitUntil(lambda: card.isVisible() and card.width() > 80)
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    center = grip.geometry().center()
    _hover(card, 90)
    assert card.childAt(center) is not grip
    _hover(card, 30)
    assert card.childAt(center) is grip
    late_view = QWidget(card)
    late_view.setGeometry(card.rect())
    late_view.show()
    late_view.raise_()
    _hover(card, 10)
    assert card.childAt(center) is grip
    _hover(card, 90)
    assert card.childAt(center) is late_view
    _hover(card, 16)
    QApplication.sendEvent(card, QEvent(QEvent.Type.Leave))
    assert card.childAt(center) is late_view


def test_grip_fade_reverses_without_holding_clicks(qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    _, reg = _make_env("left", "hover-motion")
    reg.toggle_floating_card("hover-motion")
    card = reg.get_floating_card_widget("hover-motion")
    assert isinstance(card, QWidget)
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.waitUntil(lambda: grip.isVisible() and card.width() > 80)
    _hover(card, 18)
    qtbot.waitUntil(lambda: 0 < grip._opacity < 1)
    _hover(card, 100)
    assert card.childAt(grip.geometry().center()) is not grip
    _hover(card, 16)
    qtbot.waitUntil(lambda: grip._opacity == 1)
    _hover(card, 80)
    qtbot.waitUntil(lambda: grip._opacity == 0)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    _hover(card, 20)
    assert grip._opacity == 1
    _hover(card, 80)
    assert grip._opacity == 0


def _drag_event(handle, kind, global_pos):
    local = handle.mapFromGlobal(global_pos)
    button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
    buttons = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.MouseButton.LeftButton
    event = QMouseEvent(kind, QPointF(local), QPointF(global_pos), button, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(handle, event)


def test_drag_thumbnail_follows_pointer_then_lands(qtbot, monkeypatch):
    from PyQt5 import sip

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, reg = _make_env("left", "thumbnail", _EditorCard)
    reg.toggle_floating_card("thumbnail")
    card = reg.get_floating_card_widget("thumbnail")
    assert isinstance(card, _EditorCard)
    card.editor.setText("预览内容")
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.waitUntil(lambda: grip.isVisible() and card.width() > 80)
    _hover(card, 14)
    start = grip.mapToGlobal(grip.rect().center())
    middle = tm.mapToGlobal(tm.rect().center())
    right = tm.mapToGlobal(QPoint(tm.width() - 70, 170))
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    assert grip._thumbnail is None
    _drag_event(grip, QEvent.Type.MouseMove, middle)
    thumb = grip._thumbnail
    assert thumb is not None and thumb.isVisible() and thumb._target == "full"
    assert thumb.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    before = thumb.pos()
    assert not thumb._snapshot.isNull()
    pixmap_key = thumb._snapshot.cacheKey()
    _drag_event(grip, QEvent.Type.MouseMove, right)
    assert thumb.pos() != before and thumb._target == "right"
    assert thumb._snapshot.cacheKey() == pixmap_key
    _drag_event(grip, QEvent.Type.MouseButtonRelease, right)
    assert thumb._landing and grip._thumbnail is None and tm.workbench_panel.isAncestorOf(card)
    qtbot.waitUntil(lambda: sip.isdeleted(thumb))
    assert card.editor.text() == "预览内容"

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    start = grip.mapToGlobal(grip.rect().center())
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, middle)
    instant = grip._thumbnail
    assert instant is not None and instant._progress == 1
    qtbot.keyClick(card.editor, Qt.Key.Key_Escape)
    assert instant.isHidden() and grip._thumbnail is None and grip._preview is None
    assert tm.workbench_panel.isAncestorOf(card)
    tm.set_workbench_visible(False)


def test_dock_drag_threshold_cancel_and_release(qtbot):
    cid = "drag-to-dock"
    tm, reg = _make_env("left", cid, _EditorCard)
    reg.toggle_floating_card(cid)
    card = reg.get_floating_card_widget(cid)
    assert isinstance(card, _EditorCard)
    card.editor.setText("草稿")
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.waitUntil(lambda: grip.isVisible() and card.width() > 80)
    _hover(card, 18)
    # 展开时卡片已按最终宽度排版，但外框仍在裁剪。等拖柄中心露出再校验实际命中层。
    qtbot.waitUntil(lambda: grip.visibleRegion().contains(grip.rect().center()))
    start = grip.mapToGlobal(grip.rect().center())
    assert tm.childAt(tm.mapFromGlobal(start)) is grip
    right = tm.mapToGlobal(QPoint(tm.width() - 50, tm.height() // 2))
    outside = tm.frameGeometry().topLeft() + QPoint(-30, 100)
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, start + QPoint(1, 0))
    assert grip._preview is None
    _drag_event(grip, QEvent.Type.MouseMove, outside)
    assert grip._preview is not None and grip._preview.target == "window"
    qtbot.keyClick(card.editor, Qt.Key.Key_Escape)
    assert grip._preview is None
    _drag_event(grip, QEvent.Type.MouseButtonRelease, outside)
    assert reg.card_placement(cid) == "left"
    assert not reg.get_open_windows()

    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, right)
    assert grip._preview is not None and grip._preview.target == "right"
    _drag_event(grip, QEvent.Type.MouseButtonRelease, outside)
    assert grip._preview is None
    key = reg._dock_key(card)
    win = reg.get_open_windows()[key]
    qtbot.waitUntil(lambda: win.isVisible() and card.isVisible())
    assert win.isWindow() and win is not tm and card.window() is win
    assert reg.card_placement(cid) == "window"
    assert not tm._left_card_container.isAncestorOf(card)
    assert reg.get_floating_card_widget(cid) is card
    assert card.editor.text() == "草稿" and card.opens == 1
    reg.reveal_floating_card(cid)
    assert reg.get_open_windows()[key] is win

    start = grip.mapToGlobal(grip.rect().center())
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, right)
    _drag_event(grip, QEvent.Type.MouseButtonRelease, right)
    assert grip._preview is None
    assert key not in reg.get_open_windows()
    assert reg.get_floating_cards()[cid].container == "right"
    qtbot.waitUntil(lambda: tm.workbench_panel.has_card_tab(cid) and grip.isVisible())
    qtbot.keyClick(grip, Qt.Key.Key_Down)
    qtbot.waitUntil(lambda: card.isVisible() and card.width() > 80)
    assert reg.get_floating_cards()[cid].container == "bottom"
    assert card.editor.text() == "草稿"
    assert card.findChildren(CardDockHandle) == [grip]
    tm.set_workbench_visible(False)


def _trash_point(tm):
    """页面正中心顶部垃圾桶落点的全局坐标。"""
    return tm.mapToGlobal(QPoint(tm.width() // 2, 30))


def _assert_deleted(qtbot, widget):
    from PyQt5 import sip
    from PyQt5.QtCore import QCoreApplication

    for _ in range(10):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _pump()
        if sip.isdeleted(widget):
            return
        qtbot.wait(20)
    assert sip.isdeleted(widget)


def _drag_grip_to(grip, tm, point):
    start = grip.mapToGlobal(grip.rect().center())
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, point)
    target = grip._preview.target if grip._preview is not None else ""
    _drag_event(grip, QEvent.Type.MouseButtonRelease, point)
    return target


def test_trash_zone_sits_at_top_center_and_destroys_floating_card(qtbot):
    cid = "trash-floating"
    tm, reg = _make_env("left", cid, _EditorCard)
    reg.toggle_floating_card(cid)
    card = reg.get_floating_card_widget(cid)
    assert isinstance(card, _EditorCard)
    card.editor.setText("草稿")
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.waitUntil(lambda: grip.isVisible() and card.width() > 80)
    _hover(card, 14)
    trash = _trash_point(tm)
    start = grip.mapToGlobal(grip.rect().center())
    middle = tm.mapToGlobal(tm.rect().center())
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, middle)
    assert grip._preview.target == "full"
    # 顶部垃圾桶嵌在聊天区落点里：悬停进去必须立即切到 destroy
    _drag_event(grip, QEvent.Type.MouseMove, trash)
    assert grip._preview.target == "destroy"
    assert grip._thumbnail is not None and grip._thumbnail._target == "destroy"
    _drag_event(grip, QEvent.Type.MouseButtonRelease, trash)
    _assert_deleted(qtbot, card)
    assert reg.get_floating_card_widget(cid) is None
    assert reg.get_floating_cards()[cid].container == "left"
    # 下次打开重新创建实例（不是复用已销毁控件）
    reg.toggle_floating_card(cid)
    qtbot.waitUntil(lambda: reg.get_floating_card_widget(cid) is not None)
    fresh = reg.get_floating_card_widget(cid)
    assert fresh is not card
    assert fresh.editor.text() == "" and fresh.isVisible()
    tm.set_workbench_visible(False)


def test_grip_delete_key_destroys_instance(qtbot):
    cid = "key-destroy"
    tm, reg = _make_env("left", cid, _EditorCard)
    reg.toggle_floating_card(cid)
    card = reg.get_floating_card_widget(cid)
    assert isinstance(card, _EditorCard)
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.waitUntil(lambda: grip.isVisible() and card.width() > 80)
    qtbot.keyClick(grip, Qt.Key.Key_Delete)
    _assert_deleted(qtbot, card)
    assert reg.get_floating_card_widget(cid) is None
    tm.set_workbench_visible(False)


@pytest.mark.parametrize("dynamic", [False, True], ids=["page", "browser-tab"])
def test_trash_destroys_dragged_out_workbench_page(qtbot, dynamic):
    tm, reg = _make_env("left", "unused")
    panel = tm.workbench_panel
    key = reg._plugin_tab_key("test-plugin", "preview")
    if dynamic:
        card = _EditorCard()
        assert reg.open_workbench_plugin_tab("test-plugin", "preview", "预览", card, on_close=lambda: True)
    else:
        reg.register_workbench_tab("test-plugin", "files", "文件树", _EditorCard)
        assert tm.open_workbench_tab("files")
        card = panel.get_plugin_page("files")
    assert isinstance(card, _EditorCard)
    qtbot.waitUntil(lambda: card.isVisible() and card.width() > 80)
    qtbot.wait(300)  # 等工作台展开与页签滑动结束
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    _hover(card, 16)
    left = tm.mapToGlobal(QPoint(50, tm.height() // 2))
    assert _drag_grip_to(grip, tm, left) == "left"
    qtbot.waitUntil(lambda: tm._left_card_container.isAncestorOf(card) and card.isVisible())
    _hover(card, 16)
    assert _drag_grip_to(grip, tm, _trash_point(tm)) == "destroy"
    _assert_deleted(qtbot, card)
    if dynamic:
        assert key not in reg._plugin_tabs
    else:
        assert reg.get_workbench_page("files") is None
    # 重新打开时重建新实例
    if dynamic:
        fresh = _EditorCard()
        assert reg.open_workbench_plugin_tab("test-plugin", "preview", "预览", fresh)
    else:
        assert tm.open_workbench_tab("files")
        fresh = panel.get_plugin_page("files")
    assert isinstance(fresh, _EditorCard) and fresh is not card
    tm.set_workbench_visible(False)


def test_trash_respects_plugin_tab_close_veto(qtbot):
    tm, reg = _make_env("left", "unused")
    panel = tm.workbench_panel
    key = reg._plugin_tab_key("test-plugin", "preview")
    card = _EditorCard()
    assert reg.open_workbench_plugin_tab("test-plugin", "preview", "预览", card, on_close=lambda: False)
    qtbot.waitUntil(lambda: card.isVisible() and card.width() > 80)
    qtbot.wait(300)
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    _hover(card, 16)
    assert _drag_grip_to(grip, tm, _trash_point(tm)) == "destroy"
    _pump()
    assert key in reg._plugin_tabs and panel.has_card_tab(key)
    assert card.isVisible()
    tm.set_workbench_visible(False)


def test_trash_destroys_plugin_window(qtbot):
    tm, reg = _make_env("left", "unused")
    reg.register_window("test-plugin", "viewer", _EditorCard, title="独立窗口")
    win = reg.open_window("viewer")
    assert win is not None
    card = win._content
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    assert _drag_grip_to(grip, tm, _trash_point(tm)) == "destroy"
    qtbot.waitUntil(lambda: "viewer" not in reg.get_open_windows())
    _assert_deleted(qtbot, card)
    assert reg.open_window("viewer") is not None
    reg.close_window("viewer")
    tm.set_workbench_visible(False)


def test_trash_destroys_workspace_page(qtbot, monkeypatch):
    class Page(_EditorCard):
        def __init__(self, parent, context):
            super().__init__(parent)

    tm, reg = _make_env("left", "unused")
    chat = tm._windows[0]
    tm._content_area.addWidget(chat)
    monkeypatch.setattr(tm, "_build_ui_context", lambda: {})
    reg.register_workspace_page("test-plugin", "team", "团队", Page)
    pages = tm._workspace_page_host
    pages.show_page("team")
    card = tm._content_area.currentWidget()
    assert isinstance(card, Page)
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    assert _drag_grip_to(grip, tm, _trash_point(tm)) == "destroy"
    _assert_deleted(qtbot, card)
    assert pages.get_loaded_page_ids() == []
    pages.show_page("team")
    assert tm._content_area.currentWidget() is not card
    pages.teardown_plugin("test-plugin")
    tm._content_area.removeWidget(chat)
    tm.set_workbench_visible(False)


@pytest.mark.parametrize("dynamic", [False, True], ids=["page", "browser-tab"])
def test_drag_workbench_page_round_trip(qtbot, dynamic):
    tm, reg = _make_env("left", "unused")
    panel = tm.workbench_panel
    key = reg._plugin_tab_key("test-plugin", "preview")
    closes = []

    def veto():
        closes.append(True)
        return False

    if dynamic:
        card = _EditorCard()
        assert reg.open_workbench_plugin_tab("test-plugin", "preview", "预览", card, on_close=veto)
    else:
        reg.register_workbench_tab("test-plugin", "files", "文件树", _EditorCard)
        assert tm.open_workbench_tab("files")
        card = panel.get_plugin_page("files")
    assert isinstance(card, _EditorCard)
    qtbot.waitUntil(lambda: card.isVisible() and card.width() > 80)
    qtbot.wait(300)  # 等工作台展开与页签滑动结束
    card.editor.setText("未保存")
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    _hover(card, 16)
    start = grip.mapToGlobal(grip.rect().center())
    assert tm.childAt(tm.mapFromGlobal(start)) is grip
    left = tm.mapToGlobal(QPoint(50, tm.height() // 2))
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, left)
    _drag_event(grip, QEvent.Type.MouseButtonRelease, left)
    qtbot.waitUntil(lambda: tm._left_card_container.isAncestorOf(card) and card.isVisible())
    if dynamic:
        assert not panel.has_card_tab(key)
        reg.sync_workbench_cards_to_tab("winA")
        assert not panel.has_card_tab(key)
        assert reg.update_workbench_plugin_tab("test-plugin", "preview", title="已改名")
    else:
        assert reg.get_workbench_page("files") is card
        assert panel.get_plugin_page("files") is None
    for direction in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_Right):
        qtbot.keyClick(grip, direction)
        qtbot.wait(180)
        assert card.isVisible()
        assert card.editor.text() == "未保存"
        assert card.findChildren(CardDockHandle) == [grip]
        assert not closes
    assert panel.isAncestorOf(card)
    if dynamic:
        assert panel.has_card_tab(key)
        assert reg._plugin_tabs[key]["title"] == "已改名"
        assert not reg._on_plugin_tab_close_requested(key)
        assert closes == [True]
        assert reg.close_workbench_plugin_tab("test-plugin", "preview")
    else:
        assert panel.get_plugin_page("files") is card
    tm.set_workbench_visible(False)


def test_docked_preview_can_veto_close_and_return_when_displaced(qtbot):
    tm, reg = _make_env("left", "other")
    card = _EditorCard()
    key = reg._plugin_tab_key("test-plugin", "file")
    assert reg.open_workbench_plugin_tab("test-plugin", "file", "预览", card, on_close=lambda: False)
    card.editor.setText("草稿")
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.keyClick(grip, Qt.Key.Key_Up)
    qtbot.waitUntil(lambda: card.isVisible() and key in tm.titleBar._tabs)
    tm.close_replace_card(key)
    assert key in tm.titleBar._tabs and card.isVisible()
    qtbot.keyClick(grip, Qt.Key.Key_Left)
    reg.toggle_floating_card("other")
    qtbot.waitUntil(lambda: tm.workbench_panel.has_card_tab(key))
    assert key not in reg.get_floating_cards() and card.editor.text() == "草稿"
    assert reg.open_workbench_plugin_tab("test-plugin", "file", "预览", on_close=lambda: True)
    qtbot.keyClick(grip, Qt.Key.Key_Up)
    tm.close_replace_card(key)
    assert key not in tm.titleBar._tabs and key not in reg.get_floating_cards()
    assert key not in reg._plugin_tabs
    tm.set_workbench_visible(False)


def _drop_entry(tm, reg, kind, key, side):
    assert reg.begin_entry_drag(tm, kind, key, tm.mapToGlobal(QPoint(10, 28)))
    drag = getattr(tm, "_plugin_entry_drag")
    areas = drag._preview._areas
    if side not in areas:
        _drag_event(tm, QEvent.Type.MouseButtonRelease, tm.mapToGlobal(QPoint(-10, -10)))
        pytest.fail(f"{key} 缺少 {side} 落点，只有 {list(areas)}")
    point = tm.mapToGlobal(areas[side].center())
    _drag_event(tm, QEvent.Type.MouseMove, point)
    _drag_event(tm, QEvent.Type.MouseButtonRelease, point)
    _pump()


def test_sidebar_custom_click_keeps_card_binding_and_does_not_toggle_right_closed(qtbot):
    tm, reg = _make_env("full", "editor", _EditorCard)
    clicks = []
    reg.register_sidebar_item("test-plugin", "shortcut", "编辑器", card_id="editor", on_click=clicks.append)
    _drop_entry(tm, reg, "sidebar", "shortcut", "left")
    card = reg.get_floating_card_widget("editor")
    assert isinstance(card, _EditorCard)
    qtbot.waitUntil(card.isVisible)
    card.editor.setText("未保存")
    _drop_entry(tm, reg, "sidebar", "shortcut", "right")
    qtbot.waitUntil(lambda: tm.workbench_panel.isAncestorOf(card) and card.isVisible())
    _drop_entry(tm, reg, "sidebar", "shortcut", "right")
    assert card.isVisible() and card.opens == 1 and card.editor.text() == "未保存"
    assert clicks == []
    callback = next(item.on_click for item in reg.get_sidebar_items() if item.item_id == "shortcut")
    assert callback is not None
    callback({})
    assert clicks == [{}]
    tm.set_workbench_visible(False)


def test_launcher_entry_creates_one_owned_tab_at_drop_and_preserves_other_pages(qtbot):
    owner = "test-plugin"
    tm, reg = _make_env("left", "unused")
    pages = []

    def launch(_):
        page = _EditorCard()
        pages.append(page)
        assert reg.open_workbench_plugin_tab(owner, f"page-{len(pages)}", "新标签页", page)

    reg.register_ui_command("open-test-page", "新建标签页", launch, owner=owner)
    reg.register_floating_card(
        owner,
        "new-page",
        QWidget,
        container="right",
        title="启动器",
        metadata={"primary_entry": {"kind": "sidebar"}, "launcher_command": "open-test-page"},
    )
    launch("")
    tm.set_workbench_visible(False, animate=False)
    _drop_entry(tm, reg, "sidebar", "new-page", "left")
    assert len(pages) == 2 and not tm.is_workbench_visible()
    page = pages[1]
    qtbot.waitUntil(lambda: tm._left_card_container.isAncestorOf(page) and page.isVisible())
    assert tm.workbench_panel.isAncestorOf(pages[0])
    assert reg.get_floating_card_widget("new-page") is None
    assert reg.get_floating_cards()["new-page"].container == "right"
    page.editor.setText("页面状态")
    grip = page.findChild(CardDockHandle)
    assert grip is not None
    grip.moveRequested.emit("right")
    qtbot.waitUntil(lambda: tm.workbench_panel.isAncestorOf(page) and page.isVisible())
    assert page.editor.text() == "页面状态" and page.opens == 1
    reg.toggle_floating_card("new-page")
    assert len(pages) == 3 and tm.workbench_panel.isAncestorOf(pages[-1])
    tm.set_workbench_visible(False)


def test_unopened_window_entry_docks_without_showing_shell(qtbot, monkeypatch):
    """列表里的独立窗口入口从未打开时，直接拖入主窗，不能把对话 QWidget 当字典。"""
    from plugins.qt_frontend.widgets.plugin_window import PluginWindow

    tm, reg = _make_env("left", "unused")
    chat = tm._windows[0]
    monkeypatch.setattr(tm, "get_current_window", lambda: chat)
    shown = []
    original = PluginWindow.showEvent

    def record(win, event):
        shown.append(win)
        original(win, event)

    monkeypatch.setattr(PluginWindow, "showEvent", record)
    reg.register_window("test-plugin", "viewer", _EditorCard, title="独立窗口")

    def drop(side):
        _drop_entry(tm, reg, "window", "viewer", side)

    drop("right")
    win = reg.get_open_windows().get("viewer")
    assert win is not None and not shown
    card = win._content
    qtbot.waitUntil(lambda: tm.workbench_panel.isAncestorOf(card) and card.isVisible())
    card.editor.setText("保留进度")
    drop("left")
    qtbot.waitUntil(lambda: tm._left_card_container.isAncestorOf(card) and card.isVisible())
    assert win.isHidden() and not shown
    assert reg.window_placement("viewer") == "left"
    assert reg.move_window_to("viewer", "right")
    qtbot.waitUntil(lambda: tm.workbench_panel.isAncestorOf(card) and card.isVisible())
    assert reg.window_placement("viewer") == "right"
    drop("window")
    assert not reg.window_placement("viewer")
    qtbot.waitUntil(lambda: win.isVisible() and card.window() is win)
    assert card.editor.text() == "保留进度" and card.opens == 1
    assert reg.close_window("viewer")
    assert reg.open_window("viewer", main_widget=chat) is not None
    assert reg.close_window("viewer")
    tm.set_workbench_visible(False)


def test_detached_workbench_tab_keeps_close_confirmation_and_scope(qtbot):
    tm, reg = _make_env("left", "unused")
    card = _EditorCard()
    decisions = [False, True]
    assert reg.open_workbench_plugin_tab("test-plugin", "draft", "草稿", card, on_close=lambda: decisions.pop(0))
    key = reg._plugin_tab_key("test-plugin", "draft")
    qtbot.waitUntil(lambda: card.isVisible() and card.width() > 80)
    card.editor.setText("未保存")
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.keyClick(grip, Qt.Key.Key_Return)
    win = reg.get_open_windows()[key]
    assert not tm.workbench_panel.has_card_tab(key)
    assert card.window() is win and card.editor.text() == "未保存"
    reg.sync_floating_cards_to_tab("winB")
    reg.sync_floating_cards_to_tab("winA")
    assert card.window() is win and not tm.workbench_panel.has_card_tab(key)
    assert not win.close() and win.isVisible()
    assert win.close()
    assert key not in reg.get_open_windows()
    assert key not in reg._plugin_tabs
    _assert_deleted(qtbot, card)
    _assert_deleted(qtbot, win)
    tm.set_workbench_visible(False)


def test_plugin_window_can_dock_and_return_to_original_shell(qtbot):
    tm, reg = _make_env("left", "unused")
    reg.register_window("test-plugin", "viewer", _EditorCard, title="独立窗口")
    win = reg.open_window("viewer")
    assert win is not None
    card = win._content
    card.editor.setText("窗口内容")
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    start = grip.mapToGlobal(grip.rect().center())
    dest = tm.mapToGlobal(QPoint(40, tm.height() // 2))
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, dest)
    assert grip._preview is not None and grip._preview.parentWidget() is tm
    _drag_event(grip, QEvent.Type.MouseButtonRelease, dest)
    qtbot.waitUntil(lambda: tm._left_card_container.isAncestorOf(card) and card.isVisible())
    assert win.isHidden()
    qtbot.keyClick(grip, Qt.Key.Key_Right)
    qtbot.waitUntil(lambda: tm.workbench_panel.isAncestorOf(card) and card.isVisible())
    start = grip.mapToGlobal(grip.rect().center())
    _drag_event(grip, QEvent.Type.MouseButtonPress, start)
    _drag_event(grip, QEvent.Type.MouseMove, _trash_point(tm))
    assert grip._preview is not None and grip._preview.target == "destroy"
    dest = tm.mapToGlobal(grip._preview._areas["window"].center())
    _drag_event(grip, QEvent.Type.MouseMove, dest)
    assert grip._preview.target == "window"
    _drag_event(grip, QEvent.Type.MouseButtonRelease, dest)
    qtbot.waitUntil(lambda: win.isVisible() and card.isVisible())
    assert card.window() is win and card.editor.text() == "窗口内容"
    assert reg.close_window("viewer")
    tm.set_workbench_visible(False)


@pytest.mark.parametrize("exit_way", ["tab", "window", "trash", "move"])
def test_docked_window_leaves_no_stale_sidebar_selection(qtbot, exit_way):
    from plugins.qt_frontend.widgets.tab_manager_window import CHAT_TAB_ID

    tm, reg = _make_env("left", "unused")
    tm.set_workbench_visible(False)
    reg.register_window("test-plugin", "viewer", _EditorCard, title="独立窗口")
    bar = tm.titleBar
    _drop_entry(tm, reg, "window", "viewer", "full")
    card = reg.get_open_windows()["viewer"]._content
    qtbot.waitUntil(lambda: card.isVisible() and bar._active_id != CHAT_TAB_ID)
    key = bar._active_id
    assert key and key in bar._tabs
    qtbot.waitUntil(lambda: not bar._indicator_ctl.running)
    if exit_way == "tab":
        bar.tab_close_clicked.emit(key)
    elif exit_way == "window":
        assert reg.close_window("viewer")
    elif exit_way == "trash":
        qtbot.keyClick(card.findChild(CardDockHandle), Qt.Key.Key_Delete)
    else:
        _drop_entry(tm, reg, "window", "viewer", "right")
    qtbot.waitUntil(lambda: key not in bar._tabs)
    _pump()
    assert bar._active_id == CHAT_TAB_ID
    assert tm._replace_active.get(tm._current_scope_key()) == CHAT_TAB_ID
    qtbot.waitUntil(lambda: not bar._indicator_ctl.running)
    assert bar._indicator_ctl.indicator.geometry() == bar._tabs[CHAT_TAB_ID].geometry()
    assert not bar._tabs[CHAT_TAB_ID].isHidden()
    reg.close_window("viewer")
    tm.set_workbench_visible(False)


def test_workspace_page_can_return_to_content_area(qtbot, monkeypatch):
    class Page(_EditorCard):
        def __init__(self, parent, context):
            super().__init__(parent)

    tm, reg = _make_env("left", "unused")
    chat = tm._windows[0]
    tm._content_area.addWidget(chat)
    monkeypatch.setattr(tm, "_build_ui_context", lambda: {})
    reg.register_workspace_page("test-plugin", "team", "团队", Page)
    pages = tm._workspace_page_host
    pages.show_page("team")
    card = tm._content_area.currentWidget()
    assert isinstance(card, Page)
    card.editor.setText("工作区")
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.keyClick(grip, Qt.Key.Key_Right)
    qtbot.waitUntil(lambda: tm.workbench_panel.isAncestorOf(card) and card.isVisible())
    assert tm._content_area.currentWidget() is chat
    qtbot.keyClick(grip, Qt.Key.Key_Up)
    assert tm._content_area.currentWidget() is card
    assert card.editor.text() == "工作区"
    pages.teardown_plugin("test-plugin")
    tm._content_area.removeWidget(chat)
    tm.set_workbench_visible(False)


def test_drag_left_card_to_full_keeps_selection_aligned_during_sidebar_restore(qtbot, monkeypatch):
    from PyQt5.QtWidgets import QHBoxLayout

    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.tab_manager_window import CHAT_TAB_ID

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, reg = _make_env("left", "restore-tabs", _EditorCard)
    titlebar = tm.titleBar
    tray = titlebar._tab_container
    layout = titlebar._tab_layout
    selection = titlebar._indicator_ctl
    # 整组测试复用外壳。上一张卡片可能还在退场，先建立展开的初始状态。
    slot = tm._global_left_wrapper
    qtbot.waitUntil(slot.isHidden)
    tm.set_workbench_visible(False, animate=False)
    tm.resize(1080, 700)
    tm._tab_panel.set_collapsed(False)
    tm._on_sidebar_toggled(False, animate=False, auto=True)
    qtbot.waitUntil(lambda: layout.direction() == QHBoxLayout.LeftToRight)
    reg.toggle_floating_card("restore-tabs")
    card = reg.get_floating_card_widget("restore-tabs")
    assert isinstance(card, _EditorCard)
    grip = card.findChild(CardDockHandle)
    assert grip is not None
    qtbot.waitUntil(lambda: layout.direction() == QHBoxLayout.TopToBottom)
    sidebar_animation = tm._left_card_anim
    sidebar_animation.setCurrentTime(sidebar_animation.duration())
    qtbot.waitUntil(lambda: grip.isVisible() and card.width() > 80)
    rail_width = tray.width()

    _hover(card, 18)
    source = grip.mapToGlobal(grip.rect().center())
    destination = tm.mapToGlobal(tm.rect().center())
    _drag_event(grip, QEvent.Type.MouseButtonPress, source)
    _drag_event(grip, QEvent.Type.MouseMove, destination)
    assert grip._preview is not None and grip._preview.target == "full"
    _drag_event(grip, QEvent.Type.MouseButtonRelease, destination)
    assert tm._content_stack.currentIndex() == 1
    assert titlebar._active_id == "restore-tabs"
    # 同步提交停靠变化并暂停首帧，避免繁忙时第一次事件循环就跨过纵排区间。
    tm._global_left_container._flush_expand()
    slot._sync()
    assert slot._pending_host_hide
    sidebar_animation.pause()
    selection._anim.setCurrentTime(selection._anim.duration() // 3)

    # 在宽度恢复途中采样，不等选中动画结束掩盖错位。
    for t in range(0, sidebar_animation.duration(), 2):
        sidebar_animation.setCurrentTime(t)
        if tray.width() > rail_width and layout.direction() == QHBoxLayout.TopToBottom:
            break
    else:
        pytest.fail("未到达侧栏变宽但仍为纵排的动画帧")
    QApplication.processEvents()
    assert selection.indicator.geometry() == titlebar._tabs["restore-tabs"].geometry()

    sidebar_animation.setCurrentTime(sidebar_animation.duration())
    qtbot.waitUntil(lambda: layout.direction() == QHBoxLayout.LeftToRight)
    assert selection.indicator.geometry() == titlebar._tabs["restore-tabs"].geometry()
    titlebar._tabs[CHAT_TAB_ID].clicked.emit(CHAT_TAB_ID)
    qtbot.waitUntil(lambda: tm._content_stack.currentIndex() == 0)
    qtbot.waitUntil(lambda: not selection.running)
    assert layout.direction() == QHBoxLayout.LeftToRight
    assert selection.indicator.geometry() == titlebar._tabs[CHAT_TAB_ID].geometry()


def test_sidebar_label_hold_moves_closed_plugin_in_main_window(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards import card_dock_handle as dock

    monkeypatch.setattr(dock, "PLUGIN_HOLD_MS", 35)
    cid = "hold-from-sidebar"
    tm, reg = _make_env("left", cid)
    reg.register_sidebar_item("test-plugin", cid, "侧栏长按", group="system", card_id=cid)
    tm._tab_panel.refresh_ui_plugins()
    row = next(row for row in tm._tab_panel._system_plugin_buttons if row._card_id == cid)
    qtbot.waitUntil(row.isVisible)
    label = row._title_label if row._title_label.isVisible() else row._icon_label
    qtbot.mousePress(label, Qt.LeftButton)
    target = tm.mapToGlobal(QPoint(tm.width() // 2, tm.height() - 70))
    _drag_event(label, QEvent.Type.MouseMove, target)
    qtbot.waitUntil(lambda: getattr(tm, "_plugin_entry_drag", None) is not None, timeout=1000)
    assert reg.get_floating_card_widget(cid) is None
    _drag_event(label, QEvent.Type.MouseButtonRelease, target)
    qtbot.waitUntil(lambda: reg.get_floating_cards()[cid].container == "bottom")
    assert reg.get_floating_card_widget(cid) is not None


@pytest.mark.parametrize("kind", ["workbench", "card"])
def test_start_page_hold_docks_unopened_plugin_without_replacing_start_tab(qtbot, kind):
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    cid = f"start-hold-{kind}"
    tm, reg = _make_env("right", cid if kind == "card" else "unused", _EditorCard)
    if kind == "workbench":
        reg.register_workbench_tab("test-plugin", cid, "开始页长按", _EditorCard)
    tm.set_workbench_visible(True, animate=False)
    panel = tm.workbench_panel
    start_id = panel.open_start_tab()
    panel.set_current_tab_by_id(start_id)
    page = panel._start_tabs[start_id]
    page.set_entries(panel._start_page_entries())
    qtbot.waitUntil(lambda: page._ready and not page._push_pending, timeout=10000)
    positions = []
    page._view.page().runJavaScript(
        f"(() => {{const r = document.querySelector('[data-key=\"{kind}:{cid}\"]').getBoundingClientRect();"
        "return [r.left + r.width / 2, r.top + r.height / 2]})()",
        positions.append,
    )
    qtbot.waitUntil(lambda: bool(positions), timeout=3000)
    assert positions[0] is not None
    surface = page._view.focusProxy()
    qtbot.mousePress(surface, Qt.LeftButton, pos=QPoint(*(round(v) for v in positions[0])))
    try:
        qtbot.waitUntil(lambda: getattr(tm, "_plugin_entry_drag", None) is not None, timeout=2200)
        assert reg.get_floating_card_widget(cid) is None and panel.get_plugin_page(cid) is None
        target = tm.mapToGlobal(QPoint(50, tm.height() // 2))
        _drag_event(surface, QEvent.MouseMove, target)
        _drag_event(surface, QEvent.MouseButtonRelease, target)
        qtbot.waitUntil(lambda: any(
            isinstance(widget, _EditorCard) and widget.isVisible()
            for widget in tm._left_card_container.findChildren(_EditorCard)
        ))
        assert panel.current_tab_id() == start_id and panel._start_tabs[start_id] is page
    finally:
        qtbot.mouseRelease(surface, Qt.LeftButton)
        tm.set_workbench_visible(False, animate=False)


def test_servo_move_preserves_document_query_and_scroll(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    web = import_module("plugins.plugin-hub.ui.page")
    entries = [{"kind": "card", "key": str(i), "title": f"插件 {i}"} for i in range(48)]
    monkeypatch.setattr(web, "caps_for", lambda *_a, **_kw: lambda: {"grouped": lambda: {"custom": entries}})
    tm, reg = _make_env("left", "servo-move", web.PluginHubPage)
    reg.toggle_floating_card("servo-move")
    page = reg.get_floating_card_widget("servo-move")
    assert page is not None
    view = page.view

    def js(script):
        results = []
        view.page().runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=2000)
        return results[0]

    qtbot.waitUntil(lambda: page._ready, timeout=10000)
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.hub-open').length") == len(entries))
    js("window.draft = 'unsaved'; search.input.value = '插件'; search.input.dispatchEvent(new Event('input'))")
    qtbot.waitUntil(lambda: js("body.scrollHeight - body.clientHeight") > 180)
    js("body.scrollTop = 168")
    qtbot.waitUntil(lambda: js("body.scrollTop") == 168)
    grip = page.findChild(CardDockHandle)
    assert grip is not None
    for side, dest in (
        ("right", QPoint(tm.width() - 50, tm.height() // 2)),
        ("bottom", QPoint(tm.width() // 2, tm.height() - 50)),
        ("full", tm.rect().center()),
        ("left", QPoint(50, tm.height() // 2)),
    ):
        _hover(page, 18)
        start = grip.mapToGlobal(grip.rect().center())
        target = tm.mapToGlobal(dest)
        assert tm.childAt(tm.mapFromGlobal(start)) is grip
        _drag_event(grip, QEvent.Type.MouseButtonPress, start)
        _drag_event(grip, QEvent.Type.MouseMove, target)
        assert grip._preview is not None and grip._preview.target == side
        _drag_event(grip, QEvent.Type.MouseButtonRelease, target)
        qtbot.wait(320)
        assert reg.get_floating_cards()["servo-move"].container == side
        assert page.isVisible() and page.view is view and not page._suspend_timer.isActive()
        assert js("[window.draft, search.input.value, body.scrollTop]") == ["unsaved", "插件", 168]
    tm.set_workbench_visible(False)


def test_move_stack_keeps_neighbour_and_reuses_card(qtbot):
    tm, reg = _make_env("left", "ordinary")
    for cid in ("one", "two"):
        reg.register_floating_card("test-plugin", cid, _EditorCard, "left", title=cid, metadata={"stack": True})
        reg.toggle_floating_card(cid)
    stack = tm._global_left_stack
    card = reg.get_floating_card_widget("two")
    assert isinstance(card, _EditorCard)
    card.editor.setText("第二页")
    assert stack.count() == 2 and stack.active_card_id() == "two"
    for _ in range(2):
        reg.move_floating_card("two", "bottom")
        assert stack.count() == 1 and stack.active_card_id() == "one"
        reg.move_floating_card("two", "left")
        assert stack.count() == 2 and stack.active_card_id() == "two"
    qtbot.waitUntil(card.isVisible)
    assert card.editor.text() == "第二页"
    assert card.opens == 1


def test_move_from_manual_fullscreen_workbench_reveals_destination(qtbot):
    tm, reg = _make_env("right", "from-fullscreen", _EditorCard)
    tm.set_workbench_visible(True, animate=False, auto=False)
    reg.toggle_floating_card("from-fullscreen")
    card = reg.get_floating_card_widget("from-fullscreen")
    assert isinstance(card, _EditorCard)
    card.editor.setText("草稿")
    tm.set_workbench_fullscreen(True)
    try:
        assert tm.is_workbench_fullscreen()
        tm._tab_panel._on_ui_plugin_position_requested("from-fullscreen", "full")
        assert not tm.is_workbench_fullscreen() and tm.is_workbench_visible()
        qtbot.waitUntil(lambda: card.isVisible() and card.width() > 80)
        assert card.editor.text() == "草稿"
        tm._tab_panel._on_ui_plugin_position_requested("from-fullscreen", "right")
        assert tm.workbench_panel.current_tab_id() == "from-fullscreen"
        assert tm.is_workbench_visible() and card.editor.text() == "草稿"
    finally:
        tm.set_workbench_visible(False, animate=False)
