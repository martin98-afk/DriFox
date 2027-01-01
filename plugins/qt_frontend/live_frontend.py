"""只替换 Qt 桌面的视图树。操作系统窗口、服务和会话接收器持续存活。"""

from __future__ import annotations

from copy import copy

from PyQt5 import sip
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QHBoxLayout, QStackedWidget, QWidget

from drifox_zero.loaders.live_source import view_transaction

from .widgets.live_component import _discard, binding_for, rebuild_widget
from .widgets.resize_orchestrator import ResizeOrchestrator

# 首次装配与重建共用 TabManagerWindow 的构建方法。这里只记录该方法拥有的视图引用。
_ROOTS = (
    "_shell_content",
    "_tab_panel",
    "_tab_frame",
    "_sidebar_splitter",
    "_content_area",
    "_empty_state",
    "_chat_frame",
    "_scene_layer",
    "_content_stack",
    "_global_overlay",
    "_chat_wrapper",
    "_chat_wrapper_layout",
    "_splitter",
    "_splitter_left_handle",
    "_splitter_right_handle",
    "_workbench_frame",
)


def _restore_focus(focus):
    if focus is not None and not sip.isdeleted(focus) and focus.isVisible():
        focus.setFocus(Qt.FocusReason.OtherFocusReason)


def _check_ready(tm):
    if (
        not getattr(tm, "_construction_completed", False)
        or tm._opening_database
        or QApplication.activeModalWidget() is not None
        or QApplication.activePopupWidget() is not None
    ):
        raise RuntimeError("请等待桌面完成启动或关闭弹窗后重试")
    if (
        tm._wb_in_preview
        or tm._resize_blocking
        or tm._content_stack.slide_in_progress()
        or tm._tab_panel._animating
        or tm._settings_fullwindow_active
        or QWidget.mouseGrabber() is not None
    ):
        raise RuntimeError("请在窗口切换、拖动或设置页结束后重试")
    if tm._chat_vsplitter.indexOf(tm._chat_wrapper) != 0 or tm._splitter.indexOf(tm._workbench_frame) != 2:
        raise RuntimeError("窗口结构不符合当前停靠协议")


class _Handoff:
    def __init__(self, tm, undo):
        self.undo = undo
        self.old = {name: getattr(tm, name) for name in _ROOTS}
        self.sizes = tm._splitter.sizes(), tm._sidebar_splitter.sizes(), tm._chat_vsplitter.sizes()
        self.pages = [tm._content_area.widget(i) for i in range(1, tm._content_area.count())]
        self.current = tm._content_area.currentIndex()
        self.overlay = tm._content_stack.currentIndex()
        self.views = tuple(tm._windows)
        if tm._draft_window is not None and tm._draft_window not in self.views:
            self.views += (tm._draft_window,)
        self.sessions = [
            (
                v,
                v.backend,
                v.backend.selected_session_id,
                v.input_area,
                v.input_area.toPlainText(),
                getattr(v, "_current_assistant_card", None),
            )
            for v in self.views
        ]
        self.focus = tm.focusWidget()
        self.scroll = []
        for view in self.views:
            area = getattr(view, "chat_scroll_area", None)
            if area is not None and hasattr(area, "verticalScrollBar"):
                bar = area.verticalScrollBar()
                self.scroll.append((bar, bar.value()))
        self.workbench_shown = not tm._workbench_frame.isHidden()
        self.workbench_panel_shown = not tm.workbench_panel.isHidden()
        self.top_shown = not tm._global_top_container.isHidden()
        self.left_shown = not tm._global_left_wrapper.isHidden()
        self.replaced = False

    def sidebar(self, tm, parent):
        from .widgets.tab_panel import TabPanel, _TabState

        old = self.old["_tab_panel"]
        # 已有插件列表可能捕获 panel 引用，连同其宿主一起保留。
        if old._titlebar_list_widgets:
            return old
        panel = TabPanel(parent, defer_content=True)
        panel.set_auto_collapse_suppressed(True)
        for key in (
            "_active_index",
            "_item_sids",
            "_item_team",
            "_team_collapsed_states",
            "_mode",
            "_collapsed",
            "_collapsed_by_squeeze",
            "_left_card_present",
            "_streaming_count",
            "_error_count",
            "_question_count",
            "_unread_count",
            "_titlebar_list_infos",
        ):
            setattr(panel, key, copy(getattr(old, key)))
        panel._items = [copy(item) if isinstance(item, _TabState) else _TabState.from_item(item) for item in old._items]
        if panel._tree_widget is not None and old._tree_widget is not None:
            panel._tree_widget.set_expansion_state(old._tree_widget.expansion_state())
        if old._history_page is not None:
            panel._history_page = old._history_page
            history = panel._history_host.layout()
            if history is None:
                raise RuntimeError("缺少历史页布局")
            history.addWidget(old._history_page)
            panel._history_page.show()
        return panel

    def docks(self, tm, layout):
        # 已绑定卡片的容器保留其展开动画、全局订阅和停靠控制器。
        left = tm._global_left_wrapper
        tm._sidebar_splitter.addWidget(left)
        tm._sidebar_splitter.setStretchFactor(1, 1)
        left.set_partner_pane(tm._tab_panel, tm._tab_panel._collapsed_min_width)
        left.attach_to_splitter(tm._sidebar_splitter, 1)
        left.setVisible(self.left_shown)
        layout.addWidget(tm._dock_splitter, 1)
        tm._dock_splitter.show()
        tm._bottom_slot_divider.setParent(tm._chat_frame)
        if tm._chat_vsplitter.replaceWidget(0, tm._chat_wrapper) is not self.old["_chat_wrapper"]:
            raise RuntimeError("对话区交接失败")
        tm._chat_wrapper.show()
        tm._global_top_container.setVisible(self.top_shown)
        for page in self.pages:
            tm._content_area.addWidget(page)
        QStackedWidget.setCurrentIndex(tm._content_area, self.current)
        tm._content_stack.setCurrentIndex(self.overlay)

    def geometry(self, tm):
        if tm.is_workbench_fullscreen():
            tm._enter_fullscreen_layout(tm.workbench_panel._chat_active)
        for splitter, sizes in zip((tm._splitter, tm._sidebar_splitter, tm._chat_vsplitter), self.sizes):
            splitter.setSizes(sizes)
        for bar, value in self.scroll:
            if not sip.isdeleted(bar):
                bar.setValue(value)
        tm._sync_bottom_slot_divider()
        tm.titleBar.raise_()
        _restore_focus(self.focus)

    def rollback(self, tm, candidate):
        old = self.old
        if self.replaced:
            tm._shell_layout.replaceWidget(candidate, old["_shell_content"])
        vars(tm).update(old)
        if (strip := getattr(tm, "_activity_strip", None)) is not None:
            strip._panel = tm._tab_panel
        if tm._sidebar_splitter.indexOf(tm._tab_panel) < 0:
            tm._sidebar_splitter.insertWidget(0, tm._tab_panel)
            tm._tab_panel.show()
        if tm._tab_panel._history_page is not None:
            tm._tab_panel._history_host.layout().addWidget(tm._tab_panel._history_page)
            tm._tab_panel._history_page.show()
        tm.titleBar.mount_sidebar_pages(tm._tab_panel)
        if tm._global_left_wrapper.parentWidget() is not tm._sidebar_splitter:
            tm._sidebar_splitter.addWidget(tm._global_left_wrapper)
            tm._global_left_wrapper.set_partner_pane(tm._tab_panel, tm._tab_panel._collapsed_min_width)
            tm._global_left_wrapper.attach_to_splitter(tm._sidebar_splitter, 1)
            tm._global_left_wrapper.setVisible(self.left_shown)
        if tm._chat_vsplitter.widget(0) is not tm._chat_wrapper:
            failed = tm._chat_vsplitter.replaceWidget(0, tm._chat_wrapper)
            if failed is not None:
                failed.setParent(candidate)
            tm._chat_wrapper.show()
        tm._chat_frame.layout().addWidget(tm._dock_splitter, 1)
        tm._dock_splitter.show()
        tm._bottom_slot_divider.setParent(tm._chat_frame)
        tm._global_overlay.layout().addWidget(tm._global_top_container)
        tm._global_top_container.setVisible(self.top_shown)
        tm._workbench_frame.layout().addWidget(tm.workbench_panel)
        tm.workbench_panel.setVisible(self.workbench_panel_shown)
        for index, page in enumerate(self.pages, 1):
            if tm._content_area.indexOf(page) < 0:
                tm._content_area.insertWidget(index, page)
        QStackedWidget.setCurrentIndex(tm._content_area, self.current)
        tm._shell_content.show()
        self.geometry(tm)

    def validate(self, tm):
        if (
            tm._content_area.count() != len(self.pages) + 1
            or tm._content_area.currentIndex() != self.current
            or tm._content_stack.currentIndex() != self.overlay
            or tm._splitter.count() != 3
            or not tm._shell_content.isAncestorOf(tm.workbench_panel)
        ):
            raise RuntimeError("前端布局交接校验失败")
        if tm._tab_panel._collapsed != self.old["_tab_panel"]._collapsed:
            raise RuntimeError("侧栏折叠状态意外变化")
        for view, backend, sid, box, draft, card in self.sessions:
            if (
                view.backend is not backend
                or backend.selected_session_id != sid
                or view.input_area is not box
                or box.toPlainText() != draft
                or getattr(view, "_current_assistant_card", None) is not card
                or tm._content_area.indexOf(view) < 0
            ):
                raise RuntimeError("会话视图交接校验失败")

    def build(self, tm):
        undo, old = self.undo, self.old
        root = QWidget(tm)
        root.hide()
        root.setObjectName("tabManagerContent")
        root.setGeometry(old["_shell_content"].geometry())
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        undo.callback(_discard, root)
        undo.callback(self.rollback, tm, root)
        tm._shell_content = root
        tm._complete_setup_ui(handoff=self)
        panel = tm._tab_panel
        if panel is not old["_tab_panel"]:
            if (strip := getattr(tm, "_activity_strip", None)) is not None:
                strip._panel = panel
            panel.refresh_ui_plugins()
            panel.sync_collapsed_ui()
            panel._apply_mode_visibility()
        tm._workbench_frame.setVisible(self.workbench_shown)
        tm.workbench_panel.setVisible(self.workbench_panel_shown)
        tm._chat_frame.setProperty("wbHidden", not self.workbench_shown)
        tm._chat_frame.layout().setContentsMargins(old["_chat_frame"].layout().contentsMargins())
        if tm._shell_layout.replaceWidget(old["_shell_content"], root) is None:
            raise RuntimeError("无法交接桌面根布局")
        self.replaced = True
        old["_shell_content"].hide()
        root.show()
        tm._apply_theme_stylesheet()
        self.geometry(tm)
        panel.set_auto_collapse_suppressed(old["_tab_panel"]._auto_collapse_suppressed)
        self.validate(tm)
        undo.after_commit(old["_scene_layer"].clear)
        undo.after_commit(_discard, old["_chat_wrapper"])
        undo.after_commit(_discard, old["_shell_content"])
        undo.after_commit(ResizeOrchestrator.get_instance().register_stack, tm._content_area)
        undo.after_commit(tm._apply_bg_from_theme)
        return panel is not old["_tab_panel"]


def rebuild(tm, chat, target, generation, frontend_generation):
    from .live_preview import _TARGETS
    from .live_ui import suspend_customization

    current = getattr(tm, "_frontend_generation", 0)
    if type(frontend_generation) is not int or frontend_generation != current:
        raise ValueError("前端版本已改变，请重新预览")
    _check_ready(tm)
    previous = tm.updatesEnabled()
    tm.setUpdatesEnabled(False)
    try:
        with view_transaction("qt_frontend", generation) as undo:
            suspend_customization(undo)
            if target == "frontend":
                handoff = _Handoff(tm, undo)
                widgets = [w for v in handoff.views for w in v.findChildren(QWidget) if binding_for(w) is not None]
                for widget in widgets:
                    rebuild_widget(widget, undo)
                sidebar = handoff.build(tm)
            else:
                if target not in _TARGETS or "." in _TARGETS[target][0]:
                    raise ValueError("该控件不支持独立重建")
                widgets = [vars(chat)[_TARGETS[target][0]]]
                rebuild_widget(widgets[0], undo)
                sidebar = False
        tm._frontend_generation = current + 1
        return {
            "target": target,
            "generation": generation,
            "frontend_generation": current + 1,
            "widgets": len(widgets),
            "sidebar": sidebar,
        }
    finally:
        tm.setUpdatesEnabled(previous)
