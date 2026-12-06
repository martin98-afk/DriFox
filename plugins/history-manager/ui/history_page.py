# -*- coding: utf-8 -*-
"""历史会话页（workbench_tab：``page_id="history-manager"``）

原为 ``app/widgets/workbench_panel.HistoryPage``（宿主内置页），现随
``history-manager`` 插件迁出：历史会话 / 归档 子页签 + 项目切换器 + 搜索框 +
右端导入按钮，**自带** ``HistoryCard``（会话列表本体）。

数据流（能力池化）：
- 列表数据：本页自拉，经 ``session.history`` 能力（``list`` / ``archived`` /
  ``projects`` 等闭包）取持久化历史会话；不再直连 ``HistoryManager`` 单例
- 纯数据写操作（置顶 / 移动项目 / 归档 / 恢复 / 删除 / 导入）：走
  ``session.history.write``；该能力内部已含宿主联动通知（历史页刷新 +
  欢迎卡片失效 + 跨窗口广播），插件不再自己调窗口方法
- 会话切换：``session.manage``（``select(session_id)`` / ``new()``）
- 项目面：读走 ``project.read``（当前项目 / 清单 / 元数据 / 根目录），写走
  ``project.write``（切换 / 新建 / 提交 / 归档 / 导入导出 / 打开文件夹 / 拖拽）
- 团队历史会话：``team.session``（恢复 / 归档 / 进入成员会话）
- 当前会话高亮：只读 ``window.current`` 快照的 ``session_id``

项目选择面板（可折叠，默认收起）：折叠头一行展示当前过滤目标（项目 icon +
项目名），点开使用插件自包含的 ``ProjectSelectorCardContent``（项目选择卡片本体：
首行「全部项目」→ 不过滤项目，视图下行内显示项目小标签；点具体项目 →
宿主窗口切项目并自动切工作目录，本页同时过滤到该项目）。新建 / 选择文件夹 /
导入项目的工具条随面板一起迁入本页，均转调宿主窗口方法执行。

接口契约（宿主 ``MainWidget._history_card`` 代理读取）：
- ``tabChanged`` / ``closed`` / ``set_current_tab`` / ``set_search_handler`` /
  ``set_extra_button_handler`` / ``_search_input`` / ``_current_tab`` /
  ``set_opacity`` / ``content_layout`` / ``refresh_style``
- ``open_project_selector`` / ``collapse_project_selector`` /
  ``refresh_project_selector_data``（宿主标题栏项目 icon 与项目增删后的驱动入口）
"""

from typing import Any, Dict, List, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QObject,
    QParallelAnimationGroup,
    QPropertyAnimation,
    Qt,
    QTimer,
    Property,
    Signal,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import ScrollArea, TransparentToolButton
from qfluentwidgets import FluentIcon
from app.plugins.sdk import caps_for

from loguru import logger

from app.plugins.sdk import Animations, Colors, font_size_css, get_unified_scrollbar_style
from app.plugins.sdk import alpha_tint as _alpha_tint, get_project_color
from app.plugins.sdk import bind_theme_qss
from app.plugins.sdk import card_container_surface_color
from app.plugins.sdk import replay_theme_qss
from app.plugins.sdk import get_font_family_css, get_icon
from app.plugins.sdk import EmptyHint as _EmptyHint
from app.plugins.sdk import CustomTabButton
from app.plugins.sdk import SquareAvatar as _SquareAvatar

from .project_selector_card import ProjectItem, ProjectSelectorCardContent

icons = caps_for("ui.icons", plugin="history-manager", surface="ui") or FluentIcon


# 项目过滤器哨兵值（「当前项目」跟随活跃窗口；「全部项目」混合视图）
_PROJECT_CURRENT = "__current__"
_PROJECT_ALL = "__all__"

# 卡片最小宽度：左侧停靠区 / 分隔条压缩时的保底宽度（低于此值搜索框与条目被挤扁）
_CARD_MIN_WIDTH = 240

# 面板 min/max 约束复位值（QWIDGETSIZE_MAX）：动画终态 _release_panel_area 成对放开用
_PANEL_H_UNLIMITED = 16777215

# ── 项目面板展开/收起动画 ──
# 展开比收起慢：进入需要减速铺垫（decelerate），退出需要干脆（accelerate）；
# 时长也短于旧值（180ms 一闪而过 + OutCubic 长尾 = 观感拖沓）。
_PANEL_EXPAND_MS = 220
_PANEL_COLLAPSE_MS = 170
_PANEL_EASE_EXPAND = QEasingCurve.OutCubic
_PANEL_EASE_COLLAPSE = QEasingCurve.InCubic
# 内容滑入：面板内容顶部内边距由「基准 + 位移量」收回基准，与外壳裁开叠加成
# 下拉感。只改边距（子控件宽度不变 → 内嵌滚动区不重排条目），比 QGraphicsOpacity
# Effect 淡入安全：不切换渲染路径、不给内嵌 ScrollArea 制造闪烁。
_PANEL_BODY_PAD_TOP = 4
_PANEL_SLIDE_IN_Y = 10


def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。

    原实现自建 ``host=None`` 池并自报 ``declared={cap_id, ...}``：等于插件给
    自己发权限，manifest 声明永不生效，`window.*` 这类吃 host 的能力还恒为空。
    """
    from app.plugins.sdk import caps_for

    return caps_for(cap_id)


class _PanelHeightDriver(QObject):
    """面板外壳高度驱动器：Property(int) 逐帧 ``setFixedHeight``

    为什么不用 maximumHeight 动画：max 只给父布局一个上限，控件实际高度仍由
    布局施舍；面板内有最小高度约束的子控件（内嵌滚动区 setMinimumHeight(40)）
    时每帧重排 → 双向收缩。逐帧 setFixedHeight（min 与 max 同步钉死）与宿主
    ``expand_height_mixin._CardHeightDriver`` 同机制。
    """

    def __init__(self, widget: QWidget, parent=None):
        super().__init__(parent)
        self._widget = widget
        self._value = 0

    def _get_value(self) -> int:
        return self._value

    def _set_value(self, h) -> None:
        self._value = int(h)
        self._widget.setFixedHeight(self._value)

    value = Property(int, _get_value, _set_value)


class _CrossHeightDriver(QObject):
    """交叉高度驱动：一次赋值同时落两端（head = v，tail = total − v）

    面板与列表区若各跑一个独立动画，两条插值各自取整会累积误差 —— 实测中间
    帧 411 + 214 = 625，而可用高度是 626 → 过渡途中底部露 1px 缝。同一驱动
    互补计算 = 两端严格守恒，也省掉一条动画。
    """

    def __init__(self, head: QWidget, tail: QWidget, parent=None):
        super().__init__(parent)
        self._head = _PanelHeightDriver(head, self)
        self._tail = _PanelHeightDriver(tail, self)
        self._total = 0
        self._value = 0

    def set_total(self, total: int) -> None:
        """设定守恒总量（每轮动画起点的可用高度）"""
        self._total = max(int(total), 0)

    def _get_value(self) -> int:
        return self._value

    def _set_value(self, v) -> None:
        self._value = int(v)
        head = max(min(self._value, self._total), 0)
        self._head.value = head
        self._tail.value = max(self._total - head, 0)

    value = Property(int, _get_value, _set_value)


class _TopPadDriver(QObject):
    """面板内容顶部内边距驱动器：展开时内容小幅上滑（裁开 + 滑入 = 下拉感）

    逐帧只改 ``contentsMargins().top``：子控件宽度不变 → 内嵌滚动区不会重排
    条目（重排 = 抖动）。相比 ``QGraphicsOpacityEffect`` 淡入，不切渲染路径、
    不给内嵌 ScrollArea 制造半透明合成闪烁。
    """

    def __init__(self, layout, parent=None):
        super().__init__(parent)
        self._layout = layout
        self._value = _PANEL_BODY_PAD_TOP

    def _get_value(self) -> int:
        return self._value

    def _set_value(self, v) -> None:
        self._value = int(v)
        m = self._layout.contentsMargins()
        self._layout.setContentsMargins(m.left(), self._value, m.right(), m.bottom())

    value = Property(int, _get_value, _set_value)


class _HeaderChevron(QWidget):
    """折叠头旋转箭头（16px 自绘 chevron）：展开/收起 180° 旋转过渡

    QSS 做不了连续旋转插值，同 CustomTabButton 思路：QPropertyAnimation 驱动
    自定义 angle 属性，paintEvent 按角度旋转绘制；颜色随展开态切强调色。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self._angle = 0.0  # 0 = 收起（朝下）；180 = 展开（朝上）
        self._expanded = False
        self._anim = QPropertyAnimation(self, b"angle", self)
        self._anim.setDuration(Animations.EXPAND_MS)
        self._anim.setEasingCurve(QEasingCurve(Animations.EASE_OUT))

    def _get_angle(self) -> float:
        return self._angle

    def _set_angle(self, value) -> None:
        self._angle = float(value)
        self.update()  # 每帧重绘旋转 chevron

    angle = Property(float, _get_angle, _set_angle)

    def set_expanded(self, expanded: bool, duration: int = 0, ease_in: bool = False) -> None:
        """切换展开态并做旋转过渡（收敛式：动画中不重启；减少动效时直置终值）

        ``duration`` / ``ease_in`` 让箭头与面板高度动画同步（展开 decelerate、
        收起 accelerate）：箭头先转完而面板还在长 = 两个动作脱节。
        """
        self._expanded = bool(expanded)
        target = 180.0 if expanded else 0.0
        if self._anim.state() == QPropertyAnimation.Running:
            return
        if abs(self._angle - target) < 0.5:
            return
        if not Animations.motion_enabled():
            self._anim.stop()
            self._angle = target
            self.update()
            return
        self._anim.setDuration(duration or Animations.EXPAND_MS)
        self._anim.setEasingCurve(QEasingCurve(_PANEL_EASE_COLLAPSE if ease_in else _PANEL_EASE_EXPAND))
        self._anim.setStartValue(self._angle)
        self._anim.setEndValue(target)
        self._anim.start()

    def paintEvent(self, event):  # noqa: N802 (Qt 命名)
        Colors.refresh()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(Colors.TEXT_ACCENT if self._expanded else Colors.TEXT_MUTED))
        pen.setWidthF(1.6)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(self._angle)
        path = QPainterPath()
        path.moveTo(-3.2, -1.2)
        path.lineTo(0.0, 2.0)
        path.lineTo(3.2, -1.2)
        painter.drawPath(path)


class _ProjectSelectorHeader(QFrame):
    """项目选择折叠头：项目 icon + 项目全名 + 展开箭头（点击展开/收起面板）

    左侧停靠区宽度有限，项目选择卡片默认收起只留这一行；宿主标题栏项目 icon
    与本行点击都会展开面板。头像复用项目方块的缩写绘制逻辑（项目名 → 缩写 + 颜色），
    名称展示**完整**项目名（不省略，宽度超出时挤压同行搜索框）。
    """

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("projectSelectorHeader")
        self.setFixedHeight(32)  # 比同行搜索框（30）高 2px，形成「入口行」的视觉重量
        self.setCursor(Qt.PointingHandCursor)
        self._project_name = "全部项目"
        self._is_all = True
        self._expanded = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(6)
        self._avatar = _SquareAvatar("全", get_project_color("全部项目"), self, size=22)
        layout.addWidget(self._avatar, 0)
        self._name_label = QLabel("", self)
        self._name_label.setObjectName("projectSelectorHeaderName")
        layout.addWidget(self._name_label, 1)
        self._chevron = _HeaderChevron(self)
        layout.addWidget(self._chevron, 0)
        self._apply_style()

    def _apply_style(self) -> None:
        """折叠头样式：项目色淡染底 + 左侧项目色条 + hover/展开 BORDER_ACCENT 描边

        与列表内当前项目行（ProjectItem._apply_base_style 同语言：淡染 + 左色条）
        视觉同源；描边用全局强调色表达交互态（悬停/展开），项目色只负责身份。
        """
        Colors.refresh()
        color = get_project_color(self._project_name)
        tint = _alpha_tint(color, 0.12, fallback=Colors.HOVER_BG)
        hover_tint = _alpha_tint(color, 0.22, fallback=Colors.HOVER_BG_STRONG)
        idle_border = color if self._expanded else Colors.BORDER
        self.setStyleSheet(
            f"""
            QFrame#projectSelectorHeader {{
                background: {tint};
                border: 1px solid {idle_border};
                border-left: 3px solid {color};
                border-radius: 4px;
            }}
            QFrame#projectSelectorHeader:hover {{
                background: {hover_tint};
                border: 1px solid {Colors.BORDER_ACCENT};
                border-left: 3px solid {color};
            }}
            QFrame#projectSelectorHeader QLabel {{
                background: transparent;
                border: none;
                color: {Colors.TEXT_PRIMARY};
                {font_size_css(12)}
                {get_font_family_css()}
            }}
            QFrame#projectSelectorHeader QLabel#projectSelectorHeaderName {{
                font-weight: 600;
            }}
        """
        )

    def refresh_style(self) -> None:
        """主题/字体变更后重刷样式

        头像色块是 QPainter 自绘（不读 QSS），须显式按新主题重取颜色：
        深浅档切换时 ``get_project_color`` 返回不同明度，不刷新会残留旧档色。
        """
        self._avatar.set_project(self._project_name, get_project_color(self._project_name))
        self._apply_style()

    def set_project(self, name: str, is_all: bool = False) -> None:
        """更新折叠头显示（项目 icon 缩写 + 颜色随项目名）"""
        name = name or "默认项目"
        self._project_name = name
        self._is_all = is_all
        self._name_label.setText(name)
        self._avatar.set_project(name, get_project_color(name))
        self._avatar.setToolTip(name)
        self.setToolTip("全部项目（点击展开项目选择）" if is_all else f"当前项目：{name}（点击展开项目选择）")
        self._apply_style()

    def set_expanded(self, expanded: bool, duration: int = 0, ease_in: bool = False) -> None:
        """更新展开态：chevron 旋转过渡 + 描边/底色切换

        ``duration`` / ``ease_in`` 透传给箭头：箭头必须与面板高度动画同时长同
        曲线，否则箭头转完了面板还在长（两个动作脱节）。
        """
        self._expanded = bool(expanded)
        self._chevron.set_expanded(self._expanded, duration=duration, ease_in=ease_in)
        self._apply_style()

    def mousePressEvent(self, event):  # noqa: N802 (Qt 命名)
        self.clicked.emit()
        super().mousePressEvent(event)


def _history_api():
    """历史会话只读面（``session.history`` 能力）；未授权/未就绪时返回 None。

    原实现直连 ``app.utils.history_manager.HistoryManager`` 单例，绕过了能力
    声明与审计：插件能拿到多少历史数据，审核侧完全看不见。
    """
    return _caps("session.history")


def _history_write_api():
    """历史会话写面（``session.history.write`` 能力）；未授权时返回 None。"""
    return _caps("session.history.write")


class HistoryPage(QWidget):
    """历史会话页（一级页签）：历史会话 / 归档 子页签 + 列表上方搜索框"""

    closed = Signal()  # 页内关闭钮 → UIPluginRegistry 自动接 hide_card
    tabChanged = Signal(str)  # 子页签切换（history / archived）

    SUB_TABS = (("history", "历史会话"), ("archived", "归档"))

    def __init__(self, parent=None, context: Optional[dict] = None):
        super().__init__(parent)
        from .history_card import HistoryCard

        self._context = context or {}
        self._content: Optional[QWidget] = None
        self._style_synced = False  # 首次 show 时重设一次行样式（启动时序兜底）
        self._current_tab = "history"
        self._search_input: Optional[QLineEdit] = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # ── 行1：子页签（居中，单独一行） ──
        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(2)
        tabs_row.addStretch(1)
        self._sub_buttons: List[CustomTabButton] = []
        for tab_id, label in self.SUB_TABS:
            btn = CustomTabButton(tab_id, label, self)
            btn.clicked.connect(self._on_sub_tab_clicked)
            tabs_row.addWidget(btn)
            self._sub_buttons.append(btn)
        tabs_row.addStretch(1)
        self._close_btn = TransparentToolButton(get_icon("关闭"), self)
        self._close_btn.setFixedSize(30, 30)
        self._close_btn.setToolTip("关闭")
        self._close_btn.clicked.connect(self.closed.emit)
        tabs_row.addWidget(self._close_btn)
        layout.addLayout(tabs_row)

        # ── 行2：项目选择（icon + 全名）+ 搜索框 + 导入 / 新建会话按钮 ──
        self._project_header = _ProjectSelectorHeader(self)
        self._project_header.clicked.connect(self._toggle_project_panel)
        # 项目筛选按标签页独立：window_id → 筛选值（只存显式筛选，
        # 跟随模式不占桶）。单例页共享一份 UI，状态必须分桶，
        # 否则 A 标签页筛选项目 X 后 B 标签页打开也是 X。
        self._project_filter_by_tab: Dict[str, str] = {}
        # tab 切换时投影切到新活跃标签页自己的筛选记忆（页面可见才刷）
        #
        # 🛡️ 信号名必须是 ``activeTabChanged``（2026-10-15 修复）：旧代码连的是
        # ``currentChanged``，而 TabManagerWindow 本身**没有**该信号（它只存在于
        # 内部类 _ContentStack，语义是「对话页 ↔ 覆盖层页」切换，与标签页无关）
        # → 连接阶段抛 AttributeError、被下方 except 静默吞掉，分桶刷新从未生效。
        # 症状：A 页展开项目面板后切到 B 页，列表按 B 的项目刷新了，但面板高亮
        # 仍停留在 A 的项目（refresh_project_selector_data 未被调用）。
        try:
            ev = _caps("window.events")
            if ev is not None:
                ev(self._on_host_tab_changed)
        except Exception:
            logger.warning("[history-manager] 连接标签页切换信号失败（项目面板跨页同步将失效）")

        self._search_input = QLineEdit(self)
        self._search_input.setPlaceholderText("🔍 搜索会话...")
        # 清空按钮：有文本且获焦时显示（Fusion 的 SP_LineEditClearButton 图标，
        # 亮/暗主题均可见；QSS 只覆盖外观，不影响子按钮布局）
        self._search_input.setClearButtonEnabled(True)
        self._search_input.setFixedHeight(30)
        self._search_input.setMinimumWidth(80)  # 项目全名较长时的兜底
        self._apply_search_style()
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        filter_row.addWidget(self._project_header, 0)
        filter_row.addWidget(self._search_input, 1)
        # 顺序：导入（左）→ 新建（右）
        self._import_btn = TransparentToolButton(get_icon("导入"), self)
        self._import_btn.setFixedSize(30, 30)
        self._import_btn.setToolTip("导入会话")
        self._import_btn.hide()  # handler 注入前隐藏
        filter_row.addWidget(self._import_btn)
        self._new_session_btn = TransparentToolButton(get_icon("新会话"), self)
        self._new_session_btn.setFixedSize(30, 30)
        self._new_session_btn.setToolTip("新建会话")
        self._new_session_btn.clicked.connect(self._on_new_session_clicked)
        filter_row.addWidget(self._new_session_btn)
        layout.addLayout(filter_row)

        # ── 行3：项目选择面板 ↔ 会话列表区（互斥切换，交叉过渡） ──
        #    ★ 两者必须装进同一个 ``_swap_host``（内部 spacing=0）再挂外层布局：
        #      外层只看到 1 个拉伸项 → 面板显隐不改变外层 spacing 条数，
        #      「面板高 + 列表高」恒等于 host 高度 → 交叉动画严格守恒、收尾不弹。
        #      （两者直接挂外层布局时，收起态面板隐藏会少算 1 处 spacing，
        #        列表终态比动画末值高出一个 spacing → 收尾弹 6px。）
        self._swap_host = QWidget(self)
        swap_lay = QVBoxLayout(self._swap_host)
        swap_lay.setContentsMargins(0, 0, 0, 0)
        swap_lay.setSpacing(0)  # 两端紧贴，过渡中不露缝
        layout.addWidget(self._swap_host, 1)

        self._panel_anim: Optional[QParallelAnimationGroup] = None  # 进行中的交叉动画组
        self._project_panel = self._build_project_panel(self._swap_host)
        self._project_panel_open = False  # 不依赖 Qt 可见性（祖先未显示时 isVisible 恒 False）
        self._content_ready = False  # attach 后置 True（面板展开时要让出列表区域）
        self._project_panel.hide()
        swap_lay.addWidget(self._project_panel, 1)

        # 卡片最小宽度保底（左侧停靠区拖窄时搜索框/条目不被挤扁）
        self.setMinimumWidth(_CARD_MIN_WIDTH)

        # ── 列表区：裁剪外壳（高度动画）+ 钉住内容（只被裁剪、不被压缩）──
        #    与面板同一套两层结构，保证交叉过渡两侧对称、内容都不重排。
        self._list_shell = QWidget(self._swap_host)
        shell_lay = QVBoxLayout(self._list_shell)
        shell_lay.setContentsMargins(0, 0, 0, 0)
        shell_lay.setSpacing(0)
        swap_lay.addWidget(self._list_shell, 1)
        self._list_body = QWidget(self._list_shell)
        list_body_lay = QVBoxLayout(self._list_body)
        list_body_lay.setContentsMargins(0, 0, 0, 0)
        list_body_lay.setSpacing(0)
        shell_lay.addWidget(self._list_body)

        # ── 内容占位（attach 后隐藏） ──
        self._hint = _EmptyHint("历史会话未加载", self._list_body)
        list_body_lay.addWidget(self._hint, 1)

        # ── 内容滚动区：scroll_area > content_widget > content_layout。
        #    ★ HistoryCard 自己无布局，条目经 get_content_layout() 沿父链上溯
        #    找 content_layout 属性后直接插入，去掉滚动容器会被压缩成一条条。
        self._scroll_area = ScrollArea(self._list_body)
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # ★ 滚动条样式含主题色 token，必须登记（否则主题切换后滚动条停留旧色）
        bind_theme_qss(
            self._scroll_area,
            lambda c: (
                "QScrollArea { border: none; background: transparent; }"
                "QScrollArea > QWidget > QWidget { background: transparent; }" + get_unified_scrollbar_style(8)
            ),
        )
        self._content_widget = QWidget()
        self._content_widget.setStyleSheet("background: transparent;")
        self._content_layout = QVBoxLayout(self._content_widget)
        # 右 margin 14：qfluentwidgets ScrollArea 的滚动条是 overlay 浮层
        # （原生条被 SmoothScrollDelegate 强制隐藏），占右缘 13px，须留位避让
        self._content_layout.setContentsMargins(4, 2, 14, 2)
        self._content_layout.setSpacing(4)
        self._scroll_area.setWidget(self._content_widget)
        # 内容层不透明实底：启用 Qt 滚动位块传输（blit），否则每滚动一步
        # 全视口重绘（实测 200 行列表 30 次 paint/步 → 4 次）。必须在 setWidget 之后。
        from app.plugins.sdk import make_card_content_opaque

        make_card_content_opaque(self._content_widget, 246)
        self._scroll_area.hide()  # attach 前隐藏（空滚动区会闪白底）
        list_body_lay.addWidget(self._scroll_area, 1)
        # 交叉驱动：head = 面板、tail = 列表区（两端高度严格互补）
        self._cross_driver = _CrossHeightDriver(self._project_panel, self._list_shell, self)
        self._set_sub_tab_active(0)

        # ── 自带历史卡片 + 接线（替代宿主 _build_deferred_card_history） ──
        self._card = HistoryCard()
        self._card.sessionSelected.connect(self._on_session_selected)
        self._card.sessionArchived.connect(self._on_session_archived)
        self._card.refreshRequested.connect(self._on_refresh_requested)
        self._card.sessionImported.connect(self._on_session_imported)
        self._card.sessionRestored.connect(self._on_session_restored)
        self._card.sessionPermanentlyDeleted.connect(self._on_session_deleted)
        self._card.teamRestoreRequested.connect(self._on_team_restore)
        self._card.teamArchiveRequested.connect(self._on_team_archive)
        self._card.memberSelected.connect(self._on_member_selected)
        self._card.dataChanged.connect(self._on_card_data_changed)
        self._card.pinToggled.connect(self._on_pin_toggled)
        self._card.moveToProjectRequested.connect(self._on_move_to_project)
        self.attach(self._card)
        self.set_search_handler("🔍 搜索会话...", self._card.set_search_filter)
        self.set_extra_button_handler(self._card.get_import_button_handler(), tooltip="导入会话")
        self.tabChanged.connect(self._on_tab_changed)
        # 构造期只同步折叠头文本；面板数据（项目列表 + 会话数/根目录）留到
        # 展开或宿主驱动刷新时再拉，避免卡片创建路径上多打一轮 DB 统计查询。
        self._sync_project_header()

    # ── 项目选择面板（折叠；插件自包含的项目选择卡片） ──

    def _build_project_panel(self, host: QWidget) -> QWidget:
        """构建项目选择面板：「裁剪外壳 + 钉住内容」两层结构 + 工具条/列表

        外壳只做圆角底与逐帧高度裁剪，内容挂 ``body``：若内容直接挂外壳，逐帧
        ``setFixedHeight`` 时外壳内 QVBoxLayout 会压缩子控件（内嵌滚动区自带
        ``setMinimumHeight(40)``）→ 视觉上「内容被挤扁往中间缩」。卡片本体为插件自包含
        ``ProjectSelectorCardContent``（项目行 icon / 元数据 / hover「新建会话 +
        更多」）；项目增删等数据操作仍由宿主窗口实现，插件只做 UI 承载与信号转发。
        """
        panel = QFrame(host)
        panel.setObjectName("projectSelectorPanel")
        # 面板容器实底 + 边框 + 圆角：展开后是一个明确的「下拉面板」块面，
        # 与折叠头/搜索框区分；走主题 QSS 登记随主题切换重放（面板默认收起，
        # 宿主 refresh_style 派发时可能被跳过，同 _project_new_edit 的原因）。
        # ★ 背景必须用与列表 content 层同源的合成实底（card_container_surface_color），
        #   不可用 CARD_BG_DIM（4% 白）这类轻底：本卡浮在壁纸上方，轻底直接
        #   透出壁纸，行文字与花背景混在一起不可读（2026-10-30 用户反馈）。
        bind_theme_qss(
            panel,
            lambda c: (
                f"""
            QFrame#projectSelectorPanel {{
                background: {card_container_surface_color(246).name()};
                border: 1px solid {c.BORDER};
                border-radius: 6px;
            }}
        """
            ),
        )
        shell = QVBoxLayout(panel)
        shell.setContentsMargins(0, 0, 0, 0)
        body = QFrame(panel)
        self._project_panel_body = body
        vbox = QVBoxLayout(body)
        vbox.setContentsMargins(4, _PANEL_BODY_PAD_TOP, 4, 4)
        vbox.setSpacing(4)

        # ── 行1：「全部项目」聚合行 + 搜索/新建输入框 + 新建 + 选择文件夹 + 导入项目 ──
        tools = QHBoxLayout()
        tools.setSpacing(4)
        # 「全部项目」行（与卡片内项目行同款 ProjectItem 聚合态）：点击切换为不过滤视图
        self._project_all_item = ProjectItem("全部项目", False, body, is_all_entry=True)
        self._project_all_item.allClicked.connect(self._on_all_projects_selected)
        tools.addWidget(self._project_all_item, 0)

        self._project_new_edit = QLineEdit(body)
        self._project_new_edit.setPlaceholderText("搜索/新建项目...")
        self._project_new_edit.setClearButtonEnabled(True)  # 一键清空过滤词
        self._project_new_edit.setFixedHeight(24)
        self._project_new_edit.setMinimumWidth(60)
        # ★ 面板默认收起（构造期建好但不可见）→ 宿主 refresh_style 派发时若只刷
        #   可见卡有可能被跳过，故走主题 QSS 登记，主题切换时随子树重放
        bind_theme_qss(
            self._project_new_edit,
            lambda c: (
                f"""
            QLineEdit {{
                background: {c.HOVER_BG};
                border: 1px solid {c.BORDER};
                border-radius: 4px;
                color: {c.TEXT_PRIMARY};
                padding: 2px 6px;
                {font_size_css(11)}
                {get_font_family_css()}
            }}
            QLineEdit:focus {{
                border: 1px solid {c.TEXT_ACCENT};
            }}
        """
            ),
        )
        self._project_new_edit.returnPressed.connect(self._on_new_project_submitted)
        self._project_new_edit.textChanged.connect(
            lambda t: self._project_selector.set_filter(t)  # 实时搜索过滤项目列表
        )
        tools.addWidget(self._project_new_edit, 1)

        self._project_new_btn = TransparentToolButton(icons.ADD, body)
        self._project_new_btn.setFixedSize(24, 24)
        self._project_new_btn.setToolTip("创建项目")
        self._project_new_btn.clicked.connect(self._on_new_project_submitted)
        tools.addWidget(self._project_new_btn, 0)

        self._project_folder_btn = TransparentToolButton(icons.FOLDER, body)
        self._project_folder_btn.setFixedSize(24, 24)
        self._project_folder_btn.setToolTip("选择文件夹作为项目根目录")
        self._project_folder_btn.clicked.connect(lambda: self._project_action("pick_folder"))
        tools.addWidget(self._project_folder_btn, 0)

        self._project_import_btn = TransparentToolButton(get_icon("导入"), body)
        self._project_import_btn.setFixedSize(24, 24)
        self._project_import_btn.setToolTip("导入项目（从 .drifox_project 压缩包）")
        self._project_import_btn.clicked.connect(lambda: self._project_action("import_archive"))
        tools.addWidget(self._project_import_btn, 0)
        vbox.addLayout(tools)

        self._project_selector = ProjectSelectorCardContent(body)
        self._project_selector.allProjectsSelected.connect(self._on_all_projects_selected)
        self._project_selector.projectSelected.connect(self._on_project_row_selected)
        self._project_selector.newProjectCreated.connect(lambda name: self._project_action("create", name))
        self._project_selector.archiveProject.connect(lambda name: self._project_action("archive", name))
        self._project_selector.exportProject.connect(lambda name: self._project_action("export_archive", name))
        self._project_selector.importProjectRequested.connect(lambda: self._project_action("import_archive"))
        self._project_selector.projectFileDropped.connect(lambda path: self._project_action("drop_file", path))
        self._project_selector.openFolderRequested.connect(
            lambda name, root: self._project_action("open_folder", name, root)
        )
        self._project_selector.newSessionRequested.connect(self._on_row_new_session)
        self._project_selector.folderDropped.connect(lambda path: self._project_action("drop_folder", path))
        vbox.addWidget(self._project_selector, 1)
        shell.addWidget(body, 1)
        self._panel_pad_driver = _TopPadDriver(vbox)
        return panel

    def _project_action(self, action: str, *args) -> None:
        """调用项目写面能力（``project.write``）；未授权时静默降级

        原实现用 ``_call_window("_on_xxx", ...)`` 反射活跃窗口的私有方法，
        插件的真实依赖面在代码里不可见，宿主改名即静默失效。
        """
        api = _caps("project.write")
        if api is None:
            logger.warning(f"[history-manager] 项目能力 project.write 不可用，忽略动作 {action}")
            return
        fn = api.get(action)
        if not callable(fn):
            logger.warning(f"[history-manager] project.write 无动作 {action}")
            return
        try:
            fn(*args)
        except Exception as e:
            logger.warning(f"[history-manager] 项目动作 {action} 失败: {e}")

    def _session_action(self, action: str, *args) -> None:
        """调用会话切换面能力（``session.manage``）；未授权时静默降级"""
        api = _caps("session.manage")
        if api is None:
            logger.warning(f"[history-manager] 会话能力 session.manage 不可用，忽略动作 {action}")
            return
        fn = api.get(action)
        if not callable(fn):
            logger.warning(f"[history-manager] session.manage 无动作 {action}")
            return
        try:
            fn(*args)
        except Exception as e:
            logger.warning(f"[history-manager] 会话动作 {action} 失败: {e}")

    def _sync_project_header(self) -> None:
        """折叠头显示当前过滤目标（「全部项目」/ 具体项目）

        🛡️ 归档子页签不做项目过滤（归档轻量记录无 project 字段，见
        ``_enrich_archived_list`` 注释），此时头部若仍显示具体项目名，会给出
        「列表只含该项目归档会话」的错误暗示 —— 归档页签统一显示全量语义。
        """
        if self._current_tab == "archived":
            self._project_header.set_project("全部项目的归档", is_all=True)
            return
        if self._get_tab_filter() == _PROJECT_ALL:
            self._project_header.set_project("全部项目", is_all=True)
            return
        self._project_header.set_project(self._resolved_project_filter() or "默认项目")

    def refresh_project_selector_data(self) -> None:
        """刷新项目选择面板数据（项目列表 / 会话数·工作目录数 / 根目录）

        数据一律经 ``project.read`` / ``session.history`` 能力取，不直连
        ``HistoryManager`` 单例、不摸窗口私有字段（``_current_project`` /
        ``_build_project_meta_map`` 这类字段的实现归宿主）。
        """
        proj = _caps("project.read")
        hist = _history_api()
        projects: List[str] = []
        if hist is not None:
            try:
                projects = list(hist["projects"]())
            except Exception:
                projects = []
        if not projects and self._card is not None:
            projects = self._card.get_project_list()  # 兜底：从已加载列表聚合
        current = ""
        if proj is not None:
            try:
                current = proj["current"]() or ""
            except Exception:
                current = ""
        current = current or "默认项目"
        if current not in projects:
            projects.insert(0, current)

        meta_map = {}
        root_dir_map = {}
        if proj is not None:
            try:
                meta_map = proj["meta"](projects) or {}
            except Exception:
                meta_map = {}
            try:
                root_dir_map = proj["root_dirs"](projects) or {}
            except Exception:
                root_dir_map = {}

        self._project_selector.set_projects_data(projects, current, meta_map, root_dir_map)
        self._sync_project_header()

    def open_project_selector(self) -> None:
        """外部入口（宿主标题栏项目 icon / ``/project_selector``）：展开面板并刷新数据"""
        self.refresh_project_selector_data()
        self._set_project_panel_visible(True)

    def collapse_project_selector(self) -> None:
        """收起面板（宿主切换项目、归档项目后调用）"""
        self._set_project_panel_visible(False)

    def follow_window_project(self) -> None:
        """项目过滤器切回「跟随活跃窗口项目」（宿主新建项目后驱动）

        新建项目 = 窗口项目已切到新项目；若本页仍过滤着旧项目，刷新后列表
        停留在旧项目会话（窗口项目与筛选脱节）。清掉当前活跃标签页的筛选
        记忆（跟随模式不占桶）后 ``_resolved_project_filter()`` 跟随活跃
        窗口项目，列表即显示新项目。
        """
        self._set_tab_filter(_PROJECT_CURRENT)
        if self._card is not None:
            self._card.set_show_project_labels(False)
        self._sync_project_header()
        self.refresh()

    def _toggle_project_panel(self) -> None:
        """折叠头点击：展开/收起面板（展开时先拉最新数据）"""
        will_show = not self._project_panel_open
        if will_show:
            self.refresh_project_selector_data()
        self._set_project_panel_visible(will_show)

    def _set_project_panel_visible(self, visible: bool) -> None:
        """展开/收起面板：面板与列表区**交叉过渡**（同帧反向缩放，总高守恒）

        旧实现是「先隐藏列表区 → 面板从 0 长出」：列表在第 0 帧凭空消失、收起
        时又在末帧凭空出现 → 两次硬切，这是「难看」的主因。这里改为两端反向
        动画：面板 0↔A、列表区 A↔0 同帧推进，卡片总高恒定，视觉上一个块面把
        另一个块面推开，没有突变。

        守恒前提：两端同挂 ``_swap_host``（内部 spacing=0）→ 隐藏端不吃外层
        spacing，「面板高 + 列表高」恒等于 host 高度，且 A 直接取两端当前高度
        之和 —— 不必按「卡片高度 − 常量」去**估算**（旧实现的估算误差会让面板
        比可用区差几个像素 → 内容被挤出或留缝）。

        两个内容体（``_project_panel_body`` / ``_list_body``）在动画期都钉住高度：
        只被外壳裁剪、不被布局压缩（否则列表条目随每帧重排 → 抖动）。
        中途反向（连点）从当前高度续接，不重置到 0 → 不跳。
        """
        visible = bool(visible)
        self._project_panel_open = visible
        self._project_header.set_expanded(
            visible,
            duration=_PANEL_EXPAND_MS if visible else _PANEL_COLLAPSE_MS,
            ease_in=not visible,
        )
        self._stop_project_panel_anim()

        panel = self._project_panel
        body = self._project_panel_body
        shell = self._list_shell
        list_body = self._list_body

        # 交叉总量 A = 切换区总高（守恒量）。★ 取 ``_swap_host.height()`` 而不是
        #   两端高度之和：隐藏端不被布局更新，会**残留上次的高度**
        #   （实测首帧 panel=30 而 shell=626 → 和 656 远大于可用 626，
        #     照此展开会把面板撑出容器）。可见端的起点按 A 反推，保证和恒为 A。
        total = self._swap_host.height()
        if total <= 0:  # 尚未布局（启动期）：退回两端之和
            total = max(panel.height(), 0) + max(shell.height(), 0)
        if visible:
            panel_from = min(max(panel.height(), 0) if panel.isVisible() else 0, total)
            shell_from = max(total - panel_from, 0)
        else:
            shell_from = min(max(shell.height(), 0) if shell.isVisible() else 0, total)
            panel_from = max(total - shell_from, 0)

        # 复位上一轮动画钉死的约束（否则 setFixedHeight 起点被 min/max 夹住）
        for w in (panel, shell, body, list_body):
            w.setMinimumHeight(0)
            w.setMaximumHeight(_PANEL_H_UNLIMITED)
        shell.setVisible(True)
        list_body.setVisible(True)

        self._cross_driver.set_total(total)
        if visible:
            self._sync_list_visibility()  # 列表区按内容态显隐（随后被外壳裁掉）
            panel.setVisible(True)
            body.setFixedHeight(max(total, 1))  # 面板内容钉到终高，只被外壳逐帧露出
            list_body.setFixedHeight(max(shell_from, 1))  # 列表内容钉住，只被裁掉
            panel_to = total
        else:
            body.setFixedHeight(max(panel_from, 1))  # 收起方向：面板内容钉住不被压缩
            list_body.setFixedHeight(max(total, 1))  # 列表内容钉到终高，只被外壳露出
            panel_to = 0
        self._cross_driver.value = panel_from  # 两端同时落到起点

        if not self.isVisible() or not Animations.motion_enabled():
            # 页面不可见（启动期/卡片隐藏中）或系统减少动效：跳过动画直置终值
            self._cross_driver.value = panel_to
            self._release_panel_area()
            return

        duration = _PANEL_EXPAND_MS if visible else _PANEL_COLLAPSE_MS
        curve = QEasingCurve(_PANEL_EASE_COLLAPSE if not visible else _PANEL_EASE_EXPAND)
        group = QParallelAnimationGroup(self)
        anim = QPropertyAnimation(self._cross_driver, b"value", group)
        anim.setDuration(duration)
        anim.setStartValue(panel_from)
        anim.setEndValue(panel_to)
        anim.setEasingCurve(curve)
        group.addAnimation(anim)
        # 内容滑入（收起方向幅度减半：退出要干脆，全幅滑出会拖）
        pad = QPropertyAnimation(self._panel_pad_driver, b"value", group)
        pad.setDuration(duration)
        pad.setStartValue(_PANEL_BODY_PAD_TOP + (_PANEL_SLIDE_IN_Y if visible else 0))
        pad.setEndValue(_PANEL_BODY_PAD_TOP + (0 if visible else _PANEL_SLIDE_IN_Y // 2))
        pad.setEasingCurve(curve)
        group.addAnimation(pad)
        group.finished.connect(self._on_project_panel_anim_finished)
        self._panel_anim = group
        group.start()

    def _sync_list_visibility(self) -> None:
        """列表区内部显隐（未加载占位 / 会话滚动区 二选一）"""
        self._hint.setVisible(not self._content_ready)
        self._scroll_area.setVisible(self._content_ready)

    def _release_panel_area(self) -> None:
        """动画终态统一出口：放开 min/max 约束并按开合状态落位

        动画期间走 ``setFixedHeight``（min 与 max 同时收紧）；终态若只放开
        maximumHeight 会永久卡死在动画末值高度，必须 min/max 成对恢复。
        """
        for w in (self._project_panel_body, self._list_body, self._project_panel, self._list_shell):
            w.setMinimumHeight(0)
            w.setMaximumHeight(_PANEL_H_UNLIMITED)
        if self._project_panel_open:
            # 展开态：列表区让位（钉 0 高 + 停绘），面板由布局给满
            self._list_shell.setFixedHeight(0)
            self._list_body.setVisible(False)
            self._project_panel.setVisible(True)
            self._project_new_edit.setFocus()  # 展开完成：聚焦搜索/新建框
        else:
            self._project_panel.setVisible(False)
            self._project_panel.setFixedHeight(0)  # 防残留高度（下次展开从 0 起）
            self._list_body.setVisible(True)
            self._list_shell.setVisible(True)
            self._sync_list_visibility()

    def _stop_project_panel_anim(self) -> None:
        """停止进行中的交叉动画（保留当前高度，供反向切换续接）

        只 stop、不补齐终态：旧实现 stop 后立刻 ``_release_panel_area()`` →
        连点时先跳到终态、再从反向起点动（「跳一下再动」）。落位交给下一轮
        动画终态或显式关闭路径。
        """
        group = self._panel_anim
        if group is None:
            return
        self._panel_anim = None
        group.stop()
        group.deleteLater()

    def _on_project_panel_anim_finished(self) -> None:
        """动画自然结束：清引用并落位（展开 → 聚焦搜索框；收起 → 交还列表区）"""
        group, self._panel_anim = self._panel_anim, None
        if group is not None:
            group.deleteLater()
        self._release_panel_area()

    def _on_project_row_selected(self, project: str) -> None:
        """项目行点击：与旧项目下拉一致，仅作为会话筛选（不切窗口项目、不新建会话）

        跨项目会话仍可直接点开：窗口侧 ``_on_history_session_selected`` 会按
        会话记录自动切项目与工作目录。
        """
        self._set_tab_filter(project or _PROJECT_CURRENT)
        if self._card is not None:
            self._card.set_show_project_labels(False)
        self._set_project_panel_visible(False)
        self._sync_project_header()
        self.refresh()

    def _on_all_projects_selected(self) -> None:
        """「全部项目」行点击：不过滤项目（行内显示项目标签）+ 收起面板"""
        self._set_tab_filter(_PROJECT_ALL)
        if self._card is not None:
            self._card.set_show_project_labels(True)
        self._set_project_panel_visible(False)
        self._sync_project_header()
        self.refresh()

    def _on_new_session_clicked(self) -> None:
        """新建会话（顶部按钮）：当前筛选到具体项目时先切到该项目；「全部项目」下保持原项目

        与「点项目行仅做筛选」配套：筛选本身不动窗口项目；点「新建会话」时
        才把窗口项目切到被筛选的项目（宿主 ``_on_project_selected`` 内含
        「切项目 + 工作目录 + 新建会话 + 团队广播」）。筛选为「全部项目」
        或跟随当前项目时，直接在原项目下新建。
        收尾隐藏历史会话卡片：新建 = 真切换，卡片让位（与卡片 × 关闭同一
        registry 通道；切回该标签页不再自动恢复）。
        """
        target = self._get_tab_filter()
        proj = _caps("project.read")
        current = proj["current"]() if proj is not None else None
        if target and target not in (_PROJECT_ALL, _PROJECT_CURRENT) and target != current:
            # 宿主 switch 内含 close_history=True，切完自动让位
            self._project_action("switch", target)
        else:
            self._session_action("new")
        # 新建会话 = 真切换：隐藏历史会话卡片，让出左侧停靠区
        self.closed.emit()

    def _on_row_new_session(self, project_name: str) -> None:
        """项目行内「新建会话」：窗口项目切到行所属项目 + 新建会话 + 卡片让位

        与顶部「新建会话」按钮（``_on_new_session_clicked``，跟随筛选）不同，
        本入口以**行所属项目**为目标：点哪个项目，窗口项目就切到哪个项目并
        在其下新建会话。非当前项目走宿主 ``_on_project_selected``（内含切项目
        + 切工作目录 + 新建会话 + 团队广播 + 收起面板）；已是当前项目则直接
        新建。收尾：项目选择跟随窗口新项目（折叠头/列表/勾选与新项目一致），
        并隐藏历史会话卡片——新建 = 真切换，卡片让位，用户可从历史入口重开。
        """
        proj = _caps("project.read")
        current = proj["current"]() if proj is not None else None
        if project_name and project_name != current:
            # 宿主 switch 内含切项目 + 工作目录 + 新建会话 + 团队广播
            self._project_action("switch", project_name)
        else:
            self._session_action("new")
        # 项目选择跟随窗口新项目（窗口项目已切到行项目，折叠头/列表/勾选一致）
        self.follow_window_project()
        # 新建会话 = 真切换：隐藏历史会话卡片，让出左侧停靠区
        self.closed.emit()

    def _on_new_project_submitted(self) -> None:
        """工具条输入框回车 / + 按钮：交窗口统一处理（命中已有项目则切换）"""
        name = self._project_new_edit.text().strip()
        if not name:
            return
        self._project_new_edit.clear()
        self._set_project_panel_visible(False)
        self._project_action("submit", name)

    # ── 对外：卡片引用 ──

    @property
    def card(self):
        """会话列表卡片（宿主 ``MainWidget._history_popup_card`` 代理读取）"""
        return self._card

    # ── 子页签 ──

    @property
    def content_layout(self):
        """内容布局（HistoryCard.get_content_layout() 沿父链上溯命中本属性）"""
        return self._content_layout

    def _on_sub_tab_clicked(self, tab_id: str) -> None:
        self.set_current_tab(tab_id)

    def set_current_tab(self, tab_id: str) -> None:
        """程序化切换子页签（变化时发射 tabChanged，由本页驱动列表刷新）"""
        if tab_id not in {t for t, _ in self.SUB_TABS} or tab_id == self._current_tab:
            return
        self._current_tab = tab_id
        for btn in self._sub_buttons:
            btn.set_active(btn.tab_id == tab_id)
        self.tabChanged.emit(tab_id)

    def _set_sub_tab_active(self, index: int) -> None:
        for i, btn in enumerate(self._sub_buttons):
            btn.set_active(i == index)

    # ── 挂载 / 宿主注入（兼容原 SystemCardFrame 接口） ──

    def attach(self, content: Any) -> None:
        """挂载 HistoryCard 内容（放进滚动区内容布局）"""
        if self._content is not None:
            return
        self._content = content
        self._content_ready = True
        self._hint.hide()
        self._content_layout.addWidget(content)
        content.show()
        self._scroll_area.setVisible(not self._project_panel_open)

    def set_search_handler(self, placeholder: str, callback) -> None:
        """设置搜索框占位文本 + 文本变化回调"""
        if self._search_input is None:
            return
        self._search_input.setPlaceholderText(placeholder)
        self._search_input.textChanged.connect(callback)

    def set_extra_button_handler(self, handler, icon=None, tooltip="") -> None:
        """注入导入按钮回调（子页签行右端）"""
        if icon is not None:
            self._import_btn.setIcon(icon)
        self._import_btn.setToolTip(tooltip or "导入会话")
        self._import_btn.clicked.connect(handler)
        self._import_btn.show()

    def set_opacity(self, opacity: float) -> None:
        """透明度联动契约（原 SystemCardFrame 为空实现，此处同语义）"""

    # ── 数据刷新（跟随活跃窗口投影） ──

    def showEvent(self, event):  # noqa: N802 (Qt 命名)
        super().showEvent(event)
        # 首次显示兜底：行卡样式固化于构造时 token，若构造早于主题就绪（启动
        # 时序），渲染完成后以就绪 token 重设一次；后续主题切换由 EV_THEME_CHANGED
        # 驱动。延迟触发避免与分批渲染交错（重入 _process_render_batch 会崩）。
        if not self._style_synced:
            self._style_synced = True
            QTimer.singleShot(400, self.refresh_style)
        self.refresh()

    # ── 数据自拉（数据来自 ``session.history`` 能力，不再直连 HistoryManager） ──

    def refresh(self) -> None:
        """自拉数据渲染（不绕宿主窗口方法，也不直连宿主单例）"""
        self._sync_project_header()
        if self._card is not None:
            self._card.set_show_project_labels(self._get_tab_filter() == _PROJECT_ALL)
        if self._current_tab == "archived":
            self._card.switch_tab("archived")
            self._card.set_archived_sessions(self._enrich_archived_list())
        else:
            self._card.switch_tab("history")
            hist = _history_api()
            history_list = hist["list"](self._resolved_project_filter(), True) if hist is not None else []
            self._card.set_history(history_list, self._locate_current_index(history_list))

    # ── 项目筛选：按标签页独立（window_id 分桶）──

    def _active_window_id(self) -> Optional[str]:
        """本页所在窗口的 id（分桶键）；不可用时 None

        走 ``window.current`` 快照而非 ``window.active``：分桶键语义是「本页
        所在的窗口」，宿主窗口优先就是正确口径（旧实现取活跃窗口，多标签
        下页在 A 而活跃在 B 时会记错桶）。
        """
        snap = _caps("window.current")
        if snap is None:
            return None
        try:
            wid = (snap() or {}).get("window_id")
        except Exception:
            return None
        return str(wid) if wid else None

    def _get_tab_filter(self) -> str:
        """当前活跃标签页的筛选值；未筛选过 = 跟随当前项目"""
        wid = self._active_window_id()
        if wid is None:
            return _PROJECT_CURRENT
        return self._project_filter_by_tab.get(wid, _PROJECT_CURRENT)

    def _set_tab_filter(self, value: str) -> None:
        """写当前活跃标签页的筛选记忆（跟随模式清除桶条目）"""
        wid = self._active_window_id()
        if wid is None:
            # TabManagerWindow 尚未就绪 / 无活跃窗口时无法分桶。此时静默 return
            # 会让「点项目行」整个没反应且毫无线索，至少留一条可诊断的日志。
            logger.warning("[history-manager] 无法写入项目筛选：未取得活跃 window_id")
            return
        if value == _PROJECT_CURRENT:
            self._project_filter_by_tab.pop(wid, None)
        else:
            self._project_filter_by_tab[wid] = value

    def _on_host_tab_changed(self, _index: int) -> None:
        """tab 切换：投影切到新活跃标签页自己的筛选记忆（页面可见才刷）"""
        if not self.isVisible():
            return
        # 🛡️ 搜索词跟着窗口走：卡片是单例，不清会让上一个标签页的搜索词在
        # 新标签页继续过滤（列表残缺且用户不知情）。与子页签切换同口径
        # （_on_tab_changed 已 clear 输入框）——此处补卡片侧与输入框侧两处状态。
        self._clear_search_state()
        self.refresh()
        if self._project_panel_open:
            self.refresh_project_selector_data()

    def _clear_search_state(self) -> None:
        """清空搜索状态（卡片过滤词 + 输入框文本 + 待触发的防抖定时器）"""
        if self._card is not None and hasattr(self._card, "clear_search"):
            try:
                self._card.clear_search()
            except Exception:
                pass
        if self._search_input is not None:
            try:
                self._search_input.blockSignals(True)
                self._search_input.clear()
                self._search_input.blockSignals(False)
            except Exception:
                pass

    def _resolved_project_filter(self) -> Optional[str]:
        """解析项目过滤器（「当前项目」跟随宿主窗口项目；「全部项目」→ None 不过滤）"""
        raw = self._get_tab_filter()
        if raw == _PROJECT_ALL:
            return None
        if raw == _PROJECT_CURRENT:
            proj = _caps("project.read")
            if proj is not None:
                try:
                    return proj["current"]() or "默认项目"
                except Exception:
                    return "默认项目"
            return "默认项目"
        return raw

    def _locate_current_index(self, history_list: List[dict]) -> Optional[int]:
        """在列表中定位宿主窗口当前会话（团队合并条目按成员命中）"""
        snap = _caps("window.current")
        if snap is None:
            return None
        try:
            current_sid = (snap() or {}).get("session_id")
        except Exception:
            return None
        if not current_sid:
            return None
        for i, session in enumerate(history_list):
            if session.get("team_merged"):
                members = session.get("members") or []
                if any(m.get("session_id") == current_sid for m in members):
                    return i
            elif session.get("session_id") == current_sid:
                return i
        return None

    def _enrich_archived_list(self) -> List[dict]:
        """归档会话列表 enrich（mtime 预览缓存；逻辑自 main_widget._refresh_archived_sessions 迁入）"""
        import json as _json
        import os as _os

        from app.plugins.sdk import get_message_preview

        hist = _history_api()
        if hist is None:
            return []
        archived_list = hist["archived"]()
        # 注：归档记录只有 path/session_id/title（project 在文件正文里，轻量列表
        # 未读取），故归档子页签无法按项目过滤。两侧语义由 _sync_project_header
        # 在归档页签下显式标注「全部项目的归档」来对齐，避免头部写"项目X"、
        # 列表却是全量的歧义。
        if not hasattr(self, "_archived_cache"):
            self._archived_cache = {}  # path → (mtime, enrich_dict)

        enriched_list = []
        for session in archived_list:
            fp = session["path"]
            cached = self._archived_cache.get(fp)
            try:
                current_mtime = _os.path.getmtime(fp)
            except OSError:
                current_mtime = 0

            if cached and cached[0] == current_mtime:
                session["message_count"] = cached[1].get("message_count", 0)
                session["last_time"] = cached[1].get("last_time", "")
                session["preview"] = cached[1].get("preview", "")
            else:
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        data = _json.loads(f.read())
                    messages = data.get("messages", [])
                    # 🛡️ R7：team 邮件（_hook_event="TeamMail"）计入 user 消息数
                    msg_count = data.get(
                        "message_count",
                        len(
                            [
                                m
                                for m in messages
                                if m.get("role") == "user"
                                and (not m.get("_hook_event") or m.get("_hook_event") == "TeamMail")
                            ]
                        ),
                    )
                    last_time = data.get("last_time", data.get("saved_at", ""))
                    preview = get_message_preview(messages) if messages else ""
                    session["message_count"] = msg_count
                    session["last_time"] = last_time
                    session["preview"] = preview
                    self._archived_cache[fp] = (
                        current_mtime,
                        {"message_count": msg_count, "last_time": last_time, "preview": preview},
                    )
                except Exception:
                    pass
            enriched_list.append(session)

        # 清理已不存在文件的缓存键（删除/恢复归档后立即生效，防无限增长）
        current_paths = {s["path"] for s in archived_list}
        for stale_key in [k for k in self._archived_cache if k not in current_paths]:
            self._archived_cache.pop(stale_key, None)
        return enriched_list

    def refresh_data(self) -> None:
        """工作台通用页协议入口（宿主 ``refresh_current_page_data`` 调用）"""
        self.refresh()

    def show_card(self) -> None:
        """浮动卡显示入口（CardManager show_card 钩子）：显示即刷新列表

        ★ ``setVisible(True)`` 必须留：CardContainer.add_card 挂载时显式
        ``setVisible(False)``，容器靠 ``not isHidden()`` 判定是否有可见卡片
        才展开（card_container._schedule_expand）。CardManager.show_card 只在
        卡片**没有** ``show_card`` 方法时才兜底 ``setVisible(True)``；本页有
        该方法，故显示动作只能由本方法自己完成，缺失即「点侧栏按钮无反应、
        左侧卡打不开」。
        """
        self.setVisible(True)
        self.refresh()

    # ── 卡片信号 → 能力面（会话/团队/导入逻辑归宿主，经能力调用） ──

    def _on_tab_changed(self, tab_id: str) -> None:
        if self._search_input is not None:
            self._search_input.clear()
            self._search_input.setPlaceholderText("🔍 搜索历史会话..." if tab_id == "history" else "🔍 搜索归档会话...")
        self.refresh()

    def _on_session_selected(self, index: int) -> None:
        """选中历史会话 → 加载到当前窗口（按 session_id 走能力，不传 index）"""
        record = self._card.get_history_at_index(index) if self._card is not None else None
        if record is None:
            return
        api = _caps("session.manage")
        if api is None:
            logger.warning("[history-manager] session.manage 不可用，无法加载会话")
            return
        sid = record.get("session_id")
        if sid:
            try:
                api["select"](sid)
            except Exception as e:
                logger.warning(f"[history-manager] 加载会话失败: {e}")

    def _on_session_archived(self, index: int) -> None:
        """归档会话（按 session_id 走写面）"""
        record = self._card.get_history_at_index(index) if self._card is not None else None
        if record is None or not record.get("session_id"):
            return
        api = _history_write_api()
        if api is None:
            logger.warning("[history-manager] session.history.write 不可用，无法归档会话")
            return
        try:
            api["archive"](record["session_id"])
        except Exception as e:
            logger.warning(f"[history-manager] 归档会话失败: {e}")

    def _on_refresh_requested(self) -> None:
        self.refresh()

    def _on_session_imported(self, record: dict) -> None:
        api = _history_write_api()
        file_path = (record or {}).get("file_path")
        if api is None or not file_path:
            return
        try:
            api["import"](file_path)
        except Exception as e:
            logger.warning(f"[history-manager] 导入会话失败: {e}")

    def _on_session_restored(self, file_path: str) -> None:
        api = _history_write_api()
        if api is None:
            return
        try:
            api["restore"](file_path)
        except Exception as e:
            logger.warning(f"[history-manager] 恢复归档会话失败: {e}")

    def _on_session_deleted(self, file_path: str) -> None:
        api = _history_write_api()
        if api is None:
            return
        try:
            api["delete_archived"](file_path)
        except Exception as e:
            logger.warning(f"[history-manager] 删除归档会话失败: {e}")

    def _on_team_restore(self, run_id: str) -> None:
        self._team_action("restore", run_id)

    def _on_team_archive(self, run_id: str) -> None:
        self._team_action("archive", run_id)

    def _on_member_selected(self, record: dict) -> None:
        self._team_action("enter_member", record)

    def _team_action(self, action: str, arg) -> None:
        """团队历史会话动作（``team.session`` 能力）"""
        api = _caps("team.session")
        if api is None:
            logger.warning(f"[history-manager] team.session 不可用，忽略动作 {action}")
            return
        fn = api.get(action)
        if not callable(fn):
            return
        try:
            fn(arg)
        except Exception as e:
            logger.warning(f"[history-manager] 团队动作 {action} 失败: {e}")

    # ── 纯数据写操作（写面能力内部已包含库主联动通知） ──

    def _on_pin_toggled(self, index: int, pinned: bool) -> None:
        """右键置顶/取消置顶"""
        record = self._card.get_history_at_index(index) if self._card is not None else None
        session_id = (record or {}).get("session_id")
        api = _history_write_api()
        if not session_id or api is None:
            return
        try:
            api["set_pinned"](session_id, bool(pinned))
        except Exception as e:
            logger.warning(f"[history-manager] 置顶会话失败: {e}")

    def _on_move_to_project(self, index: int, project: str) -> None:
        """右键移动到项目"""
        record = self._card.get_history_at_index(index) if self._card is not None else None
        session_id = (record or {}).get("session_id")
        api = _history_write_api()
        if not session_id or not project or api is None:
            return
        try:
            api["move_to_project"](session_id, project)
        except Exception as e:
            logger.warning(f"[history-manager] 移动会话到项目失败: {e}")
        self.refresh()

    # ── 列表数据联动 ──

    def _on_card_data_changed(self) -> None:
        """列表数据渲染完成：注入右键菜单项目列表 + （面板展开时）刷新项目数据"""
        hist = _history_api()
        if hist is not None and self._card is not None:
            try:
                self._card.set_project_list(hist["projects"]())
            except Exception:
                pass
        if self._project_panel_open:
            self.refresh_project_selector_data()

    # ── 样式 ──

    def _apply_search_style(self) -> None:
        Colors.refresh()
        self._search_input.setStyleSheet(
            f"""
            QLineEdit {{
                background: {Colors.HOVER_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 4px;
                color: {Colors.TEXT_PRIMARY};
                padding: 2px 8px;
                {font_size_css(12)}
                {get_font_family_css()}
            }}
            QLineEdit:focus {{
                border: 1px solid {Colors.TEXT_ACCENT};
            }}
            QLineEdit::placeholder {{
                color: {Colors.INPUT_PLACEHOLDER};
            }}
        """
        )

    def refresh_style(self) -> None:
        Colors.refresh()
        self._hint.refresh_style()
        for btn in self._sub_buttons:
            btn.refresh_style()
        if self._search_input is not None:
            self._apply_search_style()
        self._project_header.refresh_style()
        self._project_all_item.refresh_style()
        if hasattr(self._project_selector, "refresh_style"):
            self._project_selector.refresh_style()
        if hasattr(self._card, "refresh_style"):
            self._card.refresh_style()
        # ★ 兜底：重放本页子树里登记过的主题 QSS（滚动区滚动条、项目搜索框，
        #   以及列表渲染期动态创建的空态标签 / 分页按钮）。上方枚举必然随功能
        #   演进而漏，重放走"控件在则样式在"，不依赖人工维护清单。
        replay_theme_qss(self)
