# -*- coding: utf-8 -*-
"""
TabPanel — Tab 管理器左侧面板

每个 Tab 项显示：Agent 图标 + 会话标题 + 关闭按钮。
支持拖拽排序、右键菜单、滚轮滚动。
"""

import hashlib
import math as _math
import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache, partial

# ── 模块级缓存：避免 paintEvent 中反复解析 rgba 字符串 ──
from typing import Any, Dict, List, Optional

from loguru import logger
from PyQt5.QtCore import QElapsedTimer, QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal, QVariantAnimation
from PyQt5.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap, QPen
from PyQt5.QtGui import (
    QColor as _QColor,
)
from PyQt5.QtGui import (
    QPen as _QPen,
)
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from ..sidebar_entries import (
    BUILTIN_ENTRY_CUSTOM_PLUGINS as _BUILTIN_ENTRY_CUSTOM_PLUGINS,
    collect_sidebar_entries as _collect_sidebar_entries,
    get_pinned_plugins as _get_pinned,
    set_plugin_pinned as _set_plugin_pinned,
    sort_plugin_entries as _sort_plugin_entries,
)
from ..utils.app_icon import AppIcon as FIF
from ..qt.controls import TransparentToolButton
from ..qt.config import isDarkTheme

from ..dependencies import base_state
from ..utils.color_parse import parse_color as _parse_color_shared
from ..dependencies import base_settings
from ..utils.design_tokens import (
    Animations,
    BorderRadius,
    Colors,
    font_size_css,
    get_icon_button_style,
    get_popup_menu_style,
    get_sidebar_badge_style,
    get_unified_scrollbar_style,
    make_scroll_content_opaque,
    scale_font_size,
    scale_icon_size,
    set_style_sheet_if_changed,
    qcolor_from_token,
)
from ..utils.motion import retarget
from ..utils.scroll_tuning import install_fast_wheel
from ..utils.appearance import get_font_family_css, get_icon, get_unified_font
from .cards.settings.personal_account_row import PersonalAccountRow
from .elided_label import _ElidedLabel
from .file_drop import FILE_DRAG_EVENTS, handle_file_drag
from .grid_menu import GridEntry, GridMenu
from .rounded_menu import ActionMenu
from .simple_hover_tooltip import install_hover_tooltip
from .workspace_tree import (
    _SCROLLBAR_RESERVE,
    KIND_PROJECT,
    KIND_SESSION,
    KIND_WIDGET,
    TreeNodeSpec,
    WorkspaceTree,
    draw_tree_guide,
    tree_content_left,
)


def _stable_text_hue(text: str) -> int:
    """文本 → 稳定色相（0-359）：md5 替代内置 hash（进程级随机化致重启变色）"""
    return int(hashlib.md5(text.encode("utf-8")).hexdigest(), 16) % 360


_IS_MAC = sys.platform == "darwin"


# hsl 串（角色胶囊色 ``hsl(204, 65%, 50%)``）：QSS 认，QColor(str) 不认，
# 统一解析已收敛到 plugins.qt_frontend.utils.color_parse.parse_color（语义并集，含 hsl 分支）。
def _parse_rgba(rgba_str: str) -> _QColor:
    """将 'rgba(r,g,b,a)' / 'hsl(h, s%, l%)' / '#rgb' 字符串解析为 QColor

    ⚠️ hsl 必须显式换算：``QColor("hsl(...)").isValid()`` 恒 False，直接交给
    QColor 会退成黑色；QSS 能解析 hsl 而 QPainter 不能，这是两套解析器。
    之前缺这条分支，折叠态团队角色块全部退成灰色兜底（128,128,128）。
    """
    return _parse_color_shared(rgba_str, fallback="#808080")


# 主题前景色同时用于页签和侧栏行的低透明度底色。
_ROW_TINT = _parse_rgba(Colors.TEXT_PRIMARY)
# 选中态统一用主题 accent：行底淡色 + 左侧 2px 指示条。
_ACCENT_TINT = _parse_rgba(Colors.TEXT_ACCENT)


def _tint_pixmap(pm: QPixmap, color) -> QPixmap:
    """把图标像素整体染成 color（保留 alpha）；用于「新建对话」强调图标。"""
    from PyQt5.QtGui import QImage

    img = pm.toImage().convertToFormat(QImage.Format_ARGB32)
    painter = QPainter(img)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.fillRect(img.rect(), QColor(color))
    painter.end()
    out = QPixmap.fromImage(img)
    out.setDevicePixelRatio(pm.devicePixelRatio())
    return out

# ── 对话页面板显示模式 ──
PANEL_MODE_LIST = "list"  # 列表模式（默认）：已打开对话页 + 团队框平铺
PANEL_MODE_TREE = "tree"  # 工作区树模式（v2 扁平）：项目 → 会话

# 树模式节点 indent（像素）：项目头 0 / 已打开 Tab 节点 14 / 会话行 42
# v2 去掉了工作树中间层：项目直挂会话，内容起点由各行 margins 承担
# （TabItem/set_tree_row 与 _SessionRow 各摆各的），indent 只供树折叠跳过
# 逻辑判层（同层 ≤ 折叠点、更深层 > 折叠点），不驱动缩进视觉。
_TREE_INDENT_PROJECT = 0
_TREE_INDENT_TAB = 14
_TREE_INDENT_SESSION = 42
# 单个项目下最多渲染的非置顶历史会话条数（侧栏窄，防止一次性构建上百行；置顶不受限）
_TREE_MAX_SESSIONS = 50

_EXPANDED_LEFT = 6
_EXPANDED_RIGHT = 8


def _project_icon_data(name: str) -> tuple:
    """项目头像跟随深浅主题切换，历史项目名只做有限缓存。"""
    try:
        from ..utils.theme_manager import theme_manager

        light = bool(theme_manager.is_light_theme())
    except Exception:
        light = False
    try:
        return _cached_project_icon(name, light)
    except Exception:
        return "?", "rgba(128,128,128,255)"


@lru_cache(maxsize=1024)
def _cached_project_icon(name: str, _light: bool) -> tuple:
    from ..dependencies import project_meta

    return project_meta.extract_project_initials(name), project_meta.get_project_color(name, alpha=255)


def _invalidate_cached_colors():
    """主题变更后重新解析缓存颜色，确保 paintEvent 使用最新色值

    含项目头像缓存：其颜色现为主题感知，切主题必须整体作废重算。
    """
    global _ROW_TINT, _ACCENT_TINT
    _ROW_TINT = _parse_rgba(Colors.TEXT_PRIMARY)
    _ACCENT_TINT = _parse_rgba(Colors.TEXT_ACCENT)
    _cached_project_icon.cache_clear()
    try:
        from ..dependencies import project_meta

        project_meta.invalidate_color_cache()
    except Exception:
        pass


# 团队 leader 角色名：团队框内默认置顶
_LEADER_AGENT = "leader"


@dataclass(slots=True, eq=False)
class _TabState:
    """团队成员和 Web 侧栏的活动会话状态，无需创建隐藏的 Qt 行。"""

    _title: str
    _project_initials: str = ""
    _project_color: str = ""
    _project_text_color: str = ""
    _custom_icon: QIcon | QPixmap | None = None
    _streaming: bool = False
    _stream_error: bool = False
    _question: bool = False
    _unread: bool = False
    _team_mode: bool = True
    _compact: bool = False
    _tree_row: bool = False
    _capsule_color: str = ""
    _member_time_text: str = ""
    _role_text: str = ""
    _unified_title: str = ""
    _sub_text: str = ""
    _sub_time: str = ""
    _pinned: bool = False
    _selected: bool = False

    @classmethod
    def from_item(cls, item: "TabItem") -> "_TabState":
        return cls(
            _title=item._title,
            _project_initials=item._project_initials,
            _project_color=item._project_color,
            _project_text_color=item._project_text_color,
            _custom_icon=item._custom_icon,
            _streaming=item._streaming,
            _stream_error=item._stream_error,
            _question=item._question,
            _unread=item._unread,
            _team_mode=item._team_mode,
            _compact=item._compact,
            _tree_row=item._tree_row,
            _capsule_color=item._capsule_color,
            _member_time_text=item._member_time_text,
            _role_text=item._role_text,
            _unified_title=item._unified_title,
            _sub_text=item._sub_text,
            _sub_time=item._sub_time_text,
            _pinned=item._pinned,
            _selected=item._selected,
        )

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)

    def set_tree_row(self, on: bool) -> None:
        self._tree_row = bool(on)

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)

    def set_title(self, title: str) -> None:
        self._title = str(title or "")

    def set_project(self, initials: str, color_rgba: str, text_color: str = "") -> None:
        self._project_initials = initials
        self._project_color = color_rgba
        self._project_text_color = text_color

    def set_team_mode(self, team_mode: bool) -> None:
        self._team_mode = bool(team_mode)

    def set_capsule(self, text: str, color: str = "") -> None:
        self._role_text = str(text or "")
        self._capsule_color = color or (
            f"hsl({_stable_text_hue(self._role_text)}, 65%, 50%)" if self._role_text else ""
        )

    def clear_capsule(self) -> None:
        self._role_text = ""
        self._capsule_color = ""

    def set_unified_title(self, title: str) -> None:
        self._unified_title = str(title or "").strip()

    def set_member_time(self, text: str) -> None:
        self._member_time_text = str(text or "")

    def set_tree_subtitle(self, text: str, time_text: str = "") -> None:
        self._sub_text = str(text or "")
        self._sub_time = str(time_text or "")

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = bool(pinned)

    def set_streaming(self, streaming: bool, error: bool = False) -> None:
        self._streaming = bool(streaming)
        self._stream_error = bool(error)

    def set_question(self, question: bool) -> None:
        self._question = bool(question)

    def set_unread(self, unread: bool) -> None:
        self._unread = bool(unread)

# 错误态红条颜色
_CACHED_ERROR_RED = _QColor(220, 50, 50)

# 流式环基色（深色主题直接用，浅色主题 darker 一档）。青蓝与绿/蓝/橙/紫等常见
# 项目色都能拉开色系，保证 3px 环压在方块外侧仍然清晰。
_STREAM_RING_COLOR = "#3DDCFF"

# 未读环色（后台流式结束滞留的会话）：亮蓝整环慢闪，与青蓝旋转流式 / 橙黄待答 /
# 红色报错区分；切到该会话（已读）即消失。
_UNREAD_RING_COLOR = "#3B82F6"

# 亮块角速度调制幅度（度）：叠加在匀速相位上形成「快—慢—快」节奏。
# 26° 时快慢比约 1.6:1，肉感明显但不顿挫。
_RING_RHYTHM_DEG = 26.0


def _ring_head_angle(phase: float) -> float:
    """亮块所在角度（度）：匀速相位 + sin 调制

    纯函数（不碰 UI），便于单测锁定节奏形态；paintEvent 与动画帧共用同一公式。
    用 sin(2·phase)：一圈内两次加速/减速，比单次调制更有呼吸感。
    """
    return phase + _RING_RHYTHM_DEG * _math.sin(_math.radians(phase) * 2.0)


def _stream_ring_hue(phase: float) -> float:
    """亮头色相（度）：随**位置**绕环一周走完整光谱

    锚定在位置而非时间：亮块转到哪，那里就是那一种颜色，一圈 360° 走完彩虹。
    这样旋转时彩虹跟着走（用户要的「旋转保留彩虹」），但同一个位置的颜色恒定，
    不会像随时间变色那样闪烁。取互补起步（青 185°）与方块常见的绿/蓝/橙/紫都拉开。
    """
    return (185.0 + phase) % 360.0


@lru_cache(maxsize=128)
def _ring_solid_pen(rgb: int, alpha: int) -> QPen:
    """状态环整环 pen 缓存（streaming 慢底 / question / error 三处共用）。"""
    c = _QColor(rgb)
    c.setAlpha(alpha)
    pen = _QPen(c)
    pen.setWidth(3)
    pen.setJoinStyle(Qt.RoundJoin)
    return pen


@lru_cache(maxsize=512)
def _ring_segment_pen(hue_deg: int, alpha: int, width: int, cap_style: int, dark: bool) -> QPen:
    """状态环拖尾分段的 QPen 缓存（消除逐帧 20 次 QPen/QColor 构造）。

    streaming 状态环以 15fps 逐帧重绘，每帧原本 new 20 个 QPen + 20 个 QColor。
    分段颜色只取决于「整数色相 + alpha + 线宽 + 端点样式 + 明暗档」，全部离散，
    故按这些维度缓存。hue_deg 由调用方量化到整数度（360 档封顶），配合
    maxsize=512 保证缓存有界，不会随连续相位无限增长。
    """
    light = 0.80 if dark else 0.55
    if 45.0 <= hue_deg <= 190.0:
        light -= 0.14 if dark else 0.08
    c = _QColor.fromHslF((hue_deg % 360) / 360.0, 0.92, light)
    c.setAlpha(alpha)
    pen = _QPen(c)
    pen.setWidth(width)
    pen.setCapStyle(cap_style)
    return pen


def _status_ring_color(state: str, phase: float) -> QColor:
    """按状态取环色：streaming 恒主题青蓝 / question 橙黄慢闪 / error 红色快闪 / unread 蓝色慢闪

    色相全程不循环：色相轮转只在「颜色本身是信息」时才有意义，而这里颜色
    只表示「正在运行」，变色反而让多 tab 并发时各自乱变、认不出是同一状态。
    流式的运动信息交给亮块旋转（见 _paint_status_ring_on）。

    环色与色块主色必须**不同色系**：色块就是项目色/角色色，同色系细线会被吃掉
    （实测绿方块配绿环完全看不出环）。青蓝与绿/蓝/橙/紫都能拉开。

    error / question 的 alpha 随相位闪烁（0.5+0.5·sin 归一化映射 40~255）：
    暗相位接近熄灭、亮相位全亮。呼吸式小幅摆动不够——icon 与环同色系时
    常亮/轻呼吸都会被吃掉，只有明暗突变仍可辨认。相位冻结在 0（减少动态
    效果）时落在中点亮度，静态可见不闪。
    """
    if state == "error":
        c = _QColor(_CACHED_ERROR_RED)
    elif state == "question":
        c = _QColor(245, 158, 11)
    elif state == "unread":
        c = _QColor(_UNREAD_RING_COLOR)
    else:
        dark = isDarkTheme()
        c = _QColor(_STREAM_RING_COLOR)
        if not dark:
            # 浅色主题压暗：亮青在 #fafafc 侧栏底与浅蓝选中底上会淡到看不见
            c = c.darker(180)
        return c
    t = 0.5 + 0.5 * _math.sin(_math.radians(phase))
    c.setAlpha(int(40 + t * 215))
    return c


@lru_cache(maxsize=32)
def _status_ring_points(x: float, y: float, width: float, height: float, radius: float):
    """缓存固定环形的等弧长点列；相位和主题不影响几何。调用方只读点列。"""
    path = QPainterPath()
    path.addRoundedRect(QRectF(x, y, width, height), radius, radius)
    total_len = path.length()
    return tuple(path.pointAtPercent(path.percentAtLength(total_len * i / 240)) for i in range(240))


def _paint_status_ring_on(painter, rect, state: str, phase: float, radius: float = 5.0, *, dark=None) -> None:
    """状态环绘制原语：icon 方块（_TabProjectIcon）与团队角色胶囊（TabItem 行层）共用

    3px 圆角方环，与被环统的色块同心并留 1px 空隙。线宽 3px：2px 在 26px 外框上
    太细，扫视几乎读不到（实测）。

    三态靠**运动形态与配色**区分，色相全程不变：
    - streaming：一个亮块沿环旋转（锥形渐变亮头 + 拖尾），角速度按 sin 调制
      形成「快—慢—快」节奏。亮块恒为主题青蓝，与任意项目色拉开系；多 tab
      并发时不会各自乱变色相。
    - question：橙黄整环慢闪（3s 一周期）+ 环径 ±0.5px 呼吸：单靠 alpha 在
      浅色主题上对比度变化不明显，环径同相位叠加
    - error：红整环快闪（1.5s 一周期，暗相位接近熄灭）。icon 与环同色系时
      常亮会被吃掉，明暗突变仍可辨认（原常亮方案已废，2026-10-27）
    - unread：亮蓝整环慢闪（3s 一周期，与 question 同相位）：后台流式结束
      滞留的未读行，切到该会话即消失

    ⚠️ 不用主色派生环色：色块就是项目/角色色，同色系细线会被吃掉。
    ⚠️ 不用 dash 缺口模拟旋转：26px 尺度上静止的缺口读成「断线边框」。
    """
    if not state:
        return
    painter.setBrush(Qt.NoBrush)

    inset = 1.5
    if state == "question":
        # 环径 ±0.5px 呼吸：单靠 alpha 在浅色主题上对比度变化不明显
        inset = 1.5 + _math.sin(_math.radians(phase)) * 0.5
    ring = QRectF(rect).adjusted(inset, inset, -inset, -inset)

    if state == "streaming":
        # 慢底：整环极淡同色，避免亮块转到背面时环「消失」
        dark = isDarkTheme() if dark is None else dark
        base_alpha = 56 if dark else 46
        painter.setPen(_ring_solid_pen(_QColor(_STREAM_RING_COLOR).rgb(), base_alpha))
        painter.drawRoundedRect(ring, radius, radius)

        # 亮块 = 沿路径的拖尾。不用 QConicalGradient：26px 圆角路径上 Qt 会把
        # 锥形渐变量化成肉眼可见的分段色块，实测像贴了几块补丁。也不用
        # drawArc：那是外接椭圆，与圆角方环形状不符。
        # 做法：把路径按百分比离散成点列，沿点列取段绘制，每段独立 alpha。
        # 按弧长均匀取点，固定几何复用缓存，避免每帧重复计算贝塞尔弧长。
        samples = 240
        pts = _status_ring_points(ring.x(), ring.y(), ring.width(), ring.height(), radius)
        # 角度 = 匀速相位 + sin 调制 → 视觉上快慢交替（一圈约 1.8s）
        head_deg = _ring_head_angle(phase)
        head_idx = int(round(((head_deg % 360.0) / 360.0) * samples)) % samples
        seg_total = 20
        tail_samples = int(samples * 0.62 / seg_total)
        # 彩虹沿**拖尾位置**铺开（色相随 k 递增），不随相位变化：旋转时整条
        # 彩虹跟着走，颜色本身不闪。色相跨度 150° 覆盖青→蓝→紫→粉，相邻段
        # 差约 8°，在 3px 线上平滑过渡不成色带。
        hue0 = _stream_ring_hue(phase)
        for k in range(seg_total):
            fade = 1.0 - k / seg_total
            hue = (hue0 + k * 7.5) % 360.0
            # 色相量化到整数度：连续浮点会让缓存键随相位无限增长；1° 步进
            # 在 3px 线上肉眼不可辨，但把键空间压到 360 档。
            seg_pen = _ring_segment_pen(
                int(hue), int(255 * fade**1.2), 3,
                Qt.RoundCap if k == 0 else Qt.FlatCap, dark,
            )
            painter.setPen(seg_pen)
            poly = [pts[(head_idx - k * tail_samples - m) % samples] for m in range(tail_samples + 1)]
            painter.drawPolyline(*poly)
        return

    ring_color = _status_ring_color(state, phase)
    painter.setPen(_ring_solid_pen(ring_color.rgb(), ring_color.alpha()))
    painter.drawRoundedRect(ring, radius, radius)


@lru_cache(maxsize=8)
def _streaming_frame(width: int, height: int, dpr: float, phase: float, dark: bool) -> QPixmap:
    """相同缩放和明暗主题下，同一拍的流式环只画一次。头像与文字仍逐行绘制。"""
    frame = QPixmap(_math.ceil(width * dpr), _math.ceil(height * dpr))
    frame.setDevicePixelRatio(dpr)
    frame.fill(Qt.GlobalColor.transparent)
    painter = QPainter(frame)
    painter.setRenderHint(QPainter.Antialiasing)
    _paint_status_ring_on(painter, QRect(0, 0, width, height), "streaming", phase, dark=dark)
    painter.end()
    return frame


# ── 绘制原语（模块级）──────────────────────────────────────────────
class _TabProjectIcon(QWidget):
    """标签页项目图标 — 与 _SquareAvatar（square_avatar.py）一致的 DPI 感知方案

    直接 paintEvent 绘制纯色圆角矩形 + 白色缩写字母，
    Qt 自动处理 devicePixelRatio，无需中间 QPixmap / 手动 round(ceil) 物理像素。
    """

    def __init__(self, parent=None, size: int = 20, *, animated_icons=None):
        super().__init__(parent)
        self._animated_icons = animated_icons
        self._size = size
        self._initials = ""
        self._color = QColor(128, 128, 128)
        self._text_color = QColor("#ffffff")
        self._fallback_pixmap: QIcon | QPixmap | None = None
        # 状态环（折叠窄条项目/团队方块用）："" 无环 / streaming / question / error
        self._ring_state = ""
        self._ring_phase = 0.0
        self.compact_activity = False
        # 方块内缩量：紧凑态 3px（给外侧 2px 环 + 1px 间隙让位），展开态 0
        self._block_inset = 0
        self.setFixedSize(size, size)

    def set_block_inset(self, inset: int) -> None:
        """设置方块内缩量（紧凑态 3px：给外侧 2px 环 + 1px 间隙让位）

        ⚠️ 内缩改的是**方块**而非容器：容器在紧凑态放大到 26px，方块恒 20px，
        因此状态来去时方块几何与缩写字号完全不变（零跳变），也不会像
        「有态内缩 / 无态恢复」那样每次切换抖 6px。
        """
        inset = max(0, int(inset))
        if self._block_inset == inset:
            return
        self._block_inset = inset
        self.update()

    def set_status_ring(self, state: str, phase: float = 0.0) -> None:
        """设置/清除方块外侧状态环（折叠窄条 20px 方块无法用整行流光表达运行态）

        state："" 清除 / streaming / question / error / unread。相位驱动流式弧旋转与
        待答呼吸/闪烁，由 TabPanel 的动画定时器逐帧推进。
        """
        state = state if state in ("streaming", "question", "error", "unread") else ""
        if self._ring_state == state and abs(self._ring_phase - phase) < 1e-6:
            return
        if self._animated_icons is not None and state != self._ring_state:
            if state:
                self._animated_icons.add(self)
            else:
                self._animated_icons.discard(self)
        self._ring_state = state
        self._ring_phase = phase
        self.update()

    def _ring_color(self) -> QColor:
        """按状态取环色（实现见模块级 _status_ring_color）"""
        return _status_ring_color(self._ring_state, self._ring_phase)

    def set_project(self, initials: str, color_rgba: str, text_color: str = ""):
        """设置项目头像：缩写 + 颜色（rgba 字符串如 'rgba(33,139,255,255)'）

        text_color 非空时直接用作缩写字色（语义常量色如临时会话隐身紫，
        字色随色定义处声明），空则恒白：两种主题的项目色都被 get_project_color
        压进白字可读带（浅档白字≥5.1 / 深档白字≥3.5）。
        """
        self._initials = initials if initials else "?"
        self._color = self._parse_rgba(color_rgba)
        self._text_color = QColor(text_color) if text_color else QColor("#ffffff")
        self._fallback_pixmap = None  # 清除 pixmap fallback
        self.update()

    def set_fallback_pixmap(self, pixmap):
        """设置通用 pixmap 兜底（非项目头像时使用）"""
        self._fallback_pixmap = pixmap
        self._initials = ""  # 清除 project 模式
        self.update()

    @staticmethod
    def _parse_rgba(rgba_str: str) -> QColor:
        """解析 'rgba(r,g,b,a)' / 'hsl(h, s%, l%)' / '#hex' 为 QColor

        ⚠️ 复用模块级 _parse_rgba：它包含 hsl 分支。此前这里只认 rgba()/#，
        角色胶囊色是 ``hsl(204, 65%, 50%)`` 形式，全部退成灰色兜底
        （折叠态团队方块一律灰 = 无法分辨成员的直接原因）。
        """
        if isinstance(rgba_str, str) and rgba_str.startswith("#"):
            return QColor(rgba_str)
        return _parse_rgba(rgba_str)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        rect = self.rect()

        # ── 项目头像模式：直接画圆角矩形 + 自适应字色 ──
        if self._initials:
            inset = self._block_inset
            block = rect.adjusted(inset, inset, -inset, -inset) if inset else rect
            radius = min(7, block.height() // 3)
            painter.setPen(Qt.NoPen)
            painter.setBrush(self._color)
            painter.drawRoundedRect(block, radius, radius)

            painter.setPen(self._text_color)
            font = get_unified_font()
            font.setPixelSize(scale_font_size(block.height() * 14 // 24))
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(block, Qt.AlignCenter, self._initials)
            self._paint_status_ring(painter, rect)
            return

        # 自定义图标与文字头像共享内缩和状态环。源矩形是物理像素，不能再除一次 DPR。
        pix = self._fallback_pixmap
        if pix is not None:
            inset = self._block_inset
            block = rect.adjusted(inset, inset, -inset, -inset)
            if isinstance(pix, QIcon):
                pix.paint(painter, block)
            elif not pix.isNull():
                painter.setRenderHint(QPainter.SmoothPixmapTransform)
                bounds = QRect(QPoint(), pix.size().scaled(block.size(), Qt.AspectRatioMode.KeepAspectRatio))
                bounds.moveCenter(block.center())
                painter.drawPixmap(bounds, pix, pix.rect())
            self._paint_status_ring(painter, rect)

    def _paint_status_ring(self, painter, rect) -> None:
        """方块外侧状态环（折叠/展开同一套），绘制原语见模块级 _paint_status_ring_on"""
        if not self._ring_state:
            return
        if self._ring_state == "streaming" and self.compact_activity:
            # 窄栏已有状态字，单色细弧表示仍在运行，避免与相邻项目色竞争。
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(qcolor_from_token(Colors.TEXT_ACCENT), 1.8, Qt.SolidLine, Qt.RoundCap))
            points = _status_ring_points(1.0, 1.0, rect.width() - 2, rect.height() - 2, 6.0)
            start = int(self._ring_phase * len(points) / 360) % len(points)
            end = start + len(points) // 3
            painter.drawPolyline(*(points[start:end] + points[:max(0, end - len(points))]))
            return
        if self._ring_state == "streaming":
            dpr = painter.device().devicePixelRatioF()
            frame = _streaming_frame(rect.width(), rect.height(), dpr, self._ring_phase, isDarkTheme())
            painter.drawPixmap(rect.topLeft(), frame)
        else:
            _paint_status_ring_on(painter, rect, self._ring_state, self._ring_phase, radius=5)


class _SidebarRow(QFrame):
    """插件、新建对话与会话行复用同一套圆角与悬停过渡。"""

    clicked = pyqtSignal()

    _HOVER_ALPHA = 0.06
    _SELECTED_ALPHA = 0.12

    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected = False
        self._hovered = False
        self._tint_alpha = 0.0
        self._tint_anim = None
        self._keyboard_focus = False
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def keyPressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        key = event.key()
        if event.modifiers() == Qt.KeyboardModifier.NoModifier:
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                event.accept()
                if not event.isAutoRepeat():
                    self.clicked.emit()
                return
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End) and self._focus_list_row(key):
                event.accept()
                return
        super().keyPressEvent(event)

    def _focus_list_row(self, key):
        # 按布局中的顺序走，团队只有一个入口。移动焦点时不切换会话、不加载历史。
        host = self.parentWidget()
        layout = host.layout() if host is not None else None
        if not isinstance(layout, QVBoxLayout):
            return False
        index = layout.indexOf(self)
        if index < 0:
            return False
        step = 1 if key in (Qt.Key.Key_Down, Qt.Key.Key_Home) else -1
        if key == Qt.Key.Key_Home:
            index = -1
        elif key == Qt.Key.Key_End:
            index = layout.count()
        for i in range(index + step, layout.count() if step > 0 else -1, step):
            item = layout.itemAt(i)
            row = item.widget() if item is not None else None
            if isinstance(row, _SidebarRow) and row.isVisible() and row.isEnabled():
                row.setFocus(Qt.FocusReason.TabFocusReason if step > 0 else Qt.FocusReason.BacktabFocusReason)
                return True
        return False

    def focusInEvent(self, a0):
        event = a0
        super().focusInEvent(event)
        if event is not None and event.reason() in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        ):
            self._keyboard_focus = True
            # 方向键以编程方式移动焦点，Qt 不一定跟随滚动。整行及焦点描边都应进入视口。
            parent = self.parentWidget()
            while parent is not None:
                if isinstance(parent, QScrollArea):
                    parent.ensureWidgetVisible(self, 0, 4)
                    break
                parent = parent.parentWidget()
            self._refresh_tint()
            self.update()

    def focusOutEvent(self, a0):
        super().focusOutEvent(a0)
        if self._keyboard_focus:
            self._keyboard_focus = False
            self._refresh_tint()
            self.update()

    def _set_tint_alpha(self, alpha):
        if self._tint_alpha != alpha:
            self._tint_alpha = alpha
            self.update()

    def _refresh_tint(self, *, animate: bool = True):
        highlighted = self._hovered or self._keyboard_focus
        target = self._SELECTED_ALPHA if self._selected else self._HOVER_ALPHA if highlighted else 0.0
        if not animate or not self.isVisible() or not Animations.motion_enabled():
            if self._tint_anim is not None:
                self._tint_anim.stop()
            self._set_tint_alpha(target)
            return
        if self._tint_anim is not None and self._tint_anim.state() == QVariantAnimation.Running:
            if self._tint_anim.endValue() == target:
                return
        elif self._tint_alpha == target:
            return
        if self._tint_anim is None:
            self._tint_anim = QVariantAnimation(self)
            self._tint_anim.valueChanged.connect(self._set_tint_alpha)
        # 快速扫过多行时，未亮满的行按剩余色差回落，避免一串旧行同时拖尾。
        distance = min(1.0, abs(target - self._tint_alpha) / self._HOVER_ALPHA)
        duration = round(Animations.HOVER_MS * max(1 / 3, distance))
        if not retarget(
            self._tint_anim, self._tint_alpha, target, duration=duration,
            epsilon=0.002, curve=Animations.EASE_HOVER,
        ):
            self._set_tint_alpha(target)

    def hideEvent(self, event):
        if self._tint_anim is not None:
            self._tint_anim.stop()
        self._hovered = False
        self._keyboard_focus = False
        self._tint_alpha = self._SELECTED_ALPHA if self._selected else 0.0
        super().hideEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self._refresh_tint()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._refresh_tint()
        super().leaveEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._tint_alpha <= 0 and not self._keyboard_focus:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self._keyboard_focus:
            painter.setPen(QPen(qcolor_from_token(Colors.INPUT_FOCUS_BORDER), 1))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 8, 8)
        painter.setPen(Qt.NoPen)
        # 0..6% 是中性悬停，6..12% 平滑过渡到主题色。标记和底色共用一条曲线。
        progress = (self._tint_alpha - self._HOVER_ALPHA) / (self._SELECTED_ALPHA - self._HOVER_ALPHA)
        progress = max(0.0, min(1.0, progress))
        tint = QColor.fromRgbF(
            *[a + (b - a) * progress for a, b in zip(_ROW_TINT.getRgbF()[:3], _ACCENT_TINT.getRgbF()[:3])],
            self._tint_alpha,
        )
        painter.setBrush(tint)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        if progress:
            bar = QColor(_ACCENT_TINT)
            bar.setAlphaF(progress)
            painter.setBrush(bar)
            height = 6 + 10 * progress
            painter.drawRoundedRect(QRectF(2.0, (self.height() - height) / 2.0, 2.0, height), 1.0, 1.0)
        painter.end()


class _InsetHLine(QWidget):
    """左右内缩的 1px 分隔线（随主题取 DIVIDER_COLOR）；paintEvent 实时读 token。"""

    def __init__(self, parent=None, top: int = 0, bottom: int = 0, inset: int = 14):
        super().__init__(parent)
        self._top = int(top)
        self._bottom = int(bottom)
        self._inset = int(inset)
        self.setFixedHeight(1 + self._top + self._bottom)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event):
        painter = QPainter(self)
        c = _parse_rgba(Colors.DIVIDER_COLOR)
        w = max(0, self.width() - self._inset * 2)
        painter.fillRect(QRect(self._inset, self._top, w, 1), c)
        painter.end()

class _PluginGridMenu(GridMenu):
    """自定义插件弹窗：网格（图标 + 名称）+ 顶部「创建自己的插件」。

    列数按条目数收敛（2~3 列），每格 104×76；弹窗左缘对齐窗口左缘、从
    触发按钮下缘向下展开——弹窗与按钮同一条竖轴，点完按钮鼠标只往下移。
    列数上限压到 3 而不再铺 4 列：网格越宽，最右条目离触发按钮越远，
    点完「插件扩展」还要横向追着鼠标跑（用户反馈）。宁可往下多排一行。
    条目多到网格高度超过屏幕可用高度 60% 时，网格区限高 + 滚轮滚动，
    「创建自己的插件」固定在顶部不随滚动移出。
    """

    CELL_W = 104
    CELL_H = 76
    PAD = 10
    GAP = 6
    MAX_COLS = 3
    MAX_HEIGHT_RATIO = 0.6
    MAX_HEIGHT_PX = 640
    # 网格以外的固定占高（上下内边距 + 顶部创建按钮），外部限高时要从总高里扣掉
    CHROME_H = 52

    def __init__(self, anchor, items, on_pick, on_create, on_context=None, max_height=None, on_drag=None):
        super().__init__(anchor)
        self._on_pick = on_pick
        self._on_create = on_create
        self._on_drag = on_drag
        if on_drag is not None:
            from .cards.card_dock_handle import PluginEntryHold

            self._entry_hold = PluginEntryHold(self)
            self.aboutToHide.connect(self._entry_hold.cancel)
        self._on_context = on_context  # 网格条目右键菜单动作回调（payload, (动作, 参数)）
        # 先让 QMenu 接管空面板，避免 QWidgetAction 改父级时整组按钮重复应用样式。
        panel = QWidget()
        action = QWidgetAction(self)
        action.setDefaultWidget(panel)
        self.addAction(action)
        panel.setObjectName("pluginGridPanel")
        panel.setAttribute(Qt.WA_StyledBackground, True)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(self.PAD, self.PAD, self.PAD, 8)
        outer.setSpacing(0)

        cols = max(2, min(self.MAX_COLS, len(items)))
        screen_h = QApplication.primaryScreen().availableGeometry().height()
        limit = min(int(screen_h * self.MAX_HEIGHT_RATIO), self.MAX_HEIGHT_PX)
        if max_height is not None:
            # max_height 是「整个弹窗允许的最大高度」：扣掉顶部按钮与内边距，
            # 剩下的给网格——窗口矮于屏幕时弹窗不出窗口
            limit = min(limit, int(max_height) - self.CHROME_H)
        entries = [GridEntry(icon, title, payload) for icon, title, payload in items]
        scroll = self._setup_grid(panel, entries, columns=cols, stacked=True, limit=limit)
        overflow = self._size_grid(cols, self.CELL_W)

        create = QPushButton(get_icon("新建"), "创建自己的插件", panel)
        create.setIconSize(QSize(16, 16))
        create.setObjectName("pluginGridCreate")
        # 入口固定在顶部（分隔线在下）：条目多要滚动时依然一眼可见，
        # 不用滚到底部才能新建
        create.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; border-bottom: 1px solid {Colors.DIVIDER_COLOR};"
            f" border-radius: 0px; color: {Colors.TEXT_SECONDARY}; text-align: left; padding-left: 10px;"
            f" {get_font_family_css()} {font_size_css(12)}; }}"
            f"QPushButton:hover {{ background: {Colors.TAB_ACTIVE_BG}; color: {Colors.TEXT_PRIMARY}; }}"
        )
        create.setCursor(Qt.PointingHandCursor)
        create.setMinimumHeight(34)
        create.clicked.connect(self._create)
        outer.addWidget(create)
        outer.addWidget(scroll)

        # 需要滚动时预留滚动条宽度（QSS 6px + 2px 容差），避免固定宽格子被挤压
        scrollbar_w = 8 if overflow else 0
        panel.setFixedWidth(
            cols * self.CELL_W + (cols - 1) * self.GAP + self.PAD * 2 + scrollbar_w
        )
        self.setStyleSheet("QMenu { background: transparent; border: none; padding: 0; }")
        panel.setStyleSheet(
            f"#pluginGridPanel {{ background: {Colors.CARD_BG.format(alpha=255)};"
            f" border: 1px solid {Colors.BORDER}; border-radius: 10px; }}"
        )

    def eventFilter(self, obj, event):
        """拦截网格格子的右键：父级 QMenu 收到右键会关闭整个弹窗"""
        if self._on_drag is not None:
            hold = self._entry_hold
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                pressed = obj.entry

                def start(point):
                    if pressed is not None and obj.entry is pressed and obj.isDown() and self._on_drag(pressed.key, point):
                        obj.setDown(False)
                        self.close()

                hold.press(event.globalPos(), start)
            elif event.type() == QEvent.MouseMove:
                hold.move(event.globalPos())
            elif event.type() in (QEvent.MouseButtonRelease, QEvent.Hide, QEvent.Leave, QEvent.Wheel):
                hold.cancel()
        if event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease) and event.button() == Qt.RightButton:
            if event.type() == QEvent.MouseButtonPress:
                self._context_entry = obj.entry
            else:
                pressed = getattr(self, "_context_entry", None)
                self._context_entry = None
                payload = obj.property("pluginPayload")
                if payload is not None and pressed is obj.entry and obj.visibleRegion().contains(event.pos()):
                    self._show_cell_context(obj, payload, event.pos())
            return True
        return super().eventFilter(obj, event)

    def _pick(self, payload):
        self.close()
        self._on_pick(payload)

    def _show_cell_context(self, cell, payload, pos):
        """网格条目右键菜单：与侧栏插件行同一套项（方位/弹出/固定）"""
        if self._on_context is None:
            return
        kind, key, _title, plugin_name = payload

        def _dispatch(handler):
            # 方位/弹出：菜单 triggered 立即分发；先关弹窗再执行
            self.close()
            self._on_context(payload, handler)

        menu, handlers = _build_plugin_context_menu(self, kind, key, plugin_name, _dispatch)
        action = menu.exec_(cell.mapToGlobal(pos))
        menu.deleteLater()
        handler = handlers.get(action)
        # 固定项未挂 triggered，等菜单关闭后分发（会重建侧栏行）
        if handler is not None and handler[0] == "pin":
            self.close()
            self._on_context(payload, handler)

    def _create(self):
        self.close()
        self._on_create()


_ACTIVITY_LABELS = {"streaming": "生成中", "question": "待回答", "error": "出错", "unread": "未读"}


class TabItem(_SidebarRow):
    """单个 Tab 项的 UI 组件

    树模式（v2）下为两行式：标题 / 预览·时间（与历史会话行同构）；
    列表模式下副行隐藏，仅显示标题（与改动前一致）。
    """

    closeRequested = pyqtSignal()
    pinToggleRequested = pyqtSignal()  # 图钉点击（置顶态由 TabPanel 从数据层读）

    def __init__(
        self, title: str, icon=None, parent=None, panel=None, project_initials: str = "", project_color: str = ""
    ):
        super().__init__(parent)
        self._title = title
        self.setAccessibleName(title)
        self._project_initials = project_initials
        self._project_color = project_color
        self._custom_icon = icon if isinstance(icon, (QIcon, QPixmap)) and not icon.isNull() else None
        self._project_text_color = ""  # 语义常量色的固定字色（空=按亮度自适应）
        self._streaming = False
        self._stream_error = False
        self._question = False  # AI 提问等待用户回答（橙黄脉动）
        self._unread = False  # 后台运行结束后保留到用户切回该会话
        self._team_mode = False  # 团队模式：隐藏项目 icon（项目 icon 移到团队标题处）
        self._compact = False
        self._status_caption = ""
        # 树行化（列表模式复位）：28px / 无图标 / 淡靛蓝选中 / 关闭钮 hover 才显。
        # 单入口 set_tree_row 收敛，由 TabPanel 在树/列表两个重建点调用。
        self._tree_row = False
        self._capsule_color = ""  # 胶囊颜色（无项目数据时兜底首字图标用同色）
        self._member_time_text = ""  # 团队模式成员行右侧「最后活动时间」（替代标题）
        self._role_text = ""  # 团队角色名原文（标签省略后 text() 不回原文，取首字/提示用这个）
        self._sub_text = ""
        self._sub_time_text = ""
        self._unified_title = ""  # 团队统一任务标题（折叠态 tooltip / 成员行标题统一用）
        self._compact_saved = None  # 紧凑态恢复现场（展开时逐控件配对还原）
        self._panel = panel  # TabPanel 引用，用于读取 _anim_phase
        # ── 关闭按钮二次确认（内联确认，参照 worktree_section）──
        self._confirming_close = False  # 关闭确认态（首次点击进入，二次点击真正关闭）
        # 树行化副行（预览 · 时间）与置顶态（由 TabPanel 逐帧同步）
        self._sub_text = ""
        self._pinned = False
        # ── hover 信息卡（专用浮层，替代系统 tooltip）──
        # 懒建：只有真正 hover 过的行才持有顶层窗口；延迟 800ms 让鼠标划过
        # 侧栏时不误弹（400ms 时几乎一停就弹，切行操作被遮挡），同时与标题
        # hover 滚动（350ms 起滚）错开，滚动先播、卡片后到，不抢视觉焦点。
        self._hover_card = None
        # 点击抑制：点击本行后本次悬停不再弹卡（用户已选中该行，卡片属于事后干扰）。
        # 只在「移出整行」或「行被隐藏」时解除，重新进入即恢复纯 hover 行为。
        self._hover_suppressed = False
        # 首次悬停才建表，显示与跨间隙收起互斥。
        self._hover_timer = None
        self._hover_pending = False
        self._setup_ui()
        # 团队模式下标题隐藏、角色名（_capsule_label）接管文本区，两者都要监听
        for _w in (self._icon_widget, self._title_label):
            _w.installEventFilter(self)

    def _setup_ui(self):
        self.setFixedHeight(40)  # 行高分档由 _refresh_row_height 决定（树行 44 / 团队行 32 / 其余 40，均随头像外框下限抬高）
        self.setCursor(Qt.PointingHandCursor)

        # 图标尺寸：跟随系统字体缩放
        self._icon_size = scale_icon_size(20)

        layout = QHBoxLayout(self)
        # 左右 2：选中/hover 块已改为贴 widget 缘（paintEvent），块内 pad = margin 2
        # + 图标环位 3 = 5px（原 margin 8 + 内缩叠加达 9px，用户反馈过大）。
        # 左 4 与系统插件行（uiPluginRow 行内 4）对齐的旧约定由块贴缘方案取代
        row_pad = 2 if _IS_MAC else 4
        layout.setContentsMargins(2, row_pad, 4, row_pad)
        layout.setSpacing(6)

        # 图标 — _TabProjectIcon 直接 QPainter 绘制圆角矩形+文字，与 _SquareAvatar 一致
        self._icon_widget = _TabProjectIcon(
            self, size=self._icon_size, animated_icons=getattr(self._panel, "_animated_icons", None)
        )
        self._icon_widget._uses_hover_card = True
        self._icon_widget.setToolTip(self._title)
        self._apply_project_to_icon()
        layout.addWidget(self._icon_widget)
        # 外框恒留状态环位（折叠/展开都画环），方块尺寸由 block_inset 恒定
        self._apply_compact_icon_box(False)

        # 文本区（两行式主体）：标题 / 副行（树行化时显示预览·时间）
        self._body = QWidget(self)
        self._body.setStyleSheet("background: transparent;")
        body_layout = QVBoxLayout(self._body)
        # 关闭按钮按需创建，首次悬停前先预留同等宽度，避免标题突然改变省略位置。
        body_layout.setContentsMargins(0, 0, self._ACTION_SIZE + layout.spacing(), 0)
        body_layout.setSpacing(2)
        self._body_layout = body_layout

        # 标题：超宽从尾部省略（会话名前段辨识度最高，尾部多是时间/编号等
        # 可丢信息），保证关闭按钮始终可见；悬停时全文横向滚动播放，
        # 不必再靠 tooltip 遮住行内容（全局开关 UI/HoverScrollText 可关）
        self._title_label = _ElidedLabel(self._title, self._body, elide_mode=Qt.ElideRight, hover_scroll=True)
        self._title_label._uses_hover_card = True
        body_layout.addWidget(self._title_label)

        layout.addWidget(self._body, 1)

        self._apply_title_style()

        self._refresh_row_height()

    def __getattr__(self, name):
        # 保留旧的内部控件访问接口，按需创建可选的行控件。
        if name == "_capsule_label":
            self._ensure_capsule_label()
            return object.__getattribute__(self, name)
        if name in ("_sub_row", "_sub_label", "_sub_time"):
            self._ensure_sub_row()
            return object.__getattribute__(self, name)
        if name == "_member_time":
            self._ensure_member_time()
            return object.__getattribute__(self, name)
        if name == "_pin_btn":
            self._ensure_pin_button()
            return object.__getattribute__(self, name)
        if name in ("_close_btn", "_close_btn_orig_ss"):
            self._ensure_close_button()
            return object.__getattribute__(self, name)
        if name == "_close_timer":
            return self._ensure_close_timer()
        raise AttributeError(name)

    def _apply_title_style(self):
        """应用标题样式：使用系统字体 + 缩放字号 + 当前主题色

        注意：单纯用 setStyleSheet 设置 font-family 在某些 Qt 场景下会被父级
        stylesheet 覆盖。这里同时调用 setFont，setFont 优先级最高，确保生效。

        每次主题或字体设置变更后都需调用，确保颜色和字体一致。
        """
        from ..utils.appearance import get_unified_font

        # 树行化后并入 12px 体系（与历史会话行一致）；列表模式保持 13px
        size = 12 if self._tree_row else 13
        # 直接通过 setFont 强制应用字体（避开 stylesheet 继承坑）
        # [PERF] 同字体短路：setFont 即使字体完全不变也会走 fontChange →
        # 布局失效重算；比较值后再设，
        # 与 apply_font_size_to_widget 的短路写法一致。
        _tf = get_unified_font(size)
        _tf.setWeight(QFont.DemiBold if self._selected else QFont.Normal)
        if self._title_label.font() != _tf:
            self._title_label.setFont(_tf)
        # 颜色随主题刷新（字体同一行写也能 setFont，但颜色走 stylesheet 更稳）
        # 同串短路：主题刷新遍历全部标签项时，避免重复 repolish。
        set_style_sheet_if_changed(
            self._title_label,
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; {get_font_family_css()} {font_size_css(size)};"
            f" font-weight: {600 if self._selected else 400};",
        )
        _sf = get_unified_font(10)
        sub_label = self.__dict__.get("_sub_label")
        if sub_label is not None:
            if sub_label.font() != _sf:
                sub_label.setFont(_sf)
            set_style_sheet_if_changed(
                sub_label,
                f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(10)};",
            )
        sub_time = self.__dict__.get("_sub_time")
        if sub_time is not None:
            if sub_time.font() != _sf:
                sub_time.setFont(_sf)
            set_style_sheet_if_changed(
                sub_time,
                f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(10)};",
            )
        member_time = self.__dict__.get("_member_time")
        if member_time is not None:
            if member_time.font() != _sf:
                member_time.setFont(_sf)
            set_style_sheet_if_changed(
                member_time,
                f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(10)};",
            )
        # 团队身份文字（原彩色胶囊改为普通文字：角色名半透明，不抢标题/时间）
        capsule_label = self.__dict__.get("_capsule_label")
        if capsule_label is not None:
            _role_font = get_unified_font(12)
            if capsule_label.font() != _role_font:
                capsule_label.setFont(_role_font)
            set_style_sheet_if_changed(
                capsule_label,
                f"color: {Colors.TEXT_SECONDARY}; background: transparent; "
                f"{get_font_family_css()} {font_size_css(12)};",
            )
        # 行尾文案按当前状态重新上色（主题刷新会抹掉状态色）
        self._sync_member_tail()

    def refresh_style(self):
        """主题 / 字体变更后刷新样式，重新调整图标尺寸与文字字号/颜色"""
        # 重新读取缩放后的图标尺寸
        new_size = scale_icon_size(20)
        if new_size != self._icon_size:
            self._icon_size = new_size
            self._icon_widget.setFixedSize(self._icon_size, self._icon_size)
            self._apply_compact_icon_box(self._compact)
            self._apply_project_to_icon()
        self._refresh_tree_indent()
        self._pin_icon = None
        self._sync_pin()
        self._apply_title_style()
        self._refresh_row_height()
        self._sync_member_tail()
        # 主题或字号变化后，紧凑态也要恢复项目缺失时的占位头像。
        if self._compact:
            self._apply_compact_icon()
        self.update()

    def _ensure_capsule_label(self):
        if self.__dict__.get("_capsule_label") is not None:
            return
        label = _ElidedLabel("", self, elide_mode=Qt.ElideLeft)
        label.setVisible(False)
        label.setFixedHeight(20)
        self._capsule_label = label
        label._uses_hover_card = True
        self.layout().insertWidget(self.layout().indexOf(self._body), label)
        label.installEventFilter(self)
        self._apply_title_style()

    def _ensure_sub_row(self):
        if self.__dict__.get("_sub_row") is not None:
            return
        self._sub_row = QWidget(self._body)
        self._sub_row.setStyleSheet("background: transparent;")
        sub_layout = QHBoxLayout(self._sub_row)
        sub_layout.setContentsMargins(0, 0, 0, 0)
        sub_layout.setSpacing(6)
        self._sub_label = _ElidedLabel(self._sub_text, self._sub_row)
        self._sub_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        sub_layout.addWidget(self._sub_label, 1)
        self._sub_time = QLabel(self._sub_time_text, self._sub_row)
        self._sub_time.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self._sub_time.setStyleSheet("background: transparent;")
        sub_layout.addWidget(self._sub_time, 0)
        self._sub_time.setVisible(bool(self._sub_time_text))
        self._sub_row.setVisible(False)
        self._body_layout.addWidget(self._sub_row)
        self._apply_title_style()

    def _ensure_member_time(self):
        if self.__dict__.get("_member_time") is not None:
            return
        self._member_time = QLabel("", self)
        self._member_time.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self._member_time.setStyleSheet("background: transparent;")
        self._member_time.setVisible(False)
        self.layout().addWidget(self._member_time)
        self._apply_title_style()

    _ACTION_SIZE = 20

    def _sync_action_space(self):
        """行尾按钮显示与隐藏不挪动标题、摘要和时间。折叠及团队成员行不占空位。"""
        reserve = 0
        for key, needed in (("_close_btn", not self._team_mode), ("_pin_btn", self._tree_row)):
            occupied = needed and not self._compact
            button = self.__dict__.get(key)
            if button is None:
                if occupied:
                    reserve += self._ACTION_SIZE + self.layout().spacing()
                continue
            policy = button.sizePolicy()
            if policy.retainSizeWhenHidden() != occupied:
                policy.setRetainSizeWhenHidden(occupied)
                button.setSizePolicy(policy)
        self._body_layout.setContentsMargins(0, 0, reserve, 0)

    def _ensure_pin_button(self):
        if self.__dict__.get("_pin_btn") is not None:
            return
        self._pin_btn = TransparentToolButton(self)
        self._pin_btn.setFixedSize(self._ACTION_SIZE, self._ACTION_SIZE)
        self._pin_btn.setIconSize(QSize(scale_icon_size(14), scale_icon_size(14)))
        self._pin_btn.setCursor(Qt.PointingHandCursor)
        self._pin_btn.setVisible(False)
        self._pin_btn.setAttribute(Qt.WA_NoMousePropagation, True)
        self._pin_btn.clicked.connect(lambda *_a: self.pinToggleRequested.emit())
        close = self.__dict__.get("_close_btn")
        if close is not None:
            self.layout().insertWidget(self.layout().indexOf(close), self._pin_btn)
        else:
            self.layout().addWidget(self._pin_btn)
        self._sync_action_space()

    def _ensure_close_button(self):
        if self.__dict__.get("_close_btn") is not None:
            return
        self._close_btn = TransparentToolButton(self)
        self._close_btn.setIcon(FIF.CLOSE)
        self._close_btn.setAccessibleName("关闭会话")
        self._close_btn.setFixedSize(self._ACTION_SIZE, self._ACTION_SIZE)
        self._close_btn.setVisible(False)
        self._close_btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self._close_btn_orig_ss = self._close_btn.styleSheet()
        self._close_btn.clicked.connect(self._on_close_btn_clicked)
        # 无论先置顶还是先悬停，关闭按钮始终位于最右侧。
        self.layout().addWidget(self._close_btn)
        self._sync_action_space()

    def _ensure_close_timer(self):
        timer = self.__dict__.get("_close_timer")
        if timer is not None:
            return timer
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(3000)
        timer.timeout.connect(self._cancel_close_confirm)
        self._close_timer = timer
        return timer

    def set_selected(self, selected: bool):
        if self._selected == selected:
            return
        self._selected = selected
        # 窄栏的色条是当前会话标记，不能在内容切走后还指向上一行。
        self._refresh_tint(animate=not self._compact)
        self._apply_title_style()

    def set_streaming(self, streaming: bool, error: bool = False):
        self._streaming = streaming
        self._stream_error = error
        self._sync_compact_ring()
        self._sync_icon_tooltip()
        self._sync_member_tail()
        self.update()

    def set_question(self, question: bool):
        """设置"提问等待回答"态：头像橙黄脉动 + 行尾状态字"""
        self._question = question
        self._sync_compact_ring()
        self._sync_icon_tooltip()
        self._sync_member_tail()
        self.update()

    def set_unread(self, unread: bool):
        """标记后台任务未读，窄栏以文字标出。"""
        unread = bool(unread)
        if self._unread == unread:
            return
        self._unread = unread
        self._sync_compact_ring()
        self._sync_icon_tooltip()
        self.update()

    def set_title(self, title: str):
        if self._title == title:
            return
        self._title = title
        self.setAccessibleName(title)
        self._title_label.setText(title)
        if self._compact and not self._project_initials and not self._team_mode:
            self._apply_compact_icon()
        self._sync_icon_tooltip()

    def _sync_icon_tooltip(self) -> None:
        """图标、读屏和已显示的悬停卡跟随同一份活动状态。"""
        state = self._ring_spec()[0]
        self.setAccessibleDescription(_ACTIVITY_LABELS.get(state, ""))
        if self._hover_card is not None and self._hover_card.isVisible():
            self._show_hover_card()
        title = self._unified_title or self._title
        if self._team_mode:
            role = self._role_text.strip()
            if role:
                title = f"{role} · {title}"
        if not self._compact:
            if self._icon_widget.toolTip() != title:
                self._icon_widget.setToolTip(title)
            return
        if self._stream_error:
            state = "上次运行出错"
        elif self._streaming:
            state = "正在生成…"
        elif self._question:
            state = "等待你的回答"
        elif self._unread:
            state = "有新内容未读"
        else:
            state = ""
        self._icon_widget.setToolTip(f"{title}\n{state}" if state else title)

    # ── hover 信息卡（专用浮层，替代系统 tooltip）──────────────

    def eventFilter(self, obj, event):
        """项目 icon / 标题的进入离开 → 启停信息卡（不拦截事件本身）

        标题 label 自带 hover 横向滚动（_ElidedLabel hover_scroll），这里只
        旁听 Enter/Leave，绝不 consume 事件，滚动照常工作。
        """
        if self._compact and obj is self._icon_widget:
            # 紧凑态整行响应悬停，图标与状态文字之间移动不重置计时。
            if event.type() == QEvent.ToolTip:
                return True
            return super().eventFilter(obj, event)
        if (
            obj is self._icon_widget
            or obj is self._title_label
            or obj is self.__dict__.get("_capsule_label")
        ):
            t = event.type()
            if t in (QEvent.Enter, QEvent.HoverEnter):
                self._schedule_hover_card(True)
            elif t in (QEvent.Leave, QEvent.HoverLeave):
                self._schedule_hover_card(False)
            elif t == QEvent.ToolTip:
                return True  # 拦截原生 tooltip：本行改用专用信息卡
        return super().eventFilter(obj, event)

    def _schedule_hover_card(self, show: bool) -> None:
        # 未弹出过信息卡时，快速划过只需取消显示，不必再起收起计时器。
        if self._hover_suppressed or (not show and self._hover_card is None):
            if self._hover_timer is not None:
                self._hover_timer.stop()
            return
        if self._hover_timer is None:
            self._hover_timer = QTimer(self)
            self._hover_timer.setSingleShot(True)
            self._hover_timer.timeout.connect(self._on_hover_timeout)
        self._hover_pending = show
        show_delay = 350 if self._compact else 800
        self._hover_timer.start(show_delay if show else 140)

    def _on_hover_timeout(self):
        if self._hover_pending:
            self._show_hover_card()
        else:
            self._maybe_hide_hover_card()

    def _cursor_over_card(self) -> bool:
        """光标是否落在信息卡上（卡片在侧栏右侧，鼠标可移过去读）"""
        card = self._hover_card
        if card is None:
            return False
        try:
            from PyQt5.QtGui import QCursor

            return card.isVisible() and card.frameGeometry().contains(QCursor.pos())
        except RuntimeError:
            return False

    def _maybe_hide_hover_card(self) -> None:
        """延迟到期：光标已不在行内也不在卡片上才收起"""
        if self._cursor_over_card():
            return
        try:
            from PyQt5.QtGui import QCursor

            if self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                return
        except RuntimeError:
            pass
        self._hide_hover_card()

    def mousePressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.clicked.emit()
        else:
            self._suppress_hover_card()
            event.ignore()

    def _suppress_hover_card(self) -> None:
        """点击本行后抑制信息卡：立即收起已弹出的卡，本次悬停不再弹

        点击即选中该行，右侧卡片此时再出现属于事后干扰；用户要的只是
        「纯 hover 才显示」。解除点在 leaveEvent / hideEvent，重新进入照常弹。
        """
        self._hover_suppressed = True
        if self._hover_timer is not None:
            self._hover_timer.stop()
        self._hide_hover_card()

    def _show_hover_card(self) -> None:
        """延迟到期：弹出信息卡（数据从宿主窗口现取，不缓存）"""
        if self._hover_suppressed or not self.isVisible() or self._panel is None:
            return
        try:
            from .tab_hover_card import TabHoverCard

            payload = self._hover_payload()
            if not payload:
                return

            if self._hover_card is None:
                # 卡片是 parent=None 的独立顶层窗口（同 SimpleHoverTooltip），
                # 不进入本行子对象树；行销毁时显式释放，避免顶层窗口泄漏。
                self._hover_card = TabHoverCard()
                self.destroyed.connect(self._hover_card.deleteLater)
            self._hover_card.show_for(self, self._panel, payload)
        except Exception:
            logger.debug("[TabItem] hover 信息卡显示失败", exc_info=True)

    def _hide_hover_card(self) -> None:
        if self._hover_card is not None:
            try:
                self._hover_card.hide_card()
            except RuntimeError:
                self._hover_card = None

    def _hover_payload(self) -> dict:
        """信息卡数据：标题 / 摘要 / 触发时间 / 状态 / 项目 / 分支 / 工作树

        标题与状态取行内既有字段（与 icon tooltip 同源）；摘要与时间来自
        会话轻量记录，项目/分支/工作树与展开历史列表共用同一口径。
        """
        title = self._unified_title or self._title
        state = self._ring_spec()[0] or "idle"

        project = ""
        workdir = ""
        worktree = ""
        branch = ""
        branch_label = ""
        desc = ""
        time_text = ""
        sid = ""
        record: dict = {}
        host = win = None
        panel = self._panel
        if panel is not None:
            try:
                idx = panel._items.index(self)
                host = panel._resolve_tab_host()
            except Exception:
                idx = -1
                host = None
            if host is not None:
                # 单窗口化：TabPanel 行 = 活动会话条（index ↔ session_id），与
                # host._windows 下标不再对齐。项目名按该行会话读活动表
                # row.project；沿用窗口下标会在多会话共享单窗口时越界取空，
                # 全部回退成「未归属项目」。
                if idx >= 0:
                    try:
                        strip = getattr(host, "_activity_strip", None)
                        sid = strip.session_at(idx) if strip is not None else ""
                        if sid:
                            from ..dependencies import session_activity

                            row = session_activity.activity(sid)
                            project = str(getattr(row, "project", "") or "").strip()
                    except Exception:
                        project = ""
                windows = list(getattr(host, "_windows", []) or [])
                if 0 <= idx < len(windows):
                    win = windows[idx]
                elif len(windows) == 1:
                    win = windows[0]  # 单窗口多会话：共享唯一视图
            if not sid and idx >= 0:
                try:
                    sid = panel._opened_session_id(idx)
                except Exception:
                    sid = ""
            if sid:
                try:
                    from ..dependencies import shared_history

                    history = shared_history()
                    if history is not None:
                        record = history.frontend_session_hover(sid) or {}
                except Exception:
                    record = {}
            if record:
                if not project:
                    project = str(record.get("project") or "").strip()
                workdir = str(record.get("worktree_path") or "").strip()
                desc = str(record.get("preview") or "").strip()
                trigger = str(record.get("last_user_ts") or record.get("last_time") or "")
                if trigger:
                    try:
                        from ..dependencies import session_preview

                        time_text = str(session_preview.format_relative_time(trigger) or "")
                    except Exception:
                        time_text = ""
            if win is not None:
                if not project:
                    project = (getattr(win, "_current_project", "") or "").strip()
                if not workdir:
                    try:
                        workdir = (getattr(win, "_current_workdir", {}) or {}).get(project, "") or ""
                    except Exception:
                        workdir = ""
                if not workdir and project:
                    try:
                        workdir = win.backend.memory_manager.get_working_directory(project) or ""
                    except Exception:
                        workdir = ""
                if not workdir:
                    try:
                        workdir = win._get_current_workdir() or ""
                    except Exception:
                        workdir = ""
            if workdir:
                try:
                    from .tab_hover_card import TabHoverCard

                    branch, worktree, branch_label = TabHoverCard.git_labels(workdir, project)
                except Exception:
                    branch = ""

        if sid and not self._unified_title:
            # 活动事件的标题是启动时快照。当前会话读主标题，后台只查本会话的内存索引。
            from ..dependencies import chat_session

            current = getattr(host, "_current_view_session_id", None)
            display_title = getattr(win, "_get_session_display_title", None)
            live = display_title() if callable(current) and current() == sid and callable(display_title) else ""
            for candidate in (live, record.get("title"), title):
                candidate = str(candidate or "").strip()
                if candidate not in ("对话", "新对话") and not chat_session.is_default_title(candidate):
                    title = candidate
                    break
            else:
                title = desc.splitlines()[0][:64] if desc else "新对话"
            if title == desc:
                desc = ""

        return {
            "title": title,
            "state": state,
            "project": project,
            "branch": branch,
            "branch_label": branch_label,
            "worktree": worktree,
            "desc": desc,
            "time": time_text,
            "role": self._role_text if self._team_mode else "",
            "initials": self._project_initials,
            "color": self._project_color,
            "text_color": self._project_text_color,
        }

    def _apply_project_to_icon(self):
        """优先显示项目头像，通用图标可在树行、紧凑态和团队模式之间保留。"""
        if self._project_initials and self._project_color:
            self._icon_widget.set_project(self._project_initials, self._project_color, self._project_text_color)
        elif self._custom_icon is not None:
            self._icon_widget.set_fallback_pixmap(self._custom_icon)
        self._icon_widget.setVisible(not self._tree_row and self._has_icon())

    def _has_icon(self) -> bool:
        return bool(self._project_initials and self._project_color) or self._custom_icon is not None

    def set_project(self, initials: str, color_rgba: str, text_color: str = ""):
        """设置项目头像（缩写+颜色）。无项目时回退到自定义图标，两者都没有时隐藏。

        text_color：语义常量色的固定字色（如临时紫配白），空=按亮度自适应。
        团队模式成员行不用项目 icon（显示角色单字母头像），数据照写不显。
        """
        self._project_initials = initials
        self._project_color = color_rgba
        self._project_text_color = text_color
        self._apply_project_to_icon()
        # 树行化无图标形态
        if self._tree_row:
            self._icon_widget.setVisible(False)
            return
        if self._team_mode:
            # 团队行：头像由角色决定，项目数据变化只影响退出团队后的展示
            self._apply_member_icon()
        elif self._compact:
            self._apply_compact_icon()
        self._sync_team_row_visible()

    def set_icon(self, icon):
        """设置通用 icon（QPixmap/QIcon 兜底）"""
        self._custom_icon = icon if isinstance(icon, (QIcon, QPixmap)) and not icon.isNull() else None
        self.set_project("", "")

    def set_tree_row(self, on: bool):
        """树行化（v2 两行式）：单入口收敛 行高 / 图标 / 副行 / 图钉 / 关闭钮 / 字号

        树行化后已打开对话页与树内历史会话行同构：44px 两行式（标题 /
        预览·时间，副行文本由 set_tree_subtitle 逐帧同步）、无项目图标、
        内容左缘缩进对齐项目名 + 左侧引导竖线、标题 12px、关闭钮 hover 才显、
        图钉置顶后常显。

        ⚠️ 只由 TabPanel 在「树布局重建（True）/ 列表重建复位（False）」两个
        点调用；与紧凑态互斥（树模式折叠时降级列表渲染）。
        """
        on = bool(on)
        if self._tree_row == on:
            return
        self._tree_row = on
        self._sync_action_space()
        if on:
            self.layout().setContentsMargins(tree_content_left(), 5, _SCROLLBAR_RESERVE, 5)
            self._icon_widget.setVisible(False)
            self._ensure_sub_row()
            self._sub_row.setVisible(True)
            close_btn = self.__dict__.get("_close_btn")
            if close_btn is not None:
                close_btn.setVisible(False)  # hover 才显（enterEvent）
            self._sync_pin()
        else:
            row_pad = 2 if _IS_MAC else 4
            self.layout().setContentsMargins(2, row_pad, 4, row_pad)
            self._sub_row.setVisible(False)
            pin_btn = self.__dict__.get("_pin_btn")
            if pin_btn is not None:
                pin_btn.setVisible(False)
            if self._team_mode:
                # 团队行：角色单字母头像（与折叠态同一套）
                self._apply_member_icon()
            elif self._compact:
                self._apply_compact_icon()
            else:
                self._icon_widget.setVisible(self._has_icon())
            # 标题/角色文字/时间按团队模式重新裁决
            self._sync_team_row_visible()
        self._apply_title_style()
        self._refresh_row_height()
        self.update()

    def set_tree_subtitle(self, text: str, time_text: str = ""):
        """树行化副行文本：左段（预览·工作树名，可省略）+ 右段（相对时间，右对齐）"""
        text = str(text or "")
        self._sub_text = text
        time_text = str(time_text or "")
        self._sub_time_text = time_text
        if self.__dict__.get("_sub_row") is not None:
            if self._sub_label.text() != text:
                self._sub_label.setText(text)
            if self._sub_time.text() != time_text:
                self._sub_time.setText(time_text)
            self._sub_time.setVisible(bool(time_text))

    def set_pinned(self, pinned: bool):
        """置顶态同步：置顶常显图钉（金色），未置顶 hover 才显"""
        pinned = bool(pinned)
        if self._pinned == pinned:
            return
        self._pinned = pinned
        self._sync_pin()

    def _sync_pin(self):
        """图钉显隐与图标态同步（仅树行化下参与显示）"""
        if not self._tree_row or self._compact:
            pin_btn = self.__dict__.get("_pin_btn")
            if pin_btn is not None:
                pin_btn.setVisible(False)
            return
        if self.__dict__.get("_pin_btn") is None:
            if not self._pinned and not self._hovered:
                return
            self._ensure_pin_button()
        icon = ("取消置顶" if self._pinned else "置顶", isDarkTheme())
        if self.__dict__.get("_pin_icon") != icon:
            self._pin_icon = icon
            self._pin_btn.setIcon(get_icon(icon[0]))
            self._pin_btn.setToolTip(icon[0])
            self._pin_btn.setAccessibleName(icon[0])
        self._pin_btn.setVisible(self._pinned or self._hovered)

    def set_capsule(self, text: str, color: str = ""):
        """设置团队成员身份（角色名 + 角色色）

        成员行不再显示彩色胶囊：角色名以普通文字显示，角色色只用于单字母
        头像（展开/折叠同一套，流式/待答光效也画在这个头像上）。
        """
        if not color:
            # 从 agent 名 hash 生成稳定色（md5 稳定 hash，跨进程恒定）
            h = _stable_text_hue(text)
            color = f"hsl({h}, 65%, 50%)"
        self._capsule_color = color
        self._role_text = text
        if text:
            self._ensure_capsule_label()
        capsule_label = self.__dict__.get("_capsule_label")
        if capsule_label is not None:
            capsule_label.setText(text)
        self._apply_title_style()  # 角色文字样式随主题/字号刷新
        self._sync_icon_tooltip()
        # 团队模式：角色变了 → 单字母头像首字/颜色同步重绘
        if self._team_mode:
            if self._compact:
                self._apply_member_icon()
                if capsule_label is not None:
                    capsule_label.setVisible(False)
            else:
                self._apply_member_icon()
                self._sync_team_row_visible()
        else:
            # 非团队态保持旧 API 语义（update_tab_capsule 显示角色名），
            # 紧凑态仍隐藏（窄条只留头像）
            if capsule_label is not None:
                capsule_label.setVisible(not self._compact)

    def set_unified_title(self, title: str):
        """团队统一任务标题（整个团队共用一个标题：header 展示，成员行只进 tooltip）

        空串回退成员自身会话标题（非团队 / 标题未生成场景）。
        """
        title = str(title or "").strip()
        if self._unified_title == title:
            return
        self._unified_title = title
        self._sync_icon_tooltip()

    def set_member_time(self, text: str):
        """团队成员行行尾文案的数据源（最后活动时间，相对时间字符串）

        实际显示由 _sync_member_tail 决定：空闲时才显示时间，忙时行尾让
        给状态文案（生成中/待回答/出错）。
        """
        text = str(text or "")
        if self._member_time_text == text:
            return
        self._member_time_text = text
        self._sync_member_tail()

    def _sync_member_tail(self):
        """成员行行尾语义：忙时显示状态文案，空闲显示最后活动时间

        状态是扫列表时的注意力落点，行尾直接写「生成中…/待回答/出错」
        比看头像外环快；状态文案配色与头像状态环同一套（青蓝/橙黄/红）。
        忙时时间退到 tooltip，不丢信息。
        """
        if not (self._team_mode and not self._compact and not self._tree_row):
            return
        if self._stream_error:
            text, state = "出错", "error"
        elif self._streaming:
            text, state = "生成中…", "streaming"
        elif self._question:
            text, state = "待回答", "question"
        else:
            text, state = self._member_time_text, ""
        if not text:
            member_time = self.__dict__.get("_member_time")
            if member_time is not None:
                member_time.setVisible(False)
            return
        self._ensure_member_time()
        if self._member_time.text() != text:
            self._member_time.setText(text)
        self._member_time.setVisible(True)
        color = _status_ring_color(state, 0.0).name() if state else Colors.TEXT_MUTED
        set_style_sheet_if_changed(
            self._member_time,
            f"color: {color}; background: transparent; {get_font_family_css()} {font_size_css(10)};",
        )
        self._member_time.setToolTip(
            ("最后活动：" + self._member_time_text) if state and self._member_time_text else ""
        )

    def _sync_team_row_visible(self):
        """团队模式成员行文字区：角色名（普通文字）+ 最后活动时间；标题让位

        整个团队只显示一个任务标题（团队框 header），成员行改为
        「角色单字母头像 + 角色名 + 最后活动时间」。角色名占剩余宽度并自动
        省略（长名如 root-cause-analyst 不得撑破面板），body 让位给时间。
        """
        if self._tree_row or self._compact:
            return
        lay = self.layout()
        self._title_label.setVisible(not self._team_mode)
        has_role = bool(self._role_text.strip())
        if has_role:
            self._ensure_capsule_label()
        capsule_label = self.__dict__.get("_capsule_label")
        if capsule_label is not None:
            capsule_label.setVisible(bool(self._team_mode and has_role))
        self._sync_member_tail()
        # 团队行：角色名吃剩余宽度（超长省略），标题体让位；非团队相反
        if self._team_mode:
            if capsule_label is not None:
                lay.setStretchFactor(capsule_label, 1)
            lay.setStretchFactor(self._body, 0)
        else:
            if capsule_label is not None:
                lay.setStretchFactor(capsule_label, 0)
            lay.setStretchFactor(self._body, 1)

    def set_team_mode(self, team_mode: bool):
        """设置团队模式：成员行用角色单字母头像，不复用项目 icon

        True：角色单字母头像 + 角色名（普通文字）+ 最后活动时间；标题让位，
              整个团队只显示一个任务标题（团队框 header 承担）；
        False：恢复项目 icon + 标题（非团队模式回归不变）。
        紧凑态（折叠）：同样用角色单字母头像（状态光效画在头像上）。
        """
        if self._team_mode == team_mode:
            return
        self._team_mode = team_mode
        self._sync_action_space()
        if team_mode:
            self._cancel_close_confirm()
            # 团队成员行不显示单个关闭按钮（右键菜单「关闭标签页」仍可关）
            close_btn = self.__dict__.get("_close_btn")
            if close_btn is not None:
                close_btn.setVisible(False)
        else:
            # 退出团队：清团队专属状态（统一标题 / 成员时间），避免非团队行残留
            self._unified_title = ""
            self._member_time_text = ""
            member_time = self.__dict__.get("_member_time")
            if member_time is not None and member_time.text():
                member_time.setText("")
                member_time.setVisible(False)
        if self._compact:
            self._apply_compact_icon()
            # 团队/非团队行高不同（32 / 40），紧凑态外框随之换档
            self._apply_compact_icon_box(True)
        else:
            if team_mode:
                self._apply_member_icon()
            else:
                # 退出团队：恢复项目 icon（旧行为：非团队行退出后必有可见色块）
                self._apply_project_to_icon()
                self._icon_widget.setVisible(True)
            # 团队/非团队外框档位不同（24 / 26），展开态同样要换档：
            # 只在紧凑分支换会让展开态团队行沿用 26 档外框，行高按 24 档算不够，
            # 首字母头像上下各溢出 1px（实测）。
            self._apply_compact_icon_box(False)
            self._sync_team_row_visible()
        self._sync_compact_ring()
        # 行高分档跟随模式：团队模式（列表态）成员行 32px
        self._refresh_row_height()
        self.update()

    def _refresh_row_height(self):
        """行高分档：树行 44px（两行式）/ 团队模式成员行 32px / 其余 40px


        按行高下限和头像加上下边距的较大值排版。头像外框 scale_icon_size(24/26)
        随字号档放大（默认档团队行即 28），行高若写死 32/40，内容区（高 - margin 4×2）
        装不下外框，头像顶出选中底/hover 底（(2,2,w-4,h-4) 与方块错位，实测）。
        团队行首字母头像比项目 icon 更常驻可见，溢出尤其显眼，必须由外框撑开行高。
        """
        if self._tree_row:
            self.setFixedHeight(44)
            return
        # 紧凑态不分树/列表（折叠窄条只有头像，无树行两行式可言）
        in_list = self._compact or self._panel is None or getattr(self._panel, "_mode", PANEL_MODE_LIST) != PANEL_MODE_TREE
        # 取实际外框尺寸而非重算 scale_icon_size(...)：外框档位在 _apply_compact_icon_box
        # 里按团队/紧凑档位决定，两处各算一次必然再踩「行高按 24 档、控件按 26 档」的偏差。
        box = self._icon_widget.width()
        if self._compact:
            # 状态文字由行绘制，给它留出固定的一行，切换状态时头像不跳动。
            caption = self._status_caption
            row_pad = 2 if _IS_MAC else 3
            extra = self._caption_height() if caption else 0
            self.layout().setContentsMargins(0, row_pad, 0, row_pad + extra)
            if extra:
                self.setFixedHeight(box + 2 * row_pad + extra)
                return
        # 紧凑态只留头像：行高压到 32（icon 外框 26 + 上下 3px），
        # 与插件行 30 的节奏接近；仍保持 40 会让 rail 底部会话列表
        # 两个头像之间空出接近一行的高度。
        if _IS_MAC and in_list:
            if self._compact:
                self.setFixedHeight(max(30, box + 4, self._title_label.fontMetrics().height() + 4))
            elif self._team_mode:
                self.setFixedHeight(max(32, box + 8, self._title_label.fontMetrics().height() + 8))
            else:
                # 展开列表：38px 行高，给图标状态环与双行文字留呼吸空间。
                self.setFixedHeight(max(38, box + 8, self._title_label.fontMetrics().height() + 8))
            return
        if self._compact:
            layout = self.layout()
            assert layout is not None
            margins = layout.contentsMargins()
            self.setFixedHeight(max(32, box + margins.top() + margins.bottom()))
            return
        self.setFixedHeight(max(32 if (self._team_mode and in_list) else 40, box + 8))

    def _refresh_tree_indent(self):
        """树行化内容左缩进随缩放档位重算（字号缩放后对齐点会变）"""
        if not self._tree_row:
            return
        m = self.layout().getContentsMargins()
        left = tree_content_left()
        if m[0] != left:
            self.layout().setContentsMargins(left, m[1], m[2], m[3])

    _ICON_BOX = 26  # 图标外框（方块 20px + 外环 3px + 间隙 1px）
    _ICON_BOX_TEAM = 24  # 团队模式成员行基线 32px 高，外框收一档（行高按框+8 抬高）

    def _apply_compact_icon_box(self, compact: bool) -> None:
        """图标容器给状态环留位：容器放大、方块尺寸恒定

        只改容器尺寸与方块内缩，**不改方块尺寸**：方块恒 20px、缩写字恒 11px，
        状态来去零几何跳变。若改成「有态内缩、无态恢复」，每次切换方块会在
        20↔14px 之间抖 6px，多 tab 列表里会看到方块集体抽一下。

        折叠/展开同一套外框（环在两种形态下都绘制）：普通 tab 行 40px → 26px；
        团队模式（列表态）成员行 32px → 24px。两档下方块恒 20px，缩写字同号。
        """
        _ = compact  # 两种形态同档：环始终绘制，外框不再随折叠切换
        box = scale_icon_size(self._ICON_BOX_TEAM if self._team_mode else self._ICON_BOX)
        if self._icon_widget.width() != box:
            self._icon_widget.setFixedSize(box, box)
        self._icon_widget.set_block_inset(max(0, (box - self._icon_size) // 2))

    def _apply_member_icon(self):
        """团队身份头像：角色首字母 + 角色色（折叠/展开同一套）

        成员行唯一的身份/状态锚点：流式彩虹 / 待答呼吸 / 报错快闪都画在
        这个头像外侧。胶囊为空（异常时序）回退标题首字，避免裸 "?"。
        非中文字符统一大写（leader→L / coder→C）：方块里小写字母只剩
        x-height，视觉上明显偏小偏轻。
        """
        text = self._role_text.strip()
        if not text:
            text = (self._title or "").strip()
        ch = text[0].upper() if text else "?"
        color = self._capsule_color or ""
        if not color and text:
            h = _stable_text_hue(text)
            color = f"hsl({h}, 65%, 50%)"
        self._icon_widget.set_project(ch, color)
        self._icon_widget.setVisible(True)
        self._sync_compact_ring()

    def _apply_compact_icon(self):
        """紧凑态图标：团队成员 = 角色单字母头像；非团队 = 项目 icon

        紧凑态的活动会话优先用项目头像，缺失时显示历史会话图标。
        """
        if self._team_mode:
            self._apply_member_icon()
            return
        if self._tree_row:
            self._icon_widget.hide()
            return
        self._sync_compact_ring()
        self._set_compact_avatar()

    def _set_compact_avatar(self) -> None:
        if self._has_icon():
            self._apply_project_to_icon()
        elif self._status_caption or self._title.startswith("对话 ") or self._title in ("", "对话", "新对话"):
            # 活动事件可能只带「对话 MM-DD HH:MM」，不能把占位标题截成一个「对」。
            self._icon_widget.set_fallback_pixmap(get_icon("历史对话"))
        else:
            self._icon_widget.set_project((self._title.strip() or "聊")[0].upper(), Colors.INFO)
        self._icon_widget.show()

    def _sync_compact_ring(self) -> None:
        """窄栏用常显文字区分状态，只有运行中的任务需要持续动效。"""
        state, phase = self._ring_spec()
        compact = self._compact and not self._team_mode and not self._tree_row
        caption = _ACTIVITY_LABELS.get(state, "") if compact else ""
        self._icon_widget.compact_activity = compact
        if self._status_caption != caption:
            changed_height = bool(self._status_caption) != bool(caption)
            self._status_caption = caption
            if changed_height:
                if compact and not self._has_icon():
                    self._set_compact_avatar()
                self._refresh_row_height()
            self.update()
        self._icon_widget.set_status_ring("" if caption and state != "streaming" else state, phase)

    def _ring_spec(self):
        """返回 (state, phase)，供 set_status_ring 与动画帧共用"""
        if self._stream_error:
            # 报错快闪烁动 _anim_phase（1.5s 一周期），比 question 慢闪快一倍以区分状态
            return "error", float(getattr(self._panel, "_anim_phase", 0.0) if self._panel else 0.0)
        if self._streaming:
            return "streaming", float(getattr(self._panel, "_anim_phase", 0.0) if self._panel else 0.0)
        if self._question:
            return "question", float(getattr(self._panel, "_question_phase", 0.0) if self._panel else 0.0)
        if self._unread:
            # 与 question 同相位（3s 慢闪），色相区分：蓝 vs 橙黄
            return "unread", float(getattr(self._panel, "_question_phase", 0.0) if self._panel else 0.0)
        return "", 0.0

    def set_compact(self, compact: bool):
        """切换紧凑模式（侧边栏折叠态）：仅保留图标 + 状态指示条

        compact=True：保存恢复现场（标题/胶囊/关闭/图标可见性 + margins），
            隐藏 title/capsule/time/close，margin 收紧；团队与非团队统一
            用项目 icon（无数据时团队回退角色首字）。
        compact=False：按当前语义恢复可见性（icon/标题/时间/胶囊），
            margin 还原。
        幂等：相同状态重复调用直接返回。
        """
        if self._compact == compact:
            return
        self._compact = compact
        self._sync_action_space()
        if compact:
            self._refresh_tint(animate=False)
            # 进入紧凑态：关闭确认态无意义（按钮被隐藏），直接取消恢复
            self._cancel_close_confirm()
            # 保存恢复现场（用 isHidden 逆：显式隐藏状态，与父链显示无关）
            self._compact_saved = {
                "title_visible": not self._title_label.isHidden(),
                "capsule_visible": self.__dict__.get("_capsule_label") is not None
                and not self.__dict__["_capsule_label"].isHidden(),
                "close_visible": self.__dict__.get("_close_btn") is not None
                and not self.__dict__["_close_btn"].isHidden(),
                "margins": self.layout().getContentsMargins(),
            }
            # 隐藏文字类控件，仅留图标
            self._title_label.setVisible(False)
            sub_row = self.__dict__.get("_sub_row")
            if sub_row is not None:
                sub_row.setVisible(False)
            member_time = self.__dict__.get("_member_time")
            if member_time is not None:
                member_time.setVisible(False)
            # _body 以 stretch=1 占位（_setup_ui），只藏子控件会把 icon 推到
            # 最左侧：新建对话行/插件行无 stretch，QHBoxLayout 富余空间整体
            # 居中；TabItem 富余全被 _body 吃掉 → icon 中心 18 vs 面板中线 23
            # （46px 窄条下偏左 5px，与顶栏图标列错位）。连 _body 一起藏。
            self._body.setVisible(False)
            capsule_label = self.__dict__.get("_capsule_label")
            if capsule_label is not None:
                capsule_label.setVisible(False)
            close_btn = self.__dict__.get("_close_btn")
            if close_btn is not None:
                close_btn.setVisible(False)
            pin_btn = self.__dict__.get("_pin_btn")
            if pin_btn is not None:
                pin_btn.setVisible(False)
            # 折叠态左右 margin 归零 + icon 水平居中（替代对称 margin 4+4）：
            # 大字档下 icon 外框随 scale_icon_size 放大（+10 档 34px），若左右各留
            # 4px，TabItem 最小宽 42 叠加团队框 margins+边框后超出 46 窄条 → 团队
            # 框右缘被裁 5px（实测）。归零后行最小宽=外框宽，团队框装得下；居中对
            # 齐使 icon 中心恒在面板中线（23），不再依赖 margin 对称。
            row_pad = 2 if _IS_MAC else 3
            self.layout().setContentsMargins(0, row_pad, 0, row_pad)
            self.layout().setAlignment(self._icon_widget, Qt.AlignHCenter)
            # 紧凑态图标外框放大（方块恒定 20px + 外侧 2px 环 + 1px 间隙）。
            # 只放大容器不放大方块：状态来去时方块几何与缩写字号零变化。
            self._apply_compact_icon_box(True)
            # 行高下限跟随外框缩放（否则框装不下、icon 被挤离行中心与 hover 底错位）
            self._refresh_row_height()
            # 团队与非团队统一：项目 icon 优先，无数据时团队回退角色首字
            self._apply_compact_icon()
            self._sync_icon_tooltip()
        else:
            self._apply_compact_icon_box(False)
            saved = self._compact_saved or {}
            # 还原图标数据（compact 期间可能被 set_project/set_icon 更新）
            self._apply_project_to_icon()
            if self._tree_row:
                self._icon_widget.setVisible(False)
            elif self._team_mode:
                # 团队行：角色单字母头像（与折叠态同一套）
                self._apply_member_icon()
            else:
                # 收起期间可能新关联或清除项目，不能恢复旧可见性或泄漏占位头像。
                self._icon_widget.setVisible(self._has_icon())
            # 展开态按当前语义恢复（非折叠前现场）：折叠期间可能加入团队/设置胶囊，
            # 旧现场会漏显示——标题/时间/图标可见性按团队模式重新裁决，
            # 胶囊按团队模式+文本，close 恒隐（hover 再显）
            self._body.setVisible(True)
            sub_row = self.__dict__.get("_sub_row")
            if sub_row is not None:
                sub_row.setVisible(bool(self._tree_row))
            has_capsule_text = bool(self._role_text.strip())
            capsule_label = self.__dict__.get("_capsule_label")
            if capsule_label is not None:
                capsule_label.setVisible(self._team_mode and has_capsule_text)
            # 关闭钮恒隐待 hover（树行同样 hover 才显）
            close_btn = self.__dict__.get("_close_btn")
            if close_btn is not None:
                close_btn.setVisible(False)
            self._sync_pin()
            if "margins" in saved:
                self.layout().setContentsMargins(*saved["margins"])
            # 清除折叠态的水平居中对齐（icon 回归布局默认位置，否则展开态挤压 _body）
            self.layout().setAlignment(self._icon_widget, Qt.Alignment())
            self._compact_saved = None
            self._refresh_row_height()
            self._sync_team_row_visible()
            self._sync_compact_ring()
            self._sync_icon_tooltip()
        self.update()

    def clear_capsule(self):
        """清空团队角色身份（文字 + 角色色），头像回退标题首字"""
        capsule_label = self.__dict__.get("_capsule_label")
        if capsule_label is not None:
            capsule_label.setVisible(False)
            capsule_label.setText("")
        self._capsule_color = ""
        self._role_text = ""
        if self._team_mode and not self._tree_row:
            self._apply_member_icon()
        self._sync_icon_tooltip()

    def _on_close_btn_clicked(self):
        """关闭按钮点击：内联二次确认（参照 worktree_section 删除按钮）。

        仅在存在"进行中状态"（流式对话 _streaming / 提问等待 _question）时启用
        二次确认，防止误触丢掉正在进行的对话；对话已结束（无状态）直接关闭不打扰。

        确认流程：首次点击 → 按钮变为红色"确认关闭"，3 秒内再次点击才真正
        emit closeRequested；移出 Tab / 3 秒超时自动取消。
        """
        # 对话已结束：直接关闭，不做二次确认
        if not self._streaming and not self._question:
            self.closeRequested.emit()
            return

        if not self._confirming_close:
            # 首次点击（对话进行中）：进入确认态
            self._confirming_close = True
            self._close_btn.setIcon(QIcon())  # 清除图标，文字占位
            self._close_btn.setAccessibleName("确认关闭")
            self._close_btn.setText("确认关闭")
            # ⚠️ 必须显式透明背景 + TextOnly：局部 stylesheet 会覆盖界面控件
            # 全局样式（原背景半透明白），若只设 color 则 Qt 回退默认深色底 → 全黑；
            # 且 ToolButton 默认 IconOnly 不绘制 setText 文字。
            self._close_btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
            self._close_btn.setStyleSheet(
                "QToolButton { background: transparent; border: none; "
                f"color: #f85149; font-weight: 600; {get_font_family_css()} {font_size_css(11)} "
                "}"
            )
            # 宽度按确认态字体度量：字号随配置档缩放（11 基准 + delta，大字号档
            # 可到 17px），固定 64px 放不下四个字 → Qt elide 成「确...闭」。
            # fontMetrics 须在 setStyleSheet 之后取（polish 后才反映确认态字体）。
            text_w = self._close_btn.fontMetrics().horizontalAdvance("确认关闭")
            self._close_btn.setFixedSize(max(64, text_w + 12), 20)
            self._close_btn.setToolTip("正在对话，再次点击确认关闭，3秒后自动取消")
            self._ensure_close_timer().start()
        else:
            # 二次点击：确认关闭
            timer = self.__dict__.get("_close_timer")
            if timer is not None and timer.isActive():
                timer.stop()
            self._close_btn.setEnabled(False)  # 防重入：确认后禁用，避免连点
            self._confirming_close = False
            self.closeRequested.emit()

    def _cancel_close_confirm(self):
        """取消关闭确认态，恢复普通关闭按钮样式（移出按钮 / 超时触发）"""
        close_btn = self.__dict__.get("_close_btn")
        if close_btn is None or not self._confirming_close:
            return
        self._confirming_close = False
        timer = self.__dict__.get("_close_timer")
        if timer is not None and timer.isActive():
            timer.stop()
        close_btn.setEnabled(True)
        close_btn.setIcon(FIF.CLOSE)
        close_btn.setText("")
        close_btn.setAccessibleName("关闭会话")
        close_btn.setFixedSize(self._ACTION_SIZE, self._ACTION_SIZE)
        # 还原 控件原有样式（不能 setStyleSheet("")，否则连全局样式一起清掉）
        close_btn.setStyleSheet(self.__dict__.get("_close_btn_orig_ss", ""))
        close_btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
        close_btn.setToolTip("")

    def enterEvent(self, event):
        if self._compact:
            self._schedule_hover_card(True)
        # 紧凑态 / 团队模式守卫：折叠态不弹关闭按钮（矩阵 C3），团队成员行
        # 也不弹单个关闭按钮（右键菜单可关，悬停按钮破坏列表齐整）
        if not self._compact and not self._team_mode:
            self._ensure_close_button()
            self._close_btn.setVisible(True)
        super().enterEvent(event)
        self._sync_pin()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        # 移出 Tab 时若处于关闭确认态：取消确认（防止悬停残留误删）
        self._cancel_close_confirm()
        # 整行移出：起收起延迟（光标可能正移向右侧卡片）
        self._schedule_hover_card(False)
        # 移出即解除点击抑制：再次进入属于纯 hover，卡片照常弹
        self._hover_suppressed = False
        if self._tree_row:
            # 树行：hover 才显、移出即隐（选中不保持；选中态由底色表达）
            if not self._compact:
                close_btn = self.__dict__.get("_close_btn")
                if close_btn is not None:
                    close_btn.setVisible(False)
        elif not self._selected and not self._compact:
            # 列表模式：未选中或紧凑态恢复隐藏
            close_btn = self.__dict__.get("_close_btn")
            if close_btn is not None:
                close_btn.setVisible(False)
        self._sync_pin()

    @staticmethod
    def _caption_height() -> int:
        return min(13, scale_font_size(11)) + 5

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._tree_row:
            painter = QPainter(self)
            draw_tree_guide(painter, 0, self.height())
        elif caption := self._status_caption:
            painter = QPainter(self)
            height = self._caption_height()
            font = get_unified_font()
            font.setPixelSize(min(height - 5, max(9, (self.width() - 4) // len(caption))))
            painter.setFont(font)
            color = {
                "error": Colors.REALTIME_ERROR if isDarkTheme() else "#b42318",
                "question": Colors.RING_WARNING if isDarkTheme() else "#925000",
                "unread": Colors.TEXT_ACCENT,
            }.get(self._ring_spec()[0], Colors.TEXT_PRIMARY)
            painter.setPen(qcolor_from_token(color))
            painter.drawText(0, self._icon_widget.geometry().bottom() + 1, self.width(), height, Qt.AlignCenter, caption)

    def hideEvent(self, event):
        super().hideEvent(event)
        # 行被隐藏（切树模式 / 团队折叠 / 列表重建）→ 卡片必须同步消失，
        # 否则会留在屏幕上指向一个已不可见的行
        if self._hover_timer is not None:
            self._hover_timer.stop()
        self._hide_hover_card()
        self._cancel_close_confirm()
        close = self.__dict__.get("_close_btn")
        if close is not None:
            close.hide()
        self._sync_pin()
        # 行隐藏期间的点击抑制作废：重新可见后鼠标若仍在此行，应能正常 hover 弹卡
        self._hover_suppressed = False

    def _capsule_ring_spec(self):
        """已停用：团队行不在行层给角色名套状态环（状态只由头像外侧环承担）

        保留方法名返回 None，供旧测试/外部调用兼容；新代码不要再用。
        """
        return None


# ── 插入方位菜单图标：2x2 方块，黑=卡片显示位置，白=空白区域 ──
# 深色主题下黑块融入菜单背景，故黑块带浅灰描边保证轮廓可辨；
# 白块带同色描边保证浅色主题下同样清晰。
_POSITION_CELLS = {
    # (col, row): 方块左上角 (x, y)，16x16 viewBox，每格 7x7、间距 1
    (0, 0): (1, 1),
    (1, 0): (8, 1),
    (0, 1): (1, 8),
    (1, 1): (8, 8),
}
_POSITION_BLACK = "#151515"
_POSITION_WHITE = "#f0f0f0"
_POSITION_STROKE = "#9a9a9a"
_POSITION_ICON_CACHE: dict = {}


def _make_position_icon(black_cells) -> QIcon:
    """生成 2x2 方块方位图标（黑=显示位置，白=空白），带缓存"""
    key = frozenset(black_cells)
    cached = _POSITION_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    parts = []
    for (cx, cy), (x, y) in _POSITION_CELLS.items():
        fill = _POSITION_BLACK if (cx, cy) in key else _POSITION_WHITE
        parts.append(
            f'<rect x="{x}" y="{y}" width="7" height="7" rx="1.5" '
            f'fill="{fill}" stroke="{_POSITION_STROKE}" stroke-width="0.6"/>'
        )
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">{"".join(parts)}</svg>'
    # 渲染 32px 物理像素后由 QIcon 按需缩放，HiDPI 屏上保持清晰。
    # 注意：不能 setDevicePixelRatio —— QSvgRenderer 对带 DPR 的 QPixmap
    # 渲染异常（只渲染首个元素），实测 32px 无 DPR 正常。
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    renderer = QSvgRenderer(svg.encode("utf-8"))
    painter = QPainter(pm)
    try:
        renderer.render(painter)
    finally:
        painter.end()
    icon = QIcon(pm)
    _POSITION_ICON_CACHE[key] = icon
    return icon


_POPOUT_ICON_CACHE: list = []


def _make_popout_icon() -> QIcon:
    """生成「弹出」菜单图标：主窗口轮廓（浅块）+ 右上角弹出箭头（带缓存）

    风格对齐 _make_position_icon：16x16 viewBox + 浅灰描边，深浅主题均可辨。
    """
    if _POPOUT_ICON_CACHE:
        return _POPOUT_ICON_CACHE[0]
    # 矩形=原窗口位置；折线箭头（↗）=脱离主窗口弹出
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
        f'<rect x="1" y="6.2" width="8.8" height="8.8" rx="1.6" '
        f'fill="{_POSITION_WHITE}" stroke="{_POSITION_STROKE}" stroke-width="0.9"/>'
        f'<path d="M8.2 8.2 L14.2 2.2" stroke="{_POSITION_BLACK}" stroke-width="1.5" '
        'stroke-linecap="round"/>'
        f'<path d="M9.8 2.2 H14.2 V6.6" fill="none" stroke="{_POSITION_BLACK}" '
        'stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/>'
        "</svg>"
    )
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    renderer = QSvgRenderer(svg.encode("utf-8"))
    painter = QPainter(pm)
    try:
        renderer.render(painter)
    finally:
        painter.end()
    icon = QIcon(pm)
    _POPOUT_ICON_CACHE.append(icon)
    return icon


_NEW_CHAT_MENU_ICON_CACHE: dict = {}


def _make_new_chat_menu_icon(kind: str, px: int) -> QIcon:
    """「新建对话」行尾搜索按钮图标：放大镜（搜索会话）；沙漏（临时对话页）保留。

    统一 1.9 线性描边、同一灰阶（浅色 #4b5563 / 深色 #d6d9de），
    按 px 渲染后由 QIcon 缩放，HiDPI 下保持清晰。
    """
    color = "#d6d9de" if isDarkTheme() else "#4b5563"
    key = (kind, int(px), color)
    cached = _NEW_CHAT_MENU_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    if kind == "temp":
        body = (
            '<path d="M6 3h12M6 21h12"/>'
            '<path d="M17 3v3.6a2 2 0 0 1-.6 1.4L12 12l-4.4-4a2 2 0 0 1-.6-1.4V3"/>'
            '<path d="M17 21v-3.6a2 2 0 0 0-.6-1.4L12 12l-4.4 3.6a2 2 0 0 0-.6 1.4V21"/>'
        )
    else:
        body = '<circle cx="10.8" cy="10.8" r="6.6"/><path d="M15.7 15.7L20 20"/>'
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'
        f"{body}</svg>"
    )
    # 渲染 3x 物理像素后由 QIcon 缩放（与 _make_position_icon 同法，不设 DPR）
    render_px = max(48, int(px) * 3)
    pm = QPixmap(render_px, render_px)
    pm.fill(Qt.transparent)
    renderer = QSvgRenderer(svg.encode("utf-8"))
    painter = QPainter(pm)
    try:
        renderer.render(painter)
    finally:
        painter.end()
    icon = QIcon(pm)
    _NEW_CHAT_MENU_ICON_CACHE[key] = icon
    return icon

def _build_plugin_context_menu(parent, kind: str, card_id: str, plugin_name: str, dispatch):
    """构建插件条目右键菜单（侧栏行与插件扩展弹窗网格共用）。

    dispatch(handler) 在方位/弹出项 triggered 时立即调用（与旧行为一致，
    这两类动作不会重建触发源）；固定项不挂 triggered，由调用方在 exec_
    返回后按 handlers 分发——它会重建侧栏行，必须等菜单关闭。
    handlers 把 QAction 映射到 (动作, 参数)：
      ("position", container) / ("popout", card_id) / ("pin", plugin_name)。
    """
    menu = ActionMenu(parent)
    handlers = {}

    def _bind(action, handler):
        handlers[action] = handler
        if handler[0] != "pin":
            action.triggered.connect(lambda checked=False, h=handler: dispatch(h))

    bound_card = ""
    if kind == "sidebar":
        from ..ui_plugin_registry import UIPluginRegistry

        bound_card = UIPluginRegistry.get_instance().sidebar_card_id(card_id)
    if kind in ("card", "window") or bound_card:
        # 图标：2x2 方块，黑=卡片显示位置（下/左/右为半黑，替换=全黑）
        positions = (
            ("下", "bottom", {(0, 1), (1, 1)}),
            ("左", "left", {(0, 0), (0, 1)}),
            ("右", "right", {(1, 0), (1, 1)}),
            ("替换", "full", {(0, 0), (1, 0), (0, 1), (1, 1)}),
            ("输入框上方", "completion", {(0, 0), (1, 0)}),
        )
        for label, container, black_cells in positions:
            _bind(menu.addAction(_make_position_icon(black_cells), label), ("position", container))
        menu.addSeparator()
    if kind != "sidebar":
        _bind(menu.addAction(_make_popout_icon(), "弹出"), ("popout", card_id))
        menu.addSeparator()
    # 固定到常驻区（用户级，写 app_state）
    if plugin_name:
        is_pinned = plugin_name in _get_pinned()
        _bind(
            menu.addAction(
                FIF.UNPIN.icon() if is_pinned else FIF.PIN.icon(),
                "取消固定" if is_pinned else "固定到常驻区",
            ),
            ("pin", plugin_name),
        )
    return menu, handlers


class UIPluginRow(_SidebarRow):
    """TabPanel 中的 UI 插件行，固定图标和文本的相对位置。"""

    def __init__(
        self,
        title: str,
        icon: Optional[QIcon] = None,
        parent=None,
        plugin_name: str = "",
        card_id: str = "",
        kind: str = "card",
    ):
        super().__init__(parent)
        self.setAccessibleName(title)
        self._title = title  # 存储标题（收起态行级 tooltip 由调用方按此标题挂）
        self._plugin_name = plugin_name  # 存储插件名，主题刷新时重新获取图标
        self._entry_key: tuple[str, str, str, str, str | None] | None = None
        # 主题感知原始图标（get_icon 的 _ThemeIconEngine）。无 plugin_name 的
        # 行（如「插件扩展」入口）不能从插件配置重取，靠这份 QIcon 在明暗
        # 翻转时重新 pixmap 化——构造期 set_icon 已把 pixmap 固化进 QLabel，
        # 不重取就会一直显示首帧主题颜色。
        self._icon_source = icon
        self._card_id = card_id
        self._kind = kind  # "sidebar" | "card" | "window"（徽标按入口种类和 ID 匹配）
        self._icon_label = QLabel(self)
        self._icon_label.setFixedSize(scale_icon_size(18), scale_icon_size(18))
        # tooltip 统一挂整行（见 _setup_ui / refresh_ui_plugins），图标不再单独挂：
        # 全局 setToolTip monkey-patch 会给图标装独立 filter，父行再挂就成双 tooltip。
        # 收起态行几何仍覆盖图标，行级 filter 照样出提示。
        # 使用与 TabItem 同款的 _ElidedLabel，收起时自动省略文本
        self._title_label = _ElidedLabel(title, self)
        # _ElidedLabel 构造时按默认行为 setToolTip(全文)，全局 monkey-patch 会给它
        # 装独立 filter；行级 tooltip 已覆盖整行几何，标签再挂一份就是双 tooltip。
        # 清空 tooltip 后其 filter 的 Enter 分支读到空串不再弹（无须卸载 filter）。
        self._title_label.setToolTip("")
        # 行尾胶囊（插件经 metadata["sidebar_badge"] 声明，见 set_badge）：
        # 懒建，无声明时不占位。可显示文本、只显示圆点、自定义色。
        self._badge_label: Optional[QLabel] = None
        self._badge_spec = None  # ui_slots.SidebarBadge
        self._badge_text = ""
        self._compact = False  # 紧凑模式（侧边栏折叠态：只保留图标）
        self._compact_saved: Optional[dict] = None  # 紧凑态恢复现场

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 2 if _IS_MAC else 3, 6, 2 if _IS_MAC else 3)
        layout.setSpacing(10)
        self.setMinimumHeight(30)
        layout.addWidget(self._icon_label)
        layout.addWidget(self._title_label, 1)
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("uiPluginRow")
        self.set_icon(icon)
        # 不弹插件菜单，也不让事件冒泡到父级的会话菜单。
        self.setContextMenuPolicy(Qt.PreventContextMenu)
        # 初始应用字体和颜色，避免在 refresh_style() 被调用前显示默认 Qt 字体
        from ..utils.appearance import get_unified_font

        self._title_label.setFont(get_unified_font(13))
        self._title_label.setStyleSheet(f"color: {Colors.TEXT_PRIMARY}; {get_font_family_css()} {font_size_css(13)}")
        self._icon_label.setStyleSheet("background: transparent;")

    def set_icon(self, icon: Optional[QIcon]):
        self._icon_source = icon
        size = 18 if _IS_MAC and self._compact else scale_icon_size(18)
        self._icon_label.setFixedSize(size, size)
        pixmap = icon.pixmap(size, size) if icon is not None else QPixmap()
        if pixmap.isNull():
            # 插件发现或主题切换期间暂时取不到资源时，窄栏也必须有可见入口。
            pixmap = get_icon("插件扩展").pixmap(size, size)
        self._icon_label.setAlignment(Qt.AlignCenter)
        self._icon_label.setPixmap(pixmap)

    def set_docked(self, visible: bool):
        if self._selected == visible:
            return
        self._selected = visible
        self.setAccessibleDescription("已在左侧打开" if visible else "")
        self._refresh_tint(animate=not self._compact)

    def set_title(self, text: str):
        """改行文案（接管槽位按插件注册标题换字；不重建控件）"""
        text = str(text or "")
        if text == self._title:
            return
        self._title = text
        self.setAccessibleName(text)
        self._title_label.setText(text)

    def set_badge(self, badge=None):
        """设置行尾胶囊（None = 移除）

        参数是 ``ui_slots.SidebarBadge``（插件在注册 metadata 写
        ``sidebar_badge`` 后由 refresh_ui_plugins 解析传入）。只改 QLabel
        文本/样式，不重建行（签名短路不会因徽标变化失效）。
        紧凑态（侧栏折叠）下胶囊随标题一起隐藏：46px 窄条放不下。
        """
        if self._badge_spec == badge:
            return
        self._badge_spec = badge
        self._badge_text = badge.text if badge is not None and not badge.dot else ""
        if badge is None:
            if self._badge_label is not None:
                self._badge_label.setVisible(False)
            return
        if self._badge_label is None:
            self._badge_label = QLabel(self)
            self._badge_label.setObjectName("uiPluginRowBadge")
            self._badge_label.setAlignment(Qt.AlignCenter)
            # 标题 label 带 stretch=1，胶囊加在末尾即贴行右缘
            self.layout().addWidget(self._badge_label)
        if badge.dot:
            # 纯圆点：定宽定高 + 50% 圆角，不占文字宽度（尺寸不随字号缩放）
            size = 8
            self._badge_label.setFixedSize(size, size)
            self._badge_label.setText("")
        else:
            self._badge_label.setMinimumSize(22, 18)
            self._badge_label.setMaximumSize(16777215, 16777215)
            self._badge_label.setText(badge.text)
        self._badge_label.setToolTip(badge.tooltip or "")
        self._apply_badge_style()
        self._badge_label.setVisible(not self._compact)

    def _apply_badge_style(self):
        """胶囊样式（主题/字号变化时重刷；样式唯一来源 design_tokens）"""
        if self._badge_label is None:
            return
        spec = getattr(self, "_badge_spec", None)
        if spec is None:
            return
        set_style_sheet_if_changed(
            self._badge_label,
            get_sidebar_badge_style(
                spec.tone,
                dot=spec.dot,
                color=spec.color,
                bg=spec.bg,
                radius=4 if spec.dot else 9,
                font_px=scale_font_size(10),
            ),
        )

    def set_compact(self, compact: bool):
        """切换紧凑模式（侧边栏折叠态）：仅保留图标

        compact=True：保存恢复现场（标题可见性 + margins），隐藏标题，
            边距收紧为 (4,4,4,4)（折叠态窄条下只显示 icon）；
        compact=False：按保存的现场恢复。
        幂等：相同状态重复调用直接返回。
        """
        if self._compact == compact:
            return
        self._compact = compact
        if _IS_MAC:
            self.setMinimumHeight(34 if compact else 30)
            self.set_icon(self._icon_source)
        if compact:
            self._refresh_tint(animate=False)
            self._compact_saved = {
                "title_visible": not self._title_label.isHidden(),
                "margins": self.layout().getContentsMargins(),
            }
            self._title_label.setVisible(False)
            if self._badge_label is not None:
                self._badge_label.setVisible(False)
            # 折叠 rail 图标轴：行宽即 rail 宽，图标水平居中（内边距归零，
            # 仅留给上下的 4px）。不居中时 16px 图标贴左 4px，整列在 56 宽里
            # 偏左 18px，和其他已居中的行错开。
            self.layout().setContentsMargins(0, 4, 0, 4)
            self.layout().setAlignment(self._icon_label, Qt.AlignHCenter)
        else:
            saved = self._compact_saved or {}
            self._title_label.setVisible(bool(saved.get("title_visible", True)))
            if self._badge_label is not None:
                self._badge_label.setVisible(self._badge_spec is not None)
            self.layout().setAlignment(self._icon_label, Qt.Alignment())
            if "margins" in saved:
                self.layout().setContentsMargins(*saved["margins"])
            self._compact_saved = None
        self.update()

    def refresh_style(self):
        """刷新主题样式：字体 + 颜色 + 主题相关图标

        [PERF] 三个短路：字体同值不 setFont（fontChange 会触发布局重算）、
        QSS 同串不重设（setStyleSheet 恒 repolish）、图标仅在明暗模式翻转时
        重取（QIcon(路径) + set_icon 每次都是新的 pixmap 链，纯色切换下图标
        不变）。插件行数量 = 已装插件数，主题刷新会逐行走一遍。
        """
        from ..utils.appearance import get_unified_font

        # 应用系统字体（避免 stylesheet 继承问题）
        _tf = get_unified_font(13)
        if self._title_label.font() != _tf:
            self._title_label.setFont(_tf)
        set_style_sheet_if_changed(
            self._title_label, f"color: {Colors.TEXT_PRIMARY}; {get_font_family_css()} {font_size_css(13)}"
        )
        set_style_sheet_if_changed(self._icon_label, "background: transparent;")
        self._apply_badge_style()
        # 重新获取主题相关图标（浅/深色主题图标不同）——仅明暗模式确实翻转时
        _is_dark = isDarkTheme()
        if getattr(self, "_icon_theme_is_dark", None) != _is_dark:
            self._icon_theme_is_dark = _is_dark
            if self._icon_source is None or self._icon_source.isNull():
                self.set_icon(None)
            if self._plugin_name:
                try:
                    from ..dependencies import plugin_catalog

                    pm = plugin_catalog
                    plugin = pm.get_plugin(self._plugin_name)
                    icon_config = getattr(plugin, "icon_config", None) if plugin else None
                    icon_path = icon_config.get("dark" if _is_dark else "light") if icon_config else None
                    if icon_path:
                        self.set_icon(QIcon(str(icon_path)))
                except Exception:
                    pass
            elif self._icon_source is not None:
                # 无插件名的入口行：重走一次 pixmap，让 _ThemeIconEngine 按
                # 新主题取色（QIcon 缓存键含主题，不会拿到旧图）。
                self.set_icon(self._icon_source)

    def enable_entry_drag(self, callback):
        from .cards.card_dock_handle import PluginEntryHold

        self._entry_hold = PluginEntryHold(self)
        self._entry_drag = callback
        self._entry_press = None
        self.setFocusPolicy(Qt.TabFocus)

    def _start_entry_drag(self, point):
        self._entry_press = None
        self._entry_drag(point)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            hold = getattr(self, "_entry_hold", None)
            if hold is None:
                self.clicked.emit()
            else:
                self._entry_press = event.globalPos()
                hold.press(self._entry_press, self._start_entry_drag)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if getattr(self, "_entry_press", None) is not None:
            self._entry_hold.move(event.globalPos())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        hold = getattr(self, "_entry_hold", None)
        if hold is not None and event.button() == Qt.LeftButton:
            hold.cancel()
            click = self._entry_press is not None and self.rect().contains(event.pos())
            self._entry_press = None
            event.accept()
            if click:
                self.clicked.emit()
            return
        super().mouseReleaseEvent(event)

    def hideEvent(self, event):
        if (hold := getattr(self, "_entry_hold", None)) is not None:
            hold.cancel()
            self._entry_press = None
        super().hideEvent(event)


class TabPanel(QWidget):
    """左侧 Tab 列表面板"""

    tabSelected = pyqtSignal(int)  # 选中 Tab 索引
    tabCloseRequested = pyqtSignal(int)  # 关闭 Tab 索引
    tabBranchRequested = pyqtSignal(int)  # 分支窗口 Tab 索引
    tabSwitchSessionRequested = pyqtSignal(int)  # 切换会话（跳转 Tab + 打开历史会话）Tab 索引
    newTabRequested = pyqtSignal()  # 新建 Tab
    newTempTabRequested = pyqtSignal()  # 新建临时对话页（页内会话不落盘、不进历史）
    sidebarToggled = pyqtSignal(bool)  # 侧边栏收起(true)/展开(false)
    teamMembersChanged = pyqtSignal()  # 成员变化或抽屉显隐切换
    teamCloseRequested = pyqtSignal(str)  # 关闭整个团队（传 team_id）
    teamAddMemberRequested = pyqtSignal(str)  # 团队框"快速新建成员"按钮（传 team_id，可重复角色）
    teamNewTaskRequested = pyqtSignal(str)  # 团队框"新建任务"按钮（传 team_id：全员新会话 + 新 run_id）
    newSessionInWorkspaceRequested = pyqtSignal(str, str)  # 工作区树：在 项目 + 工作树 下新建对话页
    openSessionRecordRequested = pyqtSignal(object)  # 工作区树：打开历史会话（轻量会话记录 dict）
    newProjectRequested = pyqtSignal()  # 工作区树：标题行「+」新建项目（选文件夹流程）
    projectFoldersDropped = pyqtSignal(list)

    def __init__(self, parent=None, *, defer_content=False):
        super().__init__(parent)
        self._items: list[TabItem | _TabState] = []
        self._animated_icons: set[_TabProjectIcon] = set()
        self._native_layout_pending = False
        self._active_index: int = -1
        # 活动会话行身份：与 _items 同长、按 index 对齐（单窗口化后每行=活动会话条上的
        # 一条会话，不能再用 host._windows 下标推会话）。add_tab 写入、remove_tab 弹出。
        self._item_sids: List[str] = []
        # 团队 ID 与会话行同长，移除中间行时只移动列表后缀，无需逐项重建字典。
        self._team_ids: list[str] = []
        self._team_groups: Dict[str, "QFrame"] = {}
        # 折叠偏好随团队沿用到输入框抽屉；侧栏始终只显示团队入口。
        self._team_collapsed_states: Dict[str, bool] = {}
        self._team_collapse_save_timer: Optional[QTimer] = None
        try:
            _saved_collapsed = base_state.get("team_groups_collapsed", {})
        except Exception:
            _saved_collapsed = {}
        if isinstance(_saved_collapsed, dict):
            self._team_collapsed_states = {str(k): bool(v) for k, v in _saved_collapsed.items()}
        self._plugin_infos: list[tuple[str, str, str, str, int]] = []  # (kind, key, title, plugin_name, priority)
        self._system_plugin_layout: Optional[QVBoxLayout] = None
        self._system_plugin_buttons: list[UIPluginRow] = []
        self._custom_plugin_entries: list[tuple] = []  # 弹窗数据（kind, key, title, plugin_name, is_card）
        # 接管内置「插件扩展」入口的 sidebar 项（None/无 on_click = 走内置弹窗）
        self._custom_entry_takeover = None
        self._sidebar_items_snapshot: list = []
        self._personal_account_row: Optional[PersonalAccountRow] = None
        self._anim_clock = QElapsedTimer()
        self._anim_phase: float = 0.0  # 彩虹动画相位
        self._question_phase: float = 0.0  # question 脉动相位（独立，避免与彩虹冲突）
        self._anim_timer: Optional[QTimer] = None  # 有 tab 流式/question 时启动
        self._streaming_count: int = 0  # 当前流式 tab 计数
        self._error_count: int = 0  # 当前报错 tab 计数（报错红流同样需要动画驱动）
        self._question_count: int = 0  # 当前 question 状态 tab 计数
        self._unread_count: int = 0  # 未读滞留 tab 计数（蓝闪同样要动画驱动）
        self._is_resizing: bool = False  # resize 活跃态，用于节流动画/绘制
        # ★★ 拖拽会话标记：用户正按住 splitter 把手拖动。
        #   置位期间 resizeEvent **不得** emit sidebarToggled —— 否则宽度每跨过一次
        #   阈值就启动一次 200ms 折叠/展开动画，而用户的手还在拖，动画与拖拽同时
        #   写 QSplitter.setSizes 互相打断 = 抖动（实测复现：拖到 149px 触发折叠，
        #   动画收窄途中 Qt 每帧仍按用户拖拽位置回写宽度，两者对打）。
        #   拖拽期只做"UI 形态实时跟随"（文字/胶囊即时切换，无延迟感），
        #   真正落定交给松手后宿主 _on_splitter_idle 一次性处理。
        self._dragging_splitter: bool = False
        self._collapsed: bool = False  # 侧边栏收起状态
        # 挤压折叠标记：非用户主动（窗口 resize / 覆盖层 relayout 压缩）导致
        # 自动折叠。用于空间恢复后管理器自动展开（区别于按钮手动折叠 / 手动
        # 拖拽把手折叠——手动折叠不自动展开）。
        self._collapsed_by_squeeze: bool = False
        # ── 宽度常量：统一从 tab_manager_window 单一真源引用（禁止裸数字）──
        # ★★ 坐标系：本类 resizeEvent 里比较的是 self.width()（**content 宽**，
        #   = frame 宽 − 14），因此这里的阈值必须是 content 口径。此前误用 frame
        #   域的 _EXPANDED_MIN_FRAME_WIDTH 直接比较，等价于把折叠线抬高 14px、
        #   把滞回区撑到 24px → 用户拉宽到 188px（content 174，视觉已完全够用）
        #   仍是折叠态。禁止再跨坐标系赋值。
        # _collapsed_min_width：收起态 content 宽（仅容纳图标条）
        # _auto_collapse_width：折叠线（content 宽），低于即自动折叠
        # _auto_expand_width：展开线（content 宽）= 折叠线 + 滞回区
        from .tab_manager_window import (
            _COLLAPSED_PANEL_WIDTH,
            _EXPANDED_MIN_CONTENT_WIDTH,
            _HYSTERESIS_WIDTH,
        )

        self._collapsed_min_width: int = _COLLAPSED_PANEL_WIDTH
        self._auto_collapse_width: int = _EXPANDED_MIN_CONTENT_WIDTH
        self._auto_expand_width: int = _EXPANDED_MIN_CONTENT_WIDTH + _HYSTERESIS_WIDTH
        self._animating: bool = False  # 侧边栏宽度动画进行中（抑制 resizeEvent 自动展开/折叠）
        # ★ left 卡片占位期抑制（嵌入 sidebarSplitter 模式）：卡片打开时 TabPanel
        #   与卡片区共享同一 splitter，用户拖内部分隔条会让本面板宽度跨过折叠线，
        #   若照常触发自治折叠/展开 → 宿主把整个 frame 压到 60px → 卡片区被压成
        #   细条（实测坍缩为 19px）。该期间折叠态由宿主编排独占（卡片打开时面板
        #   恒为收起窄条，除非用户拖内把手把它拉宽），本面板不自作主张。
        #   由 TabManagerWindow 在卡片显隐时置位/复位。
        self._left_card_present: bool = False
        # 窗口 resize / relayout 过渡期抑制自动折叠：几何瞬变（_force_relayout
        # 重算、最大化/还原）会把左面板瞬时压到折叠阈值以下，若 resizeEvent
        # 据此折叠会误判为"用户拖窄"。由 TabManagerWindow 在 resize 周期开始
        # 时置 True、几何收拢后置 False，之后改由 _evaluate_squeeze_collapse
        # 按稳定后的最终宽度统一判定。
        self._auto_collapse_suppressed: bool = False
        # ── 对话页显示模式（列表 / 工作区树）──
        self._mode: str = PANEL_MODE_LIST
        self._tree_scroll: Optional[QScrollArea] = None
        self._tree_widget: Optional[WorkspaceTree] = None
        # 标题栏常驻 tab 配套的插件列表，惰性挂载到会话列表区域。
        self._titlebar_list_host: Optional[QWidget] = None
        self._titlebar_list_widgets: Dict[str, QWidget] = {}
        self._titlebar_list_infos: Dict[str, Any] = {}
        self._active_titlebar_list_id: Optional[str] = None
        self._tree_snapshot = None  # 树节点签名，用于跳过无变化的重建
        self._plugin_divider: Optional[_InsetHLine] = None  # 常驻区 pin ↔ 非 pin 的分隔线（重建时重建）
        self._tab_divider: Optional[_InsetHLine] = None  # 顶部 tab 栏 ↔ 插件栏的分隔线（随 tab 挂载）
        self._setup_ui(defer_content=defer_content)

    def _refresh_divider_styles(self):
        """主题/字体刷新入口：分隔线自绘实时读 DIVIDER_COLOR，只需重绘。"""
        for sep in (
            getattr(self, "_separator", None),
            getattr(self, "_plugin_separator_2", None),
            getattr(self, "_plugin_divider", None),
            getattr(self, "_tab_divider", None),
        ):
            if sep is not None:
                sep.update()

    def _setup_ui(self, *, defer_content=False):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ── 顶部品牌区已移除 ──
        # 原「DriFox + 版本号 + 侧栏折叠按钮 + 分隔线」整块上移到窗口标题栏
        # （CustomTitleBar 左区）。TabPanel 首行直接是系统 UI 插件区，
        # 侧栏折叠改由标题栏按钮驱动（sidebar_toggle_requested → _toggle_sidebar）。

        # ── 系统 UI 插件（常驻显示，无滚动） ──
        self._system_plugin_section = QWidget(self)
        system_plugin_layout = QVBoxLayout(self._system_plugin_section)
        system_plugin_layout.setContentsMargins(3, 3, 5, 5)
        system_plugin_layout.setSpacing(2)
        self._system_plugin_layout = system_plugin_layout
        self._system_plugin_section.setStyleSheet("background: transparent;")
        self._system_plugin_section.setVisible(False)
        layout.addWidget(self._system_plugin_section)

        # ── 自定义 UI 插件：单行入口 + 弹窗（旧实现是折叠头 + 内嵌滚动列表）──
        # 列表搬进弹窗（网格，见 _PluginGridMenu）：侧栏只占一行，与系统插件
        # 行同构，展开侧栏时不再把下方会话列表整体往下顶。
        self._custom_plugin_card = QFrame(self)
        self._custom_plugin_card.setObjectName("customPluginCard")
        card_layout = QVBoxLayout(self._custom_plugin_card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)
        self._custom_plugin_card.setVisible(False)
        layout.addWidget(self._custom_plugin_card)

        # 复用系统插件行的字号、颜色、行高、缩进和紧凑态。
        self._custom_plugin_row = UIPluginRow(
            "插件扩展",
            get_icon("插件扩展"),
            self._custom_plugin_card,
            kind="sidebar",
        )
        self._custom_plugin_row.clicked.connect(self._on_custom_entry_clicked)
        self._custom_plugin_row.enable_entry_drag(self._start_custom_entry_drag)
        self._custom_plugin_badge = QLabel("0", self._custom_plugin_row)
        self._custom_plugin_badge.setObjectName("customPluginBadge")
        self._custom_plugin_badge.setAlignment(Qt.AlignCenter)
        self._custom_plugin_badge.setMinimumSize(22, 18)
        self._custom_plugin_row.layout().addWidget(self._custom_plugin_badge)
        card_layout.addWidget(self._custom_plugin_row)
        install_hover_tooltip(self._custom_plugin_row, "插件扩展")

        self._apply_custom_card_style()

        # ── 分隔线：UI 插件区域 ↔ 新建标签页（左右内缩 14px）──
        self._plugin_separator_2 = _InsetHLine(self, top=0, bottom=2, inset=14)
        self._plugin_separator_2.setVisible(False)
        layout.addWidget(self._plugin_separator_2)

        # ── 顶部：「新建对话」行（复用插件行 uiPluginRow 布局惯例）──
        # 历史页可用时行尾显示搜索按钮：点击打开、再点收起（旧三点菜单已移除）。
        # 收起态隐藏文案与搜索按钮，只留 icon（46px 窄条容不下）。
        # ★ 分支入口已迁移到助手消息卡片页脚（用户可在任意一条消息处分支）。
        self._top_bar = QWidget(self)
        top_layout = QHBoxLayout(self._top_bar)
        # 新建对话与上方插件行共用左右留白。
        top_layout.setContentsMargins(3, 6, 5, 8)
        top_layout.setSpacing(4)

        self._new_chat_row = _SidebarRow(self._top_bar)
        self._new_chat_row.setObjectName("uiPluginRow")
        self._new_chat_row.setAccessibleName("新建对话")
        self._new_chat_row.clicked.connect(self.newTabRequested)
        self._new_chat_row.setCursor(Qt.PointingHandCursor)
        new_row_layout = QHBoxLayout(self._new_chat_row)
        new_row_layout.setContentsMargins(8, 0, 6, 0)
        new_row_layout.setSpacing(10)
        self._new_chat_row.setMinimumHeight(38)
        self._new_chat_icon = QLabel(self._new_chat_row)
        self._new_chat_icon.setFixedSize(scale_icon_size(16), scale_icon_size(16))
        self._new_chat_icon.setStyleSheet("background: transparent;")
        new_row_layout.addWidget(self._new_chat_icon)
        self._new_chat_label = _ElidedLabel("新建对话", self._new_chat_row)
        new_row_layout.addWidget(self._new_chat_label, 1)
        self._history_search_btn = QPushButton(self._new_chat_row)
        self._history_search_btn.setAccessibleName("搜索会话")
        self._history_search_btn.setFixedSize(26, 26)
        self._history_search_btn.setStyleSheet(get_icon_button_style())
        self._history_search_btn.setCursor(Qt.PointingHandCursor)
        self._history_search_btn.clicked.connect(self._open_history_search)
        self._history_search_btn.hide()
        self._history_search_btn.installEventFilter(self)
        new_row_layout.addWidget(self._history_search_btn)
        self._new_chat_row.mousePressEvent = self._on_new_chat_row_clicked
        top_layout.addWidget(self._new_chat_row, 1)
        self._update_new_chat_icon()
        # 项目统一 hover tooltip（禁用 Qt 原生样式）。只挂行级一份：
        # filter 覆盖整行几何（含 icon/搜索按钮），子控件穿越不闪断；
        # 子控件再单独挂会造成同屏双 tooltip 叠加。
        install_hover_tooltip(self._new_chat_row, "新建对话")

        layout.addWidget(self._top_bar)
        # ── 中间：Tab 列表 ──
        self._scroll_area = QScrollArea(self)
        self._scroll_area.setWidgetResizable(True)
        install_fast_wheel(self._scroll_area)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll_area.setFrameShape(QFrame.NoFrame)
        # QScrollArea viewport 在 Windows 上默认可能为白色，需显式透明；
        # 滚动条样式与项目其他列表保持一致（get_unified_scrollbar_style）
        self._scroll_area.setStyleSheet(
            f"""
            QScrollArea {{
                background: transparent;
                border: none;
            }}
            QScrollArea > QWidget > QWidget {{
                background: transparent;
            }}
            {get_unified_scrollbar_style(6)}
            """
        )
        self._scroll_area.viewport().setStyleSheet("background: transparent;")

        self._list_widget = QWidget()
        self._list_widget.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_widget)
        # 左 0：tab 行 hover/选中块左缘与上方菜单行对齐（都从 frame padding 6px 处起）；
        # 原左 2 叠 frame 6 = 8px，用户感知「对话列表外部 pad 太多」。右 6 与左侧同拍
        # （此前右 2，行块右缘距边栏右缘 6px，视觉比左侧窄）
        self._list_layout.setContentsMargins(0, 0, 6, 0)
        self._list_layout.setSpacing(2)
        self._list_layout.addStretch()
        self._scroll_area.setWidget(self._list_widget)
        self._apply_scroll_surface(self._list_widget)
        layout.addWidget(self._scroll_area, 1)

        # ── 中间：历史会话 Web 页（history-manager 插件提供）──
        # 侧栏列表区由历史会话插件的 Web 页面承载（项目树 / 置顶 / 历史会话），
        # 替换原生 tab 列表；页面实例经 HistoryService.create_page 创建（与
        # 浮动卡共用同一页面类）。插件未加载 / 被禁用时回落原生 tab 列表。
        self._history_host = QWidget(self)
        self._history_host.setObjectName("historyWebHost")
        self._history_host.setStyleSheet("background: transparent;")
        from .tab_manager_window import _DockRevealLayout

        self._history_layout = _DockRevealLayout(self._history_host)
        self._history_layout.setContentsMargins(0, 0, 0, 0)
        self._history_layout.setSpacing(0)
        self._history_page = None
        self._history_host.setVisible(False)
        layout.addWidget(self._history_host, 1)

        # ── 中间（树模式）：工作区树 项目 → 工作树 → 会话 ──
        # 与列表区并列，靠 setVisible 切换。TabItem / 团队框不需要手动搬运：
        # QLayout.addWidget 会自动 reparent，两个重建函数各摆各的容器。
        self._tree_scroll = QScrollArea(self)
        self._tree_scroll.setWidgetResizable(True)
        install_fast_wheel(self._tree_scroll)
        self._tree_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._tree_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._tree_scroll.setFrameShape(QFrame.NoFrame)
        self._tree_scroll.setStyleSheet(
            f"""
            QScrollArea {{
                background: transparent;
                border: none;
            }}
            QScrollArea > QWidget > QWidget {{
                background: transparent;
            }}
            {get_unified_scrollbar_style(6)}
            """
        )
        self._tree_scroll.viewport().setStyleSheet("background: transparent;")
        self._tree_widget = WorkspaceTree(self._tree_scroll)
        self._tree_widget.setStyleSheet("background: transparent;")
        self._tree_widget.newSessionRequested.connect(self.newSessionInWorkspaceRequested)
        self._tree_widget.openSessionRequested.connect(self.openSessionRecordRequested)
        self._tree_widget.pinSessionRequested.connect(self._on_tree_pin_session)
        self._tree_widget.expansionChanged.connect(self._on_tree_expansion_changed)
        # 「工作区」标题行（树模式专属）：右侧「+」新建项目
        self._tree_header = QWidget(self)
        self._tree_header.setStyleSheet("background: transparent;")
        _tree_header_layout = QHBoxLayout(self._tree_header)
        _tree_header_layout.setContentsMargins(6, 2, 6, 2)
        _tree_header_layout.setSpacing(4)
        self._tree_header_label = QLabel("工作区", self._tree_header)
        self._tree_header_label.setStyleSheet("background: transparent;")
        _tree_header_layout.addWidget(self._tree_header_label)
        _tree_header_layout.addStretch(1)
        self._tree_new_project_btn = TransparentToolButton(self._tree_header)
        self._tree_new_project_btn.setIcon(FIF.ADD)
        self._tree_new_project_btn.setFixedSize(20, 20)
        self._tree_new_project_btn.setCursor(Qt.PointingHandCursor)
        self._tree_new_project_btn.setToolTip("新建项目（可选择多个工作区）")
        self._tree_new_project_btn.clicked.connect(lambda *_a: self.newProjectRequested.emit())
        _tree_header_layout.addWidget(self._tree_new_project_btn)
        layout.addWidget(self._tree_header)
        self._refresh_tree_header_style()
        self._tree_header.setVisible(False)
        self._tree_scroll.setWidget(self._tree_widget)
        self._apply_scroll_surface(self._tree_widget)
        self._tree_scroll.setVisible(False)
        layout.addWidget(self._tree_scroll, 1)

        # 只接收历史列表的投放，保留插件自带列表、导航和账户栏的交互。
        self._project_drop_targets = (self._history_host, self._scroll_area.viewport(), self._tree_scroll.viewport())
        for target in self._project_drop_targets:
            target.setAcceptDrops(True)
            target.installEventFilter(self)

        # ── 标题栏 tab 配套列表区域 ──
        # 与原生会话列表 / 工作区树共用同一块伸缩空间，保留上方「新建对话」
        # 与下方账户栏。插件列表自行决定内容和滚动策略。
        self._titlebar_list_host = QWidget(self)
        self._titlebar_list_host.setObjectName("titlebarListHost")
        self._titlebar_list_host.setStyleSheet("background: transparent;")
        _titlebar_list_layout = QVBoxLayout(self._titlebar_list_host)
        _titlebar_list_layout.setContentsMargins(0, 0, 0, 0)
        _titlebar_list_layout.setSpacing(0)
        self._list_expand_button = QToolButton(self._titlebar_list_host)
        self._list_expand_button.setAutoRaise(True)
        self._list_expand_button.setCursor(Qt.PointingHandCursor)
        self._list_expand_button.setFixedSize(32, 32)
        self._list_expand_button.clicked.connect(self._expand_titlebar_list)
        _titlebar_list_layout.addWidget(self._list_expand_button, 0, Qt.AlignHCenter | Qt.AlignTop)
        self._list_expand_button.hide()
        self._titlebar_list_host.setVisible(False)
        layout.addWidget(self._titlebar_list_host, 1)

        # ── 分隔线（左右内缩 14px）──
        self._separator = _InsetHLine(self, inset=14)
        layout.addWidget(self._separator)

        # ── 底部：个人 账户（头像/名称右侧为 ⚙ 设置按钮） ──
        self._personal_account_row = PersonalAccountRow(self)
        layout.addWidget(self._personal_account_row)

        self._apply_platform_compact_style(False)

        # 顶部行样式（标题颜色/字体、图标尺寸）首帧应用
        self._refresh_top_bar_style()

        # ── 恢复上次选择的显示模式与树折叠态 ──
        try:
            cfg = base_settings()
            saved_mode = cfg.tab_panel_mode.value
            saved_expansion = base_state.get("workspace_tree_expansion", {})
        except Exception:
            saved_mode, saved_expansion = PANEL_MODE_LIST, {}
        self._mode = PANEL_MODE_TREE if saved_mode == PANEL_MODE_TREE else PANEL_MODE_LIST
        if self._tree_widget is not None and isinstance(saved_expansion, dict):
            self._tree_widget.set_expansion_state(saved_expansion)
        # ⚠️ 首帧只切可见性，内容延后一轮事件循环再构建：
        # TabPanel 是在 TabManagerWindow.__init__ 里 new 出来的，此刻宿主的
        # _tab_panel 还没赋值，而树要去问 host.get_current_window()（内部读
        # self._tab_panel.active_index）→ 直接 AttributeError 崩在启动路径上。
        if not defer_content:
            self._apply_mode_visibility(rebuild=False)
            QTimer.singleShot(0, self._rebuild_layout)

    def resizeEvent(self, event):
        """手动拖拽 splitter 把手时自动折叠/展开

        展开态：拖拽把手把面板收窄到 _auto_collapse_width 以下 → 自动折叠
        为图标条（宽度由 TabManagerWindow 动画平滑收到收起宽度）。
        收起态：拖拽把手拉开超过 _auto_expand_width → 自动切回展开态。
        宽度动画进行中（_animating=True）跳过：动画里宽度会经过
        阈值区间，若在此触发会与动画互相打断。

        ★★ 坐标系：本方法比较的 self.width() 是 **content 宽**（TabPanel 自身
        宽度 = #tabFrame 宽 − _FRAME_PADDING_X），因此 _auto_collapse_width /
        _auto_expand_width 都必须是 content 口径（见 __init__ 注释）。
        默认值：折叠线 150、展开线 156（滞回区 6px，仅吸收手抖/量化误差）。
        滞回区不可放大：用户拉宽是连续动作，滞回区一大就变成"明显拉宽了却
        仍是折叠态"（实测把滞回区撑到 20px+ 即复现此手感问题）。
        """
        super().resizeEvent(event)
        # 窗口 resize / relayout 过渡期：宽度是瞬时中间值，不代表用户意图，
        # 跳过自动折叠/展开。几何收拢完成后由 TabManagerWindow 按最终宽度
        # 统一判定（_evaluate_squeeze_collapse），避免最大化/还原等几何瞬变
        # 被误判成"用户把面板拖窄"。
        # 插件开合动画的中间宽度不代表用户拖动，不能据此改变按钮下一次的操作。
        if self._auto_collapse_suppressed or self._animating:
            return
        # ★ left 卡片占位期（卡片打开，与卡片区共享 sidebarSplitter）+
        #   ★★ 拖拽期：只跟随 UI 形态，绝不 emit。
        #   共同语义：折叠态与宽度落定由宿主编排（占位期）或等松手（拖拽期）
        #   处理，此处按滞回阈值即时切换紧凑/展开形态。
        #
        #   占位期为何也走形态自治：卡片打开时宿主把本面板置收起态，用户拖
        #   内部分隔条拉宽本面板是明确意图（想看 tab 列表）——若此处只按
        #   _collapsed 同步形态（旧实现），面板永远停在图标条，表现为
        #   「内部拉动 tab 无法退出折叠模式」（用户反馈 bug）。
        #   但 emit 仍必须禁止：占位期 emit 会让宿主把 frame 压到面板收起宽，
        #   卡片区被连带压成细条（坍缩）。形态自治 + 不发信号 = 两全。
        if self._left_card_present or self._dragging_splitter:
            # ★ 滞回区正确语义：**进入方向决定保持态**，而不是各自单向判定。
            #   已折叠 → 只有越过展开线才转展开（滞回区内保持折叠）；
            #   已展开 → 只有跌破折叠线才转折叠（滞回区内保持展开）。
            #   此前写成 "want = w < 折叠线；若已折叠且 w >= 展开线则 False"，
            #   等价于折叠态在滞回区内直接判成展开（153 落在 150~156 之间时
            #   已折叠仍被翻开）→ 拖拽微抖即来回跳变。
            if self._collapsed:
                want_collapsed = self.width() < self._auto_expand_width
            else:
                want_collapsed = self.width() < self._auto_collapse_width
            if want_collapsed != self._collapsed:
                self._collapsed = want_collapsed
                self._update_toggle_button(switch_ui=True)
            return
        # ★ 时序纪律：本方法内"改状态"与"发信号"必须成对完成，禁止在
        # emit 之前 return。此前用 QTimer.singleShot(0, emit) 延后发射，
        # 副作用是本次 resize 已把 _collapsed 改成新值并写入标记，而宿主
        # 要下一轮事件循环才收到通知 —— 中间若再来一次 resize，判定依据的
        # 宽度与已改的状态是错位的（抖动/回弹来源之一）。改为同步 emit：
        # _on_sidebar_toggled 内部走动画（不嵌套 setSizes），无重入风险。
        #
        # 拖窄自动折叠（展开态 → 收起态）
        if not self._collapsed and not self._animating and self.width() < self._auto_collapse_width:
            self._collapsed = True
            # 宽度变化触发的折叠：可能是窗口 resize / 覆盖层 relayout 挤压（意外），
            # 也可能是用户拖拽把手主动收窄（有意）。无法从单次 resize 区分，
            # 统一标记为"宽度驱动折叠"，管理器在空间恢复时据此决定是否自动展开；
            # 手动拖拽把手会在 splitterMoved 中清除该标记（尊重手动意图）。
            self._collapsed_by_squeeze = True
            self._update_toggle_button()
            self.sidebarToggled.emit(True)
            return
        # 拖宽自动展开（收起态 → 展开态）：阈值高于折叠阈值形成滞回区，
        # 折叠后拖拽抖动（宽度回到折叠线与展开线之间）不得再次展开，消除回弹。
        # 不区分折叠来源（手动/挤压）：任何收起态下拉宽超过滞回区即退出折叠，
        # 与窗口拉宽路径(_maybe_auto_expand_after_squeeze)行为一致——用户把
        # 面板/窗口拉宽即视为想要展开。手动拖把手拉开由 splitterMoved 显式处理。
        if self._collapsed and not self._animating and self.width() >= self._auto_expand_width:
            self._collapsed = False
            self._collapsed_by_squeeze = False
            self._update_toggle_button()
            self.sidebarToggled.emit(False)

    def refresh_ui_plugins(self):
        """刷新 Tab 模式顶部的 UI 插件按钮列表

        数据源（Phase D）：
        1. 独立侧边栏项（UIPluginRegistry.get_sidebar_items()）——与 floating card 解耦
        2. 存量 floating card（container="left"）——兼容派生；若插件已注册
           独立 sidebar 项，则以 sidebar 为准（避免同一插件重复渲染两行）

        系统 UI 插件（plugins/ 目录下自带）→ 常驻显示，无滚动。
        自定义 UI 插件（~/.drifox/plugins/ 用户安装）→ 默认折叠，展开后可滚轮滚动。
        """
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            sidebar_items = UIPluginRegistry.get_instance().get_sidebar_items()
        except Exception:
            sidebar_items = []

        from ..dependencies import plugin_catalog

        pm = plugin_catalog

        # 用户固定（pin）：优先级最高，固定项置常驻区顶部
        # 条目采集/分组/排序与能力池 plugin.entries 共用同一实现（registries/sidebar_entries）
        snapshot = _collect_sidebar_entries(pm)
        pinned = set(snapshot["pinned"])
        # 统一条目：(kind, key, title, plugin_name, priority)；kind ∈ {"sidebar", "card", "window"}
        system_infos: list[tuple[str, str, str, str, int]] = [
            (e["kind"], e["key"], e["title"], e["plugin_name"], e["priority"]) for e in snapshot["system"]
        ]
        custom_infos: list[tuple[str, str, str, str, int]] = [
            (e["kind"], e["key"], e["title"], e["plugin_name"], e["priority"]) for e in snapshot["custom"]
        ]
        # 行尾胶囊：{(kind, key): SidebarBadge}。插件在注册 metadata 写
        # sidebar_badge 声明（FloatingCardInfo / WindowInfo / SidebarItemInfo 均可）。
        badges: dict[tuple[str, str], object] = {
            (e["kind"], e["key"]): e["badge"] for e in snapshot["entries"] if e["badge"] is not None
        }
        self._plugin_infos = system_infos + custom_infos

        # 热重载可只替换回调。即使外观和排序都没变，点击也要读取最新注册项。
        self._sidebar_items_snapshot = list(sidebar_items)
        # 内置「插件扩展」入口的接管同步（同上：纯局部状态，不进重建签名）
        self._apply_custom_entry_takeover(
            pm, (snapshot.get("replacements") or {}).get(_BUILTIN_ENTRY_CUSTOM_PLUGINS), sidebar_items
        )

        # 历史插件隐藏了自己的入口，延迟注册、热重载和卸载都可能不改变按钮签名。
        self._sync_history_list()
        if self._native_layout_pending and self._native_rows_active():
            self._rebuild_layout()
        icon_paths = tuple(self._plugin_icon_path(pm, e[3]) for e in self._plugin_infos)
        signature = (tuple(system_infos), tuple(custom_infos), tuple(sorted(pinned)), icon_paths)
        if (
            signature == getattr(self, "_ui_plugins_signature", None)
            and len(self._system_plugin_buttons) == len(system_infos)
            and self._plugin_rows_alive()
        ):
            self._apply_plugin_badges(badges)
            return
        self._ui_plugins_signature = signature

        # 固定、更改顺序和热加载只调整受影响的入口。相同的行保留信号、提示和悬停进度。
        reusable = {}
        while self._system_plugin_layout.count():
            widget = self._system_plugin_layout.takeAt(0).widget()
            if widget is None:
                continue
            identity = getattr(widget, "_entry_key", None)
            if identity is not None and identity not in reusable:
                reusable[identity] = widget
            else:
                widget.hide()
                widget.deleteLater()
        self._system_plugin_buttons = []
        self._plugin_divider = None
        seen_pinned_row = False
        for (kind, key, title, plugin_name, _priority), icon_path in zip(system_infos, icon_paths):
            identity = (kind, key, title, plugin_name, icon_path)
            row = reusable.pop(identity, None)
            if row is None:
                try:
                    row = self._create_plugin_entry(pm, kind, key, title, plugin_name)
                except Exception as exc:
                    logger.warning(f"[refresh_ui_plugins] 跳过异常插件 {plugin_name}: {exc}")
                    continue
                row._entry_key = identity
            # 只在确实有两种可见入口时插分隔线。
            if self._plugin_divider is None and seen_pinned_row and plugin_name not in pinned:
                self._plugin_divider = _InsetHLine(self._system_plugin_section, top=4, bottom=2, inset=11)
                self._system_plugin_layout.addWidget(self._plugin_divider)
            self._system_plugin_layout.addWidget(row)
            self._system_plugin_buttons.append(row)
            if plugin_name in pinned:
                seen_pinned_row = True
        for row in reusable.values():
            row.hide()
            row.deleteLater()

        # 固定只在侧栏增加快捷入口。保留扩展入口、计数和内置弹窗中的取消固定操作。
        hub_infos = _sort_plugin_entries(custom_infos + [item for item in system_infos if item[3] in pinned])
        self._custom_plugin_entries = [
            (kind, key, title, plugin_name, kind == "card") for kind, key, title, plugin_name, _priority in hub_infos
        ]
        # 徽标与插件扩展面板实际展示的行数一致：标准入口 + 无入口界面插件补行（系统插件只按固定入口）。
        try:
            from ..plugin_places import extra_hub_plugins

            extra_count = len(extra_hub_plugins({item[3] for item in hub_infos}, pm))
        except Exception:  # noqa: BLE001
            extra_count = 0
        self._custom_plugin_badge.setText(str(len(hub_infos) + extra_count))
        self._apply_plugin_badges(badges)
        self._apply_plugin_bar_visibility()
        # 条目快照已变：通知自行渲染插件入口的消费方（能力池 plugin.entries）
        try:
            from ..dependencies import base_events, event_bus

            event_bus().publish(
                base_events.EV_PLUGIN_ENTRIES_CHANGED,
                window_id=getattr(self.window(), "_window_id", None),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[TabPanel] 插件条目变更事件发布失败：{e}")

    def _create_plugin_entry(self, pm, kind, key, title, plugin_name):
        row = UIPluginRow(
            title,
            self._get_plugin_icon(pm, plugin_name),
            self._system_plugin_section,
            plugin_name=plugin_name,
            card_id=key,
            kind=kind,
        )
        entry = (kind, key, title, plugin_name)
        row.enable_entry_drag(lambda point: self._start_plugin_entry_drag(entry, point))
        row.clicked.connect(lambda: self._activate_custom_plugin(entry))
        install_hover_tooltip(row, title)
        row.set_compact(self._collapsed)
        return row

    def _on_sidebar_item_clicked(self, info):
        """独立侧边栏项点击：组上下文（当前窗口 + item_id）派发 info.on_click"""
        parent = self.parent()
        while parent is not None and not hasattr(parent, "get_current_window"):
            parent = parent.parent()
        if parent is None or info.on_click is None:
            logger.warning(f"[TabPanel] 侧边栏插件项 {info.item_id} 点击：无宿主窗口或未定义回调")
            return
        current_window = parent.get_current_window()
        if current_window is None:
            logger.warning(f"[TabPanel] 侧边栏插件项 {info.item_id} 点击：当前窗口为空")
            return
        try:
            context = {
                "item_id": info.item_id,
                "plugin_name": info.plugin_name,
                "window_id": getattr(current_window, "_window_id", None),
                "main_widget": current_window,
            }
            info.on_click(context)
        except Exception as e:
            logger.error(f"[TabPanel] 侧边栏插件项 {info.item_id} 回调失败：{e}")

    # ── 侧边栏收起/展开 ──
    def set_animating(self, animating: bool, *, reveal_width: int = 0):
        """按钮开合期间由外框裁剪历史页。手动拖拽仍逐帧重排。"""
        self._animating = animating
        self._history_layout.set_reveal_width(max(0, reveal_width - _EXPANDED_LEFT - _EXPANDED_RIGHT))

    def set_dragging_splitter(self, dragging: bool):
        """标记用户正按住 splitter 把手拖动（拖拽会话开关）

        由 TabManagerWindow 在 splitterMoved / idle 超时时调用。

        置位期间 resizeEvent 只做 UI 形态实时跟随，**不 emit sidebarToggled**：
        宽度逐帧跨过阈值会反复启动折叠/展开动画，动画与用户拖拽同时写
        QSplitter.setSizes 相互打断 → 抖动。落定延后到松手（见 _on_splitter_idle）。
        """
        if dragging == self._dragging_splitter:
            return
        self._dragging_splitter = dragging
        if not dragging:
            # 松手：把拖拽期的 UI 形态对齐到真实折叠态（宿主随后会接管落定动画）
            self._update_toggle_button(switch_ui=True)

    def set_auto_collapse_suppressed(self, suppressed: bool):
        """开关"resize/relayout 过渡期抑制自动折叠"

        由 TabManagerWindow 在窗口 resize 周期开始时置 True（几何尚未收拢，
        左面板宽度会瞬时跌到折叠阈值以下）、在几何收拢完成后置 False。
        抑制期内 resizeEvent 不自动折叠/展开，改由窗口在稳定几何上判定，
        否则最大化/还原这类几何瞬变会让侧边栏无故收起。
        """
        self._auto_collapse_suppressed = suppressed

    def sync_collapsed_ui(self):
        """按当前 _collapsed 状态同步紧凑/展开 UI（宽度动画跨阈值时调用）

        switch_ui=True：完整切换按钮图标 + 品牌区 + TabItem/团队紧凑态，
        供宽度动画在宽度跨过阈值时驱动，避免文字在窄条中被挤压。
        """
        self._update_toggle_button(switch_ui=True)

    def _toggle_sidebar(self):
        """切换侧边栏收起/展开状态

        仅翻转状态 + 更新按钮图标；紧凑/展开 UI 切换由宽度动画驱动
        （TabManagerWindow 在宽度跨过阈值时调用 _update_toggle_button），
        避免展开瞬间文字被挤在窄条里。
        """
        self._collapsed = not self._collapsed
        # 按钮手动折叠/展开：非挤压，清除挤压标记（避免空间恢复时误自动展开）
        self._collapsed_by_squeeze = False
        self._update_toggle_button(switch_ui=False)
        self.sidebarToggled.emit(self._collapsed)
        # 规则 4：记忆用户手动终态（挤压自动折叠不落盘）

        cfg = base_settings()
        if getattr(getattr(cfg, "remember_desktop_state", None), "value", True):
            cfg.ui_sidebar_collapsed.value = self._collapsed
        # 会话级记忆：每个会话记住自己的侧栏折叠意图（对齐右侧工作台）
        try:
            from .tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            remember = getattr(tm, "_remember_sidebar_collapsed", None)
            if callable(remember):
                remember(self._collapsed)
        except Exception:
            pass

    def set_collapsed(self, collapsed: bool):
        """外部设置侧边栏收起/展开状态（如启动时恢复配置，不发射信号）"""
        if self._collapsed == collapsed:
            return
        self._collapsed = collapsed
        self._update_toggle_button()

    def _title_bar_toggle_bar(self):
        """窗口标题栏（品牌区上移后 TabPanel 不再自持折叠按钮）

        返回 None 表示无窗口宿主（单测 / TabPanel 独立构造）或标题栏尚未
        创建，调用方静默跳过即可。
        """
        try:
            from .tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm is None:
                return None
            return getattr(tm, "titleBar", None)
        except Exception:
            return None

    def _update_toggle_button(self, switch_ui: bool = True):
        """更新收起/展开按钮的图标和提示，以及收起态下的可见元素

        Args:
            switch_ui: True 时同步切换紧凑/展开 UI（默认，按钮点击外的
                所有路径）；False 时仅更新按钮图标与 tooltip（按钮点击
                走宽度动画，UI 切换由动画跨阈值时驱动）。
        """
        # 侧栏折叠按钮已上移到窗口标题栏（CustomTitleBar 左区），统一由标题栏
        # 同步图标与操作提示，并保留卡片遮挡状态；无窗口宿主时静默跳过。
        title_bar = self._title_bar_toggle_bar()
        if title_bar is not None:
            sync_toggle = getattr(title_bar, "set_sidebar_toggle_collapsed", None)
            if callable(sync_toggle):
                sync_toggle(self._collapsed)
            else:
                button = getattr(title_bar, "_sidebar_btn", None)
                if button is not None:
                    button.setIcon(get_icon("侧边栏"))
                    action = "展开侧边栏" if self._collapsed else "收起侧边栏"
                    button.setToolTip(action)
                    button.setAccessibleName(action)

        # switch_ui=False（按钮点击走宽度动画）时只更新按钮图标/tooltip，
        # 紧凑/展开 UI 由动画跨阈值时驱动，避免文字在窄条里被挤压。
        if not switch_ui:
            return

        self._apply_platform_compact_style(self._collapsed)
        if _IS_MAC:
            self._update_new_chat_icon()

        if self._collapsed:
            # 收起时新建行只剩 icon（46px 窄条容不下文案与搜索按钮）
            if getattr(self, "_new_chat_row", None) is not None:
                self._new_chat_label.setVisible(False)
                # 图标居中（与插件行同一图标轴），内边距归零让行宽 = rail 宽
                self._new_chat_row.layout().setContentsMargins(0, 4, 0, 4)
                self._new_chat_row.layout().setAlignment(self._new_chat_icon, Qt.AlignHCenter)
            # 收起时 个人 仅显示头像
            self._personal_account_row.set_show_only_avatar(True)
        else:
            # 展开时恢复新建行完整形态
            if getattr(self, "_new_chat_row", None) is not None:
                self._new_chat_label.setVisible(True)
                self._new_chat_row.layout().setAlignment(self._new_chat_icon, Qt.Alignment())
                self._new_chat_row.layout().setContentsMargins(8, 0, 6, 0)
            # 展开时恢复 个人 完整显示
            self._personal_account_row.set_show_only_avatar(False)

        # ── 紧凑模式统一收口（矩阵 A2/A3）：折叠/展开影响所有 TabItem 与团队框 ──
        # 三入口（_toggle_sidebar / set_collapsed / resizeEvent 拖拽展开）最终都
        # 走到这里，确保不依赖 sidebarToggled 信号也能同步紧凑态。
        compact = self._collapsed
        for item in self._items:
            item.set_compact(compact)
        for grp in self._team_groups.values():
            self._apply_team_compact(grp, compact)

        # ── 插件扩展单行：复用插件行的紧凑切换，徽标单独显隐 ──
        if hasattr(self, "_custom_plugin_row"):
            self._custom_plugin_row.set_compact(compact)
            self._custom_plugin_badge.setVisible(not compact)
            self._apply_custom_card_style(compact=compact)
        for row in self._system_plugin_buttons:
            row.set_compact(compact)

        # 46px 窄条放不下工作区树 → 收起态统一降级为列表渲染，展开后恢复用户选择
        self._apply_mode_visibility()

    def _apply_platform_compact_style(self, compact: bool) -> None:
        """应用平台侧栏呈现层。

        展开/收起态的左右下留白与内部节奏全平台统一（与 Windows 一致：
        展开 6/8/2、收起 0/4/0）；macOS 仅在顶部多留 38px 给标题栏浮层
        （Windows 标题栏独立占行，侧栏从标题栏下缘起排，视觉起点相同）。

        ★ 收起态有三件平台无关的事（不跟 mac 节奏走，所有平台都必须生效）：
        1. 内容整体右缩 4px：#tabFrame QSS 有 margin-left 4px、右侧没有对应
           留白，不补偿时图标列相对窗口左缘的间距比相对面板右缘多 4px
           （用户反馈「左边 pad 比右边多，是不是软件边框」——就是这 4px）。
           主布局补同宽右内边距后，图标中心在可视区域内左右等距。
        2. 列表内容边距清零：展开态右侧留 6px 让位滚动条，窄条里这 6px 会把
           会话图标整体推左 3px，与新建行/页签胶囊/个人 头像不同轴。
        3. 垂直滚动条改为隐藏：AsNeeded 出现时 viewport 少 8px，会话图标
           偏移 4px（实测 56 宽：图标中心 23，面板中线 27.5）。收起态只剩
           图标，滚轮/触控板照常滚动，8px 滚动条在窄条里也没有拖拽价值。
        """
        self._scroll_area.setVerticalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff if compact else Qt.ScrollBarAsNeeded
        )
        # 收起态主布局右缩 4px，抵消 #tabFrame 左侧 4px QSS margin（见上 1）。
        top = 38 if _IS_MAC else 0
        if compact:
            self.layout().setContentsMargins(0, top, 4, 0)
        else:
            # 展开态折中留白：左 6 / 右 8 / 底 2（mac 顶部 38 为标题栏让位）
            self.layout().setContentsMargins(_EXPANDED_LEFT, top, _EXPANDED_RIGHT, 2)
        self._list_layout.setContentsMargins(0, 0, 0 if compact else 6, 0)
        if compact:
            self._top_bar.layout().setContentsMargins(0, 4, 0, 2)
            self._system_plugin_layout.setContentsMargins(0, 3, 0, 5)
        else:
            self._top_bar.layout().setContentsMargins(3, 6, 5, 8)
            self._system_plugin_layout.setContentsMargins(3, 3, 5, 5)

    def _apply_custom_entry_takeover(self, pm, replacement, sidebar_items) -> None:
        """内置「插件扩展」入口的接管同步（每次 refresh 都跑，不受签名短路影响）

        插件在 ``register_sidebar_item`` 的 metadata 里声明
        ``replaces_builtin_entry="custom_plugins"`` 即接管该行：条目只在
        ``sidebar_entries`` 里占槽位（不进常驻/自定义分组，避免重复渲染与自引用），
        文案/图标/点击都由插件注册信息提供，位置与样式仍由宿主维护。
        插件卸载/禁用后快照里没有该条目 → 自动回落内置网格弹窗。
        """
        info = None
        if replacement is not None:
            info = next(
                (s for s in sidebar_items if s.item_id == replacement["key"] and s.on_click is not None),
                None,
            )
        previous = self._custom_entry_takeover
        self._custom_entry_takeover = info
        if getattr(previous, "card_id", None) != getattr(info, "card_id", None):
            self._custom_plugin_row.set_docked(False)
        if info is None:
            self._custom_plugin_row.set_title("插件扩展")
            self._custom_plugin_row.set_icon(get_icon("插件扩展"))
            return
        self._custom_plugin_row.set_title(replacement["title"] or "插件扩展")
        icon = self._get_plugin_icon(pm, info.plugin_name)
        self._custom_plugin_row.set_icon(
            icon if icon is not None and not icon.isNull() else get_icon("插件扩展")
        )

    def _start_custom_entry_drag(self, point):
        info = getattr(self, "_custom_entry_takeover", None)
        if info is not None:
            return self._start_plugin_entry_drag(("sidebar", info.item_id), point)
        return False

    def _on_custom_entry_clicked(self):
        """「插件扩展」行点击：有插件接管则派发给它，否则弹内置网格"""
        info = getattr(self, "_custom_entry_takeover", None)
        if info is not None and info.on_click is not None:
            self._on_sidebar_item_clicked(info)
            return
        self._show_custom_plugin_menu()

    def _show_custom_plugin_menu(self):
        """自定义插件弹窗：网格展示全部条目 + 创建入口（左对齐窗口、按钮下方展开）"""
        entries = list(getattr(self, "_custom_plugin_entries", []))
        if not entries:
            return
        from ..dependencies import plugin_catalog

        pm = plugin_catalog
        anchor = self._custom_plugin_row
        # 位置：左缘对齐窗口（侧栏）左缘，从按钮下缘向下展开。弹窗与按钮同
        # 一条竖轴，点完按钮鼠标只需往下移；下方放不下时翻到按钮上方。
        row_top = anchor.mapTo(self, QPoint(0, 0)).y()
        row_top_global = self.mapToGlobal(QPoint(0, row_top)).y()
        row_bottom = self.mapToGlobal(QPoint(0, row_top + anchor.height())).y()
        x = self.mapToGlobal(QPoint(0, 0)).x()
        # 可用范围 = 屏幕可用区 ∩ 窗口矩形：弹窗既不出窗口（用户要求），
        # 也不出屏。下方不够就翻上方；两侧都不够高时按较大一侧限高，
        # 网格内部滚动，保证底边永远在窗口内。
        screen = QApplication.screenAt(QPoint(x, row_bottom)) or QApplication.primaryScreen()
        win = self.window()
        bounds = screen.availableGeometry().intersected(QRect(win.mapToGlobal(QPoint(0, 0)), win.size()))
        margin, gap = 6, 4
        below_h = bounds.bottom() - margin - (row_bottom + gap)
        above_h = (row_top_global - gap) - (bounds.top() + margin)
        use_above = above_h > below_h
        max_menu_h = above_h if use_above else below_h
        menu = _PluginGridMenu(
            anchor,
            [
                (partial(self._get_plugin_icon, pm, plugin_name), title, (kind, key, title, plugin_name))
                for kind, key, title, plugin_name, _p in entries
            ],
            self._activate_custom_plugin,
            self._on_create_plugin_clicked,
            self._on_custom_plugin_context,
            max_height=max_menu_h,
            on_drag=self._start_plugin_entry_drag,
        )
        menu.adjustSize()
        pos = QPoint(x, row_top_global - gap - menu.height() if use_above else row_bottom + gap)
        # 极端矮窗/窄窗兜底：贴边夹紧，绝不越过窗口边线
        pos.setX(max(bounds.left() + margin, min(pos.x(), bounds.right() - menu.width() - margin + 1)))
        pos.setY(max(bounds.top() + margin, min(pos.y(), bounds.bottom() - menu.height() - margin + 1)))
        menu.exec_(pos)
        menu.deleteLater()

    def _activate_custom_plugin(self, entry):
        """常驻行与弹窗共用入口分发，独立侧栏项按当前快照取回调。"""
        kind, key, _title, plugin_name = entry
        if kind == "sidebar":
            info = next((s for s in getattr(self, "_sidebar_items_snapshot", []) if s.item_id == key), None)
            if info is not None:
                self._on_sidebar_item_clicked(info)
            return
        if kind == "window":
            self._on_ui_plugin_window_clicked(key)
            return
        self._on_ui_plugin_clicked(key)

    def _start_plugin_entry_drag(self, entry, point):
        from ..ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance().begin_entry_drag(self._resolve_tab_host(), entry[0], entry[1], point)

    def _on_custom_plugin_context(self, entry, handler):
        """弹窗条目右键：把菜单动作转成与插件行信号一致的处理器调用"""
        kind, key, _title, plugin_name = entry
        name, value = handler
        if name == "position":
            if kind == "sidebar":
                from ..ui_plugin_registry import UIPluginRegistry

                key = UIPluginRegistry.get_instance().sidebar_card_id(key)
            if key:
                self._on_ui_plugin_position_requested(key, value, kind=kind)
        elif name == "popout":
            self._on_ui_plugin_popout_requested(key, kind)
        elif name == "pin":
            self._on_ui_plugin_pin_toggled(value)

    def _on_create_plugin_clicked(self):
        """创建自己的插件：写入 /plugin-creator 命令 + 默认提示词并聚焦"""
        parent = self._resolve_tab_host()
        window = parent.get_current_window() if parent is not None else None
        if window is None or not hasattr(window, "input_area"):
            logger.warning("[TabPanel] 创建插件：找不到当前窗口输入框")
            return
        input_area = window.input_area
        trigger = (
            "/plugin-creator 帮我制作一个插件，先问清用途。按安装版流程使用 plugin_workspace 和随包接口说明，"
            "只在独立草稿目录制作和检查。不要读取当前项目或宿主源码，等我确认再安装。"
        )
        existing = input_area.toPlainText()
        input_area.blockSignals(True)
        input_area.setPlainText(f"{existing}\n{trigger}" if existing.strip() else trigger)
        cursor = input_area.textCursor()
        cursor.movePosition(cursor.End)
        input_area.setTextCursor(cursor)
        input_area.blockSignals(False)
        input_area.setFocus()
        # blockSignals 期间 textChanged 没发出：输入框高度自适应与发送按钮
        # 可用态都挂在该槽上。不补这一下，多行提示词会被裁在第一行。
        on_changed = getattr(input_area, "_on_text_changed", None)
        if callable(on_changed):
            on_changed()
        input_area.ensureCursorVisible()

    @staticmethod
    def _get_plugin_icon(plugin_manager, plugin_name):
        """读取插件当前主题图标，读取失败时不影响列表显示"""
        try:
            plugin = plugin_manager.get_plugin(plugin_name)
            icon_config = getattr(plugin, "icon_config", None) if plugin else None
            icon_path = icon_config.get("dark" if isDarkTheme() else "light") if icon_config else None
            return QIcon(str(icon_path)) if icon_path else None
        except Exception:
            return None

    @staticmethod
    def _plugin_icon_path(plugin_manager, plugin_name: str):
        """插件当前主题图标路径（refresh_ui_plugins 签名用，不构造 QIcon）"""
        try:
            plugin = plugin_manager.get_plugin(plugin_name)
            icon_config = getattr(plugin, "icon_config", None) if plugin else None
            if not icon_config:
                return None
            return str(icon_config.get("dark" if isDarkTheme() else "light") or "")
        except Exception:
            return None

    def _plugin_rows_alive(self) -> bool:
        """现有插件行控件是否仍存活

        签名短路的前提是「上次构建的行还在」。父容器被销毁/行被外部
        deleteLater 后再命中签名，会留下空白列表，故逐行做析构探测。
        """
        from PyQt5 import sip

        return not any(sip.isdeleted(row) for row in self._system_plugin_buttons)

    def _apply_plugin_badges(self, badges: dict) -> None:
        """把 metadata 声明的胶囊同步到现有行（不重建控件）

        badges: {(kind, key): SidebarBadge}。行按自身 _kind/_card_id 认领，
        未声明的行显式清空（撤销后不留残影）。
        """
        for row in self._system_plugin_buttons:
            try:
                row.set_badge(badges.get((row._kind, row._card_id)))
            except RuntimeError:  # 行已被 deleteLater
                continue

    def set_card_badge(self, card_id, badge):
        """只更新浮动卡派生的行，保留同名窗口或独立侧栏项自己的角标。"""
        for row in self._system_plugin_buttons:
            if row._kind == "card" and row._card_id == card_id:
                row.set_badge(badge)

    def set_left_card_visible(self, card_id: str, visible: bool) -> None:
        if getattr(self._custom_entry_takeover, "card_id", None) == card_id:
            self._custom_plugin_row.set_docked(visible)
        for row in self._system_plugin_buttons:
            if row._kind == "card" and row._card_id == card_id:
                row.set_docked(visible)

    def _on_ui_plugin_clicked(self, card_id: str):
        """在当前活动 Tab 中打开 UI 插件卡片"""
        parent = self.parent()
        while parent is not None and not hasattr(parent, "get_current_window"):
            parent = parent.parent()
        if parent is None:
            logger.warning(f"[TabPanel] UI 插件 {card_id} 点击：无法找到 TabManagerWindow")
            return
        current_window = parent.get_current_window()
        if current_window is None:
            logger.warning(f"[TabPanel] UI 插件 {card_id} 点击：当前窗口为空")
            return
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().toggle_floating_card(card_id, main_widget=current_window)
        except Exception as e:
            logger.error(f"[TabPanel] UI 插件 {card_id} 打开失败：{e}")

    def _on_ui_plugin_window_clicked(self, window_id: str):
        """左侧栏点击独立弹窗条目：开/关切换（toggle 语义）"""
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().toggle_window(window_id)
        except Exception as e:
            logger.error(f"[TabPanel] 插件弹窗 {window_id} 切换失败：{e}")

    def _on_ui_plugin_popout_requested(self, key: str, kind: str):
        """右键「弹出为独立窗口」：card → popout_card；window → open_window"""
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry.get_instance()
            if kind == "card":
                registry.popout_card(key)
            else:
                registry.open_window(key)
        except Exception as e:
            logger.error(f"[TabPanel] 插件弹窗 {key} 弹出失败：{e}")

    def _on_ui_plugin_pin_toggled(self, plugin_name: str):
        """侧边栏插件行右键「固定到常驻区/取消固定」：写 app_state 后整表刷新"""
        if not plugin_name:
            return
        _set_plugin_pinned(plugin_name, plugin_name not in _get_pinned())
        self.refresh_ui_plugins()

    def _on_ui_plugin_position_requested(self, card_id: str, container: str, *, kind: str = "card"):
        """按指定方位移动 UI 插件卡片（仅内存生效，不持久化）"""
        parent = self.parent()
        while parent is not None and not hasattr(parent, "get_current_window"):
            parent = parent.parent()
        if parent is None:
            logger.warning(f"[TabPanel] UI 插件 {card_id} 定位：无法找到 TabManagerWindow")
            return
        current_window = parent.get_current_window()
        if current_window is None:
            logger.warning(f"[TabPanel] UI 插件 {card_id} 定位：当前窗口为空")
            return
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry.get_instance()
            if kind == "window":
                registry.move_window_to(card_id, container, main_widget=current_window)
            else:
                registry.move_and_reveal_card(card_id, container, main_widget=current_window)
        except Exception as e:
            logger.error(f"[TabPanel] UI 插件 {card_id} 定位失败：{e}")

    def _refresh_plugin_style(self):
        """刷新插件区域的主题和字号样式"""
        # 品牌区（DriFox + 版本号 + 折叠按钮）已上移到窗口标题栏 CustomTitleBar，
        # 其样式由标题栏 refresh_style() 负责；此处不再处理。
        # 系统插件
        for row in self._system_plugin_buttons:
            row.refresh_style()
        # 插件扩展单行（主题/字号随面板刷新；行本身复用插件行的刷新逻辑）
        if hasattr(self, "_custom_plugin_row"):
            self._custom_plugin_row.refresh_style()
            self._refresh_custom_entry_takeover_icon()
        self._apply_custom_card_style(compact=self._collapsed)
        # ── 顶部：「对话页」标题 + 新建/模式图标按钮随主题/字号刷新 ──
        self._refresh_top_bar_style()

    def _refresh_custom_entry_takeover_icon(self) -> None:
        """主题翻转后按插件 manifest 重取接管行图标

        ``UIPluginRow.refresh_style`` 对无 plugin_name 的行会退回内置图标
        （_icon_source），接管行需在其后覆盖一次。
        """
        info = getattr(self, "_custom_entry_takeover", None)
        if info is None:
            return
        try:
            from ..dependencies import plugin_catalog

            icon = self._get_plugin_icon(plugin_catalog, info.plugin_name)
            if icon is not None and not icon.isNull():
                self._custom_plugin_row.set_icon(icon)
        except Exception:  # noqa: BLE001
            pass

    def _update_new_chat_icon(self):
        """刷新「新建对话」行图标（主题感知，浅/深色主题图标不同，需重取 pixmap）"""
        if getattr(self, "_new_chat_icon", None) is None:
            return
        size = 18 if _IS_MAC and self._collapsed else scale_icon_size(16)
        self._new_chat_icon.setFixedSize(size, size)
        icon = get_icon("新建会话")
        if icon is not None and not icon.isNull():
            pm = icon.pixmap(size, size)
            self._new_chat_icon.setPixmap(_tint_pixmap(pm, Colors.TEXT_ACCENT))

    def _on_new_chat_row_clicked(self, event):
        """「新建对话」行点击 = 普通新建对话页（搜索按钮自身消费事件不冒泡）"""
        from PyQt5.QtCore import Qt as _Qt

        if event.button() == _Qt.LeftButton:
            self.newTabRequested.emit()

    def release_project_drop_targets(self):
        for target in self._project_drop_targets:
            target.setAcceptDrops(False)

    def eventFilter(self, obj, event):
        if event.type() in FILE_DRAG_EVENTS and obj in self._project_drop_targets and not self._collapsed:
            if handle_file_drag(obj, event, self.projectFoldersDropped.emit, project=True):
                return True
        # 行内按钮共用一个悬浮提示，横向移入按钮时切换文案。
        if obj is getattr(self, "_history_search_btn", None):
            if event.type() == QEvent.Enter:
                self._new_chat_row.setToolTip(obj.accessibleName())
            elif event.type() in (QEvent.Leave, QEvent.Hide):
                self._new_chat_row.setToolTip("新建对话")
        return super().eventFilter(obj, event)

    def _open_history_search(self):
        """行尾搜索按钮：交给历史页按当前状态切换（点击打开、再点收起）。"""
        page = self._history_page
        if callable(getattr(page, "open_search", None)) and page.isVisible():
            page.open_search()

    def _refresh_top_bar_style(self):
        """刷新顶部行样式：「新建对话」行（颜色/字体/图标）+ 图标按钮（主题图标/图标尺寸）

        [PERF] QSS 走同串短路；图标（新建会话 pixmap / 搜索）
        仅在明暗模式翻转或图标尺寸变化时重建——主题刷新会每轮走到这里，
        纯色切换下图标本身不变。
        """
        if getattr(self, "_new_chat_label", None) is not None:
            _tf = get_unified_font(13)
            _tf.setWeight(QFont.DemiBold)
            if self._new_chat_label.font() != _tf:
                self._new_chat_label.setFont(_tf)
            set_style_sheet_if_changed(
                self._new_chat_label,
                f"color: {Colors.TEXT_PRIMARY}; background: transparent; {get_font_family_css()} {font_size_css(13)}; font-weight: 600;",
            )
        _icon_px = scale_icon_size(16)
        _icon_sig = (isDarkTheme(), _icon_px)
        if getattr(self, "_top_bar_icon_sig", None) != _icon_sig:
            self._top_bar_icon_sig = _icon_sig
            self._update_new_chat_icon()
            # 搜索是主题感知图标：明暗翻转时重取，避免位图缓存停留在旧配色
            self._history_search_btn.setIcon(_make_new_chat_menu_icon("search", _icon_px))
        self._history_search_btn.setIconSize(QSize(_icon_px, _icon_px))

    def _batch_adding(self) -> bool:
        return getattr(self, "_batch_add_depth", 0) > 0

    def begin_batch_add(self):
        """开始批量添加 tab：期间 add_tab 跳过 _rebuild_team_layout，end_batch_add 统一重建。

        连续添加 N 个 Tab（如团队恢复/新建任务全员建会话）时，若每个 add_tab
        都全量重建团队布局，代价为 O(N²)。批量模式下只在外层 end_batch_add
        时重建一次，代价降为 O(N)。支持嵌套调用（内部计数），必须与
        end_batch_add 成对使用。
        """
        self._batch_add_depth = getattr(self, "_batch_add_depth", 0) + 1

    def end_batch_add(self):
        """结束批量添加 tab：统一重建一次视觉布局（仅在最外层结束时）。"""
        depth = getattr(self, "_batch_add_depth", 0)
        self._batch_add_depth = max(0, depth - 1)
        if self._batch_add_depth == 0:
            self._rebuild_layout()
            self.teamMembersChanged.emit()

    def begin_batch_remove(self):
        """开始批量删除 tab：期间 remove_tab 跳过 _rebuild_team_layout 与空组清理，
        end_batch_remove 统一重建。

        连续删除 N 个 Tab（如解散团队全员）时，若每个 remove_tab 都全量重建团队
        布局，代价为 O(N²)。批量模式下只在外层 end_batch_remove 时重建一次，
        代价降为 O(N)。支持嵌套调用（内部计数），必须与 end_batch_remove 成对使用。
        """
        self._batch_remove_depth = getattr(self, "_batch_remove_depth", 0) + 1

    def end_batch_remove(self):
        """结束批量删除 tab：统一清理批量期间可能变空的团队容器并重建一次布局
        （仅在最外层结束时）。"""
        depth = getattr(self, "_batch_remove_depth", 0)
        self._batch_remove_depth = max(0, depth - 1)
        if self._batch_remove_depth == 0:
            # 统一清理批量期间可能变空的团队容器（内部有成员判定，不空不删）
            for team_id in getattr(self, "_pending_empty_teams", ()):
                self._maybe_remove_empty_group(team_id)
            self._pending_empty_teams = set()
            self._rebuild_layout()
            self.teamMembersChanged.emit()

    @property
    def _item_team(self) -> dict[int, str]:
        """前端热重载交接使用的索引快照，兼容旧版面板。"""
        return dict(enumerate(self._team_ids))

    @_item_team.setter
    def _item_team(self, snapshot: dict[int, str]) -> None:
        self._team_ids = [snapshot[i] for i in range(len(snapshot))]

    def _team_at(self, index: int) -> str:
        return self._team_ids[index] if 0 <= index < len(self._team_ids) else ""

    def _wire_tab_item(self, item: TabItem) -> None:
        """连接普通会话行的关闭、置顶和点击事件。"""
        item.closeRequested.connect(
            lambda _item=item: self.tabCloseRequested.emit(self._items.index(_item) if _item in self._items else -1)
        )
        item.pinToggleRequested.connect(
            lambda _item=item: self._on_tab_pin_toggle(self._items.index(_item) if _item in self._items else -1)
        )

        def activate():
            item._suppress_hover_card()
            if item in self._items:
                self.set_active_index(self._items.index(item))

        item.clicked.connect(activate)

    def _native_rows_active(self) -> bool:
        """按当前容器判断，面板尚未 show 时也能区分 Web 页和原生列表。"""
        return self._active_titlebar_list_id is None and self._history_host.isHidden()

    def _native_row(self, index: int) -> TabItem:
        """仅在图标栏、回退列表或原生工作区树排版时创建独立会话行。"""
        state = self._items[index]
        if isinstance(state, TabItem):
            return state
        assert not self._team_ids[index]
        item = TabItem(
            state._title,
            state._custom_icon,
            self._list_widget,
            panel=self,
            project_initials=state._project_initials,
            project_color=state._project_color,
        )
        if state._project_text_color:
            item._project_text_color = state._project_text_color
            item._apply_project_to_icon()
        if state._role_text:
            item.set_capsule(state._role_text, state._capsule_color)
        item.set_team_mode(state._team_mode)
        item.set_unified_title(state._unified_title)
        item.set_member_time(state._member_time_text)
        item.set_pinned(state._pinned)
        if state._streaming or state._stream_error:
            item.set_streaming(state._streaming, state._stream_error)
        if state._question:
            item.set_question(True)
        item.set_unread(state._unread)
        item.set_compact(self._collapsed)
        item.set_selected(state._selected)
        self._wire_tab_item(item)
        self._items[index] = item
        return item

    def _release_native_row(self, row: QWidget, icon: _TabProjectIcon) -> None:
        """摘出前停止动画跟踪并隐藏行，让悬停提示立即收起。"""
        self._animated_icons.discard(icon)
        icon._animated_icons = None
        row.hide()
        self._list_layout.removeWidget(row)
        if self._tree_widget is not None:
            self._tree_widget.detach_widget(row)
        row.deleteLater()

    def _replace_team_state(self, index: int, replacement: Any) -> Any:
        """以团队状态记录或普通行替换成员，保持窗口索引与当前成员引用稳定。"""
        previous = self._items[index]
        if isinstance(previous, TabItem):
            self._release_native_row(previous, previous._icon_widget)
        self._items[index] = replacement
        for group in self._team_groups.values():
            if group._last_member is previous:
                group._last_member = replacement
        return replacement

    def add_tab(
        self,
        title: str,
        icon=None,
        project_initials: str = "",
        project_color: str = "",
        project_text_color: str = "",
        *,
        team_id: str = "",
        session_id: str = "",
    ) -> int:
        """Web 历史页和团队成员只登记状态，原生列表按需创建行。"""
        idx = len(self._items)
        # 批量恢复时先收齐标题、项目图标与状态，结束后按最终值创建可见行。
        if team_id or not self._native_rows_active() or (self._batch_adding() and icon is None):
            item = _TabState(
                _team_mode=bool(team_id),
                _title=title,
                _custom_icon=icon,
                _project_initials=project_initials,
                _project_color=project_color,
                _project_text_color=project_text_color,
                _compact=self._collapsed,
            )
        else:
            item = TabItem(
                title,
                icon,
                self._list_widget,
                panel=self,
                project_initials=project_initials,
                project_color=project_color,
            )
            if project_text_color:
                item._project_text_color = project_text_color
                item._apply_project_to_icon()
            self._wire_tab_item(item)

        # 新 tab 不直接插入布局：扁平索引 insertWidget 在存在团队容器时会
        # 越界插到 stretch 之后。所有行统一由 _rebuild_team_layout 摆放。
        self._items.append(item)
        self._item_sids.append(str(session_id or ""))
        self._team_ids.append(team_id)
        if team_id:
            # 批量建窗期间也要能同步团队标题、项目和上次选中成员。
            self._get_or_create_team_group(team_id)

        # 重建视觉布局：新 tab 作为独立项加入（置于团队框下方）。
        # _rebuild_team_layout 有快照保护，开销小。
        # 批量添加期间（begin_batch_add/end_batch_add 包围）跳过重建，
        # 由 end_batch_add 统一重建一次，避免连续 N 次添加触发 O(N²) 全量重建。
        if getattr(self, "_batch_add_depth", 0) == 0:
            self._rebuild_layout()

        # 折叠态新建 tab：立即紧凑（矩阵 D1/D2）
        if self._collapsed:
            item.set_compact(True)

        # 如果这是第一个 Tab，自动选中
        if len(self._items) == 1:
            self.set_active_index(0)

        return idx

    def set_tab_team(self, index: int, team_id: str):
        """设置指定索引 Tab 的团队归属。

        team_id 为空/None 时移回独立区；否则移入/创建对应 team 容器。
        _items 保持扁平索引；视觉布局由 _rebuild_team_layout 重建。
        """
        if not (0 <= index < len(self._items)):
            return
        team_id = team_id or ""
        old_team = self._team_ids[index]
        if old_team == team_id:
            return  # 无变化
        item = self._items[index]
        if team_id and isinstance(item, TabItem):
            item = self._replace_team_state(index, _TabState.from_item(item))
        if isinstance(item, _TabState):
            item.set_team_mode(bool(team_id))
            if not team_id:
                item.clear_capsule()
                item.set_unified_title("")
                item.set_member_time("")

        # 活跃增量计数随成员迁移：从旧团队框减、向新团队框加（仅活跃中的成员有量可迁）
        for _src, _cnt in (
            ("_streaming", "_team_streaming_count"),
            ("_stream_error", "_team_error_count"),
            ("_question", "_team_question_count"),
        ):
            if not getattr(item, _src, False):
                continue
            for _tid, _sign in ((old_team, -1), (team_id, 1)):
                _grp = self._team_groups.get(_tid) if _tid else None
                if _grp is not None:
                    setattr(_grp, _cnt, max(0, getattr(_grp, _cnt, 0) + _sign))
                    self._update_team_badge(_grp)
        self._team_ids[index] = team_id
        if team_id:
            item.set_selected(False)
        elif self._active_index == index:
            item.set_selected(True)
        if old_team in self._team_groups:
            previous = self._team_groups[old_team]
            if previous._last_member is item:
                previous._last_member = None
            if self._active_index == index:
                self._set_team_selected(previous, False)
        if team_id:
            grp = self._get_or_create_team_group(team_id)
            if self._active_index == index:
                grp._last_member = item
                self._set_team_selected(grp, True)
        # 若旧 team 已空，清理容器
        if old_team:
            self._maybe_remove_empty_group(old_team)

        if not self._batch_adding() and not getattr(self, "_batch_remove_depth", 0):
            self._rebuild_layout()
            self.teamMembersChanged.emit()

    def set_team_label(self, team_id: str, name: str):
        """设置指定 team 框 header 的团队统一任务标题

        Args:
            team_id: Tab 分组 key（与 set_tab_team 使用的 team_id 一致）
            name: 统一任务标题（空串兜底为"团队"）

        用法：TabManagerWindow 在 add_window / refresh_capsule_for_window /
        成员标题变化时调用，传入团队 run 内最早生成的真实标题（未生成时
        回退团队名）。整个团队只在这里展示一个任务标题，成员行不再重复。
        """
        grp = self._team_groups.get(team_id)
        if grp is None:
            return  # 容器尚未创建（窗口未 join team / 未 set_tab_team）
        label = getattr(grp, "_team_name_label", None)
        if label is None:
            return
        # 空名兜底（与 _get_or_create_team_group 中占位文本一致）
        title = (name or "").strip() or "团队"
        grp.setAccessibleName(title)
        label.setText(title)
        # 折叠态：header 是本团队的唯一可见入口（tooltip / 无项目时的首字占位）
        if getattr(grp, "_team_compact", False):
            header = getattr(grp, "_team_header", None)
            if header is not None:
                header.setToolTip(title)
            icon = getattr(grp, "_team_icon", None)
            if icon is not None and not getattr(grp, "_team_icon_key", None):
                ch = title[0]
                icon.set_project(ch, Colors.INFO)

    def set_team_unified_title(self, team_id: str, title: str):
        """把统一任务标题下发给该团队全部成员行（折叠态 tooltip 用）

        成员行标题已不显示（让位给最后活动时间），但折叠窄条只有图标方块，
        hover 时需要「角色 · 任务标题」才能辨认；各成员会话标题仍是默认
        占位，统一标题才能表达团队任务。
        """
        title = (title or "").strip()
        for item, tid in zip(self._items, self._team_ids):
            if tid == team_id:
                item.set_unified_title(title)

    def set_team_project(self, team_id: str, initials: str, color: str):
        """设置团队框 header 的项目 icon（缩写 + 颜色，复用 _TabProjectIcon）

        Args:
            team_id: Tab 分组 key（与 set_tab_team 使用的 team_id 一致）
            initials: 项目缩写（空串表示无团队级项目，隐藏 header icon）
            color: rgba 颜色字符串（如 'rgba(33,139,255,255)'）

        数据源必须是团队级 project（TeamManager.get_team_project）：多个成员
        窗口共享同一个团队框 header，读任一窗口自身项目会导致展示不一致。
        值相等时跳过（避免无效重绘）。
        """
        grp = self._team_groups.get(team_id)
        if grp is None:
            return  # 容器尚未创建
        icon = getattr(grp, "_team_icon", None)
        if icon is None:
            return
        if not initials:
            icon.setVisible(False)
            grp._team_icon_key = None
            # 折叠态清空项目：同步复位恢复现场，避免展开后复活旧项目 icon
            if getattr(grp, "_team_compact", False):
                grp._team_icon_orig_data = None
            return
        # 值相等跳过：同一 (initials, color) 不重复重绘（纯 key 缓存判断，
        # 不依赖 isVisible——父链未显示时 isVisible 恒 False 会误判）
        key = (initials, color)
        if grp._team_icon_key == key:
            return
        icon.set_project(initials, color)
        icon.setVisible(True)
        grp._team_icon_key = key

    def set_tab_team_mode(self, index: int, team_mode: bool):
        """设置指定 Tab 的团队模式（成员行改用项目 icon + 胶囊 + 时间）"""
        if 0 <= index < len(self._items):
            self._items[index].set_team_mode(team_mode)

    def _get_or_create_team_group(self, team_id: str) -> "QFrame":
        """每次运行共用一行。保留成员的逻辑索引，供通知和插件精确寻址。"""
        grp = self._team_groups.get(team_id)
        if grp is not None:
            return grp
        from PyQt5.QtWidgets import QVBoxLayout as _QVBL

        grp = _SidebarRow(self._list_widget)
        grp.setObjectName("teamGroup")
        grp.setAccessibleName("团队")
        grp.clicked.connect(lambda: self._activate_team(team_id))
        grp.setProperty("teamId", team_id)

        # ── outer：grp 主布局（嵌套结构：header + inner_widget） ──
        outer = _QVBL(grp)
        outer.setContentsMargins(6, 4, 6, 4)
        outer.setSpacing(2)

        # ── header：团队名 + 关闭按钮 ──
        header = QWidget(grp)
        header.setObjectName("teamGroupHeader")
        header.setProperty("teamId", team_id)
        header.setAttribute(Qt.WA_Hover, True)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 2, 0, 4)
        header_layout.setSpacing(4)
        header.setCursor(Qt.PointingHandCursor)
        header.mousePressEvent = lambda ev: self._activate_team(team_id) if ev.button() == Qt.LeftButton else ev.ignore()

        team_icon = _TabProjectIcon(header, size=scale_icon_size(26), animated_icons=self._animated_icons)
        team_icon.set_block_inset(3)
        team_icon.setVisible(False)
        # 高度恒定：隐藏时仍保留布局占位，项目 icon 异步加载完成显示后
        # header 不 reflow（否则 icon 计入/移出布局导致标题栏高度跳变）
        _icon_sp = team_icon.sizePolicy()
        _icon_sp.setRetainSizeWhenHidden(True)
        team_icon.setSizePolicy(_icon_sp)
        header_layout.addWidget(team_icon)

        from .elided_label import _ElidedLabel as _ELLabel

        name_label = _ELLabel("", header, elide_mode=Qt.ElideRight, hover_scroll=True)
        name_label.setObjectName("teamGroupName")
        name_label.setText("团队")

        header_layout.addWidget(name_label, 1)
        # 右侧常驻人数。悬停后把位置让给新建任务和关闭按钮。
        badge = QLabel("0", header)
        badge.setObjectName("teamGroupBadge")
        badge.setProperty("state", "idle")
        badge.setAlignment(Qt.AlignCenter)
        badge.setVisible(False)
        header_layout.addWidget(badge)

        btn_area = QWidget(header)
        btn_area_layout = QHBoxLayout(btn_area)
        btn_area_layout.setContentsMargins(0, 0, 0, 0)
        btn_area_layout.setSpacing(4)
        btn_area.setFixedHeight(20)
        header_layout.addWidget(btn_area)

        # 新建任务按钮：hover 显示（与 add/close 联动），点击 → teamNewTaskRequested(team_id)
        # 🎨 图标：与主界面"新建对话"按钮一致的 新会话.svg（铅笔+加号，语义：全员新建会话）
        new_task_btn = TransparentToolButton(btn_area)
        new_task_btn.setObjectName("teamGroupNewTaskBtn")
        new_task_btn.setIcon(get_icon("新会话"))
        new_task_btn.setFixedSize(20, 20)
        new_task_btn.setToolTip("新建任务：全员新建会话 + 生成新 run")
        new_task_btn.setVisible(False)
        new_task_btn.setAttribute(Qt.WA_NoMousePropagation, True)
        # clicked 信号会带 bool 参数（checked 状态），用 *args 忽略
        new_task_btn.clicked.connect(lambda *_args, _tid=team_id: self.teamNewTaskRequested.emit(_tid))
        btn_area_layout.addWidget(new_task_btn)

        # 快速新建成员入口只保留右键菜单（header 只留「新建任务」与「解散」两个
        # 按钮：三按钮 hover 区在窄栏下拥挤且图标辨识差，用户定案去掉）

        close_btn = TransparentToolButton(btn_area)
        close_btn.setObjectName("teamGroupCloseBtn")
        close_btn.setIcon(FIF.CLOSE)
        close_btn.setFixedSize(20, 20)
        close_btn.setToolTip("关闭团队")
        close_btn.setVisible(False)
        close_btn.setAttribute(Qt.WA_NoMousePropagation, True)
        # 保存控件样式，解散确认态回退时还原（同 TabItem._close_btn_orig_ss）
        grp._team_close_btn_orig_ss = close_btn.styleSheet()
        # clicked 信号会带 bool 参数（checked 状态），用 *args 忽略；
        # 解散是重操作：走内联二次确认（TabItem._on_close_btn_clicked 同范式）
        close_btn.clicked.connect(lambda *_args, _tid=team_id: self._on_team_close_clicked(_tid))
        btn_area_layout.addWidget(close_btn)
        outer.addWidget(header)

        grp.setLayout(outer)
        grp.layout().setProperty("teamId", team_id)

        # 访问器
        grp._team_header = header
        grp._team_name_label = name_label
        grp._team_close_btn = close_btn
        grp._team_new_task_btn = new_task_btn
        grp._team_icon = team_icon
        grp._team_btn_area = btn_area  # 占位容器访问器（_apply_team_compact 折叠态隐藏用）
        grp._team_icon_key = None  # 值相等跳过缓存（initials, color）
        grp._last_member = None
        grp._team_badge = badge
        # badge 增量计数（状态迁移级维护，禁遍历 _items 全量统计）
        grp._team_streaming_count = 0
        grp._team_error_count = 0
        grp._team_question_count = 0
        grp._team_total = 0
        grp._team_close_confirming = False  # 解散二次确认态（TabItem 同范式）
        grp._team_close_timer = None

        # hover 控制 new_task/close 按钮可见性（紧凑态守卫：折叠态不弹按钮，矩阵 C3）
        def _enter(_e, _h=header, _btn=close_btn, _task=new_task_btn):
            if not getattr(grp, "_team_compact", False):
                badge.hide()
                _task.setVisible(True)
                _btn.setVisible(True)
                # 🛡️ 问题A 修复：按钮由隐藏→显示时，若鼠标已停在某按钮上方，
                # Qt 不会为"显示后才在鼠标下"的控件补发 Enter → 该按钮的
                # _HoverTooltipFilter 收不到 Enter，tooltip 计时不启动（hover
                # 无提示）。手动查询鼠标所在控件，命中按钮则补发
                # QEnterEvent，让 tooltip 计时正常启动。
                from PyQt5.QtCore import QPointF as _QPointF
                from PyQt5.QtGui import QCursor as _QCursor, QEnterEvent as _QEnterEvent
                from PyQt5.QtWidgets import QApplication as _QApp

                _w = _QApp.widgetAt(_QCursor.pos())
                if _w in (_task, _btn):
                    _lp = _w.mapFromGlobal(_QCursor.pos())
                    _gp = _QCursor.pos()
                    _QApp.sendEvent(_w, _QEnterEvent(_QPointF(_lp), _QPointF(_lp), _QPointF(_gp)))

        def _leave(_e, _h=header, _btn=close_btn, _task=new_task_btn, _panel=self, _tid=team_id):
            _btn.setVisible(False)
            _task.setVisible(False)
            # 移出 header：取消解散确认态（防悬停残留误解散，同 TabItem.leaveEvent）
            _panel._cancel_team_close_confirm(_tid)
            _panel._update_team_badge(grp)

        header.enterEvent = _enter
        header.leaveEvent = _leave

        # 紧凑态字段（_apply_team_compact 使用）
        grp._team_compact = False
        grp._team_icon_orig_visible = False
        grp._team_icon_orig_data = None

        self._apply_team_group_style(grp)
        self._team_groups[team_id] = grp
        # 折叠态新建团队框：header 立即紧凑（规格书 2.2）
        if self._collapsed:
            self._apply_team_compact(grp, True)
        # 恢复选中状态。抽屉展开状态由输入区读取。
        self._set_team_selected(grp, self._team_at(self._active_index) == team_id)
        # 初始补偿：团队框创建可能晚于成员进入 streaming/question（恢复/迁移场景），
        # 此处一次性统计作为增量计数起点（创建时一次，非热路径）
        for item, tid in zip(self._items, self._team_ids):
            if tid == team_id:
                grp._team_total += 1
                grp._team_streaming_count += item._streaming
                grp._team_error_count += item._stream_error
                grp._team_question_count += item._question
        self._update_team_badge(grp)
        return grp

    def _activate_team(self, team_id: str):
        """重返上次成员。同名角色按对象定位，移除后优先回到 leader。"""
        grp = self._team_groups.get(team_id)
        if grp is None:
            return
        candidates = [i for i, tid in enumerate(self._team_ids) if tid == team_id]
        if not candidates:
            return
        index = min(candidates, key=lambda i: (
            self._items[i] is not grp._last_member,
            self._items[i]._role_text != _LEADER_AGENT,
        ))
        self.set_active_index(index)

    @staticmethod
    def _set_team_selected(grp, selected: bool):
        if grp._selected != selected:
            grp._selected = selected
            grp._refresh_tint()

    def team_collapsed(self, team_id: str) -> bool:
        return self._team_collapsed_states.get(team_id, False)

    def toggle_team_drawer(self, team_id: str):
        # 折叠态归输入区抽屉所有，不依赖侧栏团队框：单窗口化后侧栏行由活动条
        # 投影（add_tab 不带 team_id），_team_groups 里没有对应团队框。
        if team_id:
            self._schedule_team_collapse_save(team_id, not self.team_collapsed(team_id))
            self.teamMembersChanged.emit()

    def _schedule_team_collapse_save(self, team_id: str, collapsed: bool):
        """折叠态落盘调度：400ms 去抖合并连点（与 workspace_tree_expansion 同范式）"""
        self._team_collapsed_states[team_id] = collapsed
        timer = self._team_collapse_save_timer
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(400)
            timer.timeout.connect(self._flush_team_collapse_state)
            self._team_collapse_save_timer = timer
        timer.start()

    def _flush_team_collapse_state(self):
        """去抖到期：把团队框折叠态真正写盘（app_state.json）"""
        try:
            base_state.set("team_groups_collapsed", dict(self._team_collapsed_states))
        except Exception:
            pass

    def _update_team_badge(self, grp: "QFrame"):
        """角标保留人数；异常、待答和执行状态同时通过图标外环显示。"""
        badge = grp._team_badge
        if grp._team_question_count:
            state, ring, tip = "warn", "question", f"{grp._team_question_count} 人待确认"
        elif grp._team_error_count:
            state, ring, tip = "warn", "error", f"{grp._team_error_count} 人出错"
        elif grp._team_streaming_count:
            state, ring, tip = "run", "streaming", f"{grp._team_streaming_count} 人执行中"
        else:
            state, ring, tip = "idle", "", ""
        if badge.property("state") != state:
            badge.setProperty("state", state)
            badge.style().unpolish(badge)
            badge.style().polish(badge)
        badge.setText(str(grp._team_total))
        badge.setToolTip(f"{grp._team_total} 位成员" + (f" · {tip}" if tip else ""))
        badge.setVisible(not grp._team_compact and grp._team_close_btn.isHidden())
        phase = self._question_phase if ring == "question" else self._anim_phase
        grp._team_icon.set_status_ring(ring, phase if ring else 0.0)
        if not grp._team_compact:
            grp._team_header.setToolTip(badge.toolTip())

    def _on_team_close_clicked(self, team_id: str):
        """解散团队按钮：内联二次确认（TabItem._on_close_btn_clicked 同范式）

        解散是重操作，无条件确认：首击 → ⚠ 红色确认态 + 3s 超时回退；
        二击才 emit teamCloseRequested。
        """
        grp = self._team_groups.get(team_id)
        if grp is None:
            return
        btn = getattr(grp, "_team_close_btn", None)
        if btn is None:
            return
        if getattr(grp, "_team_close_confirming", False):
            # 二次点击：确认解散
            timer = getattr(grp, "_team_close_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            grp._team_close_confirming = False
            self._restore_team_close_btn(grp)
            self.teamCloseRequested.emit(team_id)
            return
        # 首击：进入确认态（⚠ 占位 + 危险色，3s 内不点自动回退）
        grp._team_close_confirming = True
        btn.setIcon(QIcon())  # 清图标，文字占位（与 TabItem 确认态一致）
        btn.setText("⚠")
        # ⚠️ 必须显式透明背景 + TextOnly：局部 stylesheet 会覆盖界面控件
        # 全局样式（若只设 color 则 Qt 回退默认深色底）；IconOnly 不绘制 setText 文字。
        btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
        btn.setStyleSheet(
            "QToolButton { background: transparent; border: none; "
            f"color: {Colors.RING_DANGER}; font-weight: 600; {get_font_family_css()} {font_size_css(11)}"
            " }"
        )
        btn.setToolTip("解散团队：再次点击确认，3秒后自动取消")
        timer = QTimer(grp)
        timer.setSingleShot(True)
        timer.setInterval(3000)
        timer.timeout.connect(lambda _tid=team_id: self._cancel_team_close_confirm(_tid))
        grp._team_close_timer = timer
        timer.start()

    def _cancel_team_close_confirm(self, team_id: str):
        """取消解散确认态，恢复普通关闭按钮（3s 超时 / 移出 header 触发）"""
        grp = self._team_groups.get(team_id)
        if grp is None or not getattr(grp, "_team_close_confirming", False):
            return
        grp._team_close_confirming = False
        timer = getattr(grp, "_team_close_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        self._restore_team_close_btn(grp)

    def _restore_team_close_btn(self, grp: "QFrame"):
        """恢复解散按钮常规外观（CLOSE 图标 + 原控件级样式）"""
        btn = getattr(grp, "_team_close_btn", None)
        if btn is None:
            return
        btn.setIcon(FIF.CLOSE)
        btn.setText("")
        btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
        # 还原创建时保存的界面控件样式（不能 setStyleSheet("")，否则连全局样式一起清）
        btn.setStyleSheet(getattr(grp, "_team_close_btn_orig_ss", ""))
        btn.setToolTip("解散团队")

    def _apply_team_group_style(self, grp: "QFrame", bg_alpha: int = 40):
        """应用团队分组框样式：细边框 + 卡片背景 + 圆角，视觉清晰但不喧宾夺主

        同时刷新 header 子控件（团队名 QLabel + 关闭按钮）的样式，确保
        主题切换后 header 文字色与边框同步。

        Args:
            bg_alpha: 卡片背景透明度（0-255）。展开态默认 40（保持原视觉），
                折叠态由 _apply_team_compact 传入 70 增强窄条视觉边界（T4a 根因4），
                避免全局改色破坏展开态零回归（P2-1 方案 B）。
        """
        Colors.refresh()
        # 注意：Colors.HOVER_BG = "rgba(255, 255, 255, 0.08)" 不含 {alpha} 占位符，
        # .format(alpha=N) 是空操作（alpha 始终是字面 0.08），背景会过透明。
        # 用 CARD_BG（"rgba(33, 33, 38, {alpha})"，含占位符）正确代入 alpha。
        grp.setStyleSheet(f"""
            #teamGroup {{
                background: {Colors.CARD_BG.format(alpha=bg_alpha)};
                border: none;
                border-radius: 8px;
                margin: 1px 0;
            }}
            #teamGroupHeader {{
                background: transparent;
                border: none;
            }}
            #teamGroupName {{
                color: {Colors.TEXT_PRIMARY};
                background: transparent;
                {get_font_family_css()} {font_size_css(12)}
                font-weight: bold;
                padding: 0px;
            }}
            #teamGroupNewTaskBtn {{
                background: transparent;
                border: none;
                border-radius: 4px;
                padding: 2px;
            }}
            #teamGroupNewTaskBtn:hover {{
                background: {Colors.HOVER_BG};
            }}
            #teamGroupAddBtn {{
                background: transparent;
                border: none;
                border-radius: 4px;
                padding: 2px;
            }}
            #teamGroupAddBtn:hover {{
                background: {Colors.HOVER_BG};
            }}
            #teamGroupCloseBtn {{
                background: transparent;
                border: none;
                border-radius: 4px;
                padding: 2px;
            }}
            #teamGroupCloseBtn:hover {{
                background: {Colors.HOVER_BG};
            }}
            #teamGroupBadge {{
                color: {Colors.TEXT_MUTED};
                background: {Colors.HOVER_BG};
                border-radius: {BorderRadius.XS};
                padding: 1px 6px;
                {get_font_family_css()} {font_size_css(10)}
                min-width: 14px;
            }}
            /* 语义态走 QSS 动态属性三档（数字静态，不逐帧动画）：
               run=运行中（流式/报错均计，error 不覆盖 busy 口径）；
               warn=待回答（question，需用户介入） */
            #teamGroupBadge[state="run"] {{
                color: {Colors.INFO};
                background: {Colors.HOVER_BG_STRONG};
                font-weight: 600;
            }}
            #teamGroupBadge[state="warn"] {{
                color: {Colors.WARNING};
                background: {Colors.HOVER_BG_STRONG};
                font-weight: 600;
            }}
        """)
        # header 是独立子控件（在 grp 主布局外），需要单独刷新样式避免主题切换遗漏
        header = getattr(grp, "_team_header", None)
        if header is not None:
            header.setStyleSheet("""
                QWidget#teamGroupHeader {
                    background: transparent;
                    border: none;
                }
            """)

    def _apply_team_compact(self, grp: "QFrame", compact: bool):
        """团队框 header 紧凑模式（侧边栏折叠态）：仅保留团队 icon

        compact=True：
          - 隐藏标题 label 与 new_task/add/close 按钮；
          - icon 无内容时用团队标题首字 + 主题强调色绘制占位并显示（矩阵 C1）；
          - header 设置 tooltip=团队标题（矩阵 C2）。
        compact=False：逐控件配对恢复——标题显示、new_task/add/close 恢复 hover 逻辑、
          icon 恢复原可见性与原数据（矩阵 D1 对称性）、tooltip 清空。
        幂等：相同状态重复调用直接返回。
        """
        header = getattr(grp, "_team_header", None)
        if header is None:
            return
        if getattr(grp, "_team_compact", False) == compact:
            return
        grp._team_compact = compact
        name_label = getattr(grp, "_team_name_label", None)
        close_btn = getattr(grp, "_team_close_btn", None)
        add_btn = getattr(grp, "_team_add_btn", None)
        new_task_btn = getattr(grp, "_team_new_task_btn", None)
        team_icon = getattr(grp, "_team_icon", None)
        grp._compact = compact
        badge = getattr(grp, "_team_badge", None)
        team_title = (name_label._full_text if name_label else "").strip() or "团队"

        if compact:
            # 记录恢复现场（icon 可见性 + 数据；用 isHidden 逆，与父链显示无关）
            grp._team_icon_orig_visible = not (team_icon and team_icon.isHidden())
            grp._team_icon_orig_data = None
            if team_icon is not None:
                grp._team_icon_orig_data = {
                    "initials": team_icon._initials,
                    "color": team_icon._color,
                    "fallback": team_icon._fallback_pixmap,
                }
                if getattr(grp, "_team_icon_key", None):
                    # 已有项目数据（set_team_project 写入过）→ 折叠态沿用项目
                    # icon，不替换为团队名首字母（折叠/展开 icon 统一为项目 icon）
                    team_icon.setVisible(True)
                else:
                    # 无项目数据 → 占位：任务标题首字 + 主题强调色
                    ch = team_title[0] if team_title else "?"
                    team_icon.set_project(ch, Colors.INFO)
                    team_icon.setVisible(True)
            if name_label is not None:
                name_label.setVisible(False)
            # 窄条放不下箭头与 badge：一并隐藏（展开态恢复显示）
            if badge is not None:
                badge.setVisible(False)
            if close_btn is not None:
                close_btn.setVisible(False)
            if add_btn is not None:
                add_btn.setVisible(False)
            if new_task_btn is not None:
                new_task_btn.setVisible(False)
            btn_area = getattr(grp, "_team_btn_area", None)
            if btn_area is not None:
                # 占位容器折叠态整体隐藏：窄条不放按钮区（C3），也避免 68px 空白
                btn_area.setVisible(False)
            header.setToolTip(team_title)
            # 折叠态：团队框边距从 (6,4,6,4) 收紧到 (1,3,1,3)。46px 窄条下
            # 6+6 侧边距 + 列表 2+2 已吃掉 16px，成员块只能挤在 34px 里且整体
            # 偏右 3px（实测块中心 x=21 vs 面板中线 x=23）；收紧后右侧与顶栏
            # 图标列对齐。展开态零影响。
            gp = grp.layout()
            if gp is not None:
                grp._team_margins_orig = gp.getContentsMargins()
                gp.setContentsMargins(1, 3, 1, 3)
                gp.setSpacing(2)
            # 折叠态增强窄条视觉边界：背景加深（P2-1 方案 B，仅折叠态）
            self._apply_team_group_style(grp, bg_alpha=70)
        else:
            orig = getattr(grp, "_team_margins_orig", None)
            if orig is not None:
                gp = grp.layout()
                if gp is not None:
                    gp.setContentsMargins(*orig)
                grp._team_margins_orig = None
            if name_label is not None:
                name_label.setVisible(True)
            btn_area = getattr(grp, "_team_btn_area", None)
            if btn_area is not None:
                btn_area.setVisible(True)
            if close_btn is not None:
                close_btn.setVisible(False)
            if add_btn is not None:
                add_btn.setVisible(False)
            if new_task_btn is not None:
                new_task_btn.setVisible(False)
            if team_icon is not None:
                # 折叠期间 set_team_project 写入/更新过项目数据（_team_icon_key
                # 非空）→ 以当前数据为准保留显示，不还原折叠前旧快照
                # （覆盖"折叠态创建/改项目 → 展开后项目 icon 消失"场景）
                if getattr(grp, "_team_icon_key", None):
                    team_icon.setVisible(True)
                    grp._team_icon_orig_data = None
                else:
                    # 折叠期间无项目数据 → 还原原数据与可见性（HexArgb 保留
                    # alpha，避免 rgba→hex 丢透明度）
                    data = getattr(grp, "_team_icon_orig_data", None) or {}
                    if data.get("fallback") is not None:
                        team_icon.set_fallback_pixmap(data["fallback"])
                        team_icon.setVisible(getattr(grp, "_team_icon_orig_visible", False))
                    elif data.get("initials"):
                        from PyQt5.QtGui import QColor as _QColor

                        team_icon.set_project(data["initials"], data["color"].name(_QColor.HexArgb))
                        team_icon.setVisible(getattr(grp, "_team_icon_orig_visible", False))
                    else:
                        # 折叠前无项目数据 → 恢复隐藏并清空占位符残留
                        team_icon._initials = ""
                        team_icon._fallback_pixmap = None
                        team_icon.setVisible(False)
            header.setToolTip("")
            # 展开态恢复原背景透明度（零回归）
            self._apply_team_group_style(grp, bg_alpha=40)
        self._update_team_badge(grp)
        header.update()

    def _maybe_remove_empty_group(self, team_id: str):
        """若指定 team 容器已无成员，从布局移除并 deleteLater。"""
        grp = self._team_groups.get(team_id)
        if grp is None:
            return
        # 若还有成员，不删
        if team_id in self._team_ids:
            return
        self._release_native_row(grp, grp._team_icon)
        self._team_groups.pop(team_id, None)

    def _rebuild_team_layout(self):
        """按当前 _team_ids 重建视觉布局：

        顺序：所有 team 容器（置顶，按 _items 中首次出现顺序排列）→ 所有
        独立 TabItem（无 team 归属）→ 末尾 stretch 始终在最末。团队成员在
        _items 中保留轻量状态记录，不创建隐藏成员行。

        已经就位的行留在原布局。单项增删只调整变动位置，保留其余行的焦点与几何。
        """
        teams = {}
        singles = []
        for i, team in enumerate(self._team_ids):
            if team:
                teams[team] = teams.get(team, 0) + 1
            else:
                singles.append(i)
        # 只比较数量会漏掉同一批中等量替换的会话。只存行的标识，不持有已删除控件。
        groups = [self._get_or_create_team_group(team) for team in teams]
        rows = [*groups, *(self._native_row(i) for i in singles)]
        snapshot = (tuple(map(id, rows)), tuple(teams.values()))
        if getattr(self, "_layout_snapshot", None) == snapshot:
            return
        self._layout_snapshot = snapshot
        for group, count in zip(groups, teams.values()):
            group._team_total = count
            self._update_team_badge(group)

        # 已移除的会话和空团队已由各自的删除路径脱离布局。需要交换位置的团队
        # 先移出再插入，避免重复挂载；尾部始终只留一个伸缩项。
        layout = self._list_layout
        for index, row in enumerate(rows):
            current = layout.itemAt(index)
            if current is None or current.widget() is not row:
                # 批量追加时当前位置是尾部伸缩项，后面不可能再有已挂载的行。
                if current is not None and current.widget() is not None and layout.indexOf(row) >= 0:
                    layout.removeWidget(row)
                layout.insertWidget(index, row)
        while layout.count() > len(rows) + 1:
            layout.takeAt(len(rows))
        last = layout.itemAt(len(rows))
        if last is None or last.widget() is not None:
            if last is not None:
                layout.takeAt(len(rows))
            layout.addStretch()

        # ── 列表模式复位：清掉树行化留下的行高 / 图标 / 字号 / margins 状态 ──
        # 同时强制可见：树里被折叠节点跳过的成员会被 WorkspaceTree.rebuild
        # 隐藏（否则会以旧几何继续绘制形成残影），切回列表必须显式显示，
        # 否则表现为「列表空白」。
        for i, item in enumerate(self._items):
            # 树行化复位（含行高/图标/字号/margins）；列表模式幂等无副作用
            item.set_tree_row(False)
            if isinstance(item, TabItem):
                item.setVisible(not self._team_ids[i])
        for grp in self._team_groups.values():
            grp.setVisible(True)

        # 折叠态重建后统一应用紧凑（补充点 1：重建不得出现非紧凑新控件）
        if self._collapsed:
            for item in self._items:
                item.set_compact(True)
            for grp in self._team_groups.values():
                self._apply_team_compact(grp, True)

    # ── 显示模式：列表 / 工作区树 ───────────────────────────────────
    def current_mode(self) -> str:
        """当前选择的显示模式（"list" / "tree"）"""
        return self._mode

    def set_mode(self, mode: str, persist: bool = True):
        """切换对话页面板显示模式

        Args:
            mode: PANEL_MODE_LIST / PANEL_MODE_TREE；非法值回落列表模式
            persist: 是否写入 Settings（启动时恢复上次选择）
        """
        mode = PANEL_MODE_TREE if mode == PANEL_MODE_TREE else PANEL_MODE_LIST
        # 实际发生切换 + 目标是工作区树模式 → 弹「开发测试中」提醒
        # 启动恢复路径不走 set_mode，所以启动不会触发；同模式重复点选也不会触发。
        if mode == PANEL_MODE_TREE and mode != self._mode:
            self._warn_tree_mode_in_dev()
        if persist and mode != self._mode:
            # ⚠️ 必须走 Settings.set(..., save=True)：直接给 item.value 赋值只改内存，
            # 不落盘。Settings.save() 在退出流程里被三层防护拦住（_closing_down /
            # _closing / QApplication.closingDown），靠「之后某个别的设置顺带 save」
            # 才能写进 app.config —— 表现为「退出前切回列表，重开又变回树模式」。
            try:
                cfg = base_settings()
                cfg.set(cfg.tab_panel_mode, mode, save=True)
            except Exception:
                pass
        self._mode = mode
        self._apply_mode_visibility()

    def _warn_tree_mode_in_dev(self):
        """切到工作区树模式时弹出 mask dialog 提醒「开发测试中，谨慎使用」

        复用 plugins.qt_frontend.widgets.common_dialogs.InfoDialog，保持项目统一弹窗风格。
        弹窗失败/异常不影响切换 —— 提醒是辅助的，不应阻断用户操作。
        """
        try:
            from .common_dialogs import InfoDialog

            host = self.window()
            dialog = InfoDialog(
                title="工作区模式 · 开发中",
                content=(
                    "工作区模式（按项目 / 工作树归组）功能仍在开发测试中，\n"
                    "可能存在不稳定或边界 case，请谨慎使用并留意后续更新。"
                ),
                confirm_text="知道了",
                parent=host if host is not None else self,
            )
            dialog.exec_()
        except Exception:
            logger.exception("工作区模式提醒弹窗失败")

    @staticmethod
    def _embedded_history_context(registry):
        """仅允许随包的侧栏历史页复用桌面文档宿主，覆盖版仍走插件宿主。"""
        from pathlib import Path

        context = {"embedded": True}
        if os.environ.get("DRIFOX_SHARED_PLUGIN_SERVO") == "0" or os.environ.get("DRIFOX_SHARED_SERVO") == "0":
            return context
        path = registry.get_plugin_path("history-manager")
        if path and Path(path).resolve() == Path(__file__).resolve().parents[2] / "history-manager":
            from .servo_view import chat_servo_owner, plugin_servo_owner

            def owner(remote):
                return plugin_servo_owner(remote=True) if remote else chat_servo_owner(None)

            context["owner_factory"] = owner
        return context

    def _ensure_history_page(self, *, allow_create: bool):
        """确保侧栏历史会话 Web 页已创建（history-manager 插件提供）。

        页面实例经插件的 HistoryService.create_page 创建（与浮动卡共用同一
        页面类）；插件未加载 / 被禁用 / 创建失败时返回 None，调用方回落原生
        tab 列表（_scroll_area）。
        """
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry.get_instance()
            svc = registry.get_service("service.history-manager:history")
        except Exception:
            svc = None
        page = getattr(self, "_history_page", None)
        if page is not None:
            alive = True
            try:
                from PyQt5 import sip

                alive = not sip.isdeleted(page)
            except Exception:
                pass
            pages = svc.pages() if svc is not None and hasattr(svc, "pages") else []
            if alive and svc is not None and any(p is page for p in pages):
                return page
            # 已销毁 / 插件热重载后旧页脱离新服务 / 插件被卸载：销毁旧页后重建
            self._history_page = None
            try:
                page.setParent(None)
                page.deleteLater()
            except RuntimeError:
                pass
        # 非历史模式只清理失效的旧页，等实际展开列表时再启动 WebView。
        if not allow_create:
            return None
        create_page = getattr(svc, "create_page", None)
        if not callable(create_page):
            return None
        try:
            page = create_page(self._history_host, self._embedded_history_context(registry))
        except Exception:
            logger.exception("[TabPanel] 创建历史会话 Web 页失败")
            return None
        if not isinstance(page, QWidget):
            return None
        self._history_page = page
        self._history_host.layout().addWidget(page)
        page.setVisible(True)
        return page

    def _sync_history_list(self):
        """跟随历史服务切换内嵌页与原生列表，不重建会话行或工作区树。"""
        custom_list = self._active_titlebar_list_id is not None
        tree_active = self._mode == PANEL_MODE_TREE and not self._collapsed
        show_history = not (custom_list or tree_active or self._collapsed)
        page = self._ensure_history_page(allow_create=show_history)
        self._history_search_btn.setVisible(show_history and callable(getattr(page, "open_search", None)))
        if custom_list:
            return
        history_active = show_history and page is not None
        if not self._collapsed:
            self._top_bar.layout().setContentsMargins(3, 6, 5, 0 if history_active else 8)
        # 同一空间只给一个列表，避免两者短暂平分高度，导致 Web 页多排版一帧。
        if not history_active:
            self._history_host.hide()
        self._scroll_area.setVisible(not tree_active and not history_active)
        if history_active:
            self._history_host.show()
            self._stop_anim_timer()
        elif self._streaming_count + self._question_count + self._error_count + self._unread_count:
            self._ensure_anim_timer()

    def _apply_plugin_bar_visibility(self):
        """独占列表只保留页签行。切回编码时按最新注册表恢复插件入口。"""
        active = self._titlebar_list_infos.get(self._active_titlebar_list_id)
        hidden = bool(active and (getattr(active, "metadata", None) or {}).get("hide_plugin_bar"))
        system = not hidden and bool(self._system_plugin_buttons)
        custom = not hidden and bool(self._custom_plugin_entries)
        self._system_plugin_section.setVisible(system)
        self._custom_plugin_card.setVisible(custom)
        self._plugin_separator_2.setVisible(system or custom)

    def _apply_mode_visibility(self, rebuild: bool = True):
        """按「当前模式 + 折叠态」决定两个滚动区的可见性并重建对应布局

        收起态（46px 窄条）放不下工作区树，统一降级为列表渲染；侧栏重新
        展开后自动回到用户选择的模式（_mode 本身不被改写）。

        Args:
            rebuild: 是否立即重建布局。构造期传 False —— 见 _setup_ui 末尾
                的延后构建说明（宿主 TabManagerWindow 可能还没初始化完）。
        """
        self._apply_plugin_bar_visibility()
        custom_list_active = self._active_titlebar_list_id is not None
        if custom_list_active:
            self._stop_anim_timer()
            self._top_bar.setVisible(False)
            if self._tree_scroll is not None:
                self._tree_scroll.setVisible(False)
            if self._tree_header is not None:
                self._tree_header.setVisible(False)
            if self._scroll_area is not None:
                self._scroll_area.setVisible(False)
            if self._history_host is not None:
                self._history_host.setVisible(False)
            if self._titlebar_list_host is not None:
                self._titlebar_list_host.setVisible(True)
            self._apply_titlebar_list_mode()
            return
        tree_active = self._mode == PANEL_MODE_TREE and not self._collapsed
        self._top_bar.setVisible(True)
        self._sync_history_list()
        if self._tree_scroll is not None:
            self._tree_scroll.setVisible(tree_active)
        if self._tree_header is not None:
            self._tree_header.setVisible(tree_active)
        if self._tree_widget is not None:
            self._tree_widget.set_compact(self._collapsed)
        # 顶栏改版后无独立模式标题（「新建对话」行替代），标题语义由列表自身承载。
        # ⚠️ 切换容器后两侧布局都被搬空过，必须作废两边的快照缓存：
        # 否则 _rebuild_team_layout / _rebuild_tree_layout 会因签名未变直接
        # return —— 表现为「切回列表后空白」或「树模式专属状态没复位」。
        self._layout_snapshot = None
        self._tree_snapshot = None
        if rebuild or self._native_layout_pending:
            self._rebuild_layout()

    def _rebuild_layout(self):
        """Web 页或插件列表占用侧栏时只记下变更，返回原生容器后统一排版。"""
        if self._batch_adding() or getattr(self, "_batch_remove_depth", 0):
            return
        if not self._native_rows_active():
            self._native_layout_pending = True
            # 隐藏期间可能等量替换行，单看数量和团队索引会错误命中快照。
            self._layout_snapshot = None
            self._tree_snapshot = None
            return
        self._native_layout_pending = False
        if self._mode == PANEL_MODE_TREE and not self._collapsed:
            self._rebuild_tree_layout()
        else:
            self._rebuild_team_layout()

    def refresh_tree(self):
        """外部数据变更（新建/归档历史会话等）后强制刷新工作区树

        作废签名缓存，保证下一次重建一定真正执行。
        """
        self._tree_snapshot = None
        self._rebuild_layout()

    def _on_tree_expansion_changed(self, state):
        """树的折叠态变化 → 落 app_state（重启后保持展开现场）

        折叠态属「上次状态」而非用户偏好，存 app_state.json，不进系统配置。
        每次点箭头都会变，这里做一次 400ms 去抖合并写盘，避免连点箭头时反复写文件。
        """
        try:
            self._pending_expansion = dict(state or {})
            timer = getattr(self, "_expansion_save_timer", None)
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.setInterval(400)
                timer.timeout.connect(self._flush_expansion_state)
                self._expansion_save_timer = timer
            timer.start()
        except Exception:
            pass

    def _flush_expansion_state(self):
        """去抖到期：把折叠态真正写盘（app_state.json）"""
        try:
            base_state.set("workspace_tree_expansion", dict(self._pending_expansion or {}))
        except Exception:
            pass

    def _active_list_container(self) -> QWidget:
        """当前生效的列表容器。"""
        if self._active_titlebar_list_id is not None:
            widget = self._titlebar_list_widgets.get(self._active_titlebar_list_id)
            if widget is not None:
                return widget
        if self._tree_widget is not None and self._mode == PANEL_MODE_TREE and not self._collapsed:
            return self._tree_widget
        return self._list_widget

    @property
    def active_titlebar_list_id(self) -> Optional[str]:
        """当前显示的标题栏配套列表 ID。"""
        return self._active_titlebar_list_id

    def _expand_titlebar_list(self) -> None:
        if self._collapsed:
            self._toggle_sidebar()

    def _apply_titlebar_list_mode(self) -> None:
        tab_id = self._active_titlebar_list_id
        if tab_id is None:
            return
        widget = self._titlebar_list_widgets[tab_id]
        info = self._titlebar_list_infos[tab_id]
        compact = getattr(widget, "set_compact", None)
        has_compact = callable(compact)
        if callable(compact):
            try:
                compact(self._collapsed)
            except Exception:
                logger.exception(f"[TabPanel] {info.plugin_name}/{tab_id} 切换列表折叠态失败")
                has_compact = False
        use_button = self._collapsed and not has_compact
        widget.setVisible(not use_button)
        button = self._list_expand_button
        if use_button:
            from ..dependencies import plugin_catalog

            icon = QIcon(info.icon_path)
            if icon.isNull():
                icon = self._get_plugin_icon(plugin_catalog, info.plugin_name)
            button.setIcon(icon if icon and not icon.isNull() else get_icon("tab切换"))
            label = f"展开{info.label or tab_id}列表"
            button.setToolTip(label)
            button.setAccessibleName(label)
        button.setVisible(use_button)

    def has_titlebar_list(self, tab_id: str) -> bool:
        return tab_id in self._titlebar_list_infos

    def sync_titlebar_lists(self, infos) -> None:
        """同步注册表中的标题栏配套列表，并清理热卸载的 widget。"""
        incoming = {info.tab_id: info for info in infos or ()}
        active_id = self._active_titlebar_list_id
        for tab_id in list(self._titlebar_list_infos):
            if tab_id in incoming and self._titlebar_list_infos[tab_id] is incoming[tab_id]:
                continue
            widget = self._titlebar_list_widgets.pop(tab_id, None)
            if widget is not None:
                widget.hide()
                widget.deleteLater()
            self._titlebar_list_infos.pop(tab_id, None)
        self._titlebar_list_infos.update(incoming)
        if active_id not in incoming:
            self.show_conversation_list()
        elif active_id not in self._titlebar_list_widgets:
            self._active_titlebar_list_id = None
            self.show_titlebar_list(active_id)

    def show_titlebar_list(self, tab_id: str) -> bool:
        """显示指定标题栏 tab 的插件列表，首次显示时惰性创建。"""
        info = self._titlebar_list_infos.get(tab_id)
        if info is None:
            return False
        widget = self._titlebar_list_widgets.get(tab_id)
        if widget is None:
            host = self._resolve_tab_host()
            from ..ui_plugin_registry import callback_context

            def list_context():
                window = host.get_current_window() if host is not None else None
                snapshot = getattr(window, "_resolve_theme_snapshot", None)
                theme = snapshot() if callable(snapshot) else {"is_dark": isDarkTheme()}
                return callback_context(
                    info.plugin_name, window, {**theme, "tab_id": tab_id, "list_id": tab_id, "panel": self}
                )

            try:
                if info.accepts_context:
                    context = list_context()
                    context["context_provider"] = list_context
                    widget = info.widget_factory(self._titlebar_list_host, context)
                else:
                    widget = info.widget_factory(self._titlebar_list_host)
                if not isinstance(widget, QWidget):
                    raise TypeError("列表工厂必须返回 QWidget")
            except Exception:
                logger.exception(f"[TabPanel] {info.plugin_name}/{tab_id} 创建列表失败")
                widget = QLabel(f"{info.label or tab_id}列表加载失败", self._titlebar_list_host)
                widget.setWordWrap(True)
                widget.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
            self._titlebar_list_widgets[tab_id] = widget
            self._titlebar_list_host.layout().addWidget(widget)
        refresh_data = getattr(widget, "refresh_data", None)
        if callable(refresh_data):
            try:
                refresh_data()
            except Exception:
                logger.exception(f"[TabPanel] {info.plugin_name}/{tab_id} 刷新列表失败")
        for current_id, current in self._titlebar_list_widgets.items():
            if current_id != tab_id:
                current.hide()
        self._active_titlebar_list_id = tab_id
        self._apply_mode_visibility(rebuild=False)
        return True

    def show_conversation_list(self) -> None:
        """回到内置会话列表区域。"""
        if self._active_titlebar_list_id is None:
            return
        self._active_titlebar_list_id = None
        for widget in self._titlebar_list_widgets.values():
            widget.setVisible(False)
        if self._titlebar_list_host is not None:
            self._titlebar_list_host.setVisible(False)
        self._apply_mode_visibility(rebuild=False)

    # ── 工作区树：数据编排 + 布局重建 ───────────────────────────────
    def _tab_owners(self, record_by_sid: dict, current_sid: str, current_project: str) -> List[tuple]:
        """按 _items 顺序收集每个活动会话行的 (项目, 工作树, team_id)

        单窗口化后 TabPanel 的每一行是活动会话条上的一条会话（行 ↔ session_id
        见 _item_sids），与 host._windows（至多唯一视图一项）不再一一对应；
        旧口径按 windows[i] 取项目，第 2 行起会全部落到「默认项目」。项目优先取
        历史记录，其次活动表 row.project，再次（当前会话）窗口项目。
        """
        owners: List[tuple] = []
        for i in range(len(self._items)):
            sid = self._item_sids[i] if i < len(self._item_sids) else ""
            rec = record_by_sid.get(sid) or {}
            project = str(rec.get("project") or "").strip()
            if not project and sid:
                project = self._activity_project(sid)
            if not project and sid and sid == current_sid:
                project = current_project
            owners.append(
                (project or "默认项目", str(rec.get("worktree_path") or "").strip(), self._team_ids[i])
            )
        return owners

    @staticmethod
    def _activity_project(sid: str) -> str:
        """活动会话行的归属项目（未落历史的新会话只能从活动表取）"""
        try:
            from ..dependencies import session_activity

            row = session_activity.activity(sid)
            return str(getattr(row, "project", "") or "").strip()
        except Exception:
            return ""

    @staticmethod
    def _window_session_id(win) -> str:
        """窗口当前会话的 session_id（取不到返回空串）"""
        try:
            sm = getattr(win, "session_manager", None)
            sess = sm.get_current_session() if sm is not None else None
            return str(getattr(sess, "session_id", "") or "") if sess is not None else ""
        except Exception:
            return ""

    def _open_session_ids(self, windows) -> set:
        """已打开会话的 session_id 集合（历史列表里剔除，避免与活动行重复）

        含活动条上的全部会话（运行中/等待回答/报错）与窗口当前会话。
        """
        ids = {str(sid) for sid in self._item_sids if sid}
        for win in windows:
            sid = self._window_session_id(win)
            if sid:
                ids.add(sid)
        return ids

    def _collect_tree_specs(self) -> List[TreeNodeSpec]:
        """编排工作区树节点（v2 扁平结构）：项目 → 会话（置顶组 / 已打开 / 历史）

        节点必须按「父在前、子在后」输出；WorkspaceTree 遇到折叠的父节点会
        整体跳过其后续子节点（懒构建，不创建 widget）。

        v2 变化：去掉工作树中间层（工作树名降级为会话行副行的信息位）；
        置顶会话跨分组提到项目内最前（已打开 + 历史混排）。
        """
        specs: List[TreeNodeSpec] = []
        if self._tree_widget is None:
            return specs

        # 构造期窗口可能尚未就绪。全部窗口关闭时仍从共享历史服务取数据。
        try:
            host = self._resolve_tab_host()
            windows = list(getattr(host, "_windows", []) or [])
            current = host.get_current_window() if hasattr(host, "get_current_window") else None
            source = current if current is not None else (windows[-1] if windows else None)
            history = getattr(getattr(source, "backend", None), "history_manager", None)
        except Exception:
            windows, current, history = [], None, None
        if history is None:
            try:
                from drifox_zero.application import service as _service

                history = _service("service.session_storage:history")()
            except Exception:
                history = None
        # 只为已打开的会话建立 ID 索引，其余历史直接按项目分组。
        open_sids = self._open_session_ids(windows)
        record_by_sid: dict = {}
        plain_by_project: dict[str, list] = {}
        try:
            all_sessions = history.get_history_list(merge_team=True) if history is not None else []
        except Exception:
            all_sessions = []
        for rec in all_sessions or ():
            sid = str(rec.get("session_id") or "")
            if sid in open_sids:
                record_by_sid[sid] = rec
            elif not rec.get("team_merged"):
                project = (rec.get("project") or "").strip() or "默认项目"
                plain_by_project.setdefault(project, []).append(rec)

        cur_project = (getattr(current, "_current_project", "") or "").strip()
        owners = self._tab_owners(record_by_sid, self._window_session_id(current), cur_project)
        # 活动条只扫一次。同一团队用第一个成员的项目定位入口，人数按全部成员计算。
        opened_by_project: dict[str, list] = {}
        team_counts: dict[str, int] = {}
        for i, (project, wt, tid) in enumerate(owners):
            opened = opened_by_project.setdefault(project, [])
            if tid:
                team_counts[tid] = team_counts.get(tid, 0) + 1
                if team_counts[tid] > 1:
                    continue
            opened.append((i, wt))
        for tid, count in team_counts.items():
            group = self._get_or_create_team_group(tid)
            group._team_total = count
            self._update_team_badge(group)

        try:
            projects = dict.fromkeys(str(p) for p in (history.get_projects() if history is not None else []))
        except Exception:
            projects = {}
        projects.update(dict.fromkeys(opened_by_project))
        if not projects:
            projects["默认项目"] = None
        if not cur_project and owners:
            cur_project = owners[0][0]
        if cur_project in projects:
            del projects[cur_project]
            project_order = [cur_project, *projects]
        else:
            project_order = sorted(projects)

        # 只探测本次实际展示的工作树。大量历史会话共享目录，逐条查 .git
        # 会阻塞侧栏，跨轮缓存又会漏掉刚被删除的工作树。
        resolved_paths = {"": ""}

        def resolve_path(wt: str) -> str:
            if wt not in resolved_paths:
                resolved_paths[wt] = self._resolve_worktree(wt, ())
            return resolved_paths[wt]

        for project in project_order:
            plain = plain_by_project.get(project, ())
            opened_pairs = opened_by_project.get(project, ())
            has_open = bool(opened_pairs)
            p_initials, p_color = _project_icon_data(project)
            specs.append(
                TreeNodeSpec(
                    key=f"project:{project}",
                    kind=KIND_PROJECT,
                    title=project,
                    indent=_TREE_INDENT_PROJECT,
                    icon="folder",
                    # 项目根用项目 icon（缩写字色块），与 Tab 上的项目头像同一套视觉
                    initials=p_initials,
                    color=p_color,
                    # 计数 tag 已去掉（用户要求）；总数转为副行文本 + tooltip
                    is_project=True,
                    subtitle=f"{len(plain) + len(opened_pairs)} 个会话",
                    active_count=len(opened_pairs),
                    project=project,
                    worktree="",
                    tooltip=f"项目：{project}\n历史会话 {len(plain)} · 已激活 {len(opened_pairs)}",
                    bold=True,
                    expanded_by_default=(project == cur_project or has_open),
                )
            )

            # 置顶历史和活动行统一按时间排序，普通历史只准备首页。
            pinned = []
            recent = []
            for rec in plain:
                if rec.get("pinned"):
                    wt = resolve_path((rec.get("worktree_path") or "").strip())
                    pinned.append((rec.get("last_time") or "", self._session_spec(project, wt, rec)))
                elif len(recent) < _TREE_MAX_SESSIONS:
                    recent.append(rec)
            active = []
            for i, wt in opened_pairs:
                rec = record_by_sid.get(self._opened_session_id(i)) or {}
                spec = self._opened_tab_spec(i, project, resolve_path(wt), rec)
                if rec.get("pinned"):
                    pinned.append((rec.get("last_time") or "", spec))
                else:
                    active.append(spec)

            pinned.sort(key=lambda pair: pair[0], reverse=True)
            specs.extend(spec for _, spec in pinned)
            specs.extend(active)
            for rec in recent:
                wt = resolve_path((rec.get("worktree_path") or "").strip())
                specs.append(self._session_spec(project, wt, rec))
        return specs

    def _opened_session_id(self, index: int) -> str:
        """第 index 个活动会话行的 session_id（取不到返回空串）"""
        if 0 <= index < len(self._item_sids):
            return self._item_sids[index]
        return ""

    def _session_spec(self, project: str, wt: str, rec: dict) -> TreeNodeSpec:
        """历史会话的 TreeNodeSpec（两行式副行：预览·工作树名 | 时间右对齐）"""
        sid = str(rec.get("session_id") or "")
        title = (rec.get("title") or "").strip() or "未命名会话"
        sub, when = self._session_subtitle_parts(rec, wt)
        return TreeNodeSpec(
            key=f"session:{sid}",
            kind=KIND_SESSION,
            title=title,
            indent=_TREE_INDENT_SESSION,
            project=project,
            worktree=wt,
            record=rec,
            tooltip=title,
            subtitle=sub,
            subtitle_time=when,
        )

    def _opened_tab_spec(self, index: int, project: str, wt: str, rec: dict) -> TreeNodeSpec:
        """已打开对话页的 TreeNodeSpec（两行式副行；副行数据由 TabItem 逐帧同步）"""
        team_id = self._team_ids[index]
        if team_id:
            return TreeNodeSpec(
                key=f"team:{team_id}",
                kind=KIND_WIDGET,
                title="",
                indent=_TREE_INDENT_TAB,
                widget=self._team_groups[team_id],
            )
        row = self._native_row(index)
        sub, when = self._session_subtitle_parts(rec, wt)
        sid = self._opened_session_id(index)
        return TreeNodeSpec(
            key=f"tab:{sid or index}",
            kind=KIND_WIDGET,
            title="",
            indent=_TREE_INDENT_TAB,
            widget=row,
            record=rec,
            subtitle=sub,
            subtitle_time=when,
        )

    @staticmethod
    def _session_subtitle_parts(rec: dict, wt: str) -> tuple:
        """会话行副行拆两段：(左段预览·工作树名, 右段相对时间)

        时间必须独立成段——右对齐要求它在自己的控件里（与左段混在一条
        省略文本里，省略长度一变时间位置就飘）。
        """
        from ..dependencies import session_preview

        parts: List[str] = []
        preview = str((rec or {}).get("preview") or "").strip()
        if preview:
            parts.append(preview)
        if wt:
            parts.append(os.path.basename(wt.rstrip("/\\")) or wt)
        _rec = rec or {}
        # 右侧时间取最后一条真实用户消息时间（与列表排序键一致），存量缺失回退 last_time
        when = session_preview.format_relative_time(str(_rec.get("last_user_ts") or _rec.get("last_time") or ""))
        return " · ".join(parts), when

    @staticmethod
    def _norm_registered(registered) -> list:
        """预计算已登记 worktree 的归一化三元组 (原路径, norm, norm+分隔符)

        ⚠️ normpath/normcase 不能放在 _resolve_worktree 里逐条会话重算：那是
        O(会话数 × 已登记工作树数)，历史一多就把侧栏重建拖成秒级。
        """
        out = []
        for p in registered or ():
            kn = os.path.normcase(os.path.normpath(p))
            out.append((p, kn, kn.rstrip(os.sep) + os.sep))
        return out

    @staticmethod
    def _resolve_worktree(wt: str, registered_norm) -> str:
        """把一个「工作目录路径」归一到树里的一个工作树节点，"" 表示主仓库

        会话记录里的 worktree_path 存的是**当前工作目录**，不一定是工作树：它可能是
        主仓库根目录、~/.drifox/workspaces/<项目名> 这类临时目录，或者指向一个已被
        外部删除的路径。直接拿它建节点就会长出「与项目同名的幽灵工作树」。

        判定顺序（全走文件系统判断，**不起 git 子进程** —— 本方法在树每次重建时
        对每条会话调用一次，起子进程会把侧栏卡住）：
        1. 空 / 目录已不存在 → 主仓库
        2. 命中已知工作树列表（调用方传入的预计算归一化三元组）→ 原样
        3. 位于某个已知工作树之下 → 归到该工作树
        4. .git 是**文件**且指向的 gitdir 存在（git worktree 特征）→ 原样
        5. 其余（主仓库根目录 / 临时工作目录 / 非 git 目录 / zombie worktree）→ 主仓库
        """
        if not wt or not os.path.isdir(wt):
            return ""
        norm = os.path.normcase(os.path.normpath(wt))
        for known, kn, kn_slash in registered_norm:
            if norm == kn or norm.startswith(kn_slash):
                return known
        from ..dependencies import git_worktree

        return wt if git_worktree.GitWorktreeDetector.is_valid_worktree_link(wt) else ""

    def _rebuild_tree_layout(self):
        """树模式布局重建：把已打开的 Tab / 历史会话挂进 项目→会话 树里（v2 扁平）

        与 _rebuild_team_layout 平级：两者都只读 _items / _team_ids，只是决定
        widget 摆进哪个容器。QLayout.addWidget 会自动 reparent，切模式无需搬运。
        """
        if self._tree_widget is None:
            return
        specs = self._collect_tree_specs()
        # 签名快照：节点关键展示字段（含副行左右段/置顶），未变则跳过重建
        snapshot = tuple(
            (
                s.key, s.title, s.subtitle, s.subtitle_time, s.active_count, s.tooltip, s.avatar_sig,
                s.worktree, bool((s.record or {}).get("pinned")), id(s.widget),
            )
            for s in specs
        )
        if getattr(self, "_tree_snapshot", None) == snapshot:
            return
        self._tree_snapshot = snapshot
        self._tree_widget.rebuild(specs)
        compact = self._collapsed
        for i, item in enumerate(self._items):
            # 团队成员行的轻量状态记录不进树；对应 TabItem 占位一律隐藏
            if self._team_ids[i] and isinstance(item, TabItem):
                item.hide()
        # 已打开行的副行/置顶态：按 spec widget 引用回填（不按行号拼 key，活动条移行不串行）
        for spec in specs:
            item = spec.widget
            if spec.kind == KIND_WIDGET and isinstance(item, TabItem):
                # 已打开对话页树行化：44px 两行式 / 无项目图标 / 淡靛蓝选中 / hover 才显关闭钮
                item.set_tree_row(True)
                item.set_tree_subtitle(spec.subtitle, spec.subtitle_time)
                item.set_pinned(bool((spec.record or {}).get("pinned", False)))
                item.set_compact(compact)

    def _on_tree_pin_session(self, record, pinned: bool):
        """历史会话行图钉：写置顶标记后刷新树（置顶会跨分组重排）

        ⚠️ 写路径同样走「窗口链 → 全局单例」回落：无窗口时仍要能切置顶
        （HistoryManager 是全局单例，与窗口存活无关）。
        """
        try:
            sid = str((record or {}).get("session_id") or "")
            if not sid:
                return
            host = self._resolve_tab_host()
            current = host.get_current_window() if hasattr(host, "get_current_window") else None
            history = getattr(getattr(current, "backend", None), "history_manager", None)
            if history is None:
                from drifox_zero.application import service as _service

                history = _service("service.session_storage:history")()
            if history is None:
                return
            history.set_session_pinned(sid, bool(pinned))
            self.refresh_tree()
        except Exception as e:
            logger.warning(f"[TabPanel] 会话置顶失败: {e}")

    def _on_tab_pin_toggle(self, index: int):
        """已打开 Tab 的图钉点击：按当前态取反后写置顶"""
        if not (0 <= index < len(self._items)):
            return
        sid = self._opened_session_id(index)
        if not sid:
            return
        self._on_tree_pin_session({"session_id": sid}, not self._items[index]._pinned)

    def remove_tab(self, index: int):
        """移除指定索引的 Tab"""
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            # 移除标签时同步全部动画状态，避免等待回答计数残留导致空闲定时器空转。
            if item._streaming:
                self._streaming_count = max(0, self._streaming_count - 1)
            if item._stream_error:
                self._error_count = max(0, self._error_count - 1)
            if item._question:
                self._question_count = max(0, self._question_count - 1)
            if item._unread:
                self._unread_count = max(0, self._unread_count - 1)
            if self._streaming_count + self._question_count + self._error_count + self._unread_count == 0:
                self._stop_anim_timer()
            if isinstance(item, TabItem):
                self._release_native_row(item, item._icon_widget)

            self._item_sids.pop(index)
            old_team = self._team_ids.pop(index)
            # 同步递减所属团队框 badge 增量计数（成员总数由后续重建刷新）
            if old_team:
                grp = self._team_groups.get(old_team)
                if grp is not None:
                    if grp._last_member is item:
                        grp._last_member = None
                    if self._active_index == index:
                        self._set_team_selected(grp, False)
                    if item._streaming:
                        grp._team_streaming_count = max(0, grp._team_streaming_count - 1)
                    if item._stream_error:
                        grp._team_error_count = max(0, grp._team_error_count - 1)
                    if item._question:
                        grp._team_question_count = max(0, grp._team_question_count - 1)
                    self._update_team_badge(grp)

            # 批量删除模式（begin_batch_remove/end_batch_remove 包围）：空组清理
            # 与视觉布局重建延迟到 end_batch_remove 统一执行，避免连续删除 N 个
            # tab 触发 O(N²) 全量重建（与 begin_batch_add 对称）。
            if getattr(self, "_batch_remove_depth", 0) > 0:
                # 轻量团队状态没有布局项，批量结束时统一清理可能变空的组。
                if old_team:
                    # 记录可能变空的 team，end 时统一判定清理
                    if not hasattr(self, "_pending_empty_teams"):
                        self._pending_empty_teams = set()
                    self._pending_empty_teams.add(old_team)
            else:
                # 若被移除 tab 所在 team 已空，移除 group 容器
                if old_team:
                    self._maybe_remove_empty_group(old_team)
                # 重建视觉布局：removeWidget 仅脱绑 widget，不重新排序，
                # 删除前部独立 tab 后剩余独立 tab 会停留在 team 容器之后。
                self._rebuild_layout()

            # 更新选中态
            if self._active_index == index:
                self._active_index = -1
                # 切换到相邻 Tab
                new_idx = min(index, len(self._items) - 1) if self._items else -1
                if old_team and not getattr(self, "_batch_remove_depth", 0) and old_team in self._team_ids:
                    self._activate_team(old_team)
                else:
                    self.set_active_index(new_idx)
            elif self._active_index > index:
                self._active_index -= 1
            if old_team and not getattr(self, "_batch_remove_depth", 0):
                self.teamMembersChanged.emit()

    def set_active_index(self, index: int):
        """设置选中 Tab"""
        # 取消旧的选中态
        if 0 <= self._active_index < len(self._items):
            old_item = self._items[self._active_index]
            if self._active_index != index and not self._team_at(self._active_index):
                old_item.set_selected(False)
            if isinstance(old_item, TabItem):
                old_item._cancel_close_confirm()  # 切换选中时取消旧 tab 的关闭确认态
                close_btn = old_item.__dict__.get("_close_btn")
                if close_btn is not None:
                    close_btn.setVisible(False)

        old_team = self._team_at(self._active_index)
        new_team = self._team_at(index)
        if old_team and old_team != new_team and old_team in self._team_groups:
            self._set_team_selected(self._team_groups[old_team], False)
        if new_team and new_team in self._team_groups:
            grp = self._team_groups[new_team]
            grp._last_member = self._items[index]
            self._set_team_selected(grp, True)
        self._active_index = index

        # 设置新的选中态
        if 0 <= index < len(self._items):
            if not new_team:
                self._items[index].set_selected(True)
            self.tabSelected.emit(index)

    def update_tab_title(self, index: int, title: str):
        """更新 Tab 标题"""
        if 0 <= index < len(self._items):
            self._items[index].set_title(title)

    def update_tab_project(self, index: int, initials: str, color_rgba: str, text_color: str = ""):
        """更新 Tab 的项目头像（缩写+颜色，直接 QPainter 绘制；text_color 固定字色，空=自适应）"""
        if 0 <= index < len(self._items):
            self._items[index].set_project(initials, color_rgba, text_color)

    def update_tab_capsule(self, index: int, text: str):
        """显示团队角色胶囊"""
        if 0 <= index < len(self._items):
            item = self._items[index]
            old = item._role_text
            item.set_capsule(text)
            # ⭐ leader 状态变化（补设/移除胶囊）→ 触发团队内重排置顶。
            # 非 leader 变化的更新被 _layout_snapshot 快照拦截，开销可忽略。
            if not self._batch_adding() and old != text and self._team_ids[index]:
                if (old == _LEADER_AGENT) != (text == _LEADER_AGENT):
                    self._rebuild_layout()
                self.teamMembersChanged.emit()

    def update_tab_member_time(self, index: int, text: str):
        """更新团队模式成员行右侧「最后活动时间」（非团队行无效果）"""
        if 0 <= index < len(self._items):
            self._items[index].set_member_time(text)

    def clear_tab_capsule(self, index: int):
        """隐藏团队角色胶囊"""
        if 0 <= index < len(self._items):
            item = self._items[index]
            item.clear_capsule()
            # ⭐ 角色胶囊被移除（leader 退出团队）→ 重排（与 update_tab_capsule 对称）
            self._rebuild_layout()

    def update_tab_streaming(self, index: int, streaming: bool, error: bool = False):
        """更新 Tab 的流式/错误状态"""
        if not (0 <= index < len(self._items)):
            return
        item = self._items[index]
        old_streaming = item._streaming
        old_error = item._stream_error
        # old/new 早退守卫（对齐 update_tab_question）：同参重复调用零开销
        if old_streaming == streaming and old_error == error:
            return
        item.set_streaming(streaming, error)
        if streaming and not old_streaming:
            self._streaming_count += 1
            self._ensure_anim_timer()
        elif not streaming and old_streaming:
            self._streaming_count = max(0, self._streaming_count - 1)
        if error and not old_error:
            # 报错同样驱动动画（红色快闪的相位源）
            self._error_count += 1
            self._ensure_anim_timer()
        elif not error and old_error:
            self._error_count = max(0, self._error_count - 1)
        if self._streaming_count + self._question_count + self._error_count + self._unread_count == 0:
            self._stop_anim_timer()
        # 团队框 badge 增量计数同步（仅状态迁移分支走到这里）
        grp = self._team_groups.get(self._team_ids[index])
        if grp is not None:
            if streaming != old_streaming:
                grp._team_streaming_count = max(0, grp._team_streaming_count + (1 if streaming else -1))
            if error != old_error:
                grp._team_error_count = max(0, grp._team_error_count + (1 if error else -1))
            self._update_team_badge(grp)

    def update_tab_question(self, index: int, question: bool):
        """更新 Tab 的 question 状态（AI 提问等待用户回答）"""
        if not (0 <= index < len(self._items)):
            return
        old = self._items[index]._question
        if old == question:
            return
        self._items[index].set_question(question)
        if question:
            self._question_count += 1
            self._ensure_anim_timer()
        else:
            self._question_count = max(0, self._question_count - 1)
            if self._streaming_count + self._question_count + self._error_count + self._unread_count == 0:
                self._stop_anim_timer()
        # 团队框 badge 增量计数同步（仅状态迁移分支走到这里）
        grp = self._team_groups.get(self._team_ids[index])
        if grp is not None:
            grp._team_question_count = max(0, grp._team_question_count + (1 if question else -1))
            self._update_team_badge(grp)

    def update_tab_unread(self, index: int, unread: bool):
        """更新 Tab 的未读态（后台运行结束滞留：项目 icon 蓝闪，已读即消失）"""
        if not (0 <= index < len(self._items)):
            return
        item = self._items[index]
        unread = bool(unread)
        if bool(getattr(item, "_unread", False)) == unread:
            return
        item.set_unread(unread)
        if unread:
            self._unread_count += 1
            self._ensure_anim_timer()
        else:
            self._unread_count = max(0, self._unread_count - 1)
            if self._streaming_count + self._question_count + self._error_count + self._unread_count == 0:
                self._stop_anim_timer()

    def _ensure_anim_timer(self):
        """确保彩虹动画定时器已启动

        ★ 系统「减少动态效果」时直接不启动：彩虹流光 / question 呼吸是**纯
        装饰性**的无限循环动画，关掉后仍有静态状态色与图标反馈，不需要运动。
        放在这个唯一入口上，``set_resizing(False)`` 的恢复路径也自动受控。
        """
        if self._collapsed and not self._streaming_count and not self._team_groups:
            self._stop_anim_timer()
            return
        if self._is_resizing or not self.isVisible() or not self._native_rows_active() or not Animations.motion_enabled():
            return
        if self._anim_timer is None:
            from PyQt5.QtCore import QTimer

            # [PERF] 66ms ≈ 15fps（原 50ms/20fps）。流光是慢速扫动的渐层，
            # 15fps 与 20fps 视觉无差异，但绘制开销降低 25%。相位增量同步放大
            # （12→16、6→8）以保持角速度与动画周期完全不变。
            self._anim_timer = QTimer(self)
            self._anim_timer.setInterval(66)
            self._anim_timer.timeout.connect(self._on_anim_tick)
        if not self._anim_timer.isActive():
            self._anim_clock.start()
            self._anim_timer.start()

    def _stop_anim_timer(self):
        if self._anim_timer and self._anim_timer.isActive():
            self._anim_timer.stop()
        self._anim_phase = self._question_phase = 0.0

    def hideEvent(self, event):
        super().hideEvent(event)
        # 父窗口销毁时 Qt 仍可能投递隐藏事件，Python 实例属性已先被清掉。
        timer = getattr(self, "_anim_timer", None)
        if timer is not None:
            timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        if self._streaming_count + self._question_count + self._error_count + self._unread_count:
            self._ensure_anim_timer()

    def set_resizing(self, active: bool):
        """设置 resize 活跃状态

        resize 期间完全暂停动画定时器（避免无意义相位计算），
        resize 结束后如有流式 / question tab 则恢复。
        """
        self._is_resizing = active
        if active:
            if self._anim_timer and self._anim_timer.isActive():
                self._anim_timer.stop()
        else:
            if self._streaming_count + self._question_count + self._error_count + self._unread_count > 0:
                self._ensure_anim_timer()

    def _on_anim_tick(self):
        """动画帧：推进相位 + 刷新所有流式 / question tab

        resize 期间动画定时器已完全暂停（见 set_resizing），
        此处不再需要 _is_resizing 判断。
        """
        if not self._animated_icons:
            self._stop_anim_timer()
            return
        # 正常帧跟随真实间隔，长时间阻塞后不追赶整段位移。隐藏或拖动后从当前帧续播。
        elapsed = min(100, self._anim_clock.restart()) if self._anim_clock.isValid() else 66
        self._anim_phase = (self._anim_phase + elapsed * 0.24) % 360
        self._question_phase = (self._question_phase + elapsed * 0.12) % 360
        # 原生会话行和团队入口共用相位，只访问登记了状态环的图标。
        for icon in self._animated_icons:
            if icon.isVisible() and not icon.visibleRegion().isEmpty():
                phase = self._question_phase if icon._ring_state in ("question", "unread") else self._anim_phase
                icon.set_status_ring(icon._ring_state, phase)

    @staticmethod
    def _region_backdrop_visible() -> bool:
        """窗口 / sidebar 区域是否配了可见背景（壁纸 / 动画 / 底色）

        ★ 判据必须看**实际挂载点**：sidebar 背景 label 挂在 #tabFrame 上、
        window 背景挂在窗口自身，两者都在本面板之下。任一存在时，滚动内容
        层刷不透明实底就会把背景整块压掉（表现为标签页列表背景变成实心色块）。
        """
        try:
            from ..utils.theme_manager import theme_manager

            bgs = theme_manager.get_theme_backgrounds(theme_manager.get_current_theme_id())
        except Exception:
            return False
        for area in ("sidebar", "window"):
            cfg = bgs.get(area) or {}
            if not cfg.get("enabled", True):
                continue
            if cfg.get("image") or cfg.get("color") or cfg.get("animation"):
                return True
        return False

    @staticmethod
    def _apply_scroll_surface(content) -> None:
        """滚动内容层底色：无区域背景时刷等价实底启用 blit，有背景时保持透明

        实底值 = CARD_BG a150 叠 CONTENT_BG 的预合成色，只在面板下方是纯色
        时视觉等价；一旦主题给 window / sidebar 配了背景，合成色就对不上，
        只能放弃 blit 优化换取半透明穿透。
        """
        if TabPanel._region_backdrop_visible():
            try:
                content.setAutoFillBackground(False)
                pal = content.palette()
                pal.setColor(content.backgroundRole(), QColor(0, 0, 0, 0))
                content.setPalette(pal)
            except RuntimeError:
                pass  # widget 已销毁
            return
        make_scroll_content_opaque(content, Colors.CARD_BG.format(alpha=255), 150, Colors.CONTENT_BG)

    def _reapply_scroll_styles(self):
        """重新应用侧边标签列表的滚动条 QSS（含滚动条颜色跟随主题）。

        滚动条颜色来自 Colors.SCROLLBAR_HANDLE_BG（主题源属性，Colors.refresh()
        已随主题更新）；滚动区 QSS 在 __init__ 时一次性烘焙，若主题切换后不
        重建就会停留在旧主题的滚动条颜色。此方法在 refresh_style 中调用。
        """
        # 自定义 UI 插件旧滚动区已移除（列表搬进弹窗），只剩侧边 Tab 列表滚动区
        # 侧边 Tab 列表滚动区
        if hasattr(self, "_scroll_area"):
            self._scroll_area.setStyleSheet(
                f"""
                QScrollArea {{
                    background: transparent;
                    border: none;
                }}
                QScrollArea > QWidget > QWidget {{
                    background: transparent;
                }}
                {get_unified_scrollbar_style(6)}
                """
            )
            # 强制滚动条重新应用样式（水平 + 垂直，确保主题切换后颜色即时生效）
            for sb in (self._scroll_area.verticalScrollBar(), self._scroll_area.horizontalScrollBar()):
                if sb is not None:
                    sb_style = sb.style()
                    if sb_style is not None:
                        sb_style.unpolish(sb)
                        sb_style.polish(sb)

        if getattr(self, "_tree_scroll", None) is not None:
            self._tree_scroll.setStyleSheet(
                f"""
                QScrollArea {{
                    background: transparent;
                    border: none;
                }}
                QScrollArea > QWidget > QWidget {{
                    background: transparent;
                }}
                {get_unified_scrollbar_style(6)}
                """
            )
            for sb in (self._tree_scroll.verticalScrollBar(), self._tree_scroll.horizontalScrollBar()):
                if sb is not None:
                    sb_style = sb.style()
                    if sb_style is not None:
                        sb_style.unpolish(sb)
                        sb_style.polish(sb)

    def _refresh_tree_header_style(self):
        """「工作区」标题行样式：muted 小字（与列表「新建对话」行区分层级）"""
        if not hasattr(self, "_tree_header_label"):
            return
        Colors.refresh()
        self._tree_header_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(12)}; font-weight: 600;"
        )
        self._tree_new_project_btn.setIconSize(QSize(scale_icon_size(14), scale_icon_size(14)))

    def refresh_style(self):
        """ThemeManager 统一刷新入口：主题/字体变更后调用

        注意：调用方（TabManagerWindow._on_theme_changed）已执行 Colors.refresh()，
        此处不再重复调用。
        """
        # 刷新模块级缓存颜色，避免 paintEvent 使用旧主题色值
        _invalidate_cached_colors()
        from ..utils.theme_refresh import ThemeRefreshCoordinator as _TRC

        # 分隔线线色随主题（深色白线 / 浅色黑线），静态化会锁死首帧色
        _TRC.timer_start("tab_divider")
        self._refresh_divider_styles()
        _TRC.timer_end("tab_divider")
        # 重新应用侧边标签列表的滚动条 QSS（滚动条颜色随主题）
        _TRC.timer_start("tab_scroll")
        self._reapply_scroll_styles()
        for content in (self._list_widget, self._tree_widget):
            self._apply_scroll_surface(content)
        if self._list_expand_button.isVisible():
            self._apply_titlebar_list_mode()
        for tab_id, widget in self._titlebar_list_widgets.items():
            refresh = getattr(widget, "refresh_style", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    logger.exception(f"[TabPanel] {self._titlebar_list_infos[tab_id].plugin_name}/{tab_id} 刷新列表主题失败")
        _TRC.timer_end("tab_scroll")
        # 「工作区」标题行样式（颜色/字号随主题与字体缩放）
        _TRC.timer_start("tab_header")
        self._refresh_tree_header_style()
        _TRC.timer_end("tab_header")
        # 先全部调用 update()（异步，Qt 自动合并绘制事件），
        # 再对 panel 统一触发一次重绘，避免逐个 repaint() 同步卡顿
        _TRC.timer_start("tab_items")
        for item in self._items:
            if isinstance(item, TabItem):
                item.refresh_style()
        _TRC.timer_end("tab_items")
        # 同步刷新团队分组框样式（边框/背景色随主题）
        _TRC.timer_start("tab_groups")
        for grp in self._team_groups.values():
            # 折叠态保持加深背景（bg_alpha=70），避免主题刷新把 alpha 重置回 40
            self._apply_team_group_style(grp, bg_alpha=70 if getattr(grp, "_team_compact", False) else 40)
        _TRC.timer_end("tab_groups")
        self.update()
        # 工作区树（即使当前不可见也要刷新，否则切过去还是旧主题）
        _TRC.timer_start("tab_tree")
        if self._tree_widget is not None:
            self._tree_widget.refresh_style()
        _TRC.timer_end("tab_tree")
        _TRC.timer_start("tab_plugin")
        self._refresh_plugin_style()
        if self._personal_account_row is not None:
            self._personal_account_row.refresh_style()
        _TRC.timer_end("tab_plugin")
        # 历史会话 Web 页（侧栏嵌入）：改写页面 CSS 变量，字号/颜色随主题刷新
        _TRC.timer_start("tab_history")
        page = getattr(self, "_history_page", None)
        if page is not None:
            try:
                from PyQt5 import sip

                alive = not sip.isdeleted(page)
            except Exception:
                alive = True
            refresh = getattr(page, "refresh_style", None) if alive else None
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    logger.exception("[TabPanel] 历史会话页刷新主题失败")
        _TRC.timer_end("tab_history")

    def _apply_custom_card_style(self, compact: bool = False):
        """插件扩展单行样式（与系统插件行同构，容器不画底）。

        margin 与 _system_plugin_layout 的 contentsMargins 保持一致，
        保证这一行与上方插件市场/系统清理共用同一条左缘。
        """
        if not hasattr(self, "_custom_plugin_row"):
            return
        Colors.refresh()
        # 容器不画底：它要和系统插件区一样是「裸行」，分组底会让这一行看起来
        # 像另开了一张卡片（用户反馈：与上方插件市场/系统清理不是同一套样式）。
        # 折叠态必须四边全 0：QSS 单边 margin 会把 38px 行整体推偏，图标不再
        # 落在 rail 中线上（展开态才跟随系统插件区的 3/2/5/2 缩进）。
        # QSS margin 顺序是 top right bottom left：左右/下缘对齐
        # _system_plugin_layout 的 (3,2,5,2)（左 3 右 5 下 2），垂直上缘归零——
        # 上方间距由系统区 bottom margin 2 给，行高与系统行一致；旧值按
        # (左,上,右,下) 顺序写进 QSS，错位成上下 3+5，整行看着高出一截。
        margin = "0px" if compact else "0px 5px 2px 3px"
        set_style_sheet_if_changed(self._custom_plugin_card, f"""
            #customPluginCard {{
                background: transparent;
                border: none;
                margin: {margin};
            }}
            #customPluginBadge {{
                color: {Colors.TEXT_MUTED};
                background: {Colors.HOVER_BG};
                border-radius: 9px;
                padding: 1px 7px;
                {get_font_family_css()} {font_size_css(10)}
                font-weight: 600;
                min-width: 14px;
            }}
        """)

    @property
    def count(self) -> int:
        return len(self._items)

    @property
    def active_index(self) -> int:
        return self._active_index

    def _resolve_tab_host(self):
        """沿父链查找 TabManagerWindow（window_id 来源）"""
        parent = self.parent()
        while parent is not None and not hasattr(parent, "get_current_window"):
            parent = parent.parent()
        return parent

    def _inject_plugin_tab_actions(self, menu: QMenu, context: dict):
        """注入 tab 右键菜单插件项（Phase D，target="tab"）

        与消息卡片注入同语义：action_func 返回 False → 关闭菜单。
        """
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            actions = UIPluginRegistry.get_instance().get_context_actions("tab")
        except Exception:
            return
        for info in actions:
            try:
                if info.separator_before:
                    menu.addSeparator()
                action = menu.addAction(info.label)
                enabled = True
                if info.enabled_func is not None:
                    try:
                        enabled = bool(info.enabled_func(context))
                    except Exception:
                        enabled = True
                action.setEnabled(enabled)
                action.triggered.connect(lambda checked=False, i=info: self._run_plugin_tab_action(i, context))
            except Exception as e:
                logger.warning(f"[TabPanel] 插件菜单项 {info.action_id} 注入失败：{e}")

    def _run_plugin_tab_action(self, info, context: dict):
        """执行插件菜单项：action_func(context)；返回 False → 关闭菜单（保持现有语义）"""
        try:
            close_menu = info.action_func(context) is False
        except Exception as e:
            logger.error(f"[TabPanel] 插件菜单项 {info.action_id} 执行失败：{e}")
            close_menu = True
        if close_menu:
            try:
                menu = self._current_context_menu
                if menu is not None:
                    menu.close()
            except Exception:
                pass

    def _tab_menu_stylesheet(self) -> str:
        """右键菜单统一样式（TabItem 菜单与团队框菜单共用）

        外观由 get_popup_menu_style 统一：与标题栏「切换页面」弹窗同圆角、
        同底、同行高亮，避免同一侧栏里两个「⋯」弹出两种风格。
        """
        return get_popup_menu_style(min_width=168)

    def _show_team_context_menu(self, team_id: str, global_pos):
        """团队框 header 右键菜单：折叠/展开、新建任务、快速新建成员、解散

        折叠态下 hover 按钮禁弹，此菜单是折叠态唯一操作入口（兑现 header
        注释宣称的 T4 右键复用）。解散走二级确认菜单：复用按钮确认范式
        （_on_team_close_clicked 把确认态写在 close_btn 外观上）在折叠态
        按钮不可见，二次点击物理不可达，故确认语义迁到菜单内。
        """
        grp = self._team_groups.get(team_id)
        if grp is None:
            return
        menu = ActionMenu(self)
        toggle_action = menu.addAction("展开成员抽屉" if self.team_collapsed(team_id) else "收起成员抽屉")
        menu.addSeparator()
        new_task_action = menu.addAction("新建任务")
        add_member_action = menu.addAction("快速新建成员")
        menu.addSeparator()
        close_action = menu.addAction("解散团队")

        action = menu.exec_once(global_pos)
        if action is None:
            return
        if action == toggle_action:
            self.toggle_team_drawer(team_id)
            self._activate_team(team_id)
        elif action == new_task_action:
            self.teamNewTaskRequested.emit(team_id)
        elif action == add_member_action:
            self.teamAddMemberRequested.emit(team_id)
        elif action == close_action:
            # 二级确认：首击不解散，弹确认菜单再点一次才 emit（防误触）
            confirm = ActionMenu(self)
            confirm_action = confirm.addAction("⚠ 确认解散团队")
            confirm.addSeparator()
            cancel_action = confirm.addAction("取消")
            confirmed = confirm.exec_once(global_pos)
            if confirmed == confirm_action:
                self.teamCloseRequested.emit(team_id)
            elif confirmed == cancel_action:
                self._cancel_team_close_confirm(team_id)

    def contextMenuEvent(self, event):
        """显示右键菜单：侧栏仅团队框 header 保留团队菜单。

        普通会话/空白区域不再弹原生菜单（会话操作由历史 Web 页自身的右键菜单
        提供；「新建对话」行等非列表区域的右键事件直接吞掉，不回退到当前选中
        会话的菜单）。
        """
        container = self._active_list_container()
        list_pos = container.mapFromGlobal(event.globalPos())
        child = container.childAt(list_pos)
        while child is not None and child is not container:
            if child.objectName() in ("teamGroup", "teamGroupHeader"):
                # 团队框 header：弹团队菜单
                team_id = child.property("teamId")
                if team_id:
                    self._show_team_context_menu(team_id, event.globalPos())
                    return
            child = child.parentWidget()
        event.accept()

    def show_member_menu(self, clicked_index: int, global_pos: QPoint):
        """普通标签和抽屉成员复用单会话菜单。"""
        if clicked_index >= len(self._items):
            return
        target = self._items[clicked_index] if clicked_index >= 0 else None
        menu = QMenu(self)
        menu.setStyleSheet(self._tab_menu_stylesheet())
        switch_session_action = None
        branch_action = None
        close_action = None
        if clicked_index >= 0:
            # 切换会话（主操作，置顶）：跳转到该标签页并展开左侧历史会话卡
            switch_session_action = menu.addAction("切换会话")
            menu.addSeparator()
        new_action = menu.addAction("新建标签页")
        new_temp_action = menu.addAction("新建临时对话页")
        # 临时对话页做分支无意义：菜单不出现「分支标签页」入口
        _host = self._resolve_tab_host()
        strip = getattr(_host, "_activity_strip", None)
        sid = strip.session_at(clicked_index) if clicked_index >= 0 and strip is not None else ""
        is_temp = getattr(_host, "_is_temp_session", None)
        _is_temp_tab = bool(sid and callable(is_temp) and is_temp(sid))
        if clicked_index >= 0 and not _is_temp_tab:
            branch_action = menu.addAction("分支标签页")
        menu.addSeparator()
        if clicked_index >= 0:
            close_action = menu.addAction("关闭标签页")

        # Phase D：插件右键菜单项（target="tab"）
        context = {
            "tab_index": clicked_index,
            "session_id": sid,
            "window_id": getattr(self._resolve_tab_host(), "_window_id", None),
        }
        self._current_context_menu = menu  # 供 action_func 返回 False 时关闭菜单
        self._inject_plugin_tab_actions(menu, context)

        try:
            action = menu.exec_(global_pos)
        finally:
            self._current_context_menu = None
            menu.deleteLater()
        # exec_ 的嵌套事件循环期间，成员可能离队、被删除或因前序标签关闭而换位。
        if target is not None:
            if target not in self._items:
                return
            clicked_index = self._items.index(target)
        if switch_session_action is not None and action == switch_session_action:
            self.tabSwitchSessionRequested.emit(clicked_index)
        elif action == new_action:
            self.newTabRequested.emit()
        elif action == new_temp_action:
            self.newTempTabRequested.emit()
        elif clicked_index >= 0:
            if action == close_action:
                self.tabCloseRequested.emit(clicked_index)
            elif branch_action is not None and action == branch_action:
                self.tabBranchRequested.emit(clicked_index)
