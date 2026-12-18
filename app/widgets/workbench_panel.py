# -*- coding: utf-8 -*-
"""
右侧工作台浮层（WorkbenchPanel）— 纯悬浮，不挤压窗口内部元素

形态：TabManagerWindow 的 child widget，几何贴主窗口右侧（标题栏下方），
不进任何 layout，作为悬浮层由标题栏「右侧边栏」按钮 toggle 显隐。

内置区域：无（页签全部由插件注册，见下）

★ 页面已**完全插件化 · 零保留槽位**：面板不内置任何页实现、不识任何
page_id 语义，全部页由插件通过
``UIPluginRegistry.register_workbench_tab(plugin_name, page_id, label, widget_class, metadata=...)``
注册：
- ``page_id="file-tree"``           → ``plugins/file-tree/ui/cards.py``（order_hint=15，default_landing）
- ``page_id="history-manager"``  → 已迁浮动卡，不再注册工作台页
页序 = ``(metadata["order_hint"], 注册序)``；默认落点页 = ``metadata["default_landing"]``
标记页，缺省为顺序第一页（仅首次挂载页集合时生效一次，之后保留用户当前页）一个页都没注册时显示空态页。页签一律按 **tab_id**
定位（``set_current_tab_by_id`` / ``current_tab_id``），宿主不得假设 index。

数据由页面**自拉**：面板只提供无参 ``refresh_current_page_data()``（切页 /
refresh_workbench 时调用），页面自行实现可选协议 ``refresh_data()`` 从
``context`` / 活跃窗口取数 —— 面板不承载任何页面专属逻辑、不持有 backend 引用。
"""

from typing import Any, Callable, Dict, List, Optional

from PyQt5.QtCore import QPoint, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from app.core.infra.project_changed import dispatch_project_changed, is_active_window
from app.utils.design_tokens import Colors, qcolor_from_token
from loguru import logger
from app.widgets._workbench_helpers import _EmptyHint
from app.widgets.custom_title_bar import CustomTabButton, TabIndicatorController
from app.widgets.slide_tab_animator import SlideTabAnimator

# ── 尺寸常量 ──
PANEL_WIDTH_DEFAULT = 480  # 默认宽度（splitter 初始分配用）
PANEL_WIDTH_MIN = 320  # 拖拽最小宽
PANEL_WIDTH_MAX = 820  # 拖拽最大宽


# 注：_EmptyHint 已迁移到 app.widgets._workbench_helpers 共享模块，
# 被本模块与各插件工作台页共用。


class _TabScrollArea(QScrollArea):
    """工作台页签的单行滚动容器。"""

    def wheelEvent(self, event) -> None:
        bar = self.horizontalScrollBar()
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta and bar.maximum() > 0:
            bar.setValue(bar.value() - delta)
            event.accept()
            return
        super().wheelEvent(event)


class _WorkbenchTabMenu(QMenu):
    """圆角、可滚动的页签菜单，弹出时限制在主窗口客户区内。"""

    def __init__(self, parent: QWidget, bounds_widget: QWidget):
        super().__init__(parent)
        self._bounds_widget = bounds_widget
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("workbenchMoreTabsScroll")
        self._scroll.setFrameShape(QScrollArea.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._list = QWidget()
        self._list.setObjectName("workbenchMoreTabsContent")
        self._list_layout = QVBoxLayout(self._list)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(2)
        self._scroll.setWidget(self._list)
        action = QWidgetAction(self)
        action.setDefaultWidget(self._scroll)
        self.addAction(action)

    def _window_bounds(self) -> QRect:
        host = self._bounds_widget.window()
        origin = host.mapToGlobal(QPoint(0, 0))
        bounds = QRect(origin, host.size())
        bounds.adjust(8, 8, -8, -8)
        return bounds

    def set_tabs(self, tabs: list[tuple[str, str]], current_index: int, on_selected: Callable[[int], None]) -> None:
        """更新页签项，并按主窗口可用高度限制内部滚动区。"""
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        for index, (tab_id, label) in enumerate(tabs):
            button = QToolButton(self._list)
            button.setObjectName("workbenchMoreTabsItem")
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.setText(f"✓   {label}" if index == current_index else f"     {label}")
            button.setProperty("selected", index == current_index)
            button.setToolTip(label)
            button.setAccessibleName(label)
            button.setCursor(Qt.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setFixedHeight(32)
            button.clicked.connect(lambda _checked=False, idx=index: self._choose(idx, on_selected))
            self._list_layout.addWidget(button)

        self._list_layout.activate()
        content_height = self._list_layout.sizeHint().height()
        bounds = self._window_bounds()
        menu_width = max(1, min(230, bounds.width() - 20))
        scroll_height = max(1, min(content_height, bounds.height() - 20))
        self._scroll.setFixedSize(menu_width, scroll_height)
        self._list.setMinimumWidth(0)
        self.setMaximumSize(bounds.size())

    def _choose(self, index: int, on_selected: Callable[[int], None]) -> None:
        self.hide()
        on_selected(index)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        bounds = self._window_bounds()
        if bounds.width() <= 0 or bounds.height() <= 0:
            return
        width = min(self.width(), bounds.width())
        height = min(self.height(), bounds.height())
        x = min(max(self.x(), bounds.left()), bounds.right() - width + 1)
        y = min(max(self.y(), bounds.top()), bounds.bottom() - height + 1)
        self.setGeometry(x, y, width, height)


class _PagePlaceholder(QWidget):
    """页签占位页：插件页未注册 / 已卸载时的兜底内容

    插件未加载时显示本占位，避免出现空白页。
    """

    def __init__(self, text: str = "页面未加载\n\n插件未注册或已卸载", parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._hint = _EmptyHint(text, self)
        layout.addWidget(self._hint)

    def refresh_style(self) -> None:
        self._hint.refresh_style()


class WorkbenchPanel(QWidget):
    """右侧工作台面板（**嵌入式**：对话区右侧第三窗格，与左侧 TabPanel 对称）

    形态：作为主窗口 splitter 的第三个窗格（左 #tabFrame | 中 #chatFrame |
    右 #workbenchFrame），几何由 layout 管理，外层套同款圆角矩形容器。

    ★ 为什么放弃悬浮：QWebEngineView 使用原生 HWND，Qt 中**原生 widget 永远
    绘制在 alien（非原生）widget 之上**，与 Qt 内部 z-order 无关。悬浮面板必须
    覆盖在对话区之上浮出，于是必然和 WebEngine 争 z-order，三条路全有硬伤：

    - 普通 child widget → 盖不住 WebEngine：消息正文穿透面板（用户实测现象）
    - ``WA_NativeWindow`` → 能盖住，但原生 HWND 会吞掉主窗口边缘的
      ``WM_NCHITTEST``，**主窗口边框无法 resize**，且面板内点击命中异常
    - 顶层 Tool 窗口 → 脱离父窗口几何管理，move/resize 跟随有延迟（用户否决）

    嵌入式从根上绕开：工作台与对话区**并列不重叠**，WebEngine 只在自己的
    窗格内绘制，既不会遮挡工作台，也不需要任何 HWND / raise 定时器 / 屏幕
    坐标同步。副作用全部消失。

    显隐：``set_panel_visible(bool)`` 直接 show/hide（用户要求无折叠动画）。
    宽度：由 splitter handle 拖拽，本类只给 min/max 约束。

    主题：theme_manager.register_refresh_target(panel) → refresh_style()
    """

    close_requested = pyqtSignal()
    refresh_requested = pyqtSignal()
    # 本页面板内任一页请求「切换工作目录」（页面自带 workingDirChanged 信号时由
    # 面板通用转发，见 _wire_page_signals）→ 宿主转发给活跃窗口
    workingDirChanged = pyqtSignal(str)
    # 卡片 tab × 关闭钮点击（registry 连接本信号，同步清理卡片归属状态并摘 tab）
    card_tab_close_requested = pyqtSignal(str)  # card_id
    # 当前页签变化（含程序化切换）：宿主用于按对话窗口独立记忆页签
    current_tab_changed = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("workbenchPanel")
        # 嵌入式：宽度交给外层 splitter 拖拽，这里只给 min/max 约束
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumWidth(PANEL_WIDTH_MIN)
        self.setMaximumWidth(PANEL_WIDTH_MAX)

        # 任务区已迁至消息卡片内嵌看板（见 app/widgets/inline_todo_panel.py），
        # 面板不再有下半区：内容栈直接吃满整个面板。
        # 页面账本（由插件注册表 reconcile，见 sync_plugin_pages）
        # ★ 面板不认任何 page_id 语义、不保留槽位：worktree / artifacts / history
        #   与其它插件页一视同仁，顺序由 metadata["order_hint"] 决定。
        self._page_order: List[str] = []
        # 动态卡片 tab（right 容器 UI 插件卡片，见 open_card_tab）
        # {card_id: {"label": str, "widget": QWidget}}；widget 生命周期归 registry 管
        self._card_tabs: Dict[str, Dict[str, Any]] = {}
        self._default_page_id: Optional[str] = None
        # 空态页（未注册任何插件页时占位，无对应页签）
        self._empty_page = _PagePlaceholder(parent=None)
        # 宿主窗口缓存（见 _host_window：hover 预览期间 window() 会取到浮层）
        self._host_window_ref: Optional[QWidget] = None
        # 页签记忆：None = 面板尚未打开过（首次打开默认第一个页签，之后恢复上次关闭时页签）
        self._last_tab_index: Optional[int] = None
        self._last_artifacts_sig: Optional[tuple] = None
        # 逻辑选中页签（页签高亮 / 胶囊指示器的唯一依据）
        # ★ 不能读 _stack.currentIndex()：滑动是两段式，段1 期间 stack 仍是旧页，
        #   读实际页会把胶囊钉在旧位置、位移为零（用户观感「tab 切换的滑动没了」）。
        self._logical_index: int = -1

        root = QVBoxLayout(self)
        # 插件页内容贴边（无缝填充）：边距只留给顶部页签条自身
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # ── 顶部：单行页签条 + 更多菜单 ──
        # 页签数量增加时保持固定高度，避免多行换行把内容区向下推。可见页签
        # 在滚动容器内横向滚动，完整页签集合同时通过右侧「更多」菜单提供。
        self._tab_bar_host = QWidget(self)
        self._tab_bar_host.setObjectName("workbenchTabBarHost")
        self._tab_bar_host.setStyleSheet("background: transparent;")
        tab_bar = QHBoxLayout(self._tab_bar_host)
        tab_bar.setContentsMargins(10, 2, 8, 0)
        tab_bar.setSpacing(4)

        self._tab_scroll = _TabScrollArea(self._tab_bar_host)
        self._tab_scroll.setObjectName("workbenchTabScroll")
        self._tab_scroll.setFrameShape(QScrollArea.NoFrame)
        self._tab_scroll.setWidgetResizable(False)
        self._tab_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._tab_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._tab_scroll.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._tab_scroll.setFocusPolicy(Qt.NoFocus)
        self._tab_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._tab_host = QWidget(self._tab_scroll)
        self._tab_host.setObjectName("workbenchTabContent")
        self._tab_host.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._tab_host.setFixedHeight(CustomTabButton.MAC_HEIGHT)
        self._tab_bar_layout = QHBoxLayout(self._tab_host)
        self._tab_bar_layout.setContentsMargins(0, 0, 0, 0)
        self._tab_bar_layout.setSpacing(2)
        self._tab_scroll.setWidget(self._tab_host)
        self._tab_scroll.setFixedHeight(CustomTabButton.MAC_HEIGHT)
        self._tab_scroll.horizontalScrollBar().valueChanged.connect(self._schedule_tab_hover_sync)
        tab_bar.addWidget(self._tab_scroll, 1)

        self._more_tabs_button = QToolButton(self._tab_bar_host)
        self._more_tabs_button.setObjectName("moreTabsButton")
        # 只保留图标，避免页签较多时把「更多」文字挤进标题栏。
        self._more_tabs_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self._more_tabs_button.setPopupMode(QToolButton.InstantPopup)
        self._more_tabs_button.setFixedSize(30, CustomTabButton.MAC_HEIGHT)
        self._more_tabs_button.setToolTip("显示全部页签")
        self._more_tabs_button.setAccessibleName("更多页签")
        self._more_tabs_menu = _WorkbenchTabMenu(self._more_tabs_button, self)
        self._more_tabs_menu.setObjectName("workbenchMoreTabsMenu")
        self._more_tabs_menu.setToolTipsVisible(True)
        self._more_tabs_menu.aboutToShow.connect(self._populate_more_menu)
        self._more_tabs_button.setMenu(self._more_tabs_menu)
        self._more_tabs_button.hide()
        tab_bar.addWidget(self._more_tabs_button)
        root.addWidget(self._tab_bar_host)
        # 页签滑动指示器与按钮处在同一滚动坐标系内。
        self._indicator_ctl = TabIndicatorController(
            self._tab_host,
            self,
            lambda: (
                self._tab_buttons[self._logical_index].geometry()
                if 0 <= self._logical_index < len(self._tab_buttons)
                else None
            ),
        )
        # 页签徽标（插件 slot region "workbench:tab"）：订阅总线事件刷新。
        # 插件 register_slot_entry 后 publish（见 ui_plugin_registry）。
        # 回调在 publish 调用方线程执行——插件注册发生在主线程加载期，约定成立；
        # 面板销毁后经探活降级（_on_badges_changed），destroyed 时退订防悬挂。
        from app.core.infra.ui_event_bus import EV_WORKBENCH_BADGES_CHANGED, UIEventBus

        self._badges_cb = self._on_badges_changed
        UIEventBus.get_instance().subscribe(EV_WORKBENCH_BADGES_CHANGED, self._badges_cb)
        self.destroyed.connect(self._unsubscribe_badges)
        # 页签集合变化（插件热加载/卸载）：重跑 reconcile，页签免重启即时生效
        from app.core.infra.ui_event_bus import EV_WORKBENCH_TABS_CHANGED

        self._tabs_cb = self._on_tabs_changed
        UIEventBus.get_instance().subscribe(EV_WORKBENCH_TABS_CHANGED, self._tabs_cb)
        self.destroyed.connect(self._unsubscribe_tabs)

        # ── 主体：内容栈容器（tab 条已上移至面板顶部，这里只剩 stack）──
        self._bottom = QWidget(self)
        self._bottom_layout = QVBoxLayout(self._bottom)
        self._bottom_layout.setContentsMargins(0, 0, 0, 0)
        self._bottom_layout.setSpacing(4)
        self._tab_buttons: List[CustomTabButton] = []
        self._tab_ids: List[str] = []
        self._tab_labels: List[str] = []  # 与 _tab_ids 平行，供 _rebuild_tab_bar 标签变更判定

        # 内容栈：索引 = _page_order 顺序（全部由插件注册），卡片 tab 追加在后
        self._stack = QStackedWidget(self._bottom)
        # 内容页最小宽不向宿主演播（见 _ContentStack 同类处理）：
        # QStackedWidget 的 minimumSizeHint 取**所有页**最大值，单个内容宽的插件页
        # （如团队任务板按钮行 minHint=624）会把工作台窗格下限整体顶大，
        # 拖窄中间对话区时被它卡住，且与当前显示哪一页无关。
        # Ignored 让布局最小宽回到 0，页面内容由自身滚动/裁剪吸收。
        self._stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._bottom_layout.addWidget(self._stack, 1)
        # 页签切换滑动（长条模型两段式，与标题栏顶栏 tab 同款体验）
        self._slide = SlideTabAnimator(self._stack, self._bottom_layout, self)
        # 初始无任何插件页 → 先挂空态页（首帧不出现空白无提示）
        self._sync_empty_page()

        root.addWidget(self._bottom, 1)

        # 插件页签：{page_id: widget}，按注册表 reconcile（见 sync_plugin_pages）
        self._plugin_widgets: Dict[str, QWidget] = {}
        # {page_id: 归属插件名}。热重载精准重建用：面板销毁页时需要知道「这页
        # 属于谁」，而卸载后该页已从注册表消失，届时查不到归属——必须就地记账。
        self._page_owner: Dict[str, str] = {}
        self._plugin_infos: Dict[str, Any] = {}
        self._plugin_sig: Optional[tuple] = None

        self._rebuild_tab_bar()
        # 初始默认选中第一个页签（非「默认工作树」特判；当前首个页签恰为工作树）
        self.set_current_tab(0)
        self.refresh_style()
        self._subscribe_project_changed()

    # ── 显隐（直接 show/hide，无折叠动画） ──

    def set_panel_visible(self, visible: bool) -> None:
        """显示/隐藏面板（用户要求：不做折叠动画，直接隐藏/显示）"""
        if not visible:
            # 隐藏前收敛在途滑动：不收敛会留下栈脱离布局的中间态
            self._slide.finish_now()
        self.setVisible(bool(visible))
        if visible:
            self.raise_()

    def hideEvent(self, event) -> None:
        """被外部隐藏（宽度动画/宿主切换）时也收敛滑动，防几何脱离布局残留"""
        self._slide.finish_now()
        super().hideEvent(event)

    def remember_closed_tab(self) -> None:
        """关闭右侧边栏时记录当前页签（下次打开恢复，不强制重置为工作树）"""
        self._last_tab_index = self.current_tab()

    def restore_last_tab(self) -> None:
        """打开右侧边栏时的页签恢复

        首次打开默认第一个页签，之后完全按用户上次选择的页签恢复；
        页签越界（如卡片/插件页已卸载）时回落第一个页签。
        """
        idx = self._last_tab_index
        if idx is None or not 0 <= idx < self._stack.count():
            idx = 0
        self.set_current_tab(idx)

    def is_panel_visible(self) -> bool:
        return self.isVisible()

    # ── 动态卡片 tab（right 容器 UI 插件卡片） ──

    def open_card_tab(
        self, card_id: str, label: str, widget: QWidget, *,
        activate: bool = True, on_close: Optional[Callable[[], None]] = None
    ) -> None:
        """打开/激活一张卡片 tab（已存在则仅激活；同 id 换新实例则替换页内容）

        卡片页追加在 stack 末尾（内置 3 页 + 插件页之后），与 _tab_specs
        的追加顺序严格一致。widget 生命周期归调用方（registry）管理，
        本面板只负责挂载/摘除（摘除不销毁，重复打开零重建）。

        Args:
            on_close: 临时页可提供自己的关闭回调；插件卡默认通知 registry。
            activate: True（默认）= 挂载并激活为当前页，且走用户路径写入
                per-window 页签记忆（用户主动打开卡片 = 切页，切走再切回应
                停留在此）。False = 仅挂载/重建页签条，不改变当前页签也不
                写记忆（对话标签页投影恢复用——恢复卡片 tab 不应把用户当前
                停留的工作台页签抢走）。
        """
        entry = self._card_tabs.get(card_id)
        if entry is not None:
            if entry["widget"] is not widget:
                old = entry["widget"]
                pos = self._stack.indexOf(old)
                if pos >= 0:
                    self._stack.removeWidget(old)
                    old.setParent(None)
                    # ★ 原位替换而非 remove+append：append 会把卡片移到栈尾，
                    # 多卡片时栈顺序与页签顺序（按注册序）错位 → tab 与内容对不上
                    self._stack.insertWidget(pos, widget)
                else:
                    self._stack.addWidget(widget)
                entry["widget"] = widget
            entry["label"] = label
        else:
            self._card_tabs[card_id] = {"label": label, "widget": widget}
            self._stack.addWidget(widget)
            self._sync_empty_page()
        self._card_tabs[card_id]["on_close"] = on_close
        self._rebuild_tab_bar()
        if not activate:
            return
        idx = self._stack.indexOf(widget)
        if idx >= 0:
            self.set_current_tab(idx, user=True)

    def close_card_tab(self, card_id: str) -> bool:
        """关闭卡片 tab：从页签条与内容栈摘除（widget 不销毁，交还调用方）

        Returns:
            True 表示确实移除了一个 tab；False 表示该 tab 不存在（幂等）
        """
        entry = self._card_tabs.pop(card_id, None)
        if entry is None:
            return False
        # 关页前收敛：slide 目标页可能就是被移除的这张卡
        self._slide.finish_now()
        widget = entry["widget"]
        # 🛡️ 热重载防崩（2026-11-03 crash_20261103_152810）：含 QWebEngineView 的
        # 页面在可见态被 removeWidget 摘出栈，会同步触发 Chromium 绑定层销毁链
        # （Qt5WebEngineWidgets.dll 经 ctypes/libffi 读 0x0 → ACCESS_VIOLATION）。
        # 摘除前先 hide + 脱父树收敛可见性/父子链，再摘出栈；sip 已标记 deleted
        # 的 wrapper 跳过全部 Qt 侧操作（C++ 析构时 QStackedLayout 自清条目）。
        # 刻意不用 ui_helpers.is_widget_alive：其模块链会拉起 MessageCard/WebEngine，
        # 此处只需 sip.isdeleted 一个判定，避免重依赖。
        from PyQt5 import sip

        try:
            wrapper_deleted = sip.isdeleted(widget)
        except Exception:
            wrapper_deleted = False

        if not wrapper_deleted:
            try:
                if self._stack.indexOf(widget) >= 0:
                    widget.hide()
                    widget.setParent(None)
                    # 脱父树后 QStackedLayout 通常已自清条目，此兜底防实现差异
                    if self._stack.indexOf(widget) >= 0:
                        self._stack.removeWidget(widget)
            except RuntimeError:
                # wrapper 已被并发析构：Qt 侧条目自清，只走下方簿记收尾
                pass
        self._sync_empty_page()
        self._rebuild_tab_bar()
        # 当前页被移除时 QStackedWidget 已自动切到邻近页，这里同步按钮高亮；
        # 极端情况（空栈）回落第一页
        self.set_current_tab(max(0, self._stack.currentIndex()))
        return True

    def _on_card_tab_close(self, card_id: str) -> None:
        callback = self._card_tabs.get(card_id, {}).get("on_close")
        if callback is None:
            self.card_tab_close_requested.emit(card_id)
        else:
            callback()

    def has_card_tab(self, card_id: str) -> bool:
        return card_id in self._card_tabs

    # ── 页签条构建（内置 + 插件，顺序与 stack 一致） ──

    def _tab_specs(self) -> List[tuple]:
        """页签规格：插件页（按 _page_order）+ 卡片页（顺序与 QStackedWidget 一致）

        ★ 面板**不认任何 page_id 语义**：页与其标签均来自插件注册
        （``register_workbench_tab``），顺序由 ``metadata["order_hint"]`` 决定。
        """
        infos = getattr(self, "_plugin_infos", {})
        specs: List[tuple] = [
            (pid, infos[pid].label if pid in infos and infos[pid].label else pid)
            for pid in getattr(self, "_page_order", [])
        ]
        # 动态卡片 tab 追加在插件页之后（与 stack 追加顺序一致）
        for card_id, entry in self._card_tabs.items():
            specs.append((card_id, entry["label"]))
        return specs

    def _rebuild_tab_bar(self) -> None:
        """按当前插件注册表重建页签条（内置页签在前，插件按注册序在后）

        布局：单行横向滚动，超过可用宽度时由右侧「更多」菜单补充访问。

        ★ specs 未变时跳过重建：页签按钮是 hover/选中动画的载体，切窗换挂
        历史页等高频路径若每次都销毁重建，按钮上的 hover/动画状态全丢，
        且延迟删除的旧按钮在事件循环繁忙期间可能留下残影（用户实测 hover
        混乱残留的主因）。"""
        specs = self._tab_specs()
        spec_ids = [t for t, _ in specs]
        spec_labels = [label for _, label in specs]
        if spec_ids == self._tab_ids and spec_labels == self._tab_labels:
            # 页签集合与标签都未变：仅重算 hover 仲裁（光标下的高亮跟随真实位置）
            # 徽标与页签集合无关（region 条目可单独变化），早退路径同样要刷
            self._apply_badges()
            self._schedule_tab_hover_sync()
            return
        # 重建前收敛在途滑动：stack 可能已被摘离布局，且 index 会变
        self._slide.finish_now()
        while self._tab_bar_layout.count():
            item = self._tab_bar_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                # ★ 先断开父子关系再预约删除：deleteLater 只是延迟销毁，
                # 不 setParent(None) 时旧按钮仍挂 children 链上，事件循环
                # 繁忙期间可能残影（对齐 TasksPage._clear_items 同款教训）
                w.setParent(None)
                w.hide()
                w.deleteLater()
        self._tab_buttons = []
        self._tab_ids = []
        self._tab_labels = []
        for tab_id, label in specs:
            closable = tab_id in self._card_tabs
            btn = CustomTabButton(tab_id, label, self._tab_host, closable=closable, indicator_managed=True)
            btn.clicked.connect(self._on_tab_clicked)
            if closable:
                btn.close_clicked.connect(self._on_card_tab_close)
            self._tab_bar_layout.addWidget(btn)
            self._tab_buttons.append(btn)
            self._tab_ids.append(tab_id)
            self._tab_labels.append(label)
        # 重建后恢复选中态：历史页换挂等触发的重建不能让当前页高亮丢失
        # （按钮全部新建，默认非激活；此前仅 was_current 路径会经
        # set_current_tab 补高亮，其余场景高亮直接丢失）
        cur = self._logical_index
        for i, btn in enumerate(self._tab_buttons):
            btn.set_active(i == cur)
        # 增删 tab 后布局会平移旧 tab：光标静止时 Qt 不补发 enter/leave，需重算。
        self._schedule_tab_hover_sync()
        QTimer.singleShot(0, self._sync_tab_scroll)
        QTimer.singleShot(60, self._delayed_hover_resync)
        self._apply_badges()

    # ── 页签徽标（插件 slot region "workbench:tab"）──

    def _apply_badges(self) -> None:
        """从注册表读徽标条目挂到页签按钮上（幂等，可重复调用）

        条目约定见 ui_slots.BADGE：metadata["tab_id"] 定位页签，payload 三形态
        （str 文本 / QWidget 实例 / 无参工厂），同 tab 多条目时 priority 最高者
        生效（get_region_entries 已按序）。无条目的页签显式清空——徽标撤销后
        不留残影。widget 形态按条目对象身份幂等：同一 SlotEntry 不重复重建。
        """
        from PyQt5.QtWidgets import QWidget

        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry.get_instance()
        top: Dict[str, Any] = {}
        for entry in registry.get_region_entries("workbench:tab"):
            tab_id = str((entry.metadata or {}).get("tab_id") or "")
            if tab_id and tab_id not in top:
                top[tab_id] = entry
        for btn in self._tab_buttons:
            entry = top.get(btn.tab_id)
            if entry is None:
                if btn._badge_text or getattr(btn, "_custom_widget", None) is not None:
                    btn.set_badge("")
                continue
            meta = entry.metadata or {}
            payload = entry.payload
            if isinstance(payload, QWidget):
                if getattr(btn, "_custom_widget", None) is payload:
                    continue  # 同一实例已挂，不重复挂载
                btn.set_widget(payload)
            elif callable(payload) and not isinstance(payload, str):
                if getattr(btn, "_custom_source", None) is entry:
                    continue  # 同一条目的工厂不重复调用
                try:
                    widget = payload()
                except Exception as e:  # noqa: BLE001 - 工厂异常不炸整个页签条
                    logger.warning(f"[WorkbenchBadge] 徽标工厂失败 entry={entry.entry_id}: {e}")
                    continue
                if not isinstance(widget, QWidget):
                    logger.warning(f"[WorkbenchBadge] 工厂未返回 QWidget entry={entry.entry_id}")
                    continue
                btn._custom_source = entry
                btn.set_widget(widget)
            else:
                btn._custom_source = None
                btn.set_badge(str(payload or ""), str(meta.get("tooltip") or ""))

    def _on_badges_changed(self, _payload: Dict[str, Any]) -> None:
        """bus 回调：徽标条目变化 → 重挂（sip 探活防面板已销毁）"""
        try:
            self._tab_buttons  # noqa: B018 - 访问即探活，已销毁抛 RuntimeError
        except RuntimeError:
            return
        self._apply_badges()

    def _unsubscribe_badges(self) -> None:
        from app.core.infra.ui_event_bus import EV_WORKBENCH_BADGES_CHANGED, UIEventBus

        UIEventBus.get_instance().unsubscribe(EV_WORKBENCH_BADGES_CHANGED, self._badges_cb)

    def _on_tabs_changed(self, _payload: Dict[str, Any]) -> None:
        """bus 回调：插件页签注册/卸载 → 重跑 reconcile（sip 探活防面板已销毁）"""
        try:
            self._tab_buttons  # noqa: B018 - 访问即探活，已销毁抛 RuntimeError
        except RuntimeError:
            return
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        self.sync_plugin_pages(UIPluginRegistry.get_instance().get_workbench_tabs())

    def _unsubscribe_tabs(self) -> None:
        from app.core.infra.ui_event_bus import EV_WORKBENCH_TABS_CHANGED, UIEventBus

        UIEventBus.get_instance().unsubscribe(EV_WORKBENCH_TABS_CHANGED, self._tabs_cb)

    def _delayed_hover_resync(self) -> None:
        """重建后布局落定再仲裁一次 hover（sip 探活防面板已销毁）"""
        try:
            self._tab_buttons  # noqa: B018 - 访问即探活，已销毁抛 RuntimeError
        except RuntimeError:
            return
        self._schedule_tab_hover_sync()

    # ── tab hover 仲裁（对齐 CustomTitleBar 的残留修复） ──

    def sync_tab_hover(self) -> None:
        """按光标真实位置重新仲裁 tab hover（自愈入口，可安全重复调用）

        ★ 为什么不能只靠 enter/leave：工作台宽度动画 / splitter 拖拽会让
        tab 在**光标静止**时平移（FlowLayout 右对齐），而 Qt 既不为「被移到
        光标下」的 widget 补发 enterEvent、也不为「被移走」的 widget 补发
        leaveEvent → hover 高亮残留（与标题栏居中 tab 同源，修复方式同款）。"""
        if not self._tab_buttons or not self.isVisible():
            return
        global_pos = QCursor.pos()
        hit_btn = None
        for btn in self._tab_buttons:
            if btn.isVisible() and btn.rect().contains(btn.mapFromGlobal(global_pos)):
                hit_btn = btn
                break
        for btn in self._tab_buttons:
            btn.set_hover(btn is hit_btn)

    def _schedule_tab_hover_sync(self) -> None:
        """合并同一事件循环内的多次重算请求（宽度动画每帧都 resize）"""
        if getattr(self, "_hover_sync_pending", False):
            return
        self._hover_sync_pending = True
        QTimer.singleShot(0, self._run_tab_hover_sync)

    def _run_tab_hover_sync(self) -> None:
        self._hover_sync_pending = False
        self.sync_tab_hover()
        # 显式钉位：show() 首次布局走 QLayout 同步 activate，不产生
        # LayoutRequest，controller 的事件链接不到；showEvent 会调度到这里，
        # 延迟一拍后按钮几何已收敛，能正确落位。与 controller 内建事件链
        # （覆盖后续动态布局）双保险，幂等。
        idx = self._logical_index
        if 0 <= idx < len(self._tab_buttons):
            self._indicator_ctl.move_to(self._tab_buttons[idx].geometry(), animate=False)

    def leaveEvent(self, event) -> None:
        # 鼠标离开面板时兜底清空（动画/其它窗口抢焦点时子 widget 的
        # leaveEvent 不保证到达）
        for btn in self._tab_buttons:
            btn.set_hover(False)
        super().leaveEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_tab_scroll()
        self._schedule_tab_hover_sync()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # show 之前无有效几何，命中测试无意义；首帧布局后补一次
        self._schedule_tab_hover_sync()
        # ★ 残缺 context 自愈补触发：启动早期挂载的插件页可能只拿到残缺
        #   UI context（宿主窗口尚未就绪，如文件树页 project_root 恒空、
        #   工作树页提示未设置工作目录）。sync_plugin_pages 的自愈只在
        #   宿主 refresh_workbench 时驱动；单窗口场景用户不开工作台就
        #   不会触发。面板 show 时补检一次，检出坏页即定向重建。
        try:
            for page_id, widget in self._plugin_widgets.items():
                if self._page_context_incomplete(widget) and hasattr(widget, "set_context"):
                    context = self._build_page_context(self._page_owner.get(page_id, ""))
                    if context.get("backend"):
                        widget.set_context(context)
        except Exception:
            pass

    def _populate_more_menu(self) -> None:
        """重建「更多」菜单，菜单项与当前页签集合保持同步。"""
        tabs = [
            (tab_id, self._tab_labels[index] if index < len(self._tab_labels) else tab_id)
            for index, tab_id in enumerate(self._tab_ids)
        ]
        self._more_tabs_menu.set_tabs(tabs, self.current_tab(), lambda index: self.set_current_tab(index, user=True))

    def _sync_tab_scroll(self) -> None:
        """同步页签内容宽度、溢出按钮和当前页签可见性。"""
        if not hasattr(self, "_tab_host"):
            return
        self._tab_bar_layout.activate()
        hint = self._tab_bar_layout.sizeHint()
        self._tab_host.resize(max(0, hint.width()), self._tab_host.height())
        has_tabs = bool(self._tab_ids)
        self._tab_bar_host.setVisible(has_tabs)
        self._more_tabs_button.setVisible(has_tabs)
        self._tab_bar_host.layout().activate()
        overflow = has_tabs and self._tab_host.width() > self._tab_scroll.viewport().width()
        self._more_tabs_button.setVisible(overflow)
        self._more_tabs_button.setToolTip(f"显示全部页签（{len(self._tab_ids)}）")
        self._tab_bar_host.layout().activate()
        if not overflow:
            self._tab_scroll.horizontalScrollBar().setValue(0)
        index = self.current_tab()
        if 0 <= index < len(self._tab_buttons):
            self._tab_scroll.ensureWidgetVisible(self._tab_buttons[index], 12, 0)
            self._indicator_ctl.move_to(self._tab_buttons[index].geometry(), animate=False)

    def _on_tab_clicked(self, tab_id: str) -> None:
        """页签点击：按 tab_id 定位 stack 索引（与 _tab_ids 顺序一致）"""
        idx = self._tab_id_index(tab_id)
        if idx is not None:
            # user=True：用户主动切换才发射 current_tab_changed → 宿主写页签记忆
            self.set_current_tab(idx, user=True)

    def _tab_id_index(self, tab_id: str) -> Optional[int]:
        # 注意：tab 顺序与 _tab_buttons 一致；与 _stack 顺序也一致（同步添加）
        for i, t in enumerate(self._tab_ids):
            if t == tab_id:
                return i
        return None

    def set_current_tab_by_id(self, tab_id: str, *, user: bool = False) -> bool:
        """按页签 id 切换（通用直达入口：插件命令 / 宿主定向跳转）

        与 ``_on_tab_clicked`` 同一套索引定位逻辑，供工作台页命令
        （``/{page_id}``）与宿主跨模块调用复用。

        Returns:
            True 表示页签存在并已切换；False 表示当前页签集合中无此 id
            （典型场景：插件页尚未注册 / 已被卸载）
        """
        idx = self._tab_id_index(tab_id)
        if idx is None:
            return False
        self.set_current_tab(idx, user=user)
        return True

    def _tab_id_at(self, index: int) -> Optional[str]:
        """按当前页签顺序取 index 对应的 tab_id（越界返回 None）"""
        if 0 <= index < len(self._tab_ids):
            return self._tab_ids[index]
        return None

    # ── 插件页签 reconcile（宿主在 refresh_workbench 时调用） ──

    def sync_plugin_pages(
        self,
        tabs: List[Any],
        force: bool = False,
        force_plugin: str = "",
    ) -> None:
        """按插件注册表 reconcile 工作台页（签名不变则跳过重建）

        ★ 面板对页面**零语义**：不识 page_id、不保留槽位、不内置任何页实现。
        - 顺序：``(metadata["order_hint"], 注册序)``
        - 默认落点：``metadata["default_landing"]`` 标记页，缺省为顺序第一页
        - 未注册任何页时显示空态页（无页签）

        force=True（热重载）：签名不变但实现已变 → 销毁全部插件页强制重建
        （数据由页面自身 ``refresh_data()`` / ``showEvent`` 重新拉取）。

        ★ 精准重建：``force_plugin="<插件名>"`` 只销毁重建**归属该插件**的页，
        其余插件页原样保留。用于「热重载插件 A 时不连带销毁重建 B/C/D 的页」——
        旧行为 force=True 会无差别销毁全部插件页，导致无关插件的页状态
        （滚动位置/展开项/输入草稿）丢失、并造成明显卡顿。

        ★ 判定完全**无状态**：只比对「此刻注册表传入的 tabs」与「此刻已挂载页
        及其记录的归属」，不依赖任何跨调用的历史快照。热重载是异步广播 + 多
        入口 + 可重入的，任何「上一次记录 → 这一次消费」的快照都会与真实时序
        错位（曾导致「有时刷新、有时不刷、卸载后残留旧实例」）。

        Args:
            force_plugin: 需定向重建的**插件名**（不是 page_id）。插件卸载后其
                页已从 tabs 中消失，靠 ``_page_owner`` 就地记账才能定位并销毁。
        """
        raw = list(tabs or [])
        ordered = sorted(
            enumerate(raw),
            key=lambda pair: (int((getattr(pair[1], "metadata", None) or {}).get("order_hint", 0)), pair[0]),
        )
        infos: Dict[str, Any] = {info.page_id: info for _i, info in ordered}
        order: List[str] = [info.page_id for _i, info in ordered]
        sig = tuple((pid, infos[pid].label) for pid in order)

        self._plugin_infos = infos
        self._page_order = order
        self._default_page_id = self._resolve_default_page_id(order, infos)

        # ★ 残缺 context 自愈（插件页通用）：工作台 frame 在 hover 预览期间会被
        #   setParent 到浮层，此时构建出的插件页可能只拿到残缺 UI context
        #   （缺 backend）—— 症状：工作树页空列表、添加/删除/切换全部静默失效。
        #   检出这种坏页时，即便 (page_id,label) 签名未变也强制重建；仅在
        #   「宿主此刻确实能提供 backend」时触发，避免无 backend 的测试/降级
        #   环境下反复销毁重建。
        # ★ 只重建**确实残缺**的页（与 force_plugin 的精准重建同口径）：旧实现
        #   一旦命中就销毁全部插件页，会连带吃掉别的页刚收到的外部投递内容
        #   （如文件树页刚渲染的预览），表现为「首击只开树、再点一次才预览」。
        broken_pages: List[str] = []
        if not force and self._plugin_widgets:
            broken_pages = [
                pid for pid, w in self._plugin_widgets.items() if self._page_context_incomplete(w)
            ]
            if broken_pages:
                try:
                    probe_ctx = self._host_window()._build_ui_context()
                except Exception:
                    probe_ctx = {}
                if not (probe_ctx or {}).get("backend"):
                    broken_pages = []  # 宿主此刻也拿不出 backend：重建无意义

        if force_plugin:
            # 定向重建：销毁归属该插件的全部页（含已从注册表注销的页）。
            # 置空签名使其落到下方常规 reconcile，由 _mount_plugin_page 按新
            # widget_class 重建；被卸载的页则因不在 infos 中而不再重建。
            # 无目标页（首次安装 / 该插件本就没有工作台页）时交给下方 reconcile。
            targets = [pid for pid, owner in self._page_owner.items() if owner == force_plugin]
            if targets:
                self._plugin_sig = None
                for page_id in targets:
                    self._destroy_plugin_page(page_id)
        if force:
            self._plugin_sig = None
            for page_id in list(self._plugin_widgets.keys()):
                self._destroy_plugin_page(page_id)
        elif broken_pages:
            self._plugin_sig = None
            for page_id in broken_pages:
                self._destroy_plugin_page(page_id)
        elif sig == self._plugin_sig and set(order) == set(self._plugin_widgets.keys()):
            # 页集合与 (page_id,label) 签名均未变：只补一次页签条 reconcile
            # （label 未入旧签名时可能残留旧标签；_rebuild_tab_bar 内部再做
            #  id+label 比对，集合未变时仅重算 hover，成本为零）
            self._rebuild_tab_bar()
            return

        # 空态页先对齐（非空时先摘除，避免占用 index 0 干扰下面的重排）
        self._sync_empty_page()
        # 卸载已注销页
        for page_id in list(self._plugin_widgets.keys()):
            if page_id not in infos:
                self._destroy_plugin_page(page_id)
        # 挂载新页 + 按 order 重排 stack
        for index, page_id in enumerate(order):
            if page_id not in self._plugin_widgets:
                self._mount_plugin_page(infos[page_id])
            widget = self._plugin_widgets.get(page_id)
            if widget is None:
                continue
            cur_idx = self._stack.indexOf(widget)
            if cur_idx != index:
                self._stack.removeWidget(widget)
                self._stack.insertWidget(index, widget)
        self._plugin_sig = sig
        current = self._stack.currentIndex()
        self._rebuild_tab_bar()
        if current >= self._stack.count() or current < 0:
            current = 0
        self.set_current_tab(current)

    def _resolve_default_page_id(self, order: List[str], infos: Dict[str, Any]) -> Optional[str]:
        """默认落点页：显式 ``metadata["default_landing"]`` 优先，否则顺序第一页"""
        for pid in order:
            meta = getattr(infos[pid], "metadata", None) or {}
            if meta.get("default_landing"):
                return pid
        return order[0] if order else None

    def default_page_id(self) -> Optional[str]:
        """默认落点页 id（工作台首次打开 / 无页签记忆时使用）"""
        return getattr(self, "_default_page_id", None)

    def apply_default_landing(self) -> bool:
        """切到默认落点页（幂等；未注册页/无此页时返回 False）

        宿主在「当前对话窗口没有页签记忆」时调用：初次打开工作台应落插件声明的
        默认页，而不是依赖 ``_stack.currentIndex()``——插件分批注册与 reconcile
        重排会让当前索引漂移，曾导致首次打开落到非预期页。

        ★ user=False：不发射 current_tab_changed、不写 per-window 记忆，
          用户主动切页后才锁定其选择。
        """
        pid = self._default_page_id
        if pid is None:
            return False
        return self.set_current_tab_by_id(pid)

    def _sync_empty_page(self) -> None:
        """页集合为空时挂上空态页（无页签），非空时移除"""
        empty = self._empty_page
        has_pages = bool(self._page_order or self._card_tabs)
        if not has_pages:
            if self._stack.indexOf(empty) < 0:
                self._stack.addWidget(empty)
        elif self._stack.indexOf(empty) >= 0:
            self._stack.removeWidget(empty)

    def refresh_current_page_data(self) -> None:
        """让当前页自拉数据（插件页可选协议：``refresh_data()``）

        宿主不再为具体页面推送数据（原 ``update_artifacts`` / ``update_project``）：
        页自己从 ``context`` / 活跃窗口取数，宿主只发「刷新」这一个无参指令，
        从而不承载任何页面专属逻辑。
        """
        page = self._stack.currentWidget()
        fn = getattr(page, "refresh_data", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001 — 诊断日志见 except 内
                logger.exception(f"[WorkbenchPanel] 页面数据刷新失败: {type(page).__name__}")

    def _wire_page_signals(self, widget: QWidget) -> None:
        """通用页信号接线：页面若定义 ``workingDirChanged`` 则转发为面板同名信号

        （工作树页切 worktree / 恢复主仓库 / 清除根目录等场景由页面发信号，
        面板只做无差别转发，不识别页面语义。）
        """
        sig = getattr(widget, "workingDirChanged", None)
        if sig is not None and hasattr(sig, "connect"):
            try:
                sig.connect(self.workingDirChanged.emit)
            except Exception:
                logger.exception(f"[WorkbenchPanel] workingDirChanged 接线失败: {type(widget).__name__}")

    def _host_window(self):
        """返回宿主主窗口（TabManagerWindow）

        嵌入式下 parentWidget() 可能只是中间容器（如 #workbenchFrame），
        因此统一上溯到顶层窗口取 UI context。

        ★ 不能用裸 window()：hover 悬浮预览期间工作台 frame 会被 setParent
        到 HoverPreviewOverlay（Qt.Tool 顶层 owned 窗口），此时 panel.window()
        返回的是**浮层**而不是主窗口。浮层没有 _build_ui_context → 插件页拿到
        的 context 只剩最小宿主快照（backend 缺失 → 工作树页空列表、
        添加/删除/切换全部静默失效）。因此这里按"能构建 UI context 的顶层窗口"
        解析：先看缓存宿主，再按 window() → 全部顶层窗口的顺序找第一个具备
        _build_ui_context 的窗口。
        """
        cached = getattr(self, "_host_window_ref", None)
        if cached is not None:
            try:
                if hasattr(cached, "_build_ui_context"):
                    return cached
            except RuntimeError:
                pass  # C++ 对象已销毁
            self._host_window_ref = None

        candidates = []
        try:
            candidates.append(self.window())
        except Exception:
            pass
        try:
            from PyQt5.QtWidgets import QApplication

            candidates.extend(QApplication.topLevelWidgets())
        except Exception:
            pass
        for w in candidates:
            try:
                if w is not None and hasattr(w, "_build_ui_context"):
                    self._host_window_ref = w
                    return w
            except RuntimeError:
                continue  # C++ 对象已销毁
        return candidates[0] if candidates else self.parentWidget()

    def _page_context_incomplete(self, widget: Optional[QWidget]) -> bool:
        """插件页构建时是否只拿到了残缺 UI context（无 backend → 页面无数据源）

        判据看**值**不看键：``_make_page_widget`` 恒以 ``_build_ui_context()``
        的整体结果构造 context，启动早期 backend 尚未就绪时该键存在但值为
        None，只查 ``"backend" in ctx`` 会把「早期坏页」误判为完整，自愈不再
        触发（文件树页 project_root 恒空、工作树页提示未设置工作目录即此分支）。
        """
        ctx = getattr(widget, "_context", None)
        # 老签名插件页没有 _context，不做干预
        if not isinstance(ctx, dict):
            return False
        return not ctx.get("backend")

    # ── 项目 / 工作目录联动（UI 插件可选协议 on_project_changed） ──

    def _subscribe_project_changed(self) -> None:
        """订阅项目 / 工作目录变更：向当前插件页派发

        退订要点：UIEventBus 用 ``is`` 比较回调对象，bound method 每次取值都是
        新对象 —— 必须先把 ``self._on_project_changed_event`` 存进局部变量再
        同时用于 subscribe 与 unsubscribe，否则退订静默失效、留下悬挂回调。
        """
        try:
            from app.core.infra.ui_event_bus import EV_PROJECT_CHANGED, UIEventBus

            bus = UIEventBus.get_instance()
            handler = self._on_project_changed_event
            bus.subscribe(EV_PROJECT_CHANGED, handler)
            self.destroyed.connect(lambda: bus.unsubscribe(EV_PROJECT_CHANGED, handler))
        except Exception as e:
            logger.warning(f"[WorkbenchPanel] 项目变更订阅失败: {e}")

    def _on_project_changed_event(self, payload: dict) -> None:
        """项目 / 工作目录变更：只对当前页派发

        非当前页不派发：用户切到该页时 ``set_current_tab`` →
        ``refresh_current_page_data()`` 会调页面 ``refresh_data()`` 补刷。
        """
        if not is_active_window(payload.get("window_id", "")):
            return
        dispatch_project_changed(
            self._stack.currentWidget(),
            project=payload.get("project", ""),
            workdir=payload.get("workdir", ""),
            window_id=payload.get("window_id", ""),
        )

    def _build_page_context(self, plugin_name: str = "") -> Dict[str, Any]:
        """页面创建、补注和后续操作都从当前宿主取得该插件的上下文。"""
        from app.plugins.registries.ui_plugin_registry import callback_context

        def current_context() -> Dict[str, Any]:
            win = self._host_window()
            if win is None or not hasattr(win, "_build_ui_context"):
                return {}
            context = win._build_ui_context()
            # 顶层工作台委托当前聊天页提供上下文，能力池也须绑定该页的窗口。
            owner = context.get("main_widget") or win
            return callback_context(plugin_name, owner, context) if plugin_name else context

        try:
            context = current_context()
        except Exception:
            context = {}
        return {**context, "context_provider": current_context}

    def _make_page_widget(self, info: Any) -> Optional[QWidget]:
        context = self._build_page_context(getattr(info, "plugin_name", ""))
        try:
            widget = info.widget_class(parent=self._stack, context=context)
        except TypeError:
            widget = info.widget_class(parent=self._stack)
        return widget if isinstance(widget, QWidget) else None

    def _mount_plugin_page(self, info: Any) -> None:
        """构建并挂载插件页 widget（构造 parent + context，兼容无 context 的老签名）"""
        widget = self._make_page_widget(info)
        if widget is None:
            return
        self._stack.addWidget(widget)
        self._plugin_widgets[info.page_id] = widget
        self._page_owner[info.page_id] = getattr(info, "plugin_name", "") or ""
        # 挂载点补刷：页面构造可能早于主题应用（启动期插件加载先于 Colors 就绪），
        # 构造期固化的 QSS 是旧主题色；此后无人再通知它。
        # 刷完记纪元，切页补刷时不会对同一页白刷第二遍。
        from app.utils.theme_style import ensure_theme_fresh

        ensure_theme_fresh(widget)
        # 通用信号接线（页面若定义 workingDirChanged 则转发为面板同名信号）
        self._wire_page_signals(widget)

    def _destroy_plugin_page(self, page_id: str) -> None:
        """销毁插件页 widget（显式隐藏 + 移除布局，避免残影）"""
        widget = self._plugin_widgets.pop(page_id, None)
        self._page_owner.pop(page_id, None)
        if widget is not None:
            widget.hide()
            self._stack.removeWidget(widget)
            widget.deleteLater()

    # ── 页签 ──

    def set_current_tab(self, index: int, *, user: bool = False) -> None:
        """切换页签

        user=True 表示用户主动切换（页签点击 / 定向入口），仅此路径发射
        current_tab_changed 驱动宿主写入 per-window 页签记忆；程序化切换
        （切窗恢复 saved）不发射，避免污染活跃窗口记忆。

        ★ 越界保护：按窗口记忆恢复的页签可能已被卸载（卡片 tab 关闭 / 插件
        卸载）。此时 setCurrentIndex 是空操作而下方按钮循环会把全部按钮置
        非激活 —— 「tab 选中丢失」根因。越界时不强行跳页，仅把按钮高亮与
        stack 当前页重新对齐。

        ★ 切页后统一触发当前页 ``refresh_data()``（通用自拉，见
        ``refresh_current_page_data``）：宿主不识别页面语义，页面自己决定
        要不要重建（如历史页按数据签名跳过、按子页签分流）。

        ★ 「当前页」以 ``_logical_index`` 为准，不看 ``_stack.currentIndex()``：
        滑动段1 阶段 stack 仍是旧页，读实际页会误判 changed、把胶囊目标钉回。
        """
        if index < 0 or index >= self._stack.count():
            index = self._stack.currentIndex()
        prev_idx = self._logical_index if 0 <= self._logical_index < self._stack.count() else self._stack.currentIndex()
        changed = index != prev_idx
        # 长条模型滑动切页：方向 = 目标页在 tab 条中的左右位置差（用户点击才动画，
        # 程序化切换如切窗恢复直接落位不闪）。重活（refresh_data）放在段间回调，
        # 与新页首帧一起在画外完成，滑动过程中无卡顿。
        direction = 0
        if user and changed:
            direction = 1 if index > prev_idx else -1
        switched = False
        if direction != 0:
            switched = self._slide.switch(index, direction, on_switched=self.refresh_current_page_data)
        if not switched:
            self._slide.finish_now()
            self._stack.setCurrentIndex(index)
        # 逻辑选中先于高亮/胶囊写入：两者都读它，且滑动段1 stack 仍是旧页
        self._logical_index = index
        for i, btn in enumerate(self._tab_buttons):
            btn.set_active(i == index)
        # 滑动指示器：用户点击切换时滑过去；程序性切换（切窗恢复 saved）瞬移落位
        if 0 <= index < len(self._tab_buttons):
            self._indicator_ctl.move_to(self._tab_buttons[index].geometry(), animate=user)
        QTimer.singleShot(0, self._sync_tab_scroll)
        # 通知宿主记录（当前页签按对话窗口独立记忆，见 TabManagerWindow 回调）
        if user:
            self.current_tab_changed.emit(index)
        if changed and not switched:
            self.refresh_current_page_data()
        # 切页补刷外观：目标页在主题切换期间是隐藏的（只置脏没刷），
        # 这里补到当前纪元。用 widget(index) 取目标页而非 currentWidget()：
        # 滑动段1 期间 stack 仍是旧页，取 currentWidget 会刷错页。
        try:
            from app.utils.theme_style import ensure_theme_fresh

            ensure_theme_fresh(self._stack.widget(index))
        except RuntimeError:
            pass

    def current_tab(self) -> int:
        """当前页签索引（滑动段1 期间即目标页，跟随用户点击而非 stack 实际页）"""
        if 0 <= self._logical_index < self._stack.count():
            return self._logical_index
        return self._stack.currentIndex()

    def current_tab_id(self) -> Optional[str]:
        """当前页签 id（越界/空页签返回 None）

        历史会话页等**插件页**的位置由注册序决定，宿主不应假设 index，
        一律用本方法 + ``set_current_tab_by_id`` 按 id 定位。
        """
        return self._tab_id_at(self.current_tab())

    def get_plugin_page(self, page_id: str) -> Optional[QWidget]:
        """按 page_id 取已挂载的插件页实例（未挂载 / 已销毁返回 None）

        供宿主与其它插件定向投递（如把某文件交给文件树页预览）：调用前须
        保证页已 reconcile（``refresh_workbench`` 或 ``sync_plugin_pages``），
        否则页尚未构建。外部不要直接摸 ``_plugin_widgets``。
        """
        widget = self._plugin_widgets.get(page_id)
        if widget is None:
            return None
        try:
            from PyQt5 import sip

            if sip.isdeleted(widget):
                return None
        except Exception:
            pass
        return widget

    # ── 主题 ──

    def refresh_style(self) -> None:
        Colors.refresh()
        # 嵌入式：背景透明（由外层 #workbenchFrame 圆角矩形容器提供背景）
        self.setStyleSheet(
            "QWidget#workbenchPanel { background: transparent; border: none; }"
            " QWidget#workbenchTabBarHost, QScrollArea#workbenchTabScroll { background: transparent; border: none; }"
            f" QToolButton#moreTabsButton {{ color: {Colors.TEXT_SECONDARY}; background: transparent; border: 1px solid transparent;"
            f" border-radius: 6px; padding: 0; }}"
            f" QToolButton#moreTabsButton:hover, QToolButton#moreTabsButton:pressed {{ color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG}; }}"
            " QToolButton#moreTabsButton::menu-indicator { image: none; width: 0; }"
        )
        self._more_tabs_menu.setStyleSheet(
            f"QMenu#workbenchMoreTabsMenu {{ background: {Colors.CONTENT_BG}; border: 1px solid {Colors.BORDER};"
            " border-radius: 10px; padding: 6px; }"
            " QScrollArea#workbenchMoreTabsScroll, QWidget#workbenchMoreTabsContent { background: transparent; border: none; }"
            f" QToolButton#workbenchMoreTabsItem {{ color: {Colors.TEXT_PRIMARY}; background: transparent; border: none;"
            " border-radius: 5px; text-align: left; padding: 5px 10px; }"
            f" QToolButton#workbenchMoreTabsItem:hover {{ background: {Colors.HOVER_BG}; }}"
            f" QToolButton#workbenchMoreTabsItem[selected=\"true\"] {{ font-weight: 600; }}"
            f" QScrollBar:vertical {{ width: 6px; background: transparent; margin: 3px 1px; }}"
            f" QScrollBar::handle:vertical {{ background: {Colors.BORDER}; border-radius: 3px; min-height: 22px; }}"
            " QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
        )
        from qfluentwidgets import FluentIcon

        self._more_tabs_button.setIcon(FluentIcon.MORE.icon(color=qcolor_from_token(Colors.TEXT_SECONDARY)))
        self._more_tabs_button.setIconSize(QSize(14, 14))
        self._empty_page.refresh_style()
        for btn in self._tab_buttons:
            btn.refresh_style()
        from app.utils.theme_style import refresh_page_theme

        for widget in self._plugin_widgets.values():
            refresh_page_theme(widget)
        for entry in self._card_tabs.values():
            widget = entry.get("widget")
            if widget is not None:
                refresh_page_theme(widget)

    def refresh_theme(self) -> None:
        """ThemeManager 协议入口（dispatch_refresh 只认 refresh_theme）

        ★ 此前只实现 refresh_style：register_refresh_target 注册了本面板，
        但 dispatch 的 hasattr(widget, "refresh_theme") 探测落空 → 静默跳过，
        主题切换时整面板（含工作树/文件树插件页）都不刷新。
        """
        self.refresh_style()
