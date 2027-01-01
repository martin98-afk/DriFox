# -*- coding: utf-8 -*-
"""右侧工作台 hover 悬浮预览的接线与状态机测试（路线 C：Qt.Tool 顶层 owned 窗口）

宿主在 offscreen 下真实构造 TabManagerWindow，验证重构后的语义：

- 装配段创建 _wb_overlay / _wb_preview_ctrl：浮层是 Qt.Tool 顶层 owned 窗口
  （parent 仍是主窗口、flags 含 Tool+FramelessWindowHint、无 WA_NativeWindow），
  标题栏 hover 信号接到控制器；
- 全局坐标跟随：place() 用 mapToGlobal 换算屏幕坐标；主窗口移动后
  _sync_wb_overlay_geometry 重定位浮层；
- 收起态 hover 进入预览：按钮 hover 先挂 show 延时（防划过误触），到期才
  _workbench_frame 被 reparent 到浮层、控制器进入 previewing；但**预览≠打开**
  ——is_workbench_visible() 保持 False、不写
  per-tab 显隐记忆（预览是浮层盖在已稳定的对话区上，不动 splitter 布局）；
- 浮层滑入/滑出是异步动画（QVariantAnimation），故 leave/click 后要等动画
  完成（_SLIDE_MS）再看 reparent 回挂结果；
- hover 超时离开 → 浮层滑出 → frame 以 0 宽 hide 回挂 splitter index2、
  回到收起、记忆保持 False；
- 预览态点击 → frame 立即回挂后走 set_workbench_visible(True) 转
  常驻展开、is_workbench_visible True、记忆 True；
- eventFilter 把浮层自身 HoverEnter/Leave 转给控制器，驱动缓收计时取消。

浮层为独立顶层窗口，isVisible 在 offscreen 下不作为核心断言，交由人工实测。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint, Qt

from plugins.qt_frontend.widgets.sidebar_hover_preview import HoverPreviewOverlay
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

# slide_out 动画 150ms，测试等待留余量
_SLIDE_MS = 280


@pytest.fixture(autouse=True)
def _reset_tab_manager_singleton():
    from plugins.qt_frontend.tray_manager import TrayManager

    TabManagerWindow._instance = None
    TrayManager.get_instance()._tab_manager_window = None
    yield
    TabManagerWindow._instance = None
    TrayManager.get_instance()._tab_manager_window = None


@pytest.fixture
def tm_window(qtbot):
    w = TabManagerWindow.create_instance()
    w.complete_construction()
    qtbot.addWidget(w)
    w.set_workbench_visible(False, animate=False)
    return w


def _fake_cur(tm_window):
    cur = SimpleNamespace(_workbench_visible_memory=False)
    tm_window.get_current_window = lambda: cur
    return cur


class TestAssembly:
    def test_overlay_and_controller_attached(self, tm_window):
        assert isinstance(tm_window._wb_overlay, HoverPreviewOverlay)
        # owned 顶层窗口：parent 仍是主窗口，但自己是独立 HWND 的 Tool 窗口
        assert tm_window._wb_overlay.parentWidget() is tm_window
        assert tm_window._wb_overlay.isWindow()
        flags = tm_window._wb_overlay.windowFlags()
        assert bool(flags & Qt.Tool)
        assert bool(flags & Qt.FramelessWindowHint)
        # 防回退标记：路线 A 的 WA_NativeWindow（破坏 frameless resize）不得启用
        assert not tm_window._wb_overlay.testAttribute(Qt.WA_NativeWindow)
        assert tm_window._wb_overlay.testAttribute(Qt.WA_Hover)
        assert tm_window._wb_preview_ctrl is not None
        assert hasattr(tm_window.titleBar, "_workbench_btn")

    def test_flags_initialized(self, tm_window):
        assert tm_window._wb_in_preview is False
        assert tm_window._wb_preview_ctrl.is_previewing() is False


class TestGeometryFollowsWindow:
    def test_place_uses_global_coords(self, tm_window):
        tm_window.resize(1000, 800)
        overlay = tm_window._wb_overlay
        overlay.place(400)
        # 右缘内缩 EDGE_INSET、顶接标题栏：局部 (ww-inset-w, titlebar_h) 换全局
        expected = tm_window.mapToGlobal(QPoint(1000 - overlay.EDGE_INSET - 400, overlay._titlebar_h + overlay.EDGE_INSET))
        assert (overlay.x(), overlay.y()) == (expected.x(), expected.y())
        assert overlay.width() == 400
        assert overlay.height() == overlay.MAX_HEIGHT

    def test_sync_refollows_window_move(self, tm_window):
        overlay = tm_window._wb_overlay
        tm_window.resize(1000, 800)
        overlay.place(400)
        overlay.show()
        tm_window.move(120, 90)  # moveEvent 内部已触发 _sync_wb_overlay_geometry
        tm_window._sync_wb_overlay_geometry()
        expected = tm_window.mapToGlobal(QPoint(1000 - overlay.EDGE_INSET - 400, overlay._titlebar_h + overlay.EDGE_INSET))
        assert (overlay.x(), overlay.y()) == (expected.x(), expected.y())


class TestHoverEntersPreview:
    def test_frame_to_overlay_preview_not_open(self, tm_window):
        frame = tm_window._workbench_frame
        assert frame.parent() is tm_window._splitter

        tm_window.titleBar.workbench_hover_changed.emit(True)
        # 新契约：hover 进入先走 show 延时，到期才真正进入预览
        assert tm_window._wb_in_preview is False
        assert tm_window._wb_preview_ctrl._show_timer.isActive() is True
        tm_window._wb_preview_ctrl._show_timer.timeout.emit()

        # frame 同步挂入 overlay（set_content），随后 slide_in 异步展开
        assert frame.parent() is tm_window._wb_overlay
        assert tm_window._wb_in_preview is True
        assert tm_window._wb_preview_ctrl.is_previewing() is True
        # 预览≠打开：is_workbench_visible 保持 False（_wb_visible_target=False）
        assert tm_window.is_workbench_visible() is False


class TestPreviewDoesNotPolluteMemory:
    def test_memory_untouched_during_preview(self, tm_window):
        cur = _fake_cur(tm_window)
        tm_window.titleBar.workbench_hover_changed.emit(True)
        tm_window._wb_preview_ctrl._show_timer.timeout.emit()  # 进入预览
        # 预览不调 set_workbench_visible，记忆保持 False
        assert cur._workbench_visible_memory is False
        assert tm_window.is_workbench_visible() is False
        # 清理进行中的 slide_in 动画
        tm_window._wb_overlay._slide.stop()


class TestEventFilterOverlayHover:
    def test_overlay_leave_starts_timer_enter_cancels(self, tm_window):
        from PyQt5.QtCore import QEvent
        from PyQt5.QtGui import QHoverEvent

        tm_window.titleBar.workbench_hover_changed.emit(True)
        tm_window._wb_preview_ctrl._show_timer.timeout.emit()  # 进入预览
        assert tm_window._wb_in_preview is True

        p = QPoint(0, 0)
        tm_window.eventFilter(tm_window._wb_overlay, QHoverEvent(QEvent.HoverLeave, p, p, Qt.NoModifier))
        assert tm_window._wb_preview_ctrl._hide_timer.isActive() is True
        tm_window.eventFilter(tm_window._wb_overlay, QHoverEvent(QEvent.HoverEnter, p, p, Qt.NoModifier))
        assert tm_window._wb_preview_ctrl._hide_timer.isActive() is False

        tm_window._wb_overlay._slide.stop()


class TestHoverTimeoutLeaveCollapses:
    def test_timeout_leave_reparents_back_and_collapses(self, tm_window, qtbot):
        cur = _fake_cur(tm_window)
        frame = tm_window._workbench_frame
        tm_window.titleBar.workbench_hover_changed.emit(True)
        tm_window._wb_preview_ctrl._show_timer.timeout.emit()  # 进入预览
        assert frame.parent() is tm_window._wb_overlay
        tm_window._wb_overlay._slide.stop()  # 结束 slide_in，进入稳定预览

        # hover 离开 → 控制器缓收计时 → 触发 leave
        tm_window.titleBar.workbench_hover_changed.emit(False)
        tm_window._wb_preview_ctrl._hide_timer.timeout.emit()
        # slide_out 异步，等 _done 回挂
        qtbot.wait(_SLIDE_MS)

        assert tm_window._wb_in_preview is False
        assert tm_window._wb_preview_ctrl.is_previewing() is False
        assert frame.parent() is tm_window._splitter
        assert tm_window._splitter.widget(2) is frame
        assert tm_window.is_workbench_visible() is False
        assert cur._workbench_visible_memory is False


class TestClickPromotesToEmbeddedOpen:
    def test_click_while_previewing_promotes(self, tm_window, qtbot):
        cur = _fake_cur(tm_window)
        frame = tm_window._workbench_frame
        tm_window.titleBar.workbench_hover_changed.emit(True)
        tm_window._wb_preview_ctrl._show_timer.timeout.emit()  # 进入预览
        assert tm_window._wb_in_preview is True
        tm_window._wb_overlay._slide.stop()  # 结束 slide_in

        # 预览态点标题栏按钮 → 转常驻嵌入展开
        button = tm_window.titleBar._workbench_btn
        assert "点击固定" in button.toolTip()
        button.click()
        assert "收起" in button.toolTip()
        qtbot.wait(_SLIDE_MS)  # 等嵌入展开动画完成

        assert tm_window._wb_in_preview is False
        assert tm_window.is_workbench_visible() is True  # spec：转常驻打开
        assert frame.parent() is tm_window._splitter
        assert tm_window._splitter.widget(2) is frame
        assert cur._workbench_visible_memory is True  # promote 分支正常落账
        tm_window._wb_anim.stop() if tm_window._wb_anim else None  # 清理展开动画


class TestPluginPageContextDuringPreview:
    """★ 回归：预览态下插件页仍必须拿到完整 UI context

    hover 预览会把工作台 frame setParent 到 HoverPreviewOverlay（Qt.Tool 顶层
    owned 窗口），此时 ``panel.window()`` 返回的是**浮层**而非 TabManagerWindow。
    若宿主页按裸 window() 取 context，浮层没有 _build_ui_context → context 只剩
    diff_requested_callback（backend 缺失）→ 工作树页空列表且添加/删除/切换
    全部静默失效。宿主必须按"能构建 UI context 的顶层窗口"解析。
    """

    @staticmethod
    def _page_cls(store):
        from PyQt5.QtWidgets import QWidget

        class _CtxPage(QWidget):
            def __init__(self, parent=None, context=None):
                super().__init__(parent)
                self._context = dict(context or {})
                store.append(self)

        return _CtxPage

    @staticmethod
    def _worktree_info(store):
        from types import SimpleNamespace

        return SimpleNamespace(
            page_id="worktree",
            label="工作树",
            widget_class=TestPluginPageContextDuringPreview._page_cls(store),
            priority=0,
            metadata={},
        )

    def test_context_survives_overlay_reparent(self, tm_window):
        store = []
        tm_window._build_ui_context = lambda: {"backend": object(), "project_name": "X"}
        panel = tm_window.workbench_panel
        info = self._worktree_info(store)

        # 1) frame 正常嵌在 splitter → 完整 context（基准）
        panel.sync_plugin_pages([info], force=True)
        assert panel.open_plugin_page("worktree")
        assert "backend" in store[-1]._context

        # 2) frame 被摘到 hover 浮层（预览态）→ 依然必须拿到完整 context
        frame = tm_window._workbench_frame
        frame.setParent(tm_window._wb_overlay)
        tm_window._wb_overlay.set_content(frame)
        assert panel.window() is tm_window._wb_overlay  # 复现前提：window() 已是浮层
        panel.sync_plugin_pages([info], force=True)
        assert "backend" in store[-1]._context, "预览期间构建的插件页不得丢失 backend"

    def test_incomplete_context_page_is_rebuilt(self, tm_window):
        """残缺 context 的插件页即便签名未变也必须自愈重建

        （通用规则：面板不识别页面语义，任何插件页 context 缺 backend 都重建）
        """
        store = []
        tm_window._build_ui_context = lambda: {"backend": object()}
        panel = tm_window.workbench_panel
        info = self._worktree_info(store)

        panel.sync_plugin_pages([info], force=True)
        assert panel.open_plugin_page("worktree")
        first = panel._plugin_widgets["worktree"]
        assert "backend" in first._context

        # 人为降级为"残缺 context"（等价修复前在浮层里构建出来的坏页面）
        first._context = {}
        panel.sync_plugin_pages([info])  # 签名未变，但残缺 context 必须自愈重建
        second = panel._plugin_widgets["worktree"]
        assert second is not first
        assert "backend" in second._context


class TestNonPreviewToggleUnchanged:
    def test_toggle_outside_preview_flips(self, tm_window):
        cur = _fake_cur(tm_window)
        assert tm_window._wb_in_preview is False
        tm_window.toggle_workbench()
        assert tm_window.is_workbench_visible() is True
        assert cur._workbench_visible_memory is True
        tm_window._wb_anim.stop() if tm_window._wb_anim else None
        tm_window.toggle_workbench()
        assert tm_window.is_workbench_visible() is False
        assert cur._workbench_visible_memory is False
        tm_window._wb_anim.stop() if tm_window._wb_anim else None


@pytest.fixture
def add_chat(tm_window, monkeypatch):
    from PyQt5.QtCore import pyqtSignal
    from PyQt5.QtWidgets import QWidget

    from plugins.foundation.utils.config import Settings

    class Chat(QWidget):
        ai_state_changed = pyqtSignal(str)

    monkeypatch.setattr(Settings.get_instance().ui_workbench_visible, "value", False)
    tm_window.resize(1500, 800)
    tm_window.show()

    def add(name):
        chat = Chat()
        chat._window_id = name
        tm_window.add_window(chat)
        return chat

    return add


def _session_view(tm_window, sid):
    """单窗口会话模型：唯一视图 + 可切换的当前会话 id。"""
    from PyQt5.QtCore import pyqtSignal
    from PyQt5.QtWidgets import QWidget

    class Chat(QWidget):
        ai_state_changed = pyqtSignal(str)

    chat = Chat()
    chat._window_id = f"win-{sid}"
    current = SimpleNamespace(session_id=sid)
    chat.session_manager = SimpleNamespace(get_current_session=lambda: current)
    tm_window.add_window(chat)
    return chat, current


def _switch_session(tm_window, chat, current, sid):
    current.session_id = sid
    tm_window._apply_active_window_switch(chat, -1)


def test_conversation_defaults_and_independent_choices(tm_window, add_chat, qtbot):
    """会话间独立（对齐 codefox）：新会话默认收起，各会话记住自己的显隐。"""
    from plugins.foundation.utils.config import Settings

    chat, current = _session_view(tm_window, "A")
    _switch_session(tm_window, chat, current, "A")
    assert tm_window.is_workbench_visible() is False
    tm_window.toggle_workbench()
    assert Settings.get_instance().ui_workbench_visible.value is True
    assert tm_window._wb_visible_by_scope["A"] is True
    qtbot.wait(_SLIDE_MS)
    _switch_session(tm_window, chat, current, "B")
    assert tm_window.is_workbench_visible() is False
    assert tm_window._wb_visible_by_scope["B"] is False
    _switch_session(tm_window, chat, current, "A")
    assert tm_window.is_workbench_visible() is True
    _switch_session(tm_window, chat, current, "B")
    tm_window.set_workbench_visible(True, animate=False)
    _switch_session(tm_window, chat, current, "A")
    assert tm_window.is_workbench_visible() is True
    _switch_session(tm_window, chat, current, "B")
    assert tm_window.is_workbench_visible() is True
    tm_window._drop_session_workspace_state("B")
    _switch_session(tm_window, chat, current, "A")
    _switch_session(tm_window, chat, current, "B")
    assert tm_window.is_workbench_visible() is False


def test_resize_restores_only_current_conversation(tm_window, add_chat, qtbot):
    chat, current = _session_view(tm_window, "A")
    _switch_session(tm_window, chat, current, "A")
    tm_window.set_workbench_visible(True, animate=False)
    tm_window.resize(680, 800)
    qtbot.waitUntil(lambda: not tm_window.is_workbench_visible())
    assert tm_window._wb_visible_by_scope["A"] is True
    _switch_session(tm_window, chat, current, "B")
    assert not tm_window.is_workbench_visible()
    _switch_session(tm_window, chat, current, "A")
    assert not tm_window.is_workbench_visible()
    tm_window.resize(1500, 800)
    qtbot.waitUntil(tm_window.is_workbench_visible)
    _switch_session(tm_window, chat, current, "B")
    assert not tm_window.is_workbench_visible()
    _switch_session(tm_window, chat, current, "A")
    assert tm_window.is_workbench_visible()


def test_switch_during_preview_leave_keeps_target_docked(tm_window, add_chat, qtbot):
    add_chat("A")
    add_chat("B")
    select = tm_window._tab_panel.set_active_index
    tm_window.set_workbench_visible(True, animate=False)
    select(0)
    ctrl = tm_window._wb_preview_ctrl
    ctrl.on_button_hover(True)
    ctrl._show_timer.timeout.emit()
    qtbot.waitUntil(lambda: tm_window._wb_overlay.width() > 10)
    ctrl.on_button_hover(False)
    ctrl._hide_timer.timeout.emit()
    select(1)
    qtbot.wait(_SLIDE_MS)
    assert tm_window.is_workbench_visible()
    assert tm_window._splitter.widget(2) is tm_window._workbench_frame
    assert tm_window.workbench_panel.isVisible()


def test_reopen_and_rapid_switch_use_latest_page_choice(tm_window, add_chat, qtbot):
    from PyQt5.QtWidgets import QWidget

    chat, current = _session_view(tm_window, "A")
    _switch_session(tm_window, chat, current, "A")
    panel = tm_window.workbench_panel
    tm_window.set_workbench_visible(True, animate=False)
    panel.open_card_tab("first", "第一页", QWidget())
    panel.open_card_tab("second", "第二页", QWidget())
    panel.set_current_tab_by_id("second", user=True)
    assert tm_window._wb_tab_by_scope["A"] == "second"
    _switch_session(tm_window, chat, current, "B")
    assert tm_window.is_workbench_visible() is False
    _switch_session(tm_window, chat, current, "A")
    qtbot.waitUntil(lambda: tm_window.is_workbench_visible() and panel.current_tab_id() == "second")
    tm_window.set_workbench_visible(False, animate=False)
    tm_window.set_workbench_visible(True, animate=False)
    qtbot.waitUntil(lambda: panel.current_tab_id() == "second")
    panel.set_current_tab_by_id("first", user=True)
    _switch_session(tm_window, chat, current, "B")
    _switch_session(tm_window, chat, current, "A")
    qtbot.waitUntil(lambda: panel.current_tab_id() == "first")
    assert tm_window._wb_tab_by_scope["A"] == "first"


def test_workbench_drag_width_is_global_preference(tm_window, add_chat, qtbot):
    """宽度是全局布局偏好（对齐 codefox）：切会话保持一致，不 per-session。"""
    chat, current = _session_view(tm_window, "A")
    _switch_session(tm_window, chat, current, "A")
    tm_window.set_workbench_visible(True, animate=False, persist=True)
    splitter = tm_window._splitter

    tm_window.resize(1550, 850)  # showEvent 已应用启动几何，再设置宽窗口
    qtbot.waitUntil(lambda: splitter.width() > 1400)

    def drag_to(width):
        index = splitter.indexOf(tm_window._workbench_frame)
        splitter.moveSplitter(splitter.contentsRect().width() - splitter.handleWidth() - width, index)
        return splitter.sizes()[index]

    wide = drag_to(690)
    assert tm_window._wb_width_memory == wide
    _switch_session(tm_window, chat, current, "B")
    _switch_session(tm_window, chat, current, "A")
    assert abs(splitter.sizes()[2] - wide) <= 1
    narrow = drag_to(365)
    assert wide - narrow > 300
    tm_window.set_workbench_visible(False, animate=False)
    tm_window.set_workbench_visible(True, animate=False)
    assert abs(splitter.sizes()[2] - narrow) <= 1

    tm_window.resize(1000, 800)
    qtbot.waitUntil(lambda: tm_window.is_workbench_visible() and splitter.sizes()[2] < 600)
    assert abs(tm_window._wb_width_memory - narrow) <= 1
    tm_window.resize(1500, 800)
    qtbot.waitUntil(lambda: abs(splitter.sizes()[2] - narrow) <= 1)

    tm_window.set_workbench_visible(False, animate=False)
    tm_window._wb_preview_enter()
    assert tm_window._wb_overlay._target_w == tm_window._wb_width_memory
    tm_window.set_workbench_visible(True, animate=False)
    assert abs(splitter.sizes()[2] - narrow) <= 1


class TestPreviewOpenTabDoesNotExpand:
    """悬浮预览态下开新页签（浏览器 / 文件树）不得把预览顶成常驻展开。

    预览不是「打开」（is_workbench_visible() 恒 False）；旧逻辑在
    open_workbench_tab / 插件动态页签 / 右侧卡片页签里只判 is_workbench_visible()
    → 调 set_workbench_visible(True) 把浮层预览顶成常驻展开。判定改用
    is_workbench_shown()（常驻展开或预览浮层）。
    """

    @staticmethod
    def _enter_preview(tm_window):
        tm_window.titleBar.workbench_hover_changed.emit(True)
        tm_window._wb_preview_ctrl._show_timer.timeout.emit()
        assert tm_window._wb_in_preview is True
        tm_window._wb_overlay._slide.stop()

    def test_open_workbench_tab_keeps_preview(self, tm_window, monkeypatch):
        self._enter_preview(tm_window)
        calls = []
        monkeypatch.setattr(tm_window, "set_workbench_visible", lambda *a, **k: calls.append((a, k)))
        monkeypatch.setattr(tm_window, "refresh_workbench", lambda *a, **k: None)
        opened = []
        monkeypatch.setattr(
            tm_window.workbench_panel,
            "open_plugin_page",
            lambda page_id, activate=True: opened.append((page_id, activate)) or True,
        )

        assert tm_window.open_workbench_tab("file-tree") is True
        assert opened == [("file-tree", True)]
        assert calls == [], "悬浮预览已算显示，不应再调 set_workbench_visible(True)"
        assert tm_window._wb_in_preview is True
        assert tm_window._workbench_frame.parent() is tm_window._wb_overlay

    def test_plugin_tab_open_keeps_preview(self, tm_window, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        self._enter_preview(tm_window)
        calls = []
        monkeypatch.setattr(tm_window, "set_workbench_visible", lambda *a, **k: calls.append((a, k)))
        reg = UIPluginRegistry.get_instance()
        widget = QWidget()
        try:
            ok = reg.open_workbench_plugin_tab("probe-preview", "p1", "文件预览", widget, activate=True)
            key = reg._plugin_tab_key("probe-preview", "p1")
            assert ok is True
            assert tm_window.workbench_panel.has_card_tab(key)
            assert calls == [], "悬浮预览已算显示，不应再调 set_workbench_visible(True)"
            assert tm_window._wb_in_preview is True
            assert tm_window.is_workbench_visible() is False
            assert tm_window._workbench_frame.parent() is tm_window._wb_overlay
        finally:
            reg.close_workbench_plugin_tab("probe-preview", "p1")


def test_reversing_width_uses_current_geometry(tm_window, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    widths = []
    tm_window._apply_wb_width = widths.append
    tm_window._start_wb_anim(0, 480)
    anim = tm_window._wb_anim
    anim.setCurrentTime(82)
    before = widths[-1]
    widths.clear()
    tm_window._start_wb_anim(before, 0)
    assert all(abs(w - before) < 1 for w in widths)
    anim.setCurrentTime(anim.duration())
    assert widths[-1] == 0
    assert tm_window.workbench_panel.updatesEnabled()
