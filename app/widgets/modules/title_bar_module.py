# -*- coding: utf-8 -*-
"""title_bar 模块 — 会话栏（项目/标题/右侧按钮组）

源 main_widget.py L2878-L3013（setup_ui 段，搬运时基线）。
属性契约（host.setattr，全量搬运原 self.* 赋值）：
- _project_branch_container  QFrame（项目+分支组合容器）
- _project_avatar           _ProjectChip（文件夹 icon + 项目名，点击切项目）
- _project_label            _ProjectChip（与 _project_avatar 同一枚，兼容旧属性名）
- _branch_widget            插件 BranchChip（slot="branch" 装配；worktree-manager 缺失时为 None）
- title_edit                TitleEditWidget（行内标题编辑；显示态即会话下拉按钮）
- balance_display           BalanceDisplay（余额/用量，稍后入底部工具栏）
- coding_plan_ring          CodingPlanRing（编码计划圆环）
- _coding_plan_hidden       bool（圆环初始隐藏标记）
- context_usage_ring        ContextUsageRing（上下文用量圆环）
- diff_btn                  TransparentToolButton（差异对比）

极简化：移除 _pb_separator（▸ 三角连接符），avatar 与分支之间靠 8px 留白 + 视觉重量差分组。
容器不再 hover，avatar 与 branch 各自独立 hover（语义不同：切项目 vs 打开工作树页）。

2026-12-12（Codex 式标题栏）：右上角三点「更多」按钮退场（``_share_btn`` 随之
删除），会话操作菜单改由标题本身弹出——标题文字右侧有下拉箭头，点文字或箭头
即弹菜单。项目标识从「彩色缩写方块」改为「文件夹 icon + 项目名」，与空会话
输入框上沿的 ProjectTray 同一语法。

host 方法/属性引用均经 getattr 兜底（模块对宿主弱耦合：主程序路径下解析为真实方法，
行为零变化；测试 stub 缺失时静默跳过）。
"""

import sys

from PyQt5.QtCore import QEvent, QPoint, QSize, QTimer, Qt
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QApplication, QFrame, QHBoxLayout, QMenu, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from app.plugins.contracts.ui_module import UIModule
from app.utils.app_icon import AppIcon
from app.utils.design_tokens import Colors, font_size_css, opaque_surface_color
from app.utils.scroll_tuning import scroll_wheel_to
from app.utils.utils import get_font_family_css, get_icon, get_unified_font


class _ProjectChip(QPushButton):
    """标题栏项目胶囊：与空会话托盘 ProjectTray.handle 完全同款渲染。

    复用同一套 ``QPushButton#projectTrayHandle`` 外观：folder 15px 图标 +
    12px 主色文字 + padding 3px 8px + hover HOVER_BG 圆角 9px。分支胶囊
    （BranchChip）本就由托盘与标题栏共用，所以托盘、标题栏两处的项目/分支
    观感一致。

    点击 = 展开/收起项目选择面板。
    """

    _MAX_TEXT_W = 220

    def __init__(self, project: str, parent=None):
        super().__init__(parent)
        self.setObjectName("projectTrayHandle")
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(15, 15))
        self.setIcon(get_icon("folder"))
        self._project = ""
        self._apply_style()
        self.setText(project)

    def setText(self, project: str) -> None:
        self._project = project or ""
        self._sync_text()

    def setStyleSheet(self, sheet: str) -> None:
        """宿主旧刷新链会给 _project_label 塞一份项目名 QSS（13px 主色）。

        那套样式会毁掉与托盘一致的按钮外观，这里只把它当主题刷新信号。
        """
        if "QLabel {" in sheet:
            self._apply_style()
            return
        super().setStyleSheet(sheet)

    def _sync_text(self) -> None:
        self.ensurePolished()
        fm = self.fontMetrics()
        elided = fm.elidedText(self._project, Qt.ElideRight, self._MAX_TEXT_W)
        super().setText(elided.replace("&", "&&"))
        self.adjustSize()

    def _apply_style(self) -> None:
        Colors.refresh()
        sheet = f"""
            QPushButton#projectTrayHandle {{
                {get_font_family_css()} {font_size_css(12)}
                color: {Colors.TEXT_PRIMARY};
                background: transparent;
                border: 1px solid transparent;
                border-radius: 9px;
                padding: 3px 8px;
            }}
            QPushButton#projectTrayHandle:hover, QPushButton#projectTrayHandle:pressed {{
                background: {Colors.HOVER_BG};
            }}
        """
        if getattr(self, "_last_sheet", None) != sheet:
            self._last_sheet = sheet
            QPushButton.setStyleSheet(self, sheet)
        self._sync_text()


class SessionBar(QWidget):
    """chat 区顶部的会话标题条（布局内实体控件）。

    历史实现由两层独立顶层窗组成（渐变 backdrop + 透明 surface），靠全局事件
    过滤器跟踪几何、按遮挡区域裁剪遮罩、持有 WebEngine 合成表面，并在
    WM_SIZING 里手动平移浮层。这些机制每帧都要重算几何与遮罩，窗口 resize
    还要等 Qt relayout 后才对齐，体感就是额外开销与跟手延迟。

    改为布局内的普通控件后：父布局把它放在滚动区正上方，resize 由 Qt 布局
    一次完成；标题不再覆盖内容，滚动消息不会从它下面穿过，遮罩、表面持有与
    WM_SIZING 同步全部删除。

    保留两处让位：
    - 右上窗口按钮压住标题行时，title_row 右留白止于按钮组左界（标题下拉不被盖住）；
    - macOS 主窗沿用原生标题栏中间槽（title_row 借出，本控件高度归零）。
    """

    #: 标题行下方呼吸留白。行内控件高度是对齐契约的一部分（28px 时图标
    #: 中线落在 18~19，与右上 36×38 窗口按钮同带），不能再放大；标题条
    #: 整体加高只加在底边留白上（2026-12-04「标题高度太窄」）。
    BOTTOM_PAD = 6

    #: 欢迎页顶部空白拖拽带高度。欢迎卡不再贴标题栏：会话条在欢迎态收缩成
    #: 这条空白带，按住拖动窗口、双击最大化，卡片从带子下沿开始。
    WELCOME_BAND = 20

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("sessionBar")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._scroll_area = None
        self._message_layout = None
        self._viewport_top_margin = 0
        self._message_top_margin = 0
        self._welcome_active = False
        self._mac_title_bar = None
        self._top_cards = None
        self._top_drag = None
        self._drag_press = None
        self._base_color = QColor()
        self.title_row = QWidget(self)
        row_layout = QVBoxLayout(self)
        row_layout.setContentsMargins(0, 0, 0, self.BOTTOM_PAD)
        row_layout.setSpacing(0)
        row_layout.addWidget(self.title_row)
        self.refresh_theme()

    def sizeHint(self):
        hint = self.title_row.sizeHint()
        if self._welcome_active:
            # 欢迎态只剩空白拖拽带：高度不随标题行内容变化
            return QSize(hint.width(), self.WELCOME_BAND)
        return hint + QSize(0, self.BOTTOM_PAD)

    # ── 挂载 ──────────────────────────────────────────────

    def mount_on(self, area, message_layout) -> None:
        """插进对话页布局，占住滚动区上方一行。"""
        self._scroll_area = area
        self._message_layout = message_layout
        self._viewport_top_margin = area.viewportMargins().top()
        self._message_top_margin = message_layout.contentsMargins().top()
        host = area.parentWidget()
        layout = host.layout() if host is not None else None
        top_cards = getattr(host, "_top_card_container", None)
        if layout is not None and layout.indexOf(area) >= 0:
            # 标题行钉在对话页最顶：TOP 卡片容器（分享对话等系统卡）排在它下方，
            # 卡片展开时出现在标题行下面，而不是把标题行顶上去。
            anchor = top_cards if isinstance(top_cards, QWidget) and layout.indexOf(top_cards) >= 0 else area
            if layout.indexOf(self) != layout.indexOf(anchor) - 1:
                layout.removeWidget(self)
                # removeWidget 之后锚点索引可能前移，必须重新取一次。
                layout.insertWidget(max(0, layout.indexOf(anchor)), self)
        if isinstance(top_cards, QWidget) and top_cards is not self._top_cards:
            if self._top_cards is not None:
                self._top_cards.removeEventFilter(self)
            self._top_cards = top_cards
            top_cards.installEventFilter(self)
        self._apply_welcome_band(self._welcome_active)
        self.refresh_theme()
        self._sync_message_inset()
        self._sync_top_pad()

    def _attach_owner(self) -> None:
        """窗口相关装配：顶行拖动与 chatFrame 顶边标记。

        mount 发生在页面 setup_ui 期间，此时页面还未加入主窗，window() 不是
        TabManagerWindow；必须等 showEvent 后再取宿主。
        """
        owner = self.window()
        bar = getattr(owner, "titleBar", None)
        if bar is None:
            return
        top_drag = getattr(bar, "top_row_drag", None)
        if top_drag is not None and self._top_drag is not top_drag:
            self._top_drag = top_drag
            self.title_row.installEventFilter(top_drag)
            host_window = getattr(owner, "get_current_window", lambda: None)()
            title_edit = getattr(host_window, "title_edit", None)
            if title_edit is not None:
                title_edit._label.installEventFilter(top_drag)
                title_edit._edit.installEventFilter(top_drag)
                # 标题标签改成 Maximum 后短标题的行尾会空出一段：整控件也接拖动，
                # 否则那段空白既不能拖窗也不响应双击最大化。
                title_edit.installEventFilter(top_drag)
        if hasattr(owner, "set_session_backdrop"):
            # 仅作标记：会话页的 chatFrame 顶边收紧到 6px，不再给窗口按钮预留
            # 整条标题栏高度（判定见 TabManagerWindow._sync_chat_top_margin）。
            owner.set_session_backdrop(self)

    # ── 布局让位 ──────────────────────────────────────────

    def _sync_top_pad(self) -> None:
        if self._mac_title_bar is not None:
            return
        layout = self.title_row.layout()
        if layout is None:
            return
        pad_right = 0
        owner = self.window()
        title_bar = getattr(owner, "titleBar", None)
        mac_main_header = bool(getattr(title_bar, "_is_mac", False) and getattr(title_bar, "sidebar_pages", False))
        if mac_main_header:
            workbench_visible = bool(getattr(owner, "is_workbench_visible", lambda: False)())
            pad_right = 0 if workbench_visible else 42
        else:
            # 标题行恒在 TOP 卡片容器之上，始终与右上窗口按钮同带，恒需右侧让位。
            pad_right = self._window_controls_pad()
        pad_left = 0
        safe_right = self._mac_sidebar_button_right()
        if safe_right:
            pad_left = max(0, safe_right - self.mapToGlobal(QPoint(0, 0)).x())
        margins = layout.contentsMargins()
        if margins.right() != pad_right or margins.left() != pad_left:
            margins.setLeft(pad_left)
            margins.setRight(pad_right)
            layout.setContentsMargins(margins)
            # 工作台动画每帧改对话区宽 → resizeEvent → 这重算 pad
            # 只 updateGeometry 标脏会让标题行慢一帧重排
            layout.activate()
            self.title_row.updateGeometry()

    def _window_controls_pad(self) -> int:
        """标题行右端止于窗口按钮组左界（按钮压在同一水平带时）。"""
        bar = self._owner_title_bar()
        controls = getattr(bar, "window_controls", None)
        if controls is None or not controls.isVisible():
            return 0
        right = bar.mapToGlobal(QPoint(bar.width() - controls.sizeHint().width(), 0)).x() - 1
        return max(0, self.mapToGlobal(QPoint(self.width(), 0)).x() - right)

    def eventFilter(self, obj, event):
        if obj is self._top_cards and event.type() in (QEvent.Show, QEvent.Hide, QEvent.Resize):
            self._sync_top_pad()
        return False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_top_pad()

    # ── 绘制/交互 ─────────────────────────────────────────

    def refresh_theme(self) -> None:
        Colors.refresh()
        # 与消息容器共用同一份预合成实底：容器是实底时标题条同色无缝；
        # 壁纸/场景主题容器透明时标题条也保持透明，让背景连续。
        container = self._scroll_area.widget() if self._scroll_area is not None else None
        if container is not None and container.autoFillBackground():
            self._base_color = QColor(container.palette().color(container.backgroundRole()))
        else:
            self._base_color = None
        self.update()

    def paintEvent(self, event):
        if self._base_color is None:
            return
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._base_color)
        painter.end()

    def wheelEvent(self, event):
        area = self._scroll_area
        if area is not None and scroll_wheel_to(area, event):
            event.accept()
        else:
            super().wheelEvent(event)

    # ── 欢迎态拖拽带：按住移动窗口 / 双击最大化 ─────────────────

    def _welcome_band_drag(self):
        """欢迎态才有拖拽带；返回可以发起系统移动的标题栏。"""
        if not self._welcome_active:
            return None
        bar = self._owner_title_bar()
        if bar is None or not hasattr(bar, "_start_system_move"):
            return None
        return bar

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._welcome_band_drag() is not None:
            self._drag_press = event.globalPos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        press = self._drag_press
        if press is None:
            super().mouseMoveEvent(event)
            return
        if not (event.buttons() & Qt.LeftButton):
            self._drag_press = None
            super().mouseMoveEvent(event)
            return
        pos = event.globalPos()
        if (pos - press).manhattanLength() < QApplication.startDragDistance():
            event.accept()
            return
        self._drag_press = None
        bar = self._welcome_band_drag()
        if bar is not None:
            bar._start_system_move(pos)
        event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_press = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        bar = self._welcome_band_drag()
        if event.button() == Qt.LeftButton and bar is not None:
            self._drag_press = None
            bar._toggle_max_state()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    @property
    def message_overlap(self) -> int:
        """标题条不覆盖消息区：阅读跳转不再需要垫偏移。"""
        return 0

    # ── 显隐 / 平台 ───────────────────────────────────────

    def set_welcome_mode(self, active: bool) -> None:
        self._welcome_active = active
        self._apply_welcome_band(active)
        self._sync_message_inset()

    def _apply_welcome_band(self, active: bool) -> None:
        """欢迎态：标题行收起，整条收缩为顶部空白拖拽带；会话态恢复整行。"""
        self.title_row.setVisible(not active)
        self._drag_press = None
        if active:
            self.setFixedHeight(self.WELCOME_BAND)
        else:
            # 16777215 = QWIDGETSIZE_MAX：清掉 setFixedHeight 留下的上下限
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
        self.setVisible(True)
        self.updateGeometry()

    def _sync_message_inset(self) -> None:
        """欢迎页让欢迎卡贴视口顶（顶留白归零），回到会话页恢复原基线。

        实心标题条不覆盖消息区，但欢迎页沿用旧口令：视口顶距与消息 layout
        top margin 同时清零，欢迎卡才能从滚动区 y=0 开始。
        """
        area = self._scroll_area
        if area is None:
            return
        margins = area.viewportMargins()
        top = 0 if self._welcome_active else self._viewport_top_margin
        if margins.top() != top:
            margins.setTop(top)
            area.setViewportMargins(margins)
        if self._message_layout is not None:
            msg_margins = self._message_layout.contentsMargins()
            msg_top = 0 if self._welcome_active else self._message_top_margin
            if msg_margins.top() != msg_top:
                msg_margins.setTop(msg_top)
                self._message_layout.setContentsMargins(msg_margins)

    def showEvent(self, event):
        super().showEvent(event)
        if self._scroll_area is None:
            return
        self._attach_owner()
        self._sync_top_pad()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self.title_row.parentWidget() is not self:
            bar = self._mac_title_bar
            if bar is not None:
                self.title_row.removeEventFilter(bar.top_row_drag)
            self.title_row.setParent(self)
            self.layout().addWidget(self.title_row)
            self.title_row.show()
            self._mac_title_bar = None
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
            self.updateGeometry()
            return
        owner = self.window()
        if getattr(getattr(owner, "titleBar", None), "session_backdrop", None) is self:
            owner.set_session_backdrop(None)

    def _get_mac_title_bar(self):
        if sys.platform != "darwin":
            return None
        owner = self.window()
        bar = getattr(owner, "titleBar", None)
        if getattr(bar, "session_slot", None) is not None:
            return bar
        try:
            from app.widgets.tab_manager_window import TabManagerWindow

            manager = TabManagerWindow.get_instance()
            if manager is not None and id(owner) in getattr(manager, "_window_to_index", {}):
                return getattr(manager, "titleBar", None)
        except Exception:  # noqa: BLE001 — 主窗口尚未创建时保留独立窗口布局
            pass
        return None

    def _owner_title_bar(self):
        bar = self._mac_title_bar or getattr(self.window(), "titleBar", None)
        if bar is not None:
            return bar
        return self._get_mac_title_bar()

    def _mac_sidebar_button_right(self) -> int:
        """mac 侧栏折叠按钮右缘 + 8（全局 x）；非 mac 或取不到按钮返回 0。"""
        bar = self._owner_title_bar()
        if not getattr(bar, "_is_mac", False):
            return 0
        button = getattr(bar, "_sidebar_btn", None)
        if button is None or button.isHidden() or not button.isVisibleTo(bar):
            return 0
        return button.mapToGlobal(button.rect().topRight()).x() + 8


class TitleBarModule(UIModule):
    """会话栏模块：项目/分支容器 + 标题编辑 + 右侧按钮组，挂入 host 根布局"""

    module_id = "title_bar"

    def build(self, host) -> None:
        from PyQt5.QtCore import Qt
        from PyQt5.QtWidgets import QFrame, QHBoxLayout
        from app.utils.utils import get_font_family_css
        from app.widgets.ui_helpers import TitleEditWidget, font_size_css
        from app.widgets.balance_display import BalanceDisplay
        from app.widgets.coding_plan_ring import CodingPlanRing
        from app.widgets.context_usage_ring import ContextUsageRing

        # host 弱耦合回调/属性（主程序路径解析为真实方法，测试 stub 缺失则兜底）
        _current_project = getattr(host, "_current_project", "")
        on_project_toggle = getattr(host, "_toggle_project_selector_panel", None)
        refresh_branch_widget_style = getattr(host, "_refresh_branch_widget_style", lambda: None)
        refresh_project_branch_style = getattr(host, "_refresh_project_branch_style", lambda: None)
        is_duplicate_window = getattr(host, "_is_duplicate_window", False)
        source_window = getattr(host, "_source_window", None)
        copy_branch_from = getattr(host, "_copy_branch_from", lambda *_a: None)
        update_branch = getattr(host, "_update_branch", lambda: None)
        on_title_edit_finished = getattr(host, "_on_title_edit_finished", None)
        # 差异按钮入口已移除；保留 host.diff_btn = None 的兼容，
        # 防止外部代码仍持有引用（见 main_widget._open_diff_viewer）。
        host.diff_btn = None

        layout = host.layout()

        # 标题栏分组分隔线（1px 竖线，用主题色 DIVIDER_COLOR）
        def _make_vdivider() -> QFrame:
            div = QFrame(host)
            div.setFrameShape(QFrame.VLine)
            div.setFixedHeight(18)
            div.setFixedWidth(1)
            Colors.refresh()
            div.setStyleSheet(f"color: {Colors.DIVIDER_COLOR}; background: {Colors.DIVIDER_COLOR}; border: none;")
            return div

        host._session_bar = SessionBar(host)
        session_bar_layout = QHBoxLayout(host._session_bar.title_row)
        session_bar_layout.setContentsMargins(0, 0, 0, 0)
        # 显式收紧三块（项目 / 分支 / 标题）之间的间距：默认 style spacing（6~9px）
        # 叠上 chip 自身 padding 后视觉留白过大（2026-12-12 截图反馈）。
        session_bar_layout.setSpacing(2)

        # ===== 项目+分支组合控件（一体感布局） =====
        # 项目 chip 与分支 chip 直接相邻（2px），分组感由各自的图标 + hover 底提供，
        # 不再画三角连接符。
        host._project_branch_container = QFrame(host)
        host._project_branch_container.setObjectName("projectBranchContainer")
        pb_layout = QHBoxLayout(host._project_branch_container)
        pb_layout.setContentsMargins(0, 0, 2, 0)  # 外缘留白交给 session_bar_layout.spacing
        pb_layout.setSpacing(2)  # avatar ↔ 分支的连接：纯留白（chip 内 padding 已自带视觉分组）

        # 项目胶囊（文件夹 icon + 项目名）：与空会话托盘 ProjectTray.handle
        # 完全同款（QPushButton#projectTrayHandle：15px folder + 12px 文字 +
        # hover HOVER_BG 圆角 9px），点击切项目。
        host._project_avatar = _ProjectChip(_current_project, host)
        host._project_avatar.setToolTip("点击切换项目")  # tooltip 在 _update_branch() 中动态更新（含项目名/路径/分支）
        if on_project_toggle is not None:
            host._project_avatar.clicked.connect(on_project_toggle)
        # 兼容旧属性契约：_project_label 与 _project_avatar 是同一枚按钮
        # （外部只用到 setText / setStyleSheet / mapTo）
        host._project_label = host._project_avatar
        pb_layout.addWidget(host._project_avatar)

        # Git 分支 chip：插件 slot 装配（worktree-manager 缺失时 slot 空置，无分支标签）
        # 分支点击 = 打开工作树页，avatar 点击 = 切项目，语义各自独立。
        # 点击行为/初始 tooltip/隐藏态均已内聚在插件的 BranchChip 内。
        host._branch_widget = None
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            _tb_info = UIPluginRegistry.get_instance().get_titlebar_widget("branch")
            if _tb_info is not None:
                host._branch_widget = _tb_info.widget_factory(host)
        except Exception:
            pass
        if host._branch_widget is not None:
            pb_layout.addWidget(host._branch_widget)

        refresh_project_branch_style()
        # 性能优化：复制/分支窗口直接从源窗口复制 git 分支标签状态，
        # 跳过同步 git 子进程（最坏可达 3s），避免重复窗口出现卡顿
        if is_duplicate_window and source_window is not None:
            copy_branch_from(source_window)
        else:
            update_branch()

        # 将组合控件加入布局
        # 标题编辑（行内编辑模式）
        host.title_edit = TitleEditWidget("新对话", host)
        # 显示态即会话下拉按钮：点标题文字/箭头弹会话操作菜单（原右上三点按钮退场）
        host.title_edit.menuRequested.connect(lambda: self._show_session_menu(host))
        font_css = get_font_family_css()
        Colors.refresh()
        title_style = f"""QLabel {{
            color: {Colors.TEXT_PRIMARY};
            {font_size_css(15)}
            font-weight: bold;
            padding: 0px 4px;
            border-radius: 10px;
            background-color: transparent;
            {font_css}
        }}
        QLineEdit {{
            color: {Colors.TEXT_PRIMARY};
            {font_size_css(15)}
            font-weight: bold;
            padding: 0px 4px;
            border-radius: 10px;
            background-color: transparent;
            border: none;
            {font_css}
        }}
        QLineEdit:focus {{
            background-color: {Colors.TOOLBAR_BG};
            border: 1px solid {Colors.BORDER};
        }}
    """
        host.title_edit.setStyleSheet(title_style)
        if on_title_edit_finished is not None:
            host.title_edit.returnPressed.connect(on_title_edit_finished)
            host.title_edit.editingFinished.connect(on_title_edit_finished)

        session_bar_layout.addWidget(host._project_branch_container)

        # 标题栏分组分隔线：[项目▸分支] │ [标题]
        session_bar_layout.addWidget(_make_vdivider())

        session_bar_layout.addWidget(host.title_edit, 1)  # 占据剩余空间

        # 先创建余额/用量/上下文组件（稍后添加到底部工具栏，模型选择右侧）
        host.balance_display = BalanceDisplay(host)
        host.coding_plan_ring = CodingPlanRing(host)
        # 圆环隐藏状态（ring 初始隐藏）：_on_coding_plan_result 据此判断
        # 是否打"无数据"日志，避免多标签页下无数据广播刷屏
        host._coding_plan_hidden = True
        host.context_usage_ring = ContextUsageRing(host)

        # 标题栏右侧：与窗口按钮留白（会话操作已内聚到标题下拉，不再占位）
        right_layout = QHBoxLayout()
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(2)
        right_layout.setAlignment(Qt.AlignVCenter)
        right_layout.addSpacing(4)

        session_bar_layout.addLayout(right_layout)
        layout.addWidget(host._session_bar)

    @staticmethod
    def _show_session_menu(host):
        """弹会话操作菜单（锚在标题下拉按钮下方，Codex 式）。

        2026-12-12 起入口是标题本身（``title_edit.menuRequested``），不再是右上
        三点按钮；菜单项集合与旧「更多」菜单一致。外观走 RoundedMenu 圆角卡片
        （透明底 + 10px 遮罩），项高/字号按 Codex 菜单放宽，并给出单键快捷键提示。
        """
        manager = getattr(host, "session_manager", None)
        session = manager.get_current_session() if manager else None
        if session is None:
            return
        history = host.history_manager
        pinned = history.get_pin_state(session.session_id) if history else None
        anchor = getattr(host, "title_edit", None) or getattr(host, "_session_bar", None)
        menu = QMenu(anchor)
        # 不用 RoundedMenu：它的圆角遮罩会把投影一起裁掉。这里用透明顶层窗 +
        # QSS 圆角（四角透明）叠 QGraphicsDropShadowEffect，菜单才有浮起的阴影。
        menu.setWindowFlags(menu.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        menu.setAttribute(Qt.WA_TranslucentBackground)
        menu.setMinimumWidth(236)
        menu.setFont(get_unified_font(10))
        Colors.refresh()
        menu.setStyleSheet(f"""
            QMenu {{
                {get_font_family_css()} {font_size_css(14)}
                background: {Colors.CARD_BG_SOLID};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.DIVIDER_COLOR};
                border-radius: 10px;
                padding: 6px;
            }}
            QMenu::item {{ padding: 9px 20px 9px 36px; border-radius: 7px; }}
            QMenu::icon {{ left: 12px; width: 16px; height: 16px; }}
            QMenu::item:selected {{ background: {Colors.HOVER_BG_STRONG}; }}
            QMenu::item:disabled {{ color: {Colors.TEXT_MUTED}; }}
            QMenu::separator {{ height: 1px; background: {Colors.DIVIDER_COLOR}; margin: 6px 10px; }}
        """)
        rename = menu.addAction(AppIcon.EDIT.icon(color=QColor(Colors.TEXT_PRIMARY)), "重命名会话")
        pin = menu.addAction(get_icon("取消置顶" if pinned else "置顶"), "取消置顶" if pinned else "置顶聊天")
        share = menu.addAction(AppIcon.SHARE.icon(color=QColor(Colors.TEXT_PRIMARY)), "分享对话")
        branch = menu.addAction(get_icon("分支"), "创建聊天分支")
        menu.addSeparator()
        archive = menu.addAction(get_icon("归档"), "归档")
        delete = menu.addAction(AppIcon.DELETE.icon(color=QColor(Colors.ERROR)), "删除")
        pin.setEnabled(pinned is not None)
        share.setEnabled(bool(session.messages))
        branch.setEnabled(bool(session.messages))
        can_remove = pinned is not None and not host._is_streaming
        archive.setEnabled(can_remove)
        delete.setEnabled(can_remove)
        # 左缘对齐标题、下缘贴标题行：菜单像从标题“拉开”出来的，而不是飘在行尾
        pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 2))
        selected = menu.exec_(pos)
        menu.deleteLater()
        if selected is None or manager.get_current_session() is not session or host.session_manager is not manager:
            return
        if selected == rename:
            edit_window = host.title_edit.window()
            edit_window.activateWindow()
            edit_window.raise_()
            QApplication.setActiveWindow(edit_window)
            host.title_edit.setReadOnly(False)
            QTimer.singleShot(50, host.title_edit._edit.setFocus)
        elif selected == share:
            host._on_share_clicked()
        elif selected == branch:
            host._safe_duplicate_window(branch=True)
        elif selected == pin:
            if history.set_session_pinned(session.session_id, not pinned):
                host._notify_history_data_changed()
                host._refresh_chat_tree()
        elif selected == archive or selected == delete:
            host._remove_current_chat(session.session_id, permanent=selected == delete)
