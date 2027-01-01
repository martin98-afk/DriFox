# -*- coding: utf-8 -*-
"""
右侧工作台（WorkbenchPanel）— 浏览器式页签 + 开始页

形态：TabManagerWindow splitter 的第三格（左 #tabFrame | 中 #chatFrame |
右 #workbenchFrame），外层套同款圆角矩形容器。

页签模型（浏览器式）：
- 面板初始就有一个「开始页」页签（Web 开始页，见 workbench_start_page.py）；
- 插件页由插件通过
  ``UIPluginRegistry.register_workbench_tab(plugin_name, page_id, label, widget_class, metadata=...)``
  注册 —— 注册只进入开始页的插件清单，**不再默认全部铺成页签**；
- 从开始页点插件：直接加载到当前开始页页签（原位变身为插件页，不新开 tab）；
- 页签行尾 ``+`` 新建一个开始页；每个页签都可关闭，关掉最后一个内容页回落新开始页，
  只剩开始页页签时关闭它则收起右侧边栏（再次展开仍从开始页落点恢复）；
- 右侧容器卡片（``register_floating_card(container="right")``）经 open_card_tab
  打开：当前是开始页时同样原位加载，否则追加新页签。

页签一律按 **tab_id** 定位（``set_current_tab_by_id`` / ``current_tab_id``）：
开始页 ``start-<n>`` / 插件页 page_id / 卡片页 card_id。tab 顺序即
``_tab_order``（与 stack 的 widget 顺序严格一致），不再按 order_hint 排序。

数据由页面**自拉**：面板只提供无参 ``refresh_current_page_data()``（切页 /
refresh_workbench 时调用），页面自行实现可选协议 ``refresh_data()`` 从
``context`` / 活跃窗口取数 —— 面板不承载任何页面专属逻辑、不持有 backend 引用。
"""

import base64
import stat
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from PyQt5 import sip
from PyQt5.QtCore import (
    QEvent,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import QCursor, QFont, QFontMetrics, QIcon
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from ..utils import project_changed
from ..utils.design_tokens import Animations, Colors, font_size_css, qcolor_from_token
from ..utils.motion import HorizontalWheelMotion, retarget
from ..utils.render_cache import render_cache
from ..utils.appearance import get_font_family_css
from ..utils.app_icon import AppIcon
from loguru import logger
from .choice_list import ChoiceList, ChoiceSearch
from .custom_title_bar import CustomTabButton, TabIndicatorController
from .slide_tab_animator import SlideTabAnimator
from .workbench_start_page import (
    WorkbenchStartPage,
    clear_prefs as _clear_start_prefs,
    load_prefs as _load_start_prefs,
    remember_plugin,
    save_prefs as _save_start_prefs,
)

# ── 尺寸常量 ──
PANEL_WIDTH_DEFAULT = 480  # 默认宽度（splitter 初始分配用）
PANEL_WIDTH_MIN = 320  # 拖拽最小宽
PANEL_WIDTH_MAX = 820  # 拖拽最大宽
TAB_MAX_WIDTH = 160  # 页签按钮最大宽（超长标题省略，完整文案走 tooltip）

# 开始页页签的标签与 tab_id 前缀（开始页 tab_id = f"start-{n}"）
_START_TAB_LABEL = "开始页"
_START_TAB_PREFIX = "start-"

# 常见图标使用标准 MIME，避免首次绘制工作台时同步枚举 Windows 注册表。
_ICON_TYPES = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


@render_cache(maxsize=256, max_bytes=2 * 1024 * 1024)
def _icon_uri(path: str, mtime_ns: int, size: int, inode: int) -> str:
    file = Path(path)
    mime = _ICON_TYPES.get(file.suffix.lower())
    if not mime:
        import mimetypes

        mime = mimetypes.guess_type(file.name)[0] or "image/svg+xml"
    return f"data:{mime};base64," + base64.b64encode(file.read_bytes()).decode("ascii")


def _read_icon_uri(path: Any) -> str:
    """插件图标文件 → data URI（读取失败返回空串）"""
    try:
        p = Path(str(path))
        stamp = p.stat()
        if not stat.S_ISREG(stamp.st_mode):
            return ""
        return _icon_uri(str(p), stamp.st_mtime_ns, stamp.st_size, stamp.st_ino)
    except Exception:  # noqa: BLE001 - 图标缺失不阻断开始页
        return ""


def _plugin_icon_uris(plugin_name: str) -> Tuple[bool, str, str, bool]:
    """插件图标（浅色 / 深色 data URI）。

    返回 (has_icon, light, dark, invert)：深浅图标同源文件时 invert=True，
    JS 在深色主题下给图标反色（否则黑色图标在深色底上看不清）。
    """
    if not plugin_name:
        return False, "", "", False
    try:
        from ..dependencies import plugin_catalog

        info = plugin_catalog.get_plugin(plugin_name)
    except Exception:  # noqa: BLE001
        info = None
    if info is None:
        return False, "", "", False
    try:
        cfg = info.icon_config or {}
    except Exception:  # noqa: BLE001
        cfg = {}
    light_path = cfg.get("light") or cfg.get("dark") or ""
    dark_path = cfg.get("dark") or cfg.get("light") or ""
    light = _read_icon_uri(light_path)
    dark = light if light_path == dark_path else _read_icon_uri(dark_path)
    if not light and not dark:
        return False, "", "", False
    if not light:
        light = dark
    if not dark:
        dark = light
    invert = str(light_path) == str(dark_path)
    return True, light, dark, invert


@lru_cache(maxsize=96)
def _file_icon(path: str, mtime_ns: int, size: int) -> QIcon:
    # 同一文件每次构造 QIcon 都会生成不同的 cacheKey，导致整行被误判为换图。
    return QIcon(path)


def _plugin_icon_qicon(plugin_name: str) -> QIcon:
    """插件图标（按当前主题取 light/dark）→ QIcon；不可用返回空 QIcon"""
    if not plugin_name:
        return QIcon()
    try:
        from ..dependencies import plugin_catalog
        from ..utils.theme_manager import theme_manager

        info = plugin_catalog.get_plugin(plugin_name)
        cfg = (info.icon_config if info is not None else None) or {}
        theme = "light" if theme_manager.is_light_theme() else "dark"
        path = cfg.get(theme) or cfg.get("light") or cfg.get("dark") or ""
        if not path:
            return QIcon()
        stat = Path(path).stat()
        return _file_icon(str(path), stat.st_mtime_ns, stat.st_size)
    except Exception:  # noqa: BLE001
        return QIcon()


class _TabScrollArea(QScrollArea):
    """工作台页签的单行滚动容器。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._glide = HorizontalWheelMotion(self)

    def stop_glide(self):
        self._glide.stop()

    def hideEvent(self, event):
        self.stop_glide()
        super().hideEvent(event)

    def wheelEvent(self, event) -> None:
        if not self._glide.handle_wheel(event):
            super().wheelEvent(event)


class _WorkbenchTabMenu(QMenu):
    """圆角、可滚动的页签菜单，弹出时限制在主窗口客户区内。"""

    _ITEM_HEIGHT = 32
    _ITEM_PADDING_X = 10
    _CHECK_SPACING = 6
    _MIN_WIDTH = 132
    _MAX_WIDTH = 230

    def __init__(self, parent: QWidget, bounds_widget: QWidget):
        super().__init__(parent)
        self._bounds_widget = bounds_widget
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        self._panel = QWidget(self)
        layout = QVBoxLayout(self._panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self._search = ChoiceSearch("搜索页签", self._panel)
        self._search.hide()
        self._search.textChanged.connect(self._filter_tabs)
        self._search.returnPressed.connect(lambda: self._choose(self._list.currentItem()))
        self._search.installEventFilter(self)
        layout.addWidget(self._search)
        self._list = ChoiceList(self._panel, checked_role=Qt.UserRole + 1)
        layout.addWidget(self._list)
        self._empty = QLabel("没有匹配的页签\n按 Esc 清空搜索", self._list)
        self._empty.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._empty.setAlignment(Qt.AlignCenter)
        self._empty.hide()
        self._list.setObjectName("workbenchMoreTabsScroll")
        self._list.setAccessibleName("工作台页签")
        self._list.setFrameShape(QFrame.NoFrame)
        self._list.setTextElideMode(Qt.ElideRight)
        self._list.setIconSize(QSize(14, 14))
        self._list.itemClicked.connect(self._choose)
        self._list.itemActivated.connect(self._choose)
        self._list.installEventFilter(self)
        self._on_selected = None
        self._tabs: list[tuple[str, str]] = []
        self._metrics_key: tuple[str, int] | None = None
        self._widths: dict[str, int] = {}
        self._checked = -1
        self._label_width = 0
        action = QWidgetAction(self)
        action.setDefaultWidget(self._panel)
        self.addAction(action)

    def _window_bounds(self) -> QRect:
        host = self._bounds_widget.window()
        origin = host.mapToGlobal(QPoint(0, 0))
        bounds = QRect(origin, host.size())
        bounds.adjust(8, 8, -8, -8)
        return bounds

    def set_tabs(self, tabs: list[tuple[str, str]], current_index: int, on_selected: Callable[[str], None]) -> None:
        """只存储标题和稳定 ID，滚动时由 Qt 绘制可见行。"""
        self._on_selected = on_selected
        rows = self._list
        # 先清除上一次过滤留下的隐藏行，再按新顺序更新标题和勾选。
        self._search.clear()
        rows.ensurePolished()
        font = rows.font()
        metrics_key = (font.key(), rows.logicalDpiY())
        font.setBold(True)
        bold = QFontMetrics(font, rows)
        height = max(self._ITEM_HEIGHT, bold.height() + 10)
        bounds = self._window_bounds()
        max_width = max(1, min(self._MAX_WIDTH, bounds.width() - 20))
        # 菜单关闭后仍保留行和当前标题宽度。字体变化时重新测量。
        if self._tabs != tabs or self._metrics_key != metrics_key:
            if self._metrics_key != metrics_key:
                self._widths.clear()
                self._metrics_key = metrics_key
                self._tabs = []
                rows.clear()
                self._checked = -1
            self._sync_rows(tabs, height)
        # 键盘光标可能已移动但未确认，勾选状态以实际打开的页签为准。
        if self._checked != current_index:
            previous = rows.item(self._checked)
            if previous is not None:
                previous.setData(rows.checked_role, None)
                previous.setData(Qt.FontRole, None)
            current = rows.item(current_index)
            if current is not None:
                current.setData(rows.checked_role, True)
                current.setFont(font)
            self._checked = current_index
        width = self._label_width
        if width < max_width and 0 <= current_index < len(tabs):
            width = max(width, bold.horizontalAdvance(tabs[current_index][1]))
        full_height = max(1, height * len(tabs))
        available = max(1, bounds.height() - 20)
        header = self._search.height() + 4
        searchable = len(tabs) > 8 and available >= header + height * 2 and max_width >= 150
        self._search.setVisible(searchable)
        if searchable:
            available = min(10, (available - header) // height) * height
            self._search.set_match_count(len(tabs), len(tabs))
        gutter = 8 if full_height > available else 0
        width += rows.iconSize().width() + self._CHECK_SPACING + 2 * self._ITEM_PADDING_X + gutter
        width = min(max_width, self._MAX_WIDTH if searchable else max(width, self._MIN_WIDTH))
        rows.setFixedSize(width, min(available, full_height))
        self._panel.setFixedSize(width, rows.height() + (header if searchable else 0))
        rows.setCurrentRow(max(0, current_index))
        self.setMaximumSize(bounds.size())

    def _sync_rows(self, tabs: list[tuple[str, str]], height: int) -> None:
        """只更新变化的行，保留弹出时的稳定 ID 快照。"""
        rows = self._list
        if self._checked >= len(tabs):
            self._checked = -1
        if rows.count() > len(tabs):
            rows.model().removeRows(len(tabs), rows.count() - len(tabs))
        normal = rows.fontMetrics()
        widths: dict[str, int] = {}
        width = 0
        for index, (tab_id, label) in enumerate(tabs):
            if index >= len(self._tabs):
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, tab_id)
                item.setToolTip(label)
                item.setSizeHint(QSize(0, height))
                rows.addItem(item)
            elif self._tabs[index] != (tab_id, label):
                item = rows.item(index)
                assert item is not None
                item.setText(label)
                item.setData(Qt.UserRole, tab_id)
                item.setToolTip(label)
            if width < self._MAX_WIDTH:
                measured = self._widths.get(label)
                widths[label] = measured if measured is not None else normal.horizontalAdvance(label)
                width = max(width, widths[label])
        self._tabs = list(tabs)
        self._widths = widths
        self._label_width = width

    def _filter_tabs(self, query: str) -> None:
        rows = self._list
        count = rows.filter_rows(query)
        rows.return_hint = bool(count and query.strip())
        self._search.set_match_count(count, rows.count())
        # 列表占位不变，输入时光标和菜单锚点都不随结果数量跳动。
        if not count:
            self._empty.setGeometry(rows.rect())
            self._empty.raise_()
        self._empty.setVisible(not count)
        if count:
            rows.scrollToItem(rows.currentItem(), rows.PositionAtCenter)

    def _choose(self, item: QListWidgetItem | None) -> None:
        if not self.isVisible() or item is None or item.isHidden():
            return
        # 菜单展开期间，插件也可能关闭或重排页签。
        tab_id = item.data(Qt.UserRole)
        callback = self._on_selected
        self.hide()
        if callback is not None:
            callback(tab_id)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_search", None) and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Down, Qt.Key_Up, Qt.Key_PageDown, Qt.Key_PageUp, Qt.Key_Escape):
                self.keyPressEvent(event)
                return True
        if obj is getattr(self, "_list", None) and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Escape, Qt.Key_Enter, Qt.Key_Return, Qt.Key_Space):
                self.keyPressEvent(event)
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self._search.text():
            self._search.clear()
            self._search.setFocus(Qt.OtherFocusReason)
        elif event.key() in (Qt.Key_Enter, Qt.Key_Return, Qt.Key_Space):
            self._choose(self._list.currentItem())
        elif event.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_PageUp, Qt.Key_PageDown, Qt.Key_Home, Qt.Key_End):
            # 首尾行没有下一项时，忽略的按键不能再次冒泡回菜单。
            self._list.keyPressEvent(event)
            event.accept()
        else:
            super().keyPressEvent(event)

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
        if not self._search.isHidden():
            self._search.setFocus(Qt.PopupFocusReason)
        if self._list.currentItem() is not None:
            self._list.scrollToItem(self._list.currentItem(), self._list.PositionAtCenter)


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
    # 用户关闭最后一个内容页签（只剩开始页）：宿主据此自动收起自动展开的工作台
    tabs_exhausted = pyqtSignal()
    # 用户主动点内容页签/开始页条目：宿主据此把自动展开转为手动使用
    user_content_requested = pyqtSignal()
    # 双击页签：宿主据此切换工作台撑满/退出撑满（替代标题栏全屏按钮）
    tab_double_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("workbenchPanel")
        # 嵌入式：宽度交给外层 splitter 拖拽，这里只给 min/max 约束
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumWidth(PANEL_WIDTH_MIN)
        self.setMaximumWidth(PANEL_WIDTH_MAX)

        # 任务区已迁至消息卡片内嵌看板（见 plugins/system-core/ui/todo_panel.py），
        # 面板不再有下半区：内容栈直接吃满整个面板。
        # 插件页账本（由插件注册表 reconcile，见 sync_plugin_pages）
        # ★ 面板不认任何 page_id 语义、不保留槽位：注册只进入开始页的插件清单
        #   （默认顺序 = (order_hint, 注册序)），不再默认铺成页签。
        self._page_order: List[str] = []
        # 动态卡片 tab（right 容器 UI 插件卡片，见 open_card_tab）
        # {card_id: {"label": str, "widget": QWidget}}；widget 生命周期归 registry 管
        self._card_tabs: Dict[str, Dict[str, Any]] = {}
        # 开始页 tab：{tab_id: WorkbenchStartPage}；tab_id = f"start-{n}"
        self._start_tabs: Dict[str, QWidget] = {}
        self._start_seq: int = 0
        # 页签顺序（tab_id 列表）= QStackedWidget 里 widget 的顺序：
        # 开始页 start-N / 插件页 page_id / 卡片页 card_id 共用同一命名空间
        self._tab_order: List[str] = []
        self._batching_tabs = False
        self._pending_tab_rebuild: Optional[bool] = None
        # 只在创建时绑定来源。切换、重排、更新标题都不能改写这层关系。
        self._tab_openers: Dict[str, str] = {}
        # per-对话标签页（window_id）独立的页签集合：
        # {scope: {"plugins": [page_id...], "has_start": bool}}，卡片页签由 registry 的 per-tab 投影另管
        self._scope_tabs: Dict[str, Dict[str, Any]] = {}
        self._scope: Optional[str] = None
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
        tab_bar = QHBoxLayout(self._tab_bar_host)
        # 顶 5：28px 页签落在 38px 标题行内，与右上悬浮按钮（y=5..33）同排同中线
        tab_bar.setContentsMargins(10, 5, 8, 0)
        tab_bar.setSpacing(4)

        self._install_chat_tab()
        self._install_chat_exit()

        self._tab_scroll = _TabScrollArea(self._tab_bar_host)
        self._tab_scroll.setObjectName("workbenchTabScroll")
        self._tab_scroll.setFrameShape(QScrollArea.NoFrame)
        self._tab_scroll.setWidgetResizable(False)
        self._tab_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._tab_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._tab_scroll.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._tab_scroll.setFocusPolicy(Qt.NoFocus)
        self._tab_scroll.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._tab_host = QWidget(self._tab_scroll)
        self._tab_host.setObjectName("workbenchTabContent")
        self._tab_host.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._tab_host.setFixedHeight(CustomTabButton.MAC_HEIGHT)
        self._tab_bar_layout = QHBoxLayout(self._tab_host)
        self._tab_bar_layout.setContentsMargins(0, 0, 0, 0)
        self._tab_bar_layout.setSpacing(2)
        # 页签拖拽排序：拖动时显示插入指示条，松手后只移动被拖动的页签。
        self._tab_drag: Optional[Dict[str, Any]] = None
        # 批量恢复页签或同一轮增删后选中，只给最后的布局安排一次滚动定位。
        self._tab_scroll_timer = QTimer(self)
        self._tab_scroll_timer.setSingleShot(True)
        self._tab_scroll_timer.timeout.connect(self._sync_tab_scroll)
        self._tab_hover_timer = QTimer(self)
        self._tab_hover_timer.setSingleShot(True)
        self._tab_hover_timer.timeout.connect(self._schedule_tab_hover_sync)
        self._tab_drop_indicator = QFrame(self._tab_host)
        self._tab_drop_indicator.setObjectName("workbenchTabDropIndicator")
        self._tab_drop_indicator.setFixedWidth(3)
        self._tab_drop_indicator.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._drag_scroll = QTimer(self)
        self._drag_scroll.setTimerType(Qt.PreciseTimer)
        self._drag_scroll.setInterval(16)
        self._drag_scroll.timeout.connect(self._scroll_drag_edge)
        self._tab_shift = QVariantAnimation(self)
        self._tab_shift.valueChanged.connect(self._move_drag_tabs)
        self._drop_motion = QVariantAnimation(self)
        self._drop_motion.valueChanged.connect(self._move_drop_indicator)
        self._tab_drop_indicator.setStyleSheet(
            f"background-color: {Colors.TEXT_ACCENT}; border-radius: 1px;"
        )
        self._tab_drop_indicator.hide()
        self._tab_scroll.setWidget(self._tab_host)
        self._tab_scroll.viewport().setAutoFillBackground(False)
        self._tab_host.setAutoFillBackground(False)
        self._tab_scroll.setFixedHeight(CustomTabButton.MAC_HEIGHT)
        self._tab_scroll.horizontalScrollBar().valueChanged.connect(self._schedule_tab_hover_sync)
        tab_bar.addWidget(self._tab_scroll)

        # 新建开始页（浏览器式「+」）：位于页签滚动区与「更多」之间
        self._new_tab_button = QToolButton(self._tab_bar_host)
        self._new_tab_button.setObjectName("newWorkbenchTabButton")
        self._new_tab_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self._new_tab_button.setFixedSize(30, CustomTabButton.MAC_HEIGHT)
        self._new_tab_button.setToolTip("新建开始页")
        self._new_tab_button.setAccessibleName("新建开始页")
        self._new_tab_button.clicked.connect(self._on_new_tab_button)
        tab_bar.addWidget(self._new_tab_button)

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
        self._more_tabs_menu.aboutToShow.connect(self._populate_more_menu)
        self._more_tabs_button.setMenu(self._more_tabs_menu)
        self._more_tabs_button.hide()
        tab_bar.addWidget(self._more_tabs_button)
        # 剩余空间交给 stretch：「+」紧跟最右侧页签（页签少时不贴行末）
        tab_bar.addStretch(1)
        root.addWidget(self._tab_bar_host)
        # 拖动时只展示插入位置，屏蔽布局变化引发的延迟选中胶囊校正。
        self._indicator_ctl = TabIndicatorController(
            self._tab_host,
            self,
            self._active_tab_geometry,
        )
        self._indicator_ctl.indicator.set_accent_tint(True)
        self._indicator_ctl.indicator.set_radius(8)
        self._indicator_ctl.indicator.ALPHA_ACTIVE = 0.12
        # ── 主体：内容栈容器（tab 条已上移至面板顶部，这里只剩 stack）──
        self._bottom = QWidget(self)
        self._bottom_layout = QVBoxLayout(self._bottom)
        self._bottom_layout.setContentsMargins(0, 0, 0, 0)
        self._bottom_layout.setSpacing(4)
        self._tab_buttons: List[CustomTabButton] = []
        self._tab_ids: List[str] = []
        self._tab_labels: List[str] = []  # 与 _tab_ids 平行，供 _rebuild_tab_bar 标签变更判定
        self._tab_icons: List[int] = []  # 与 _tab_ids 平行：图标 cacheKey，图标变化时刷新图标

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

        root.addWidget(self._bottom, 1)

        # 插件页签：{page_id: widget}，按注册表 reconcile（见 sync_plugin_pages）
        self._plugin_widgets: Dict[str, QWidget] = {}
        # {page_id: 归属插件名}。热重载精准重建用：面板销毁页时需要知道「这页
        # 属于谁」，而卸载后该页已从注册表消失，届时查不到归属——必须就地记账。
        self._page_owner: Dict[str, str] = {}
        self._plugin_infos: Dict[str, Any] = {}

        self._rebuild_tab_bar()
        # 初始即一个「开始页」页签（浏览器式落地页）：注册的插件不再默认铺成页签
        self.open_start_tab(activate=True)
        self.refresh_style()
        self._subscribe_events()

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
        self._end_tab_gesture()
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
        return self.isVisible() or (self._chat_active and self._tab_bar_host.isVisible())

    # ── 页签模型（开始页 / 插件页 / 卡片页共用同一 _tab_order）──

    def _remove_widget_from_stack(self, widget: QWidget) -> None:
        """摘出内容栈：先 hide + 脱父树再 removeWidget（防 WebEngine 类可见态摘除崩溃）"""
        # 🛡️ 热重载防崩（2026-11-03 crash_20261103_152810）：含 QWebEngineView 的
        # 页面在可见态被 removeWidget 摘出栈，会同步触发 Chromium 绑定层销毁链
        # （Qt5WebEngineWidgets.dll 经 ctypes/libffi 读 0x0 → ACCESS_VIOLATION）。
        # 摘除前先 hide + 脱父树收敛可见性/父子链，再摘出栈；sip 已标记 deleted
        # 的 wrapper 跳过全部 Qt 侧操作（C++ 析构时 QStackedLayout 自清条目）。
        if sip.isdeleted(widget):
            return
        try:
            if self._stack.indexOf(widget) >= 0:
                widget.hide()
                widget.setParent(None)
                # 脱父树后 QStackedLayout 通常已自清条目，此兜底防实现差异
                if self._stack.indexOf(widget) >= 0:
                    self._stack.removeWidget(widget)
        except RuntimeError:
            # wrapper 已被并发析构：Qt 侧条目自清，只走上方簿记收尾
            pass

    @contextmanager
    def batch_tab_updates(self):
        """切会话或卸载时即时维护页面栈和选中索引，整批结束后只同步一次页签条。"""
        if self._batching_tabs:
            yield
            return
        self._batching_tabs = True
        try:
            yield
        finally:
            self._batching_tabs = False
            force = self._pending_tab_rebuild
            self._pending_tab_rebuild = None
            if force is not None:
                self._rebuild_tab_bar(force=force)
                if self._tab_order:
                    self.set_current_tab(max(0, min(self._logical_index, len(self._tab_order) - 1)))

    def _finalize_tab_removal(self, removed_id: str, *, user: bool = False) -> None:
        """页面摘出后统一更新顺序、来源和选中项。关闭后台页不改变选中页。"""
        try:
            removed_idx = self._tab_order.index(removed_id)
        except ValueError:
            self._rebuild_tab_bar()
            return
        self._tab_order.pop(removed_idx)
        opener = self._tab_openers.pop(removed_id, None)
        # 中间一层先被关闭，子页继承它的来源，不再指向将来同名的新页。
        for child, parent in list(self._tab_openers.items()):
            if parent == removed_id:
                if opener is None:
                    del self._tab_openers[child]
                else:
                    self._tab_openers[child] = opener
        if not self._tab_order:
            self.open_start_tab(activate=not self._chat_active and (user or not self._batching_tabs))
            if user:
                self.tabs_exhausted.emit()
            return
        old_cur = self._logical_index
        if old_cur < 0:
            target = 0
        elif removed_idx == old_cur and opener and opener in self._tab_order:
            target = self._tab_order.index(opener)
        elif removed_idx == old_cur:
            target = min(removed_idx, len(self._tab_order) - 1)
        elif removed_idx < old_cur:
            target = old_cur - 1
        else:
            target = old_cur
        target = max(0, min(target, len(self._tab_order) - 1))
        was_current = removed_idx == old_cur
        self._logical_index = target
        self._rebuild_tab_bar()
        if self._batching_tabs and not user:
            return
        self.set_current_tab(target, user=user and was_current and not self._chat_active)
        if user and not any(tid not in self._start_tabs for tid in self._tab_order):
            self.tabs_exhausted.emit()

    def _append_tab(self, tab_id: str, widget: QWidget, *, opener: Optional[str] = None) -> None:
        """仅主动新建时绑定来源，恢复会话的后台挂载不改变原关系。"""
        if opener and opener in self._tab_order:
            self._tab_openers[tab_id] = opener
        self._tab_order.append(tab_id)
        self._stack.addWidget(widget)

    def _rename_opener(self, previous: str, current: str) -> None:
        """开始页替换或恢复时同时迁移其来源和指向它的后台子页。"""
        if previous != current:
            opener = self._tab_openers.pop(previous, None)
            if opener:
                self._tab_openers[current] = opener
            for child, parent in self._tab_openers.items():
                if parent == previous:
                    self._tab_openers[child] = current

    def _replace_start_tab(self, start_id: str, tab_id: str, widget: QWidget) -> int:
        """开始页原位加载内容，保留「＋」创建时的来源和位置。"""
        self._slide.finish_now()
        page = self._start_tabs.pop(start_id)
        idx = self._tab_order.index(start_id)
        self._tab_order[idx] = tab_id
        self._rename_opener(start_id, tab_id)
        self._remove_widget_from_stack(page)
        page.deleteLater()
        self._stack.insertWidget(idx, widget)
        return idx

    # ── 开始页 tab ──

    def start_tab_id(self) -> Optional[str]:
        """当前打开的开始页 tab_id（至多一个；没有返回 None）"""
        return next(iter(self._start_tabs), None)

    def open_start_tab(self, *, activate: bool = True) -> str:
        """新建「开始页」页签（开始页至多一个：已存在则原样返回，不新建）

        仅在无开始页 tab 时允许创建（初始、+ 按钮、关闭最后一页回落、
        apply_default_landing 兜底）；已有开始页时「+」不产生任何反应。
        """
        existing = self.start_tab_id()
        if existing is not None:
            return existing
        self._start_seq += 1
        tab_id = f"{_START_TAB_PREFIX}{self._start_seq}"
        page = WorkbenchStartPage(self._stack)
        page.pluginRequested.connect(self._on_start_page_plugin_requested)
        page.pluginDragRequested.connect(self._on_start_page_plugin_drag_requested)
        page.webSearchRequested.connect(self._on_start_page_web_search)
        page.prefsChanged.connect(self._on_start_page_prefs_changed)
        page.prefsResetRequested.connect(self._on_start_page_prefs_reset)
        page.entriesRequested.connect(self._refresh_start_pages)
        self._start_tabs[tab_id] = page
        self._slide.finish_now()
        self._append_tab(tab_id, page, opener=self.current_tab_id() if activate else None)
        self._refresh_start_pages()
        self._rebuild_tab_bar()
        if activate:
            self.set_current_tab(len(self._tab_order) - 1, user=True)
        return tab_id

    def _on_new_tab_button(self) -> None:
        # 开始页至多一个：已存在时点「+」不做任何事（不新建也不切页）
        if self.start_tab_id() is not None:
            return
        self._slide.finish_now()
        self.open_start_tab(activate=True)

    # ── 对话标签页作用域（per-tab 独立页签集合） ──

    def switch_scope(self, scope: Optional[str]) -> None:
        """切换工作台页签作用域（对话标签页 window_id）

        每个对话标签页独立记忆自己的页签集合（打开了哪些插件页 / 是否有开始页）：
        切走时快照当前集合，切回时恢复目标集合。新对话标签页首次进入时
        不继承上一个标签页的打开状态——默认只有一个开始页。
        （卡片页签由 registry 的 per-tab 投影负责，不在此处理。）
        """
        scope = scope or None
        if scope == self._scope:
            return
        if self._scope is not None:
            self._scope_tabs[self._scope] = self._snapshot_scope()
        self._scope = scope
        self._tab_openers = {}
        if scope is None:
            return
        state = self._scope_tabs.get(scope)
        if state is None:
            # 新对话标签页：不保留右侧边栏打开过的 tab，只有一个开始页
            state = {"plugins": [], "has_start": True}
            self._scope_tabs[scope] = state
        with self.batch_tab_updates():
            self._apply_scope_state(state)
        # 卡片随后由 registry 逐个挂回；开始页重建后会获得新的 tab_id。
        self._tab_openers = dict(state.get("openers", {}))
        previous_start = state.get("start_id")
        start = self.start_tab_id()
        if previous_start and start:
            self._rename_opener(previous_start, start)

    def adopt_draft_scope(self, session_id: str) -> Optional[str]:
        """把当前草稿的全部在用页签留给新会话，返回需要同步迁移的旧键。"""
        previous = self._scope
        if not previous or previous == session_id or session_id in self._scope_tabs:
            return None
        self._scope_tabs.pop(previous, None)
        self._scope = session_id
        self._scope_tabs[session_id] = self._snapshot_scope()
        return previous

    def drop_scope(self, scope: Optional[str]) -> None:
        """对话标签页关闭：丢弃它的页签集合记忆，避免残留"""
        if not scope:
            return
        self._scope_tabs.pop(scope, None)
        if self._scope == scope:
            self._scope = None
            self._tab_openers.clear()

    def _snapshot_scope(self) -> Dict[str, Any]:
        """当前页签集合快照（只收插件页与开始页；卡片页签归 registry 管理）"""
        return {
            "plugins": [tid for tid in self._tab_order if tid in self._plugin_widgets],
            "has_start": bool(self._start_tabs),
            "start_id": self.start_tab_id(),
            "openers": dict(self._tab_openers),
        }

    def _append_plugin_tab(self, page_id: str) -> bool:
        """按 id 追加插件页签（不激活、不替换当前开始页）：作用域恢复用"""
        return self.open_plugin_page(page_id, activate=False)

    def _apply_scope_state(self, state: Dict[str, Any]) -> None:
        """应用某个作用域的页签集合：先补齐目标页签，再关闭不属于目标的页签"""
        target_plugins = dict.fromkeys(p for p in state.get("plugins", []) if p in self._plugin_infos)
        want_start = bool(state.get("has_start", False))
        if not target_plugins and not want_start:
            # 空集合状态非法（面板不会没有任何页签）：回退到只有一个开始页
            want_start = True

        # 先加后删：避免中途清空 _tab_order 触发「关闭最后一页回落新开始页」
        for pid in target_plugins:
            self._append_plugin_tab(pid)
        if want_start and self.start_tab_id() is None:
            self.open_start_tab(activate=False)

        for pid in [tid for tid in list(self._tab_order) if tid in self._plugin_widgets and tid not in target_plugins]:
            self._close_plugin_tab(pid, user=False)
        if not want_start:
            for sid in [tid for tid in list(self._tab_order) if tid in self._start_tabs]:
                self._close_start_tab(sid, user=False)

    def _start_page_entries(self) -> List[Dict[str, Any]]:
        """开始页的插件清单：常驻右侧（workbench tab）+ 在工作台打开的右侧容器卡片。

        顺序：先按用户保存的排序，未知项（新注册）按默认顺序追加；
        每项带 ``hidden`` 标记（管理里隐藏）。
        """
        raw: List[Dict[str, Any]] = []
        for pid in self._page_order:
            info = self._plugin_infos.get(pid)
            if info is None:
                continue
            raw.append({
                "key": "workbench:" + pid,
                "kind": "workbench",
                "id": pid,
                "title": info.label or pid,
                "plugin_name": getattr(info, "plugin_name", "") or "",
            })
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            cards = UIPluginRegistry.get_instance().get_floating_cards()
        except Exception:
            cards = {}
        for card_id, info in (cards or {}).items():
            if getattr(info, "container", "") != "right":
                continue
            # 声明 hide_sidebar 的卡片不进开始页（仅经消息卡/命令唤出，如子代理会话）
            if (getattr(info, "metadata", None) or {}).get("hide_sidebar"):
                continue
            raw.append({
                "key": "card:" + card_id,
                "kind": "card",
                "id": card_id,
                "title": getattr(info, "title", "") or card_id,
                "plugin_name": getattr(info, "plugin_name", "") or "",
            })

        prefs = _load_start_prefs()
        saved_order = prefs["order"]
        hidden = set(prefs["hidden"])
        raw_by_key = {e["key"]: e for e in raw}
        ordered: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for key in saved_order:
            entry = raw_by_key.get(key)
            if entry is not None and key not in seen:
                ordered.append(entry)
                seen.add(key)
        for entry in raw:
            if entry["key"] not in seen:
                ordered.append(entry)

        icon_cache: Dict[str, Tuple[bool, str, str, bool]] = {}
        result: List[Dict[str, Any]] = []
        for entry in ordered:
            plugin_name = entry["plugin_name"]
            if plugin_name not in icon_cache:
                icon_cache[plugin_name] = _plugin_icon_uris(plugin_name)
            has_icon, light, dark, invert = icon_cache[plugin_name]
            result.append({
                "key": entry["key"],
                "kind": entry["kind"],
                "id": entry["id"],
                "title": entry["title"],
                "hasIcon": has_icon,
                "light": light,
                "dark": dark,
                "invert": invert,
                "hidden": entry["key"] in hidden,
            })
        return result

    def _refresh_start_pages(self) -> None:
        """把最新插件清单推给所有开始页（注册表变化 / 切页刷新时调用）"""
        entries = None
        for page in self._start_tabs.values():
            try:
                if page.defer_entries_if_hidden():
                    continue
                if entries is None:
                    entries = self._start_page_entries()
                page.set_entries(entries)
            except RuntimeError:
                pass

    def _activate_content_tab(self, index: int) -> None:
        """只统计主动打开、切换的插件，不统计关闭后的落点、会话恢复和标题更新。"""
        tab_id = self._tab_id_at(index)
        if tab_id is None:
            return
        if tab_id in self._plugin_widgets:
            remember_plugin("workbench:" + tab_id)
        elif tab_id in self._card_tabs:
            from ..ui_plugin_registry import UIPluginRegistry

            cards = UIPluginRegistry.get_instance().get_floating_cards()
            owner = self._card_tabs[tab_id].get("plugin_name")
            for card_id, info in cards.items():
                meta = getattr(info, "metadata", None) or {}
                if info.container != "right" or meta.get("hide_sidebar"):
                    continue
                # 浏览器等启动器每次都创建新的动态页签，按所属插件还原稳定入口。
                if card_id == tab_id or (owner and info.plugin_name == owner and meta.get("launcher_command")):
                    remember_plugin("card:" + card_id)
                    break
        self.set_current_tab(index, user=True)

    def _on_start_page_plugin_requested(self, kind: str, entry_id: str) -> None:
        """开始页里点了插件卡片 / 搜索结果：加载到当前开始页（或切到已开页签）"""
        self.user_content_requested.emit()
        if kind == "workbench":
            self.open_plugin_page(entry_id, activate=True)
        elif kind == "card":
            try:
                from ..ui_plugin_registry import UIPluginRegistry

                UIPluginRegistry.get_instance().reveal_floating_card(entry_id)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[WorkbenchPanel] 打开右侧卡片失败 ({entry_id}): {e}")

    def _on_start_page_plugin_drag_requested(self, kind: str, entry_id: str, point) -> None:
        from ..ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry.get_instance()
        registry.begin_entry_drag(self.window(), kind, entry_id, point)

    def _on_start_page_web_search(self, query: str) -> None:
        """开始页的「在浏览器中搜索」：走内置浏览器命令；不可用回退系统浏览器"""
        query = (query or "").strip()
        if not query:
            return
        self.user_content_requested.emit()
        handled = False
        try:
            from ..dependencies import builtin_commands

            handler = builtin_commands.FunctionCommandHandlers.get("browser")
            if callable(handler):
                handler(query)
                handled = True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WorkbenchPanel] 调用浏览器命令失败: {e}")
        if handled:
            return
        try:
            from urllib.parse import quote

            from PyQt5.QtCore import QUrl
            from ..links import open_link

            url = QUrl(query)
            if url.scheme() not in ("http", "https") or not url.host():
                url = QUrl("https://www.bing.com/search?q=" + quote(query))
            open_link(url)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WorkbenchPanel] 打开系统浏览器搜索失败: {e}")

    def _on_start_page_prefs_changed(self, order: list, hidden: list) -> None:
        _save_start_prefs(list(order), list(hidden))
        self._refresh_start_pages()

    def _on_start_page_prefs_reset(self) -> None:
        _clear_start_prefs()
        self._refresh_start_pages()

    # ── 插件页 tab（按需创建：注册只进开始页清单） ──

    def _create_plugin_widget(self, info: Any) -> Optional[QWidget]:
        page_id = info.page_id
        from ..ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry.get_instance()
        widget = registry.docked_workbench_page(page_id, take=True)
        if widget is None:
            try:
                widget = self._make_page_widget(info)
            except Exception:
                logger.exception(f"[WorkbenchPanel] 插件页创建失败：{page_id}")
                return None
            if widget is None:
                return None
            self._wire_page_signals(widget)
            registry.bind_plugin_handle(widget, "page", page_id, title=info.label)
        self._plugin_widgets[page_id] = widget
        self._page_owner[page_id] = getattr(info, "plugin_name", "") or ""
        from ..utils.theme_style import ensure_theme_fresh

        ensure_theme_fresh(widget)
        return widget

    def _close_plugin_tab(self, page_id: str, *, user: bool = False) -> None:
        """关闭一个插件页签（卸载 / 用户关页签）：销毁 widget 并从 _tab_order 摘除"""
        widget = self.detach_plugin_page(page_id, user=user)
        if widget is not None and not sip.isdeleted(widget):
            widget.deleteLater()

    def close_plugin_page(self, page_id: str, *, user: bool = True) -> bool:
        """关闭并销毁已打开的插件页（拖动到垃圾桶 / Delete）；未打开返回 False。"""
        if page_id not in self._plugin_widgets:
            return False
        self._close_plugin_tab(page_id, user=user)
        return True

    def detach_plugin_page(self, page_id: str, *, user: bool = True) -> Optional[QWidget]:
        """摘下插件页签，保留页面和信号连接，供拖动换位复用。"""
        widget = self._plugin_widgets.pop(page_id, None)
        if widget is None:
            return None
        self._slide.finish_now()
        self._page_owner.pop(page_id, None)
        self._remove_widget_from_stack(widget)
        self._finalize_tab_removal(page_id, user=user)
        return widget

    def _restore_tab_widget(self, tab_id: str, widget: QWidget) -> None:
        """旧页被销毁后 Qt 会自动选中邻页，换入新页时以逻辑顺序恢复位置和选中。"""
        pos = self._tab_order.index(tab_id)
        self._stack.insertWidget(pos, widget)
        if self._logical_index == pos:
            self._stack.setCurrentIndex(pos)

    def _rebuild_plugin_widget(self, page_id: str, info: Any) -> Optional[QWidget]:
        """原位重建插件页，失败时移除旧页签，避免下次打开后内容和按钮错位。"""
        self._slide.finish_now()
        old = self._plugin_widgets.pop(page_id)
        self._page_owner.pop(page_id, None)
        self._remove_widget_from_stack(old)
        if not sip.isdeleted(old):
            old.deleteLater()
        widget = self._create_plugin_widget(info)
        if widget is None:
            self._finalize_tab_removal(page_id)
        elif page_id in self._tab_order:
            self._restore_tab_widget(page_id, widget)
        else:
            self._append_tab(page_id, widget)
        return widget

    def open_plugin_page(self, page_id: str, *, activate: bool = True) -> bool:
        """打开插件页：已打开→切过去；否则加载到当前开始页页签（不新增 tab）

        当前页签不是开始页时（如命令直接打开）追加新页签。
        """
        info = self._plugin_infos.get(page_id)
        if info is None:
            return False
        existing = self._plugin_widgets.get(page_id)
        if existing is not None:
            if sip.isdeleted(existing):
                existing = self._rebuild_plugin_widget(page_id, info)
                if existing is None:
                    return False
            if activate:
                idx = self._stack.indexOf(existing)
                if idx >= 0:
                    self._activate_content_tab(idx)
            return True
        widget = self._create_plugin_widget(info)
        if widget is None:
            return False

        cur_id = self.current_tab_id()
        if activate and cur_id in self._start_tabs:
            idx = self._replace_start_tab(cur_id, page_id, widget)
            self._rebuild_tab_bar()
            self._activate_content_tab(idx)
        else:
            self._append_tab(page_id, widget, opener=cur_id if activate else None)
            self._rebuild_tab_bar()
            if activate:
                self._activate_content_tab(len(self._tab_order) - 1)
        return True

    # ── 动态卡片 tab（right 容器 UI 插件卡片） ──

    def open_card_tab(
        self, card_id: str, label: str, widget: QWidget, *,
        activate: bool = True, on_close: Optional[Callable[[], object]] = None,
        plugin_name: str = "", icon: Optional[QIcon] = None,
        opener_id: Optional[str] = None,
    ) -> None:
        """打开/激活一张卡片 tab（已存在则仅激活；同 id 换新实例则替换页内容）

        当前页签是开始页且 activate=True 时：直接加载到该开始页（原位变身，
        不新开 tab），对齐「点插件加载到当前开始页」的浏览器式语义；
        否则追加到页签尾部。widget 生命周期归调用方（registry）管理，
        本面板只负责挂载/摘除（摘除不销毁，重复打开零重建）。

        Args:
            opener_id: 发起新页的页签，异步打开时它可能已在后台。
            on_close: 关闭回调（返回 False 则取消关闭）；插件卡默认通知 registry。
            plugin_name: 页签图标归属的插件名（动态插件页签用；空则按卡片 id 反查）。
            icon: 可选自定义页签图标（如浏览器网页 favicon）；空/None 时用插件图标。
            activate: True（默认）= 挂载并激活为当前页，且走用户路径写入
                per-window 页签记忆（用户主动打开卡片 = 切页，切走再切回应
                停留在此）。False = 仅挂载/重建页签条，不改变当前页签也不
                写记忆（对话标签页投影恢复用——恢复卡片 tab 不应把用户当前
                停留的工作台页签抢走）。
        """
        entry = self._card_tabs.get(card_id)
        if entry is not None:
            if entry["widget"] is not widget:
                self._slide.finish_now()
                self._remove_widget_from_stack(entry["widget"])
                entry["widget"] = widget
                self._restore_tab_widget(card_id, widget)
            entry["label"] = label
        else:
            self._card_tabs[card_id] = {"label": label, "widget": widget, "plugin_name": plugin_name, "icon": icon}
            # 显式来源优先于当前焦点，后台网页发起的链接也不占用用户正在看的开始页。
            if opener_id not in self._tab_order:
                opener_id = self.current_tab_id() if activate else None
            if activate and opener_id and opener_id in self._start_tabs:
                self._replace_start_tab(opener_id, card_id, widget)
            else:
                self._append_tab(card_id, widget, opener=opener_id)
        self._card_tabs[card_id]["on_close"] = on_close
        if plugin_name:
            self._card_tabs[card_id]["plugin_name"] = plugin_name
        if icon is not None:
            self._card_tabs[card_id]["icon"] = icon
        index = self._tab_id_index(card_id) if entry is not None and not self._batching_tabs else None
        if index is not None and self._tab_drag is None:
            # 后台标题 / favicon 变化只触及相应按钮，不中断其余页签的滑动动画。
            button = self._tab_buttons[index]
            key = self._tab_icon(card_id).cacheKey()
            if key != self._tab_icons[index] or label != self._tab_labels[index]:
                if key != self._tab_icons[index]:
                    self._tab_icons[index] = key
                    button._refresh_icon()
                self._tab_labels[index] = label
                button.set_text(label)
                self._tab_scroll_timer.start(0)
                self._schedule_tab_hover_sync()
        else:
            self._rebuild_tab_bar()
        if not activate:
            return
        idx = self._stack.indexOf(widget)
        if idx >= 0:
            self._activate_content_tab(idx)

    def close_card_tab(self, card_id: str, *, user: bool = False) -> bool:
        """关闭卡片 tab：从页签条与内容栈摘除（widget 不销毁，交还调用方）

        Args:
            user: 用户主动关闭（页签关闭钮 / 卡片自身关闭）→ 当前页变化时发射
                current_tab_changed 更新 per-window 页签记忆；投影切换等
                程序化摘除保持 False。

        Returns:
            True 表示确实移除了一个 tab；False 表示该 tab 不存在（幂等）
        """
        entry = self._card_tabs.pop(card_id, None)
        if entry is None:
            return False
        # 关页前收敛：slide 目标页可能就是被移除的这张卡
        self._slide.finish_now()
        self._remove_widget_from_stack(entry["widget"])
        self._finalize_tab_removal(card_id, user=user)
        return True

    def _on_card_tab_close(self, card_id: str) -> None:
        callback = self._card_tabs.get(card_id, {}).get("on_close")
        if callback is None:
            self.card_tab_close_requested.emit(card_id)
            return True
        # 插件动态页签: on_close 返回 False 取消关闭（未保存确认等）
        return callback() is not False

    def _on_tab_close_requested(self, tab_id: str) -> None:
        """页签 × 点击：按类型分发（卡片 / 插件 / 开始页）"""
        if tab_id in self._card_tabs:
            self._on_card_tab_close(tab_id)
        elif tab_id in self._plugin_widgets:
            self._close_plugin_tab(tab_id, user=True)
        elif tab_id in self._start_tabs:
            self._close_start_tab(tab_id)

    def _close_start_tab(self, tab_id: str, *, user: bool = True) -> None:
        if user and len(self._tab_order) == 1 and tab_id in self._start_tabs:
            # 只关唯一的开始页页签：直接收起右侧栏，保留面板开始页供下次展开
            self.close_requested.emit()
            return
        widget = self._start_tabs.pop(tab_id, None)
        if widget is None:
            return
        self._slide.finish_now()
        self._remove_widget_from_stack(widget)
        widget.deleteLater()
        self._finalize_tab_removal(tab_id, user=user)

    def has_card_tab(self, card_id: str) -> bool:
        return card_id in self._card_tabs

    # ── 页签条构建（顺序 = _tab_order，与 stack 一致） ──

    def _tab_icon(self, tab_id: str, plugins=None) -> QIcon:
        """页签图标：开始页=指南针；插件页/插件卡片=所属插件的主题图标"""
        if tab_id in self._start_tabs:
            try:
                from ..utils.appearance import get_icon

                return get_icon("compass")
            except Exception:  # noqa: BLE001
                return QIcon()
        plugin_name = ""
        if tab_id in self._plugin_widgets:
            info = self._plugin_infos.get(tab_id)
            plugin_name = getattr(info, "plugin_name", "") or ""
        elif tab_id in self._card_tabs:
            entry = self._card_tabs[tab_id]
            custom_icon = entry.get("icon")
            if isinstance(custom_icon, QIcon) and not custom_icon.isNull():
                return custom_icon
            plugin_name = entry.get("plugin_name", "")
            if not plugin_name:
                try:
                    from ..ui_plugin_registry import UIPluginRegistry

                    card_info = UIPluginRegistry.get_instance().get_floating_cards().get(tab_id)
                    plugin_name = getattr(card_info, "plugin_name", "") or ""
                except Exception:  # noqa: BLE001
                    plugin_name = ""
        if plugins is None:
            return _plugin_icon_qicon(plugin_name)
        if plugin_name not in plugins:
            plugins[plugin_name] = _plugin_icon_qicon(plugin_name)
        return plugins[plugin_name]

    def _tab_specs(self) -> List[tuple]:
        """页签规格：按 _tab_order 给每个 tab 配标签（开始页 / 插件页 / 卡片页）"""
        infos = getattr(self, "_plugin_infos", {})
        specs: List[tuple] = []
        for tab_id in self._tab_order:
            if tab_id in self._start_tabs:
                specs.append((tab_id, _START_TAB_LABEL))
            elif tab_id in self._plugin_widgets:
                info = infos.get(tab_id)
                label = info.label if info is not None and info.label else tab_id
                specs.append((tab_id, label))
            elif tab_id in self._card_tabs:
                specs.append((tab_id, self._card_tabs[tab_id]["label"]))
        return specs

    def _rebuild_tab_bar(self, force: bool = False) -> None:
        """按 _tab_order 重建页签条（全部页签带关闭 ×）

        布局：单行横向滚动，超过可用宽度时由右侧「更多」菜单补充访问。

        ★ specs 未变时跳过重建：页签按钮是 hover/选中动画的载体，切窗换挂
        历史页等高频路径若每次都销毁重建，按钮上的 hover/动画状态全丢，
        且延迟删除的旧按钮在事件循环繁忙期间可能留下残影（用户实测 hover
        混乱残留的主因）。"""
        if self._batching_tabs:
            self._pending_tab_rebuild = force or bool(self._pending_tab_rebuild)
            return
        # 有开始页时「+」直接隐藏（开始页至多一个，无需再建）
        self._new_tab_button.setVisible(self.start_tab_id() is None)
        specs = self._tab_specs()
        spec_ids = [t for t, _ in specs]
        spec_labels = [label for _, label in specs]
        plugins: Dict[str, QIcon] = {}
        spec_icons = [self._tab_icon(t, plugins).cacheKey() for t, _ in specs]
        if (
            not force
            and spec_ids == self._tab_ids
            and spec_labels == self._tab_labels
            and spec_icons == self._tab_icons
        ):
            # 页签集合与标签都未变：仅重算 hover 仲裁（光标下的高亮跟随真实位置）
            # 徽标与页签集合无关（region 条目可单独变化），早退路径同样要刷
            self._apply_badges()
            self._schedule_tab_hover_sync()
            return
        # 更新前收敛在途滑动：stack 可能已被摘离布局，且 index 会变
        self._slide.finish_now()
        self._finish_tab_drag()
        # 按 ID 复用已有按钮和插件徽标。仅移除消失的项，改名、换图或排序
        # 都保留原按钮的焦点与动效，避免每开一页都重建整行。
        layout = self._tab_bar_layout
        existing = {btn.tab_id: btn for btn in self._tab_buttons}
        previous_icons = dict(zip(self._tab_ids, self._tab_icons))
        wanted = set(spec_ids)
        for tab_id, btn in existing.items():
            if tab_id not in wanted:
                layout.removeWidget(btn)
                btn.hide()
                btn.setParent(None)
                btn.deleteLater()
        buttons = []
        for i, (tab_id, label) in enumerate(specs):
            btn = existing.get(tab_id)
            if btn is None:
                btn = CustomTabButton(
                    tab_id,
                    label,
                    self._tab_host,
                    closable=True,
                    indicator_managed=True,
                    icon_provider=lambda _tid=tab_id: self._tab_icon(_tid),
                    max_width=TAB_MAX_WIDTH,
                )
                btn.clicked.connect(self._on_tab_clicked)
                btn.double_clicked.connect(self._on_tab_double_clicked)
                btn.close_clicked.connect(self._on_tab_close_requested)
                btn.installEventFilter(self)
                layout.insertWidget(i, btn)
            else:
                btn.set_text(label)
                if previous_icons.get(tab_id) != spec_icons[i]:
                    btn._refresh_icon()
                if i >= layout.count() or layout.itemAt(i).widget() is not btn:
                    layout.removeWidget(btn)
                    layout.insertWidget(i, btn)
            buttons.append(btn)
        self._tab_buttons = buttons
        self._tab_ids = spec_ids
        self._tab_labels = spec_labels
        self._tab_icons = spec_icons
        cur = self._logical_index
        for i, btn in enumerate(self._tab_buttons):
            btn.set_active(not self._chat_active and i == cur)
        # 增删 tab 后布局会平移旧 tab：光标静止时 Qt 不补发 enter/leave，需重算。
        self._schedule_tab_hover_sync()
        self._tab_scroll_timer.start(0)
        self._tab_hover_timer.start(60)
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

        from ..ui_plugin_registry import UIPluginRegistry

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
        if not sip.isdeleted(self):
            self._apply_badges()

    def _on_tabs_changed(self, _payload: Dict[str, Any]) -> None:
        if sip.isdeleted(self):
            return
        from ..ui_plugin_registry import UIPluginRegistry

        self.sync_plugin_pages(UIPluginRegistry.get_instance().get_workbench_tabs())

    # ── tab hover 仲裁（对齐 CustomTitleBar 的残留修复） ──

    def sync_tab_hover(self) -> None:
        """按光标真实位置重新仲裁 tab hover（自愈入口，可安全重复调用）

        ★ 为什么不能只靠 enter/leave：工作台宽度动画 / splitter 拖拽会让
        tab 在**光标静止**时平移（FlowLayout 右对齐），而 Qt 既不为「被移到
        光标下」的 widget 补发 enterEvent、也不为「被移走」的 widget 补发
        leaveEvent → hover 高亮残留（与标题栏居中 tab 同源，修复方式同款）。"""
        if not self._tab_buttons or not self._tab_bar_host.isVisible():
            return
        # 横向滚动后，裁剪区外的页签几何仍可能覆盖「更多」和窗口按钮。
        viewport = self._tab_scroll.viewport()
        pos = viewport.mapFromGlobal(QCursor.pos())
        hit_btn = viewport.childAt(pos) if viewport.rect().contains(pos) else None
        while hit_btn is not None and hit_btn is not viewport and not isinstance(hit_btn, CustomTabButton):
            hit_btn = hit_btn.parentWidget()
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
        if self._tab_drag and self._tab_drag.get("active"):
            return
        self.sync_tab_hover()
        # 显式钉位：show() 首次布局走 QLayout 同步 activate，不产生
        # LayoutRequest，controller 的事件链接不到；showEvent 会调度到这里，
        # 延迟一拍后按钮几何已收敛，能正确落位。与 controller 内建事件链
        # （覆盖后续动态布局）双保险，幂等。
        self._indicator_ctl.snap_to_active()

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

    # ── 页签拖拽排序（跟手拖动 + 其余页签让位动画） ──

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        """页签按钮事件：左键按下拖动超阈值开始跟手，松手后按落位动画收拢"""
        if obj is self._tab_bar_host and event.type() == QEvent.Resize and self._chat_active:
            self._sync_tab_scroll()
        if not isinstance(obj, CustomTabButton):
            return super().eventFilter(obj, event)
        etype = event.type()
        if etype == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self._tab_scroll.stop_glide()
            self._end_tab_gesture()
            if obj not in self._tab_buttons:
                return False
            self._tab_drag = {
                "btn": obj,
                "tab_id": obj.tab_id,
                "start": event.globalPos(),
                "active": False,
                "settling": False,
                "target": -1,
            }
            return False
        state = self._tab_drag
        if state is None or state.get("btn") is not obj:
            return super().eventFilter(obj, event)
        if etype in (QEvent.UngrabMouse, QEvent.WindowDeactivate) and not state.get("settling"):
            if not state["active"]:
                obj._release_press()
            self._finish_tab_drag()
            return False
        if etype == QEvent.MouseMove:
            if state.get("settling"):
                return True
            if not (event.buttons() & Qt.LeftButton):
                self._finish_tab_drag()
                return False
            if not state["active"]:
                delta = event.globalPos() - state["start"]
                if abs(delta.x()) + abs(delta.y()) < QApplication.startDragDistance():
                    return False
                self._begin_tab_drag(state)
            self._update_tab_drag(event.globalPos())
            return True
        if etype == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            if not state.get("active") or state.get("settling"):
                self._finish_tab_drag()
                return False
            self._update_tab_drag(event.globalPos())
            self._settle_tab_drag()
            return True
        return super().eventFilter(obj, event)

    def _begin_tab_drag(self, state: Dict[str, Any]) -> None:
        """拖动开始：页签脱离布局跟手，其余页签留在布局里按占位槽位让位"""
        btn = state["btn"]
        # 松手由面板拦截，按钮收不到 release。开始拖动时就把按下反馈交接给浮层。
        btn._release_press()
        state["active"] = True
        state["start_scroll"] = self._tab_scroll.horizontalScrollBar().value()
        state["y"] = btn.y()
        orig_idx = self._tab_buttons.index(btn)
        state["others"] = [b for b in self._tab_buttons if b is not btn]
        state["target"] = orig_idx
        host_pos = self._tab_host.mapFromGlobal(state["start"])
        state["offset"] = host_pos.x() - btn.x()
        state["anims"] = {}
        placeholder = QWidget(self._tab_host)
        placeholder.setFixedSize(btn.width(), btn.height())
        placeholder.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        placeholder.setStyleSheet("background: transparent;")
        state["placeholder"] = placeholder
        layout = self._tab_bar_layout
        layout.removeWidget(btn)
        layout.insertWidget(max(0, min(orig_idx, layout.count())), placeholder)
        # 必须 show：隐藏控件会被 QHBoxLayout 排除在尺寸分配外，其它页签被拉宽且占位不占位
        placeholder.show()
        layout.activate()
        # 除拖动项外各页签的顺序固定。以移除占位后的中心为基准，右侧阈值
        # 额外加一格占位宽度，保留反向拖回时的滞回区间。
        spacing = max(0, layout.spacing())
        centers = []
        x = 0
        for other in state["others"]:
            width = other.width()
            centers.append(x + (width - 1) // 2)
            x += width + spacing
        state["centers"] = centers
        state["slot_width"] = placeholder.width() + spacing
        # 不透明底板：被拖页签浮到其它页签上方时遮住底下文字（自绘胶囊底色只有低不透明度）
        backplate = QFrame(self._tab_host)
        backplate.setObjectName("workbenchTabDragBackplate")
        backplate.setStyleSheet(
            f"QFrame#workbenchTabDragBackplate {{ background-color: {Colors.CONTENT_BG};"
            f" border: 1px solid {Colors.BORDER}; border-radius: {CustomTabButton.RADIUS}px; }}"
        )
        backplate.setGeometry(btn.geometry())
        backplate.show()
        backplate.raise_()
        state["backplate"] = backplate
        btn.raise_()
        self._indicator_ctl.reset()
        # 仅实际拖动才临时覆盖光标，None 表示原先继承父控件的光标。
        state["original_cursor"] = btn.cursor() if btn.testAttribute(Qt.WA_SetCursor) else None
        btn.setCursor(Qt.ClosedHandCursor)
        self._show_tab_drop_indicator(placeholder.geometry())

    def _update_tab_drag(self, global_pos: QPoint) -> None:
        """刷新跟手位置；光标中心越过相邻页签槽位中心时触发让位动画"""
        state = self._tab_drag
        if state is None or not state.get("active") or state.get("settling"):
            return
        self._track_drag_edge(state, global_pos)
        btn = state["btn"]
        host_x = self._tab_host.mapFromGlobal(global_pos).x()
        width = btn.width()
        host_w = max(width, self._tab_host.width())
        desired_x = host_x - int(state.get("offset", 0))
        x = max(0, min(host_w - width, desired_x))
        btn.move(x, state["y"])
        self._sync_tab_drag_backplate(state, x)
        # 让位阈值用光标在页签条内的位置（不受被拖页签宽度/抓取点影响）
        centers = state["centers"]
        left = bisect_right(centers, host_x - state["slot_width"])
        right = bisect_left(centers, host_x)
        target = max(left, min(state["target"], right))
        if target != state["target"]:
            self._set_tab_drag_target(state, target)

    def _track_drag_edge(self, state: Dict[str, Any], global_pos: QPoint) -> None:
        """页签溢出时，按住可见区左右边缘即可继续拖到屏外的槽位。"""
        viewport = self._tab_scroll.viewport()
        pos = viewport.mapFromGlobal(global_pos)
        bar = self._tab_scroll.horizontalScrollBar()
        margin = min(28, viewport.width() // 4)
        step = 0
        if margin and viewport.rect().adjusted(-margin, -12, margin, 12).contains(pos):
            # 越贴近边缘越快。计时器只在手势仍可推进时运行，离开边缘立即停。
            dx = pos.x() - margin
            if dx < 0 and bar.value() > bar.minimum():
                step = max(-18, dx)
            elif (dx := pos.x() - viewport.width() + margin + 1) > 0 and bar.value() < bar.maximum():
                step = min(18, dx)
        if not step:
            self._drag_scroll.stop()
            return
        state["edge_pos"] = QPoint(global_pos)
        state["edge_step"] = step
        if not self._drag_scroll.isActive():
            self._drag_scroll.start()

    def _scroll_drag_edge(self) -> None:
        state = self._tab_drag
        if not state or state.get("settling") or not self._drag_scroll.isActive():
            self._drag_scroll.stop()
            return
        bar = self._tab_scroll.horizontalScrollBar()
        bar.setValue(bar.value() + state["edge_step"])
        # 滚动改变了内容坐标，指针未移动也要重算跟手位置、插入位和让位动画。
        if self._tab_drag is state:
            self._update_tab_drag(state["edge_pos"])

    def _sync_tab_drag_backplate(self, state: Dict[str, Any], x: int) -> None:
        backplate = state.get("backplate")
        if backplate is None:
            return
        btn = state["btn"]
        try:
            backplate.setGeometry(int(x), state["y"], btn.width(), btn.height())
        except Exception:
            pass

    def _set_tab_drag_target(self, state: Dict[str, Any], target: int) -> None:
        """插入位变化：搬动布局占位，其它页签从当前几何动画到新槽位"""
        previous = state["target"]
        state["target"] = target
        placeholder = state.get("placeholder")
        if placeholder is None:
            return
        layout = self._tab_bar_layout
        others = state["others"]
        self._tab_shift.stop()
        shifts = state["anims"]
        # 占位宽度固定。只读取跨过的槽位和仍在过渡的页签，反向时从当前帧续接。
        old_x = {}
        if Animations.motion_enabled():
            start, end = sorted((previous, target))
            old_x = {btn: btn.x() for btn in shifts}
            old_x.update((btn, btn.x()) for btn in others[start:end] if btn not in old_x)
        shifts.clear()
        layout.removeWidget(placeholder)
        layout.insertWidget(max(0, min(target, layout.count())), placeholder)
        layout.activate()
        for button, start in old_x.items():
            end = button.x()
            if start != end:
                shifts[button] = (start, end)
                button.move(start, button.y())
        self._start_tab_shift(state)
        self._show_tab_drop_indicator(placeholder.geometry())

    def _move_drag_tabs(self, progress: float) -> None:
        state = self._tab_drag
        if not state:
            return
        for button, (start, end) in state["anims"].items():
            x = round(start + (end - start) * progress)
            if button.x() != x:
                button.move(x, button.y())
                if button is state["btn"]:
                    self._sync_tab_drag_backplate(state, x)

    def _start_tab_shift(self, state: Dict[str, Any]) -> None:
        # 所有页签共享时间线，快速反向时以当前屏幕位置为起点。
        if state["anims"] and retarget(
            self._tab_shift, 0, 1, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER,
            on_finished=self._finish_tab_shift,
        ):
            return
        self._move_drag_tabs(1)
        self._finish_tab_shift()

    def _finish_tab_shift(self) -> None:
        state = self._tab_drag
        if not state:
            return
        if state.get("settling"):
            self._finalize_tab_drag(state)
        else:
            state["anims"].clear()

    def _settle_tab_drag(self) -> None:
        """沿用让位目标，只让拖动项和还没到位的页签参与收拢。"""
        state = self._tab_drag
        if state is None or not state.get("active") or state.get("settling"):
            return
        self._tab_shift.stop()
        self._drag_scroll.stop()
        state["settling"] = True
        btn = state["btn"]
        state["anims"][btn] = (btn.x(), state["placeholder"].x())
        state["anims"] = {b: (b.x(), end) for b, (_, end) in state["anims"].items() if b.x() != end}
        self._hide_tab_drop_indicator()
        self._start_tab_shift(state)

    def _end_tab_gesture(self) -> None:
        # 新按下或工作台被隐藏时，已松手的排序应提交，仍在拖的要撤销。
        state = self._tab_drag
        if state and state.get("settling"):
            self._finalize_tab_drag(state)
        else:
            self._finish_tab_drag()

    def _finalize_tab_drag(self, state: Dict[str, Any]) -> None:
        """落位动画结束：清拖拽态，应用顺序变更（或强制重建恢复布局）"""
        if self._tab_drag is not state:
            return
        tab_id = state.get("tab_id")
        target = max(0, int(state.get("target", 0)))
        self._tab_drag = None
        self._hide_tab_drop_indicator()
        self._cleanup_tab_drag(state, target)
        if tab_id not in self._tab_order:
            self._rebuild_tab_bar(force=True)
            return
        old_idx = self._tab_order.index(tab_id)
        target = min(target, len(self._tab_order) - 1)
        if target != old_idx:
            self._reorder_tab(tab_id, target)
        else:
            self._sync_tab_scroll()
            self._schedule_tab_hover_sync()

    def _finish_tab_drag(self) -> None:
        state = self._tab_drag
        if state is None:
            return
        self._tab_drag = None
        self._hide_tab_drop_indicator()
        self._cleanup_tab_drag(state)

    def _cleanup_tab_drag(self, state: Dict[str, Any], target: Optional[int] = None) -> None:
        self._tab_shift.stop()
        self._drag_scroll.stop()
        state.pop("anims", None)
        if target is None and "start_scroll" in state:
            self._tab_scroll.horizontalScrollBar().setValue(state["start_scroll"])
        btn = state.get("btn")
        active = bool(state.get("active"))
        try:
            if btn is not None and not sip.isdeleted(btn):
                btn.setGraphicsEffect(None)
                if "original_cursor" in state:
                    cursor = state["original_cursor"]
                    if cursor is None:
                        btn.unsetCursor()
                    else:
                        btn.setCursor(cursor)
        except Exception:
            pass
        backplate = state.get("backplate")
        if backplate is not None:
            try:
                backplate.hide()
                backplate.setParent(None)
                backplate.deleteLater()
            except Exception:
                pass
        placeholder = state.get("placeholder")
        if placeholder is not None:
            try:
                self._tab_bar_layout.removeWidget(placeholder)
            except Exception:
                pass
            try:
                placeholder.hide()
                placeholder.setParent(None)
                placeholder.deleteLater()
            except Exception:
                pass
        if active and btn is not None and btn in self._tab_buttons:
            # 取消时回原位，落位时按新顺序更新。源按钮与其它页签一样复用。
            pos = self._tab_buttons.index(btn) if target is None else target
            self._tab_bar_layout.insertWidget(pos, btn)
            self._tab_bar_layout.activate()
            self._indicator_ctl.snap_to_active(immediate=True)
            self._schedule_tab_hover_sync()

    def _show_tab_drop_indicator(self, slot_rect: QRect) -> None:
        indicator = self._tab_drop_indicator
        height = max(10, self._tab_host.height() - 8)
        y = max(0, (self._tab_host.height() - height) // 2)
        x = max(0, min(self._tab_host.width() - indicator.width(), slot_rect.left()))
        # 第一次命中直接定位，之后只移动标记，拖动中的页签始终紧跟指针。
        if not indicator.isVisible() or not retarget(
            self._drop_motion, indicator.x(), x, duration=Animations.PRESS_MS, curve=Animations.EASE_HOVER
        ):
            indicator.setGeometry(x, y, indicator.width(), height)
        indicator.show()
        indicator.raise_()

    def _move_drop_indicator(self, x: float) -> None:
        self._tab_drop_indicator.move(round(x), self._tab_drop_indicator.y())

    def _hide_tab_drop_indicator(self) -> None:
        try:
            self._drop_motion.stop()
            self._tab_drop_indicator.hide()
        except Exception:
            pass

    def _reorder_tab(self, tab_id: str, target: int) -> bool:
        """把页签移到目标下标（0..n-1，按移除自身后的插入位理解）"""
        if tab_id not in self._tab_order:
            return False
        old_idx = self._tab_order.index(tab_id)
        target = max(0, min(int(target), len(self._tab_order) - 1))
        if target == old_idx:
            return False
        widget = self._stack.widget(old_idx)
        if widget is None:
            return False
        current_id = self._tab_id_at(self._logical_index)
        self._slide.finish_now()
        aligned = not self._batching_tabs and self._tab_drag is None and self._tab_ids == self._tab_order
        self._tab_order.insert(target, self._tab_order.pop(old_idx))
        # insertWidget 会把已在栈中的 widget 移到新位置，保持与 _tab_order 对齐
        self._stack.insertWidget(target, widget)
        if current_id is not None and current_id in self._tab_order:
            cur_idx = self._tab_order.index(current_id)
            self._logical_index = cur_idx
            if self._stack.currentIndex() != cur_idx:
                self._stack.setCurrentIndex(cur_idx)
        elif self._stack.currentWidget() is not None:
            self._logical_index = self._stack.currentIndex()
        if not aligned:
            self._rebuild_tab_bar()
            return True

        # 仅顺序变化，图标、徽标和选中状态随原按钮移动。拖放已将按钮放进目标槽位。
        for items in (self._tab_buttons, self._tab_ids, self._tab_labels, self._tab_icons):
            items.insert(target, items.pop(old_idx))
        btn = self._tab_buttons[target]
        layout = self._tab_bar_layout
        item = layout.itemAt(target)
        if item is None or item.widget() is not btn:
            layout.removeWidget(btn)
            layout.insertWidget(target, btn)
            layout.activate()
        self._indicator_ctl.snap_to_active(immediate=True)
        self._tab_scroll_timer.start(0)
        self._schedule_tab_hover_sync()
        return True

    def _populate_more_menu(self) -> None:
        """重建「更多」菜单，菜单项与当前页签集合保持同步。"""
        tabs = [
            (tab_id, self._tab_labels[index] if index < len(self._tab_labels) else tab_id)
            for index, tab_id in enumerate(self._tab_ids)
        ]
        self._more_tabs_menu.set_tabs(
            tabs,
            -1 if self._chat_active else self.current_tab(),
            lambda tab_id: self.set_current_tab_by_id(tab_id, user=True),
        )

    def _active_tab_geometry(self) -> Optional[QRect]:
        if self._chat_active or (self._tab_drag and self._tab_drag.get("active")):
            return None
        if 0 <= self._logical_index < len(self._tab_buttons):
            return self._tab_buttons[self._logical_index].geometry()
        return None

    def _install_chat_tab(self) -> None:
        # 固定在滚动区外，不参与排序、关闭和页签记忆。
        self._chat_title = None
        self._chat_state = "idle"
        self._chat_tab = CustomTabButton(
            "return-to-chat", "", self._tab_bar_host,
            icon_provider=self._chat_icon, max_width=TAB_MAX_WIDTH,
        )
        self._chat_tab.layout().setContentsMargins(8, 0, 7, 0)
        self._chat_tab.hide()
        self._tab_bar_host.layout().insertWidget(0, self._chat_tab)

    def _install_chat_exit(self) -> None:
        self._chat_active = False
        self._tab_bar_host.installEventFilter(self)
        button = self._chat_exit_button = QToolButton(self._tab_bar_host)
        button.setObjectName("exitWorkbenchFullscreen")
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.TabFocus)
        button.setFixedSize(24, CustomTabButton.MAC_HEIGHT)
        button.setCursor(Qt.PointingHandCursor)
        button.setIconSize(QSize(14, 14))
        button.setToolTip("退出全屏，恢复左右分栏")
        button.setAccessibleName("退出全屏，恢复左右分栏")
        button.clicked.connect(self._exit_chat_fullscreen)
        button.setVisible(not self._chat_tab.isHidden())
        self._tab_bar_host.layout().insertWidget(1, button)

    def _exit_chat_fullscreen(self) -> None:
        self._host_window().set_workbench_fullscreen(False)

    def mount_tab_bar(self, chat_frame: Optional[QWidget]) -> None:
        """只移动页签行。对话、输入框和原生网页始终留在各自窗格。"""
        self._chat_active = chat_frame is not None
        parent = chat_frame if chat_frame is not None else self
        # 对话外框自带顶部留白，页签换宿主时保持与窗口按钮齐平。
        bar = self._tab_bar_host.layout()
        margins = bar.contentsMargins()
        margins.setTop(max(0, 5 - parent.contentsRect().top()))
        bar.setContentsMargins(margins)
        if self._tab_bar_host.parentWidget() is not parent:
            parent.layout().insertWidget(0, self._tab_bar_host)
            self._tab_bar_host.show()
        self._chat_tab.set_active(self._chat_active)
        if self._chat_active:
            self._indicator_ctl.reset()
        for i, button in enumerate(self._tab_buttons):
            button.set_active(not self._chat_active and i == self._logical_index)
        self._sync_tab_scroll()

    def refresh_live(self, *, undo) -> None:
        needs_wiring = not hasattr(self, "_chat_tab")
        if needs_wiring:
            self._install_chat_tab()
            undo.callback(self._remove_chat_tab)
        if not hasattr(self, "_chat_exit_button"):
            self._install_chat_exit()
            undo.callback(self._remove_chat_exit)
            undo.callback(setattr, self._indicator_ctl, "_active_geometry", self._indicator_ctl._active_geometry)
            self._indicator_ctl._active_geometry = self._active_tab_geometry
            self._sync_tab_scroll()
        if needs_wiring:
            host = self.window()
            if getattr(host, "workbench_panel", None) is self:
                host._wire_workbench_chat_tab(undo)
        self.refresh_style()

    def _remove_chat_exit(self) -> None:
        self._tab_bar_host.removeEventFilter(self)
        self._chat_exit_button.hide()
        self._tab_bar_host.layout().removeWidget(self._chat_exit_button)
        self._chat_exit_button.deleteLater()
        del self._chat_exit_button, self._chat_active

    def _remove_chat_tab(self) -> None:
        tab = self._chat_tab
        tab.hide()
        self._tab_bar_host.layout().removeWidget(tab)
        tab.deleteLater()
        del self._chat_tab, self._chat_state, self._chat_title

    def _chat_presentation(self):
        return {
            "queued": ("排队中", AppIcon.PAUSE, Colors.TEXT_SECONDARY),
            "thinking": ("思考中", AppIcon.ROBOT, Colors.INFO),
            "streaming": ("生成中", AppIcon.EDIT, Colors.INFO),
            "question": ("待确认", AppIcon.FEEDBACK, Colors.WARNING),
            "error": ("出错", AppIcon.WARNING, Colors.ERROR),
        }.get(self._chat_state, ("空闲", AppIcon.CHAT, Colors.TEXT_SECONDARY))

    def _chat_icon(self) -> QIcon:
        _, icon, color = self._chat_presentation()
        return icon.icon(color=qcolor_from_token(color))

    def set_chat_tab(self, title: Optional[str], state: str = "idle") -> None:
        """全屏时显示当前会话；传 None 撤下入口。"""
        tab = self._chat_tab
        if title is not None:
            title = title.strip() or "新对话"
        title_changed = title != self._chat_title
        if not title_changed and (title is None or state == self._chat_state):
            return
        self._chat_title = title
        if title is not None:
            if state != self._chat_state:
                self._chat_state = state
                tab._refresh_icon()
            tab.set_text(title)
            status = self._chat_presentation()[0]
            tab.setToolTip(f"{title} · {status}\n在全屏中查看对话")
            tab.setAccessibleName(f"查看对话：{title}，{status}")
        if title_changed:
            if title is None:
                for button in self._tab_buttons:
                    button.setMinimumWidth(0)
                    button.setMaximumWidth(TAB_MAX_WIDTH)
            tab.setVisible(title is not None)
            self._chat_exit_button.setVisible(title is not None)
            self._sync_tab_scroll()

    def set_header_insets(self, left: int, right: int) -> None:
        """页签与窗口按钮同排，撑满时也要避开左侧浮在内容区上的开关。"""
        bar = self._tab_bar_host.layout()
        if bar is None:
            return
        margins = bar.contentsMargins()
        if margins.left() == left and margins.right() == right:
            return
        margins.setLeft(left)
        margins.setRight(right)
        bar.setContentsMargins(margins)
        self._sync_tab_scroll()

    def _fit_fullscreen_tabs(self, available: int, more_width: int) -> tuple[int, bool]:
        """按净宽分配固定对话入口和滚动页签，返回视口宽度与溢出状态。"""
        # 对话切换选中态时不挪动右箭头。
        tab = self._chat_tab
        label = tab._label
        font = label.font()
        font.setWeight(QFont.Bold)
        padding = tab.sizeHint().width() - label.sizeHint().width()
        natural = padding + QFontMetrics(font).horizontalAdvance(self._chat_title or "") + 2
        chat_width = min(natural, TAB_MAX_WIDTH)
        count = len(self._tab_buttons)
        if not count:
            tab.setFixedWidth(min(chat_width, max(padding, available)))
            return 0, False

        # 一页至少留出短文件名和关闭钮。短标题只按实际宽度算，单页无需「更多」。
        gap = self._tab_bar_layout.spacing()
        readable = 112
        widths = [b.sizeHint().width() for b in self._tab_buttons]
        needed = gap * (count - 1) + sum(min(w, readable) for w in widths)
        chat_min = min(chat_width, padding + 32)
        overflow = count > 1 and needed + chat_min > available
        budget = available - (more_width if overflow else 0)
        # 对话标题可略缩以多放一个完整标签，宽屏时仍为它保留合理的阅读宽度。
        reserve = min(chat_width, max(chat_min, budget // 5))
        slots = max(1, (budget - reserve + gap) // (readable + gap))
        target = slots * (readable + gap) - gap if overflow else needed
        share = budget // 2 if count == 1 else budget * 2 // 5
        chat_width = min(chat_width, share, budget - target)
        if chat_width < chat_min:
            chat_width = padding  # 极窄时只显示对话状态图标
        tab.setFixedWidth(chat_width)
        viewport = max(0, budget - chat_width)

        if overflow:
            # 整页签滚入视口，避免左右两端各露半个字。余下的几个像素交给行尾。
            minimum = maximum = (viewport + gap) // slots - gap
            viewport = slots * (maximum + gap) - gap
        else:
            minimum = 0
            # 短标题用不完的宽度让给长文件名，直到标题都放下或达到上限。
            remaining = viewport - gap * (count - 1)
            maximum = 224
            for i, width in enumerate(sorted(widths)):
                share = remaining // (count - i)
                if width >= share:
                    maximum = min(maximum, share)
                    break
                remaining -= width
        for button in self._tab_buttons:
            if button.minimumWidth() != minimum:
                button.setMinimumWidth(minimum)
            if button.maximumWidth() != maximum:
                button.setMaximumWidth(maximum)
        return viewport, overflow

    def _sync_tab_scroll(self) -> None:
        """同步页签内容宽度、溢出按钮和当前页签可见性。

        ``+`` 紧跟最后一个页签右侧（主流浏览器行为）：页签少时滚动区只占内容宽，
        ``+`` 紧随其后；溢出时滚动区压到可用宽，``+`` 仍在行内右端，
        并显示「更多」菜单。
        """
        if not hasattr(self, "_tab_host"):
            return
        if getattr(self, "_tab_drag", None) is not None:
            # 拖拽/落位动画期间布局由拖拽逻辑接管，不能重算页签区宽度
            return
        self._tab_scroll.stop_glide()
        has_tabs = bool(self._tab_ids)
        fullscreen = not self._chat_tab.isHidden()
        self._tab_bar_host.setVisible(has_tabs or fullscreen)

        bar = self._tab_bar_host.layout()
        margins = bar.contentsMargins()
        spacing = bar.spacing()
        avail = self._tab_bar_host.width() - margins.left() - margins.right() - spacing
        if not self._new_tab_button.isHidden():
            avail -= self._new_tab_button.width() + spacing
        more_width = self._more_tabs_button.width() + spacing
        if fullscreen:
            avail -= self._chat_exit_button.width() + 2 * spacing
            avail, overflow = self._fit_fullscreen_tabs(avail, more_width)

        self._tab_bar_layout.activate()
        content_w = max(0, self._tab_bar_layout.sizeHint().width())
        self._tab_host.resize(content_w, self._tab_host.height())
        if not fullscreen:
            overflow = has_tabs and content_w > max(0, avail)
            if overflow:
                avail -= more_width
        self._more_tabs_button.setVisible(overflow)
        self._more_tabs_button.setToolTip(f"显示全部页签（{len(self._tab_ids)}）")
        scroll_w = max(0, min(content_w, avail))
        self._tab_scroll.setFixedWidth(scroll_w)
        bar.activate()
        if not overflow:
            self._tab_scroll.horizontalScrollBar().setValue(0)
        index = self.current_tab()
        if 0 <= index < len(self._tab_buttons):
            button = self._tab_buttons[index]
            if not self._chat_active:
                self._tab_scroll.ensureWidgetVisible(button, 0 if fullscreen else 12, 0)
                self._indicator_ctl.move_to(button.geometry(), animate=False)
            if fullscreen and overflow:
                # 对话页缩放时也要对齐，但不把用户滚开的列表拉回当前页。
                scroll = self._tab_scroll.horizontalScrollBar()
                step = button.width() + self._tab_bar_layout.spacing()
                scroll.setValue(round(scroll.value() / step) * step)

    def _on_tab_clicked(self, tab_id: str) -> None:
        """页签点击：按 tab_id 定位 stack 索引（与 _tab_ids 顺序一致）"""
        idx = self._tab_id_index(tab_id)
        if idx is not None:
            # 点当前页签不构成「主动使用」：双击当前页签切换撑满时，第一次按下
            # 先发 clicked，若在此清掉自动展开标记，关闭最后一个内容页签就不再
            # 自动收起工作台
            if idx != self.current_tab() and tab_id not in self._start_tabs:
                self.user_content_requested.emit()
            # user=True：用户主动切换才发射 current_tab_changed → 宿主写页签记忆
            self._activate_content_tab(idx)

    def _on_tab_double_clicked(self, tab_id: str) -> None:
        """双击页签：切换工作台撑满/退出撑满（单击已先切到该页签）。"""
        self.tab_double_clicked.emit()

    def _tab_id_index(self, tab_id: str) -> Optional[int]:
        # 批量摘挂时按钮尚未同步，查询以页面栈为准。
        try:
            return (self._tab_order if self._batching_tabs else self._tab_ids).index(tab_id)
        except ValueError:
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
        ids = self._tab_order if self._batching_tabs else self._tab_ids
        if 0 <= index < len(ids):
            return ids[index]
        return None

    # ── 插件页签 reconcile（宿主在 refresh_workbench 时调用） ──

    def sync_plugin_pages(
        self,
        tabs: List[Any],
        force: bool = False,
        force_plugin: str = "",
    ) -> None:
        """按插件注册表同步插件清单（不自动把注册页铺成页签）

        注册表决定两件事：开始页网格里有哪些插件可打开、已打开插件页的标题/归属。
        页签只包含用户真正打开的页（开始页 / 插件页 / 卡片页）；未打开的插件
        不构建 widget、不占内容栈。

        - 新注册：只刷新开始页清单，不自动开 tab
        - 注销：若其页正在打开 → 关闭该页签并销毁 widget；否则仅从开始页移除
        - force=True / force_plugin：只重建**已打开**的插件页（热重载换新实现）
        - 残缺 context 自愈：已打开页的 context 缺 backend 时原位重建（宿主能提供
          完整 context 才触发）

        Args:
            force_plugin: 需定向重建的**插件名**（不是 page_id）。
        """
        ordered = sorted(tabs or [], key=lambda info: int((getattr(info, "metadata", None) or {}).get("order_hint", 0)))
        infos = {info.page_id: info for info in ordered}
        order = list(infos)

        cur_id = self.current_tab_id()
        prev_sig = tuple((pid, getattr(self._plugin_infos.get(pid), "label", None)) for pid in self._page_order)
        sig = tuple((pid, getattr(infos[pid], "label", None)) for pid in order)
        self._plugin_infos = infos
        self._page_order = order

        # 1) 注销：关闭仍在打开的已注销插件页（_finalize 会重建页签条/修正选中）
        removed = [pid for pid in list(self._tab_order) if pid in self._plugin_widgets and pid not in infos]
        if removed:
            with self.batch_tab_updates():
                for pid in removed:
                    self._close_plugin_tab(pid, user=False)

        # 2) 强制重建 / 残缺 context 自愈（只作用于已打开的插件页）
        rebuild: List[str] = []
        if force:
            rebuild = list(self._plugin_widgets.keys())
        elif force_plugin:
            rebuild = [pid for pid, owner in self._page_owner.items() if owner == force_plugin]
        elif self._plugin_widgets:
            # ★ 残缺 context 自愈（插件页通用）：工作台 frame 在 hover 预览期间会被
            #   setParent 到浮层，此时构建出的插件页可能只拿到残缺 UI context
            #   （缺 backend）—— 检测到就原位重建；仅当宿主此刻确实能提供
            #   backend 才触发，避免无 backend 的测试/降级环境反复销毁重建。
            broken = [pid for pid, w in self._plugin_widgets.items() if self._page_context_incomplete(w)]
            if broken:
                try:
                    probe_ctx = self._host_window()._build_ui_context()
                except Exception:
                    probe_ctx = {}
                if (probe_ctx or {}).get("backend"):
                    rebuild = broken

        for pid in rebuild:
            info = infos.get(pid)
            if info is not None and pid in self._plugin_widgets:
                self._rebuild_plugin_widget(pid, info)

        # 3) 页签条标签 / 开始页清单同步
        if sig != prev_sig or removed:
            self._refresh_start_pages()
        # 批量摘页结束时已用最新的 infos 同步页签条。
        if not removed or rebuild:
            self._rebuild_tab_bar()

        # 4) 选中对齐：当前页仍存在则保持；已被移除时按原位置收敛邻居
        if not self._tab_order:
            self.open_start_tab(activate=True)
            return
        if cur_id in self._tab_order:
            idx = self._tab_order.index(cur_id)
        else:
            idx = min(max(self._logical_index, 0), len(self._tab_order) - 1)
        self.set_current_tab(idx)

    def default_page_id(self) -> Optional[str]:
        """默认落点 tab_id = 第一个开始页页签（无开始页时 None）"""
        return self.start_tab_id()

    def apply_default_landing(self) -> bool:
        """切到默认落点（开始页）：宿主在「当前对话窗口没有页签记忆」时调用。

        ★ user=False：不发射 current_tab_changed、不写 per-window 记忆，
          用户主动切页后才锁定其选择。
        """
        for idx, tab_id in enumerate(self._tab_order):
            if tab_id in self._start_tabs:
                self.set_current_tab(idx)
                return True
        self.open_start_tab(activate=True)
        return True

    def refresh_current_page_data(self) -> None:
        """让当前页自拉数据（插件页可选协议：``refresh_data()``）

        宿主不再为具体页面推送数据（原 ``update_artifacts`` / ``update_project``）：
        页自己从 ``context`` / 活跃窗口取数，宿主只发「刷新」这一个无参指令，
        从而不承载任何页面专属逻辑。
        """
        page = self._stack.currentWidget()
        if page is not None and any(page is p for p in self._start_tabs.values()):
            # 开始页：切回 / 刷新时同步最新插件清单（含右侧容器卡片）
            self._refresh_start_pages()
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

    def _subscribe_events(self) -> None:
        """QObject 销毁时已断开自身槽，使用独立回调从原总线移除订阅。"""
        from ..dependencies import base_events, event_bus

        bus = event_bus()
        for event, handler in (
            (base_events.EV_WORKBENCH_BADGES_CHANGED, self._on_badges_changed),
            (base_events.EV_WORKBENCH_TABS_CHANGED, self._on_tabs_changed),
            (base_events.EV_PROJECT_CHANGED, self._on_project_changed_event),
        ):
            bus.subscribe(event, handler)
            self.destroyed.connect(lambda _, key=event, cb=handler: bus.unsubscribe(key, cb))

    def _on_project_changed_event(self, payload: dict) -> None:
        """项目 / 工作目录变更：只对当前页派发

        非当前页不派发：用户切到该页时 ``set_current_tab`` →
        ``refresh_current_page_data()`` 会调页面 ``refresh_data()`` 补刷。
        """
        if sip.isdeleted(self) or not project_changed.is_active_window(payload.get("window_id", "")):
            return
        project_changed.dispatch_project_changed(
            self._stack.currentWidget(),
            project=payload.get("project", ""),
            workdir=payload.get("workdir", ""),
            window_id=payload.get("window_id", ""),
        )

    def _build_page_context(self, plugin_name: str = "") -> Dict[str, Any]:
        """页面创建、补注和后续操作都从当前宿主取得该插件的上下文。"""
        from ..ui_plugin_registry import callback_context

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
        # 用户点击时做短距离方向过渡，程序化切窗恢复直接落位。
        direction = 0
        if user and changed and not self._chat_active:
            direction = 1 if index > prev_idx else -1
        switched = False
        if direction != 0:
            switched = self._slide.switch(index, direction, on_switched=self.refresh_current_page_data)
        if not switched:
            # 直接切到新目标时，不能先显示并刷新已经过时的中间页。
            self._slide.finish_now(commit=not changed)
            self._stack.setCurrentIndex(index)
        # 逻辑选中先于高亮/胶囊写入：两者都读它，且滑动段1 stack 仍是旧页
        self._logical_index = index
        if user and self._chat_active:
            self._host_window()._set_fullscreen_chat(False)
        for i, btn in enumerate(self._tab_buttons):
            btn.set_active(not self._chat_active and i == index)
        # 滑动指示器：用户点击切换时滑过去；程序性切换（切窗恢复 saved）瞬移落位
        target = self._active_tab_geometry()
        if target is not None:
            # 跨屏定位时滚动区会瞬移，胶囊也要同时到位，不能从屏外追赶目标。
            controller = self._indicator_ctl
            distance = abs(target.center().x() - controller.indicator.geometry().center().x())
            if distance >= self._tab_scroll.viewport().width():
                controller.snap_to_active(immediate=True)
            else:
                controller.move_to(target, animate=user)
        self._tab_scroll_timer.start(0)
        # 通知宿主记录（当前页签按对话窗口独立记忆，见 TabManagerWindow 回调）
        if user:
            self.current_tab_changed.emit(index)
        if changed and not switched:
            self.refresh_current_page_data()
        # 切页补刷外观：目标页在主题切换期间是隐藏的（只置脏没刷），
        # 这里补到当前纪元。用 widget(index) 取目标页而非 currentWidget()：
        # 滑动段1 期间 stack 仍是旧页，取 currentWidget 会刷错页。
        try:
            from ..utils.theme_style import ensure_theme_fresh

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
        return widget if widget is not None and not sip.isdeleted(widget) else None

    # ── 主题 ──

    def refresh_style(self) -> None:
        Colors.refresh()
        # 嵌入式：背景透明（由外层 #workbenchFrame 圆角矩形容器提供背景）
        self.setStyleSheet("QWidget#workbenchPanel { background: transparent; border: none; }")
        self._tab_bar_host.setStyleSheet(
            " QWidget#workbenchTabBarHost, QScrollArea#workbenchTabScroll { background: transparent; border: none; }"
            f" QToolButton#exitWorkbenchFullscreen, QToolButton#moreTabsButton, QToolButton#newWorkbenchTabButton {{ color: {Colors.TEXT_SECONDARY}; background: transparent; border: 1px solid transparent;"
            f" border-radius: 6px; padding: 0; }}"
            " QToolButton#exitWorkbenchFullscreen:hover, QToolButton#exitWorkbenchFullscreen:pressed,"
            f" QToolButton#moreTabsButton:hover, QToolButton#moreTabsButton:pressed,"
            f" QToolButton#newWorkbenchTabButton:hover, QToolButton#newWorkbenchTabButton:pressed {{ color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG}; }}"
            " QToolButton#moreTabsButton::menu-indicator { image: none; width: 0; }"
        )
        self._more_tabs_menu.setStyleSheet(
            f"QMenu#workbenchMoreTabsMenu {{ background: {Colors.CARD_BG.format(alpha=255)}; border: 1px solid {Colors.BORDER};"
            " border-radius: 10px; padding: 6px; }"
            f" QLineEdit, QLabel {{ background: transparent; border: none; color: {Colors.TEXT_PRIMARY};"
            f" {get_font_family_css()} {font_size_css(12)} }}"
            f" QLineEdit {{ padding: 4px; }} QLabel {{ color: {Colors.TEXT_SECONDARY}; }}"
            f" QListWidget#workbenchMoreTabsScroll {{ background: transparent; border: none; outline: none;"
            f" color: {Colors.TEXT_PRIMARY}; {get_font_family_css()} {font_size_css(12)} }}"
            " QListWidget::item { border-radius: 8px; padding: 0 30px 0 10px; }"
            f" QListWidget::item:hover {{ background: {Colors.HOVER_BG}; }}"
            f" QListWidget::item:selected {{ background: {Colors.SELECTED_BG}; color: {Colors.TEXT_PRIMARY}; }}"
            f" QScrollBar:vertical {{ width: 6px; background: transparent; margin: 3px 1px; }}"
            f" QScrollBar::handle:vertical {{ background: {Colors.BORDER}; border-radius: 3px; min-height: 22px; }}"
            " QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
        )
        self._chat_tab.refresh_style()
        self._chat_exit_button.setIcon(AppIcon.CHEVRON_RIGHT_MED.icon(color=qcolor_from_token(Colors.TEXT_SECONDARY)))
        self._more_tabs_button.setIcon(AppIcon.MORE.icon(color=qcolor_from_token(Colors.TEXT_SECONDARY)))
        self._more_tabs_button.setIconSize(QSize(14, 14))
        self._new_tab_button.setIcon(AppIcon.ADD.icon(color=qcolor_from_token(Colors.TEXT_SECONDARY)))
        self._new_tab_button.setIconSize(QSize(14, 14))
        if hasattr(self, "_tab_drop_indicator"):
            self._tab_drop_indicator.setStyleSheet(
                f"background-color: {Colors.TEXT_ACCENT}; border-radius: 1px;"
            )
        for btn in self._tab_buttons:
            btn.refresh_style()
        from ..utils.theme_style import refresh_page_theme

        for widget in self._plugin_widgets.values():
            refresh_page_theme(widget)
        for entry in self._card_tabs.values():
            widget = entry.get("widget")
            if widget is not None:
                refresh_page_theme(widget)
        for page in self._start_tabs.values():
            try:
                page.refresh_theme()
            except RuntimeError:
                pass

    def refresh_theme(self) -> None:
        """ThemeManager 协议入口（dispatch_refresh 只认 refresh_theme）

        ★ 此前只实现 refresh_style：register_refresh_target 注册了本面板，
        但 dispatch 的 hasattr(widget, "refresh_theme") 探测落空 → 静默跳过，
        主题切换时整面板（含工作树/文件树插件页）都不刷新。
        """
        self.refresh_style()
