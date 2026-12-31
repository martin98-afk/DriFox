# -*- coding: utf-8 -*-
"""工作区树 — TabPanel「树模式」的渲染容器

层次：项目 → 工作树 → 会话（历史会话行 / 已打开的对话页行）。

已打开的团队共用一个 KIND_WIDGET 节点，由 TabPanel 按团队运行 ID 归组。
成员切换由输入区的团队抽屉负责。

职责边界
--------
本模块只负责「渲染 + 交互 + 折叠态」，刻意不认识 TabItem、不认识 HistoryManager、
不 import tab_panel（避免循环导入）。调用方（TabPanel）负责把数据编排成
:class:`TreeNodeSpec` 列表，需要嵌入的外部 widget（已打开的对话页 / 团队框）通过
``spec.widget`` 挂进来，由本模块统一插入布局。

约束与坑
--------
- ⚠️ **脱离布局的子 widget 不会自动隐藏**：``QLayout.takeAt()`` 只是把布局项摘掉，
  widget 仍保留原几何并继续绘制，会形成「残影」浮在原地。折叠父节点后子节点不再
  入布局，必须逐个 ``hide()``——rebuild() 里的 _orphan 处理就是干这个的。
- 侧栏宽度可能只有 ~250px，所有文本走 ``_ElidedLabel``（中间省略 + tooltip）。
- 主题 YAML 里大量 rgba() 字符串，``QColor("rgba(...)")`` 解析失败会静默变黑，
  统一走 :func:`_parse_rgba`。
- 子节点只在父节点**展开时**才构建（懒加载），避免一次性创建上百行拖慢首帧；
  行/头按 key 缓存复用，重建只增删差异部分。
- 会话行不带图标：项目根节点已经用项目 icon 表达了归属，再叠一层图标反而噪声。
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from PyQt5.QtCore import (
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QRectF,
    Qt,
    pyqtProperty,
    pyqtSignal,
)
from PyQt5.QtGui import QColor, QPainter, QPainterPath
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QSpacerItem, QVBoxLayout, QWidget
from ..utils.app_icon import AppIcon as FIF
from ..qt.controls import TransparentToolButton
from ..qt.config import isDarkTheme

from ..utils.color_parse import parse_color as _parse_color_shared
from ..utils.design_tokens import Animations, Colors, ControlMetrics, font_size_css, scale_icon_size
from ..utils.motion import retarget
from ..utils.appearance import get_font_family_css, get_icon, get_unified_font
from ..utils import icons_light_rc as _icons_light_rc  # noqa: F401
from .composer_buttons import HoverMotion
from .elided_label import _ElidedLabel

# 节点种类
KIND_PROJECT = "project"  # 项目头
KIND_WORKTREE = "worktree"  # 工作树头
KIND_TEAM = "team"  # 团队头
KIND_SESSION = "session"  # 历史会话行
KIND_WIDGET = "widget"  # 外部 widget（已打开的对话页 / 团队框）

_HEADER_KINDS = (KIND_PROJECT, KIND_WORKTREE, KIND_TEAM)

_HEADER_HEIGHT = 28  # 非项目头（工作树 / 团队）
_PROJECT_HEADER_HEIGHT = 44  # 项目头：与下方会话行同高（两行式行节奏一致）
_SESSION_ROW_HEIGHT = 44  # 会话行（两行式：标题 / 预览·时间）

# ── 树层级几何（公开导出，TabPanel 的 TabItem 树行化复用同一套值）────
# 竖线 x 落在箭头右缘（6+12=18）：所有子行（历史会话行 + 已打开对话页行）
# 各自整行画同一 x 的竖线，相邻行自然拼成一整条；内容左缘 = 竖线 + 12px
_GUIDE_X = 18
_CONTENT_GAP = 12
# 右缘避让：滚动条贴右缘占 12px，
# 不从内容里让出空间就会压住副行右侧的时间文字（history_page 同口径 14px）
_SCROLLBAR_RESERVE = 14
_GUIDE_COLOR_CACHE: dict = {}


def tree_content_left() -> int:
    """子行内容左缘 x（px）：竖线右 12px"""
    return _GUIDE_X + _CONTENT_GAP


def tree_guide_x() -> int:
    """引导竖线 x（px）"""
    return _GUIDE_X


def tree_guide_color() -> QColor:
    """引导竖线颜色：TEXT_MUTED 降透明度（跟随主题，缓存避免逐帧构造）"""
    key = Colors.TEXT_MUTED
    cached = _GUIDE_COLOR_CACHE.get(key)
    if cached is None:
        cached = _parse_rgba(key)
        cached.setAlpha(64)
        _GUIDE_COLOR_CACHE.clear()
        _GUIDE_COLOR_CACHE[key] = cached
    return cached


def draw_tree_guide(painter: QPainter, y0: int, y1: int) -> None:
    """子行左侧的从属引导竖线（每行各画一段，连续行自然拼成一整条）

    y0/y1 为行局部坐标：子行整行画（0→height）；项目头从头像下缘画到行底，
    让竖线看上去从项目头像下挂下来。
    """
    if y1 <= y0:
        return
    painter.fillRect(tree_guide_x(), y0, 1, y1 - y0, tree_guide_color())


def tree_guide_badge_bottom(row_height: int) -> int:
    """项目头内引导线起点：项目头像（垂直居中）的下沿 y"""
    icon_px = scale_icon_size(14)
    return row_height // 2 + icon_px // 2

# hover 背景（模块级常量，避免 paintEvent 里反复构造）
# 公开导出：tab_panel 的树行化复用同一组色值（单一数据源）
HOVER_DARK = QColor(99, 102, 241, 32)
HOVER_LIGHT = QColor(120, 130, 160, 30)


def _draw_hover(painter: QPainter, rect: QRectF, progress: float):
    if progress <= 0:
        return
    painter.save()
    painter.setOpacity(progress)
    painter.setPen(Qt.NoPen)
    painter.setBrush(HOVER_DARK if isDarkTheme() else HOVER_LIGHT)
    painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), ControlMetrics.RADIUS, ControlMetrics.RADIUS)
    painter.restore()


# ── 样式纪元 ───────────────────────────────────────────────────────
# 树每次 rebuild 都会对**所有**行调用 apply_spec，而 apply_spec 末尾的
# _apply_appearance() 会跑 3~5 次 setStyleSheet —— Qt 的 setStyleSheet 要重新
# 解析 CSS 并向下传播，是这一路径上最贵的一步。实测 50 行会话 + 5 个头 ≈ 10ms/次，
# 其中绝大部分是重复设置一模一样的 QSS（内容没变、主题也没变）。
# 用「内容签名 + 样式纪元」双条件收敛：只有内容变了、或主题/字体刷新把纪元推进了，
# 才真正重刷样式。纪元由 WorkspaceTree.refresh_style() 推进。
_STYLE_EPOCH = 0


def _bump_style_epoch() -> None:
    global _STYLE_EPOCH
    _STYLE_EPOCH += 1


def _theme_sig() -> tuple:
    """主题指纹：Colors 没有版本号，拿几个必变色拼一个廉价签名

    兜底「主题换了但没走 WorkspaceTree.refresh_style」的路径 —— 本项目里
    「颜色没跟着主题变」是反复出现的缺陷模式，宁可多一次字符串比较。
    """
    return (Colors.TEXT_PRIMARY, Colors.TEXT_MUTED, Colors.HOVER_BG)


def _parse_rgba(rgba_str: str) -> QColor:
    """解析 'rgba(r,g,b,a)' / '#rrggbb' / 颜色名 → QColor。

    Qt 的 QColor 构造函数不认 CSS 的 rgba() 语法，会静默返回黑色；主题色里
    大量使用 rgba() 字符串，必须自己拆。实现已收敛到
    plugins.qt_frontend.utils.color_parse.parse_color（语义并集，含 hsl 分支与双派 alpha）。
    """
    return _parse_color_shared(rgba_str, fallback="#808080")


@dataclass
class TreeNodeSpec:
    """树的一个节点描述（由调用方编排，本模块只做渲染）"""

    key: str  # 稳定唯一 key（用于 widget 缓存与折叠态持久化）
    kind: str  # KIND_*
    title: str
    indent: int = 0  # 缩进像素（父级决定）
    icon: str = ""  # get_icon() 图标名（外部 widget 节点忽略）
    count: int = 0  # 会话总数（仅编入 tooltip 文案；行内不再渲染计数 tag）
    active_count: int = 0  # 该节点下「已激活」的对话页数（>0 显示胶囊）
    project: str = ""  # 归属项目（新建会话用）
    worktree: str = ""  # 归属工作树路径（"" = 主仓库）
    tooltip: str = ""
    expanded_by_default: bool = False
    bold: bool = False  # 标题加粗（项目头用）
    is_project: bool = False  # 项目头：44px 两行式（与下方会话行同高），副行放会话总数
    record: Optional[dict] = None  # 会话记录（KIND_SESSION）
    subtitle: str = ""  # 副行左段（会话行：预览 · 工作树名；项目头：会话总数）
    subtitle_time: str = ""  # 副行右段（会话行：相对时间，右对齐）
    widget: Optional[QWidget] = field(default=None, repr=False)  # KIND_WIDGET 的外部 widget
    # ── 项目头像（与 TabItem 的项目 icon 同一套视觉）：非空时优先于 icon 渲染 ──
    initials: str = ""  # 缩写（1-2 字符）
    color: str = ""  # 色块颜色（rgba 字符串）
    # ── 头行右侧快捷按钮：((图标名, tooltip, 无参回调), ...) ──
    # 用途：项目根行的「管理工作树」等一键入口。hover 才显，与「新建」按钮一致。
    actions: tuple = ()

    @property
    def avatar_sig(self) -> tuple:
        """头像签名（用于判断是否需要重画色块）"""
        return (self.initials, self.color)

    @property
    def actions_sig(self) -> tuple:
        """快捷按钮签名：只比 (图标, tooltip)，回调允许换对象而不重建按钮"""
        return tuple((str(a[0]), str(a[1])) for a in (self.actions or ()))


class _ProjectBadge(QWidget):
    """项目头像：圆角色块 + 自适应字色缩写

    与 TabItem 的项目 icon（``_TabProjectIcon``）保持同一套视觉，只是尺寸更小。
    直接 QPainter 绘制，Qt 自动处理 devicePixelRatio，无需中间 QPixmap。
    """

    def __init__(self, parent=None, size: int = 14):
        super().__init__(parent)
        self._size = size
        self._initials = ""
        self._color = QColor(128, 128, 128)
        self._text_color = QColor("#ffffff")
        self.setFixedSize(size, size)
        self.setVisible(False)

    def set_project(self, initials: str, color_rgba: str):
        self._initials = (initials or "").strip() or "?"
        self._color = _parse_rgba(color_rgba)
        # 字色恒白（用户决策 2026-10-12，与 _SquareAvatar/_TabProjectIcon 同规）：
        # 项目色已被 get_project_color 压进白字可读带，自适应黑白曾致深色档黑字
        self._text_color = QColor("#ffffff")
        self.update()

    def set_px(self, px: int):
        if px == self._size:
            return
        self._size = px
        self.setFixedSize(px, px)
        self.update()

    def paintEvent(self, event):  # noqa: N802 - Qt 约定
        if not self._initials:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._color)
        painter.drawRoundedRect(QRectF(self.rect()), 4, 4)
        painter.setPen(self._text_color)
        font = get_unified_font()
        font.setPixelSize(max(7, int(self._size * 0.58)))
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(self.rect(), Qt.AlignCenter, self._initials)


class _TreeArrow(QWidget):
    """折叠指示箭头：0° 指向右（折叠），90° 指向下（展开），HOVER_MS 缓动旋转"""

    def __init__(self, parent=None, size: int = 12):
        super().__init__(parent)
        self._angle = 90.0
        self.setFixedSize(size, size)
        self._anim = QPropertyAnimation(self, b"angle", self)
        self._anim.setDuration(Animations.HOVER_MS)
        self._anim.setEasingCurve(QEasingCurve(Animations.EASE_OUT))

    def get_angle(self) -> float:
        return self._angle

    def set_angle(self, value: float):
        self._angle = float(value)
        self.update()

    angle = pyqtProperty(float, get_angle, set_angle)

    def set_expanded(self, expanded: bool, animate: bool = True):
        """切换到目标角度：**从当前角度续接**，绝不丢弃请求

        ★ 旧实现是「动画进行中直接 return」——上层 ``_TreeRow.set_expanded``
        已经先写了 ``self._expanded``，连点时树内容已展开而箭头仍停在旧目标，
        视觉与真实状态**相反且不可自愈**（必须再点一次）。正解是重定向：
        ``stop()`` 后以当前实测角度为新起点，进度不丢、方向立刻跟上。
        """
        target = 90.0 if expanded else 0.0
        # 折叠一个项目会同步整棵树。其他已落定的箭头不必再查动效配置或重绘。
        # 连点反向时旧动画可能还没走出第一帧，此时仍需停止它。
        if self._angle == target and self._anim.state() == QPropertyAnimation.Stopped:
            return
        if not animate or not self.isVisible() or not Animations.motion_enabled():
            self._anim.stop()
            self.set_angle(target)
            return
        if self._anim.state() == QPropertyAnimation.Running and self._anim.endValue() == target:
            return
        if not retarget(
            self._anim,
            self._angle,
            target,
            duration=Animations.HOVER_MS,
            curve=Animations.EASE_OUT,
        ):
            self.set_angle(target)

    def paintEvent(self, event):  # noqa: N802 - Qt 约定
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(_parse_rgba(Colors.TEXT_MUTED))
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(self._angle)
        s = self.width() * 0.30
        path = QPainterPath()
        path.moveTo(-s * 0.45, -s * 0.75)
        path.lineTo(s * 0.55, 0.0)
        path.lineTo(-s * 0.45, s * 0.75)
        path.closeSubpath()
        painter.drawPath(path)


class _NodeHeader(QFrame):
    """项目 / 工作树 / 团队 的折叠头

    组成：箭头 + 图标 + 标题（省略）+「新建」按钮（hover 显示）。
    项目头行高 44px 两行式，副行放会话总数（与下方会话行同节奏）；
    其它头 28px 单行（副行为空时不占位）。
    """

    toggled = pyqtSignal(str)  # key
    newRequested = pyqtSignal(str, str)  # project, worktree_path

    def __init__(self, parent=None):
        super().__init__(parent)
        self._key = ""
        self._hover_motion = HoverMotion(self)
        self._hovered = False
        self._expanded = True
        self._indent = 0
        self._compact = False
        self._icon_name = ""
        self._project = ""
        self._worktree = ""
        self._spec_bold = False
        self._is_project = False
        self._has_children = False  # 项目头：展开且有子行时画引导线下段
        self._active_count = 0
        self._icon_px = scale_icon_size(14)
        # ── 项目头像色块（initials 非空时顶替 _icon_label）──
        self._badge = _ProjectBadge(self, size=self._icon_px)
        self._initials = ""
        self._color = ""
        # ── 头行右侧快捷按钮（项目根的「管理工作树」等入口）──
        self._actions: tuple = ()
        self._actions_sig: tuple = ()
        self._action_btns: List[QWidget] = []
        # 样式纪元收敛（见 _STYLE_EPOCH）
        self._spec_sig = None
        self._style_epoch = -1
        self._theme_sig = None

        self.setFixedHeight(_HEADER_HEIGHT)
        self.setCursor(Qt.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 0, 4, 0)
        layout.setSpacing(4)

        self._arrow = _TreeArrow(self, size=12)
        layout.addWidget(self._arrow)

        self._icon_label = QLabel(self)
        self._icon_label.setFixedSize(self._icon_px, self._icon_px)
        self._icon_label.setStyleSheet("background: transparent;")
        layout.addWidget(self._icon_label)
        layout.addWidget(self._badge)

        # 两行式主体：标题 / 副行（副行仅项目头用，放会话总数）
        # 与下方会话行同构（44px = 标题 + 副行），行节奏一致
        self._body = QWidget(self)
        self._body.setStyleSheet("background: transparent;")
        body_layout = QVBoxLayout(self._body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(2)
        self._title = _ElidedLabel("", self._body)
        self._title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        body_layout.addWidget(self._title)
        self._sub = _ElidedLabel("", self._body)
        self._sub.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._sub.setFixedHeight(14)
        self._sub.setVisible(False)
        body_layout.addWidget(self._sub)
        layout.addWidget(self._body, 1)

        # 「已激活」标记：左侧 INFO 蓝小圆点 + 数字
        # 之前是满色蓝底白字胶囊，跟旁边 muted 灰计数对比权重过大，太扎眼；
        # 拆成 dot + 数字后只剩一个 6px 的色点，远看像列表里常见的「未读/激活」点。
        self._active_dot = QLabel("", self)
        self._active_dot.setFixedSize(6, 6)
        self._active_dot.setStyleSheet(f"background: {Colors.INFO}; border-radius: 3px;")
        self._active_dot.setVisible(False)
        layout.addWidget(self._active_dot)

        self._active_num = QLabel("", self)
        self._active_num.setStyleSheet("background: transparent;")
        self._active_num.setToolTip("已激活的对话页（每个占用一个后端）")
        self._active_num.setVisible(False)
        layout.addWidget(self._active_num)

        self._new_btn = TransparentToolButton(self)
        self._new_btn.setIcon(FIF.ADD)
        self._new_btn.setFixedSize(20, 20)
        self._new_btn.setIconSize(self._icon_label.size())
        self._new_btn.setCursor(Qt.PointingHandCursor)
        self._new_btn.setToolTip("在此新建对话页")
        self._new_btn.setVisible(False)
        self._new_btn.setAttribute(Qt.WA_NoMousePropagation, True)
        self._new_btn.clicked.connect(lambda *_a: self.newRequested.emit(self._project, self._worktree))
        layout.addWidget(self._new_btn)

        self._apply_appearance()

    # ── 数据绑定 ──────────────────────────────────────────────────
    def apply_spec(self, spec: "TreeNodeSpec"):
        self._key = spec.key
        self._project = spec.project
        self._worktree = spec.worktree
        if spec.indent != self._indent:
            self._indent = spec.indent
            self._sync_margins()
        if self._title.text() != spec.title:
            self._title.setText(spec.title)
        tip = spec.tooltip or spec.title
        if self.toolTip() != tip:
            self.setToolTip(tip)
        if self._title.toolTip() != tip:
            self._title.setToolTip(tip)
        self._active_count = int(spec.active_count or 0)
        num_text = str(self._active_count) if self._active_count > 0 else ""
        if self._active_num.text() != num_text:
            self._active_num.setText(num_text)
        self._sync_badges()
        if spec.icon != self._icon_name:
            self._icon_name = spec.icon
        new_tip = f"在「{spec.title}」下新建对话页"
        if self._new_btn.toolTip() != new_tip:
            self._new_btn.setToolTip(new_tip)
        self._spec_bold = spec.bold
        is_project = bool(spec.is_project)
        if is_project != self._is_project:
            self._is_project = is_project
            self._refresh_height()
        # 副行（仅项目头）：会话总数文案；其它头不占副行高度
        sub_text = str(spec.subtitle or "") if is_project else ""
        if self._sub.text() != sub_text:
            self._sub.setText(sub_text)
        self._sub.setVisible(bool(sub_text) and self._is_project and not self._compact)
        self._apply_avatar(spec)
        self._apply_actions(spec)
        self._sync_appearance(spec)

    def _refresh_height(self):
        """行高分档：项目头 44px（与下方会话行同高）/ 其它头 28px；紧凑态统一 28px

        项目头副行会顶起内容高度，把上下留白放进 margins（与 _SessionRow 的 5px
        内边距一致）；单行头靠 VBox 自然垂直居中。
        """
        is_big = self._is_project and not self._compact
        self.setFixedHeight(_PROJECT_HEADER_HEIGHT if is_big else _HEADER_HEIGHT)
        self._sync_margins()

    def _sync_margins(self):
        """内容边距：左缘含缩进；项目头（两行）上下 5px 对齐会话行"""
        is_big = self._is_project and not self._compact
        self.layout().setContentsMargins(
            6 + self._indent, 5 if is_big else 0, _SCROLLBAR_RESERVE, 5 if is_big else 0
        )

    def set_has_children(self, has_children: bool):
        """项目头：展开且有子行时，从头像底部向下画引导线（与子行接线）"""
        has_children = bool(has_children)
        if self._has_children == has_children:
            return
        self._has_children = has_children
        self.update()

    def _sync_appearance(self, spec: "TreeNodeSpec"):
        """内容签名 + 样式纪元双条件下才真正重刷 QSS（见 _STYLE_EPOCH 注释）"""
        sig = (
            spec.key,
            spec.title,
            spec.tooltip,
            spec.indent,
            self._active_num.text(),
            self._icon_name,
            spec.avatar_sig,
            spec.bold,
        )
        if (
            sig == self._spec_sig
            and self._style_epoch == _STYLE_EPOCH
            and _theme_sig() == self._theme_sig
        ):
            return
        self._spec_sig = sig
        self._style_epoch = _STYLE_EPOCH
        self._theme_sig = _theme_sig()
        self._apply_appearance()

    def _apply_avatar(self, spec: "TreeNodeSpec"):
        """项目头像：initials 非空时用它画色块并顶掉 get_icon 图标"""
        if spec.avatar_sig == (self._initials, self._color):
            return
        self._initials, self._color = spec.avatar_sig
        if self._initials:
            self._badge.set_px(self._icon_px)
            self._badge.set_project(self._initials, self._color)

    def _apply_actions(self, spec: "TreeNodeSpec"):
        """同步头行右侧的快捷按钮

        签名只比 (图标, tooltip)：回调每次重建都可能换对象（lambda 闭包捕获新的
        project），若把回调也算进签名会每次重建都销毁重建按钮 —— 既浪费又会在
        hover 时闪。这里只更新闭包引用。
        """
        sig = spec.actions_sig
        self._actions = tuple(spec.actions or ())
        if sig != self._actions_sig:
            self._actions_sig = sig
            for btn in self._action_btns:
                self.layout().removeWidget(btn)
                btn.hide()
                btn.deleteLater()
            self._action_btns = []
            lay = self.layout()
            for name, tip, cb in self._actions:
                btn = TransparentToolButton(self)
                btn.setIcon(get_icon(name))
                btn.setFixedSize(20, 20)
                btn.setIconSize(self._icon_label.size())
                btn.setCursor(Qt.PointingHandCursor)
                btn.setToolTip(tip)
                btn.setVisible(False)
                # ⚠️ 不设这个，点击会同时冒泡到头行的 mousePressEvent → 折叠/展开
                btn.setAttribute(Qt.WA_NoMousePropagation, True)
                # ⚠️ QToolButton.clicked 带 checked 形参，包一层转成无参回调
                btn.clicked.connect(lambda _c=False, _cb=cb: _cb())
                lay.insertWidget(lay.indexOf(self._new_btn), btn)
                self._action_btns.append(btn)
        else:
            # 签名未变：只换掉回调（按钮对象复用，避免 hover 闪烁）
            for btn, (_n, _t, cb) in zip(self._action_btns, self._actions):
                try:
                    btn.clicked.disconnect()
                except Exception:
                    pass
                btn.clicked.connect(lambda _c=False, _cb=cb: _cb())

    def _sync_badges(self):
        """已激活胶囊的可见性：有文本 且 非紧凑态才显示

        只 setText 不 setVisible 会让胶囊永远不出现；而 set_compact(False) 无条件
        setVisible(True) 又会在文本为空时渲染出空药丸。统一收敛到这里。
        """
        shown = not self._compact
        has_active = self._active_count > 0
        self._active_dot.setVisible(has_active and shown)
        self._active_num.setVisible(has_active and shown)

    # ── 状态 ─────────────────────────────────────────────────────
    def set_expanded(self, expanded: bool, animate: bool = True):
        self._expanded = expanded
        self._arrow.set_expanded(expanded, animate=animate)

    def set_compact(self, compact: bool):
        """紧凑态：只留图标（侧栏窄条），隐藏文字与按钮；行高统一回 28px"""
        if self._compact == compact:
            return
        self._compact = compact
        self._title.setVisible(not compact)
        self._sub.setVisible(False)
        self._sync_badges()
        self._arrow.setVisible(not compact)
        if compact:
            self._new_btn.setVisible(False)
            for btn in self._action_btns:
                btn.setVisible(False)
        self._refresh_height()
        self.update()
        self._apply_appearance()

    # ── 样式 ─────────────────────────────────────────────────────
    def _apply_appearance(self):
        Colors.refresh()
        self.setStyleSheet("QFrame { background: transparent; border: none; }")
        self._title.setFont(get_unified_font(12))
        self._title.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(12)};"
            + (" font-weight: bold;" if self._spec_bold else "")
        )
        # 已激活指示：6px INFO 圆点 + muted 灰数字（不再是满色胶囊）
        self._active_dot.setStyleSheet(
            f"background: {Colors.INFO}; border-radius: 3px;"
        )
        self._active_num.setFont(get_unified_font(10))
        self._active_num.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(10)};"
        )
        self._sub.setFont(get_unified_font(10))
        self._sub.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(10)};"
        )
        px = scale_icon_size(14)
        if px != self._icon_px:
            self._icon_px = px
            self._icon_label.setFixedSize(px, px)
            self._badge.set_px(px)
        # 项目头像优先：有色块就不画通用图标
        if self._initials:
            self._badge.setVisible(True)
            self._icon_label.setVisible(False)
        elif self._icon_name:
            self._icon_label.setPixmap(get_icon(self._icon_name).pixmap(self._icon_label.size()))
            self._icon_label.setVisible(True)
            self._badge.setVisible(False)
        else:
            self._icon_label.setVisible(False)
            self._badge.setVisible(False)
        self._new_btn.setIconSize(self._icon_label.size())
        for btn in self._action_btns:
            btn.setIconSize(self._icon_label.size())

    def refresh_style(self):
        self._style_epoch = _STYLE_EPOCH
        self._apply_appearance()

    # ── 交互 ─────────────────────────────────────────────────────
    def enterEvent(self, event):  # noqa: N802 - Qt 约定
        self._hovered = True
        if not self._compact:
            self._new_btn.setVisible(True)
            for btn in self._action_btns:
                btn.setVisible(True)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 - Qt 约定
        self._hovered = False
        self._new_btn.setVisible(False)
        for btn in self._action_btns:
            btn.setVisible(False)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802 - Qt 约定
        if event.button() == Qt.LeftButton:
            self.toggled.emit(self._key)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event):  # noqa: N802 - Qt 约定
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        _draw_hover(painter, QRectF(self.rect()), self._hover_motion.progress)
        if self._is_project and self._has_children:
            # 引导线下段：从项目头像底部垂到行底，与子行首段接线
            draw_tree_guide(painter, tree_guide_badge_bottom(self.height()), self.height())
        super().paintEvent(event)


class _SessionRow(QFrame):
    """会话行（两行式）：标题 / 副行左（预览·工作树名）+ 副行右（时间右对齐）

    不画图标（用户明确要求）。已打开的 Tab 行由外部 TabItem 承担（KIND_WIDGET），
    本类只管历史会话；左侧引导竖线表达「从属于上方项目」，内容左缘对齐项目名。
    """

    openRequested = pyqtSignal(dict)
    pinToggled = pyqtSignal(dict, bool)  # (record, 目标置顶态)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover_motion = HoverMotion(self)
        self._hovered = False
        self._record: dict = {}
        self._pinned = False
        self._compact = False
        self._guide = True  # 左侧从属引导线（项目下的会话行恒画）
        # 样式纪元收敛（见 _STYLE_EPOCH）
        self._style_epoch = -1
        self._theme_sig = None

        self.setFixedHeight(_SESSION_ROW_HEIGHT)
        self.setCursor(Qt.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(tree_content_left(), 5, _SCROLLBAR_RESERVE, 5)
        layout.setSpacing(6)

        # 两行式主体：标题 / 副行（左：预览·工作树名 | 右：相对时间）
        self._body = QWidget(self)
        body_layout = QVBoxLayout(self._body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(2)

        self._title = _ElidedLabel("", self._body)
        self._title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        body_layout.addWidget(self._title)

        # 副行：左段（省略）+ 右段（时间，不省略，右对齐）
        sub_row = QWidget(self._body)
        sub_layout = QHBoxLayout(sub_row)
        sub_layout.setContentsMargins(0, 0, 0, 0)
        sub_layout.setSpacing(6)
        self._sub = _ElidedLabel("", sub_row)
        self._sub.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        sub_layout.addWidget(self._sub, 1)
        self._sub_time = QLabel("", sub_row)
        self._sub_time.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        sub_layout.addWidget(self._sub_time, 0)
        body_layout.addWidget(sub_row)
        self._sub_row = sub_row

        layout.addWidget(self._body, 1)

        # 图钉：hover 才显、置顶后常显（金色）
        self._pin_btn = TransparentToolButton(self)
        self._pin_btn.setFixedSize(20, 20)
        # 预留图钉槽位，鼠标划过时摘要与时间不再横跳。
        policy = self._pin_btn.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self._pin_btn.setSizePolicy(policy)
        self._pin_btn.setIconSize(self._pin_btn.size())
        self._pin_btn.setCursor(Qt.PointingHandCursor)
        self._pin_btn.setVisible(False)
        self._pin_btn.setAttribute(Qt.WA_NoMousePropagation, True)
        self._pin_btn.clicked.connect(self._on_pin_clicked)
        layout.addWidget(self._pin_btn)

        self._pin_icon = None

    def apply_spec(self, spec: "TreeNodeSpec"):
        record = spec.record or {}
        self._record = record
        title = spec.title or "未命名会话"
        if self._title._full_text != title:
            self._title.setText(title)
        tip = spec.tooltip or title
        if self.toolTip() != tip:
            self.setToolTip(tip)
        if self._title.toolTip() != tip:
            self._title.setToolTip(tip)
        sub = str(spec.subtitle or "")
        if self._sub._full_text != sub:
            self._sub.setText(sub)
        when = str(spec.subtitle_time or "")
        if self._sub_time.text() != when:
            self._sub_time.setText(when)
        self._sub_time.setVisible(bool(when))
        self._pinned = bool(record.get("pinned", False))
        self._sync_pin()
        self._sync_appearance()

    def _sync_pin(self):
        """图钉态同步：置顶常显金色，未置顶 hover 才显"""
        icon = ("取消置顶" if self._pinned else "置顶", _STYLE_EPOCH, isDarkTheme())
        if self._pin_icon != icon:
            self._pin_icon = icon
            self._pin_btn.setIcon(get_icon(icon[0]))
            self._pin_btn.setToolTip(icon[0])
        self._pin_btn.setVisible(self._pinned or self._hovered)

    def _on_pin_clicked(self):
        if self._record:
            self.pinToggled.emit(self._record, not self._pinned)

    def _sync_appearance(self):
        # 同一行复用到新会话只需更换内容，字体和色板仅在外观改变时重设。
        sig = _theme_sig()
        if self._style_epoch != _STYLE_EPOCH or self._theme_sig != sig:
            self.refresh_style()

    def set_compact(self, compact: bool):
        if self._compact == compact:
            return
        self._compact = compact
        self._title.setVisible(not compact)
        self._sub_row.setVisible(not compact)
        if compact:
            self._pin_btn.setVisible(False)
        else:
            self._sync_pin()

    def set_guide(self, guide: bool):
        """从属引导线开关（项目下恒 True；独立渲染时为 False）"""
        guide = bool(guide)
        if self._guide == guide:
            return
        self._guide = guide
        self.update()

    def _apply_appearance(self):
        Colors.refresh()
        self.setStyleSheet("QFrame { background: transparent; border: none; }")
        self._title.setFont(get_unified_font(12))
        self._title.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; {get_font_family_css()} {font_size_css(12)};"
        )
        self._sub.setFont(get_unified_font(10))
        self._sub.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(10)};"
        )
        self._sub_time.setFont(get_unified_font(10))
        self._sub_time.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(10)};"
        )

    def refresh_style(self):
        self._style_epoch = _STYLE_EPOCH
        self._apply_appearance()
        self._theme_sig = _theme_sig()
        self._sync_pin()
        self._pin_btn.setIconSize(self._pin_btn.size())

    def _refresh_indent(self):
        """内容水平边距同步（左缘缩进 + 右缘滚动条避让，重建后幂等校正）"""
        m = self.layout().getContentsMargins()
        if m[0] != tree_content_left() or m[2] != _SCROLLBAR_RESERVE:
            self.layout().setContentsMargins(tree_content_left(), m[1], _SCROLLBAR_RESERVE, m[3])

    def enterEvent(self, event):  # noqa: N802 - Qt 约定
        self._hovered = True
        self._sync_pin()
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 - Qt 约定
        self._hovered = False
        self._sync_pin()
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802 - Qt 约定
        if event.button() == Qt.LeftButton and self._record:
            self.openRequested.emit(self._record)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event):  # noqa: N802 - Qt 约定
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        _draw_hover(painter, QRectF(self.rect()), self._hover_motion.progress)
        # 引导竖线最后画：hover 背景从 x=2 起铺，先画线会被盖住
        if self._guide:
            draw_tree_guide(painter, 0, self.height())
        super().paintEvent(event)


class WorkspaceTree(QWidget):
    """工作区树容器

    调用方用 :meth:`rebuild` 传入节点描述列表；本模块负责渲染、折叠、主题刷新。

    信号：
        newSessionRequested(project, worktree_path) —— 节点头「+」点击
        openSessionRequested(record) —— 历史会话行点击
        expansionChanged(state) —— 折叠态变化（外部持久化）
    """

    newSessionRequested = pyqtSignal(str, str)
    openSessionRequested = pyqtSignal(dict)
    pinSessionRequested = pyqtSignal(dict, bool)  # (record, 目标置顶态)
    expansionChanged = pyqtSignal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(2, 0, 2, 0)
        self._layout.setSpacing(0)
        self._layout.addStretch()

        self._headers: Dict[str, _NodeHeader] = {}
        self._rows: Dict[str, _SessionRow] = {}
        self._spans: list[tuple[QSpacerItem, list[TreeNodeSpec]]] = []
        self._spare_rows: list[_SessionRow] = []
        self._syncing_rows = False
        self._row_windows = []
        self._expanded: Dict[str, bool] = {}
        self._compact = False
        self._specs: List[TreeNodeSpec] = []

    # ── 折叠态持久化 ──────────────────────────────────────────────
    def set_expansion_state(self, state: dict):
        if isinstance(state, dict):
            self._expanded = {str(k): bool(v) for k, v in state.items()}

    def expansion_state(self) -> dict:
        return dict(self._expanded)

    def set_compact(self, compact: bool):
        if self._compact == compact:
            return
        self._compact = compact
        for h in self._headers.values():
            h.set_compact(compact)
        for r in self._rows.values():
            r.set_compact(compact)
            # 紧凑态（46px 窄条）放不下会话行
            r.setVisible(not compact)

    # ── 构建 ─────────────────────────────────────────────────────
    def showEvent(self, event):
        super().showEvent(event)
        viewport = self.parentWidget()
        if viewport is not None:
            viewport.installEventFilter(self)
        self._sync_rows()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and obj is self.parentWidget():
            self._sync_rows()
        return False

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.LayoutRequest and self._spans:
            # 外部 Tab 行可独立改变高度，树的总高度可能仍由视口决定。
            self._sync_rows()
        return handled

    def moveEvent(self, event):
        super().moveEvent(event)
        self._sync_rows()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_rows()

    def _sync_rows(self, *, refresh=False):
        """连续历史行用等高占位，屏内与前后各两行复用原会话控件。"""
        if self._syncing_rows or (not refresh and not self._spans and not self._rows):
            return
        self._syncing_rows = True
        try:
            self._layout.activate()
            viewport = self.parentWidget()
            top = -self.y() if viewport is not None else 0
            bottom = top + (viewport.height() if viewport is not None else self.height())
            h = _SESSION_ROW_HEIGHT
            windows = []
            start = 0
            # 布局满足最小高度时等高占位互不重叠。直接查当前视口上方两行所属的段，
            # 每次读取实时几何，外部页签改高无需另维护坐标缓存。布局尚未撑开时沿用全扫。
            indexed = len(self._spans) > 8 and self._layout.geometry().height() >= self._layout.minimumSize().height()
            if indexed:
                pos = bisect_right(self._spans, top - 2 * h, key=lambda span: span[0].geometry().y())
                start = max(0, pos - 1)
            for index in range(start, len(self._spans)):
                spacer, items = self._spans[index]
                rect = spacer.geometry()
                y = rect.y()
                if indexed and y >= bottom + 2 * h:
                    break
                first = max(0, (top - y) // h - 2)
                end = min(len(items), (bottom - y + h - 1) // h + 2)
                if first < end:
                    windows.append((index, rect, first, end))
            if not refresh and windows == self._row_windows:
                return
            self._row_windows = windows
            wanted = {}
            for index, rect, first, end in windows:
                items = self._spans[index][1]
                for i in range(first, end):
                    spec = items[i]
                    wanted[spec.key] = (spec, rect.x(), rect.y() + i * h, rect.width())

            for key in self._rows.keys() - wanted.keys():
                row = self._rows.pop(key)
                row.hide()
                row._hovered = False
                row._record = {}
                self._spare_rows.append(row)

            for key, (spec, x, y, width) in wanted.items():
                row = self._rows.get(key)
                if row is None:
                    if self._spare_rows:
                        row = self._spare_rows.pop()
                    else:
                        row = _SessionRow(self)
                        row.openRequested.connect(self.openSessionRequested)
                        row.pinToggled.connect(self.pinSessionRequested)
                    self._rows[key] = row
                    row.set_compact(False)
                    row.apply_spec(spec)
                elif refresh:
                    row.apply_spec(spec)
                row.setGeometry(x, y, width, h)
                row.setVisible(not self._compact)

            # 折叠后保留一屏供反向展开使用，清空树时一并释放。
            while len(self._spare_rows) > (24 if self._specs else 0):
                self._spare_rows.pop().deleteLater()
        finally:
            self._syncing_rows = False

    def rebuild(self, specs: List[TreeNodeSpec]):
        """按节点描述重建树。

        节点必须按「父在前、子在后且缩进递增」的顺序给出；遇到折叠的父节点，
        其后的所有更深层节点会被整体跳过（懒构建，不创建 widget）。

        ⚠️ 被跳过的 widget（尤其是外部挂进来的已打开对话页）此前已经入过布局，
        takeAt 只是摘掉布局项、不会隐藏它 —— 必须显式 hide，否则会以旧几何
        继续绘制，形成「残影」。
        """
        self._specs = list(specs or [])
        previous = set()
        self._spans.clear()
        while self._layout.count():
            item = self._layout.takeAt(0)
            if item.widget() is not None:
                previous.add(item.widget())
        used_headers: set = set()
        pending = []

        def flush_rows():
            if pending:
                spacer = QSpacerItem(0, len(pending) * _SESSION_ROW_HEIGHT, QSizePolicy.Expanding, QSizePolicy.Fixed)
                self._spans.append((spacer, pending.copy()))
                self._layout.addItem(spacer)
                pending.clear()

        # 当前「进行中的项目」：子行实际进布局时给它打 has_children（引导线开关）
        # 折叠的项目其子行被跳过 → 不打标 → 不画引导线（视觉与真实状态一致）
        active_project: Optional[_NodeHeader] = None
        active_project_indent = -1

        skip_above_indent = None  # 非 None 时：跳过所有缩进 > 该值的节点
        for spec in self._specs:
            if skip_above_indent is not None:
                if spec.indent <= skip_above_indent:
                    skip_above_indent = None
                else:
                    continue

            if spec.kind != KIND_SESSION:
                flush_rows()
            if spec.kind in _HEADER_KINDS:
                header = self._headers.get(spec.key)
                if header is None:
                    header = _NodeHeader(self)
                    header.toggled.connect(self._on_header_toggled)
                    header.newRequested.connect(self.newSessionRequested)
                    self._headers[spec.key] = header
                header.apply_spec(spec)
                header.set_compact(self._compact)
                expanded = self._expanded.get(spec.key, spec.expanded_by_default)
                header.set_expanded(expanded)
                if not expanded:
                    skip_above_indent = spec.indent
                if spec.kind == KIND_PROJECT:
                    header.set_has_children(False)  # 有子行入布局时再置 True
                    active_project = header
                    active_project_indent = spec.indent
                elif active_project is not None and spec.indent <= active_project_indent:
                    active_project = None
                previous.discard(header)
                self._layout.addWidget(header)
                header.setVisible(True)
                used_headers.add(spec.key)
            elif spec.kind == KIND_SESSION:
                if self._compact:
                    continue  # 紧凑态不渲染会话行
                if active_project is not None and spec.indent > active_project_indent:
                    active_project.set_has_children(True)
                pending.append(spec)
            else:
                widget = spec.widget
                if widget is None:
                    continue
                if widget.parent() is not self:
                    widget.setParent(self)
                if active_project is not None and spec.indent > active_project_indent:
                    active_project.set_has_children(True)
                previous.discard(widget)
                self._layout.addWidget(widget)
                widget.setVisible(True)

        # 清理不再使用的缓存 widget
        for key in [k for k in self._headers if k not in used_headers]:
            w = self._headers.pop(key)
            w.hide()
            w.deleteLater()
        flush_rows()
        self._layout.addStretch()
        for widget in previous:
            widget.hide()
        self._sync_rows(refresh=True)

    # ── 交互 ─────────────────────────────────────────────────────
    def _on_header_toggled(self, key: str):
        # ⚠️ 必须按「当前生效状态」取反，不能用 _expanded.get(key, False)：
        # expanded_by_default=True 的节点还没写进 _expanded，取默认 False
        # 再取反会得到 True —— 首次点击展开态节点反而保持展开（点不动）。
        header = self._headers.get(key)
        current = header._expanded if header is not None else self._expanded.get(key, False)
        expanded = not current
        self._expanded[key] = expanded
        header = self._headers.get(key)
        if header is not None:
            header.set_expanded(expanded)
        self.expansionChanged.emit(self.expansion_state())
        self.rebuild(self._specs)

    # ── 外部 widget 管理 ─────────────────────────────────────────
    def detach_widget(self, widget):
        """把外部 widget 从树布局中脱绑（不销毁，所有权仍归调用方）"""
        if widget is None:
            return
        self._layout.removeWidget(widget)

    # ── 主题 ─────────────────────────────────────────────────────
    def refresh_style(self):
        # ⚠️ 先推进纪元：否则各行的 apply_spec 会以为「内容没变」而跳过重刷，
        # 主题/字体切换后颜色不更新。
        _bump_style_epoch()
        for h in self._headers.values():
            h.refresh_style()
        for r in self._rows.values():
            r.refresh_style()

    def clear(self):
        """清空所有内部缓存（模式切换/重建宿主时调用）"""
        self.rebuild([])
