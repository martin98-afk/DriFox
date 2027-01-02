# -*- coding: utf-8 -*-
"""
TabManagerWindow — Tab 管理器宿主窗口（无边框现代化窗口）

左侧 TabPanel + 右侧 QStackedWidget 嵌入 OpenAIChatToolWindow 实例。
基于 qframelesswindow.FramelessWindow：自绘标题栏（CustomTitleBar），
Windows 原生保留 Aero Snap / 摇动 / 任务栏预览 / DWM 阴影。
"""

import contextlib
import os
import sys
import time
import weakref
from collections import OrderedDict
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from PyQt5 import sip as _sip

from loguru import logger
from PyQt5.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QRect,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import QCloseEvent, QIcon, QPainterPath, QRegion, QResizeEvent
from PyQt5.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from qframelesswindow import FramelessWindow

from ..dependencies import startup_probe
from ..dependencies import base_settings
from ..utils.design_tokens import Animations, Colors, font_size_css
from ..utils.motion import retarget
from ..utils.scroll_tuning import scroll_wheel_to
from .slide_tab_animator import tab_slide_distance
from ..utils.theme_manager import theme_manager
from ..utils.appearance import get_font_family_css, get_unified_font
from .custom_title_bar import _MacTrafficLightCenterMixin
from .deferred_paint_stack import DeferredPaintStack
from .file_drop import FILE_DRAG_EVENTS
from .splitter_corners import SplitterCornerController

if TYPE_CHECKING:
    from ..main_widget import OpenAIChatToolWindow
    from .desktop_state import DesktopState

# ── 对话区限宽档位（px）：窗口过宽时限制对话内容宽度并居中，两侧留白 ──
# 避免聊天内容在超宽屏幕上被拉得难以阅读。档位可在 设置-外观 切换。
# full 档返回 0 = 不限宽，对话区占满窗口。
_CHAT_WIDTH_PRESETS = {"narrow": 820, "standard": 1000, "wide": 1200, "full": 0}


def _current_chat_width() -> int:
    """当前对话区限宽（px）；0 = 不限宽"""
    try:
        key = base_settings().ui_chat_width.value
    except Exception:
        key = "standard"
    return _CHAT_WIDTH_PRESETS.get(key, _CHAT_WIDTH_PRESETS["standard"])


# ── 覆盖层「配置类」卡片最大宽度（px）──
# 比对话区稍宽，同样在超宽窗口下限宽居中，避免系统配置卡片无限拉伸。
# 仅作用于配置类卡片（系统设置/服务商/添加服务商/Hook/MCP）；差异对比、子智能体
# 会话等内容型卡片不限宽，铺满对话区。
# 不限宽档（full）下覆盖层同步铺满，否则跟随对话区宽度 +100。
def _current_overlay_width() -> int:
    chat_w = _current_chat_width()
    return chat_w + 100 if chat_w > 0 else 0


_CONFIG_REPLACE_CARDS = frozenset({"settings", "provider_edit", "provider_picker", "hook_edit", "mcp_edit"})

# ── 标题栏 tab：内置「聊天」常驻 tab + 已知「内置替换」全局卡片 ──
# full 容器卡片（UI 插件 full 卡 + 下列内置全局卡）打开时在标题栏 tab 区显示
# （非常驻可关闭，× 点击真实隐藏卡片）；「聊天」为常驻 tab，active 时表示对话视图。
CHAT_TAB_ID = "chat"
GLOBAL_REPLACE_TITLES = {
    "settings": "系统设置",
    "provider_edit": "供应商编辑",
    "provider_picker": "供应商",
    "hook_edit": "Hook 编辑",
    "mcp_edit": "MCP 编辑",
    "diff_viewer": "文件差异对比",
    "sub_agent_session": "子代理会话",
    "chart_viewer": "图表查看",
}
KNOWN_GLOBAL_REPLACE_CARDS = frozenset(GLOBAL_REPLACE_TITLES)

# ══════════════════════════════════════════════════════════════════════════
# 侧边栏宽度常量 —— ★ 单一真源（single source of truth）
#
# ★★ 坐标系纪律（此前踩过坑，务必看懂再改）：
#   - `_FRAME_*` 系列是 **frame 宽**（QSplitter 直接控制的窗格宽度，含 padding）；
#   - `TabPanel._auto_collapse_width` 等是 **content 宽**（TabPanel.width()
#     自身宽度 = frame 宽 − _FRAME_PADDING_X）。
#   两套坐标不能混用：早期把 frame 域的值直接塞进 TabPanel 的 content 域比较，
#   等价于把阈值整体抬高 padding，并让展开/折叠的滞回区被撑成 24px —— 表现为
#   "手动拉宽到 188px（内容区 174px，视觉上已完全够用）却仍是折叠态"。
#   因此 content 域常量在此显式定义为 frame 值减去 padding，禁止再手写换算。
# ══════════════════════════════════════════════════════════════════════════

# frame 宽 = 内容宽 + #tabFrame QSS margin-left 4（右 0 让位 splitter handle）。
# ★ 2026-11-18：左栏内容改为贴边填充（与 #chatFrame 工作区同款），布局
#   contentsMargins 归零后仅剩 QSS 的 4px 左边距，故 padding 由 14 改为 4。
#   实测（offscreen）：布局 margins 6 时 frame−panel=16，归零后 frame−panel=4。
_FRAME_PADDING_X = 4

# ── 卡片态 frame↔槽位二次换算补偿（px，frame 域）──
# 卡片打开期 #tabFrame 内除 _FRAME_PADDING_X 外还多出一处装饰：
#   sidebarSplitter handle(4)。（QSS margin-left 4 已计入 _FRAME_PADDING_X）
# 实测几何方程（卡片态）：frame 宽 = TabPanel 宽 + 卡片槽位 + 8
# （= _FRAME_PADDING_X 4 + handle 4）。
# 卡片打开编排若不补偿，卡片槽每次重开被净吞 4px，连续切页时
# 逐轮递减（表现为「切页往返后卡片越切越窄」）。
_CARD_SLOT_CHROME_EXTRA = 4

# ── 侧边栏折叠线（px，★ content 宽，= TabPanel.width() 口径）──
# 展开态拖窄到该宽度以下即视为不可用 → 触发自动折叠；同时作为挤压折叠后
# 展开的目标下限（不得窄于该值，否则标题文字被压成窄条）。
#
# ★★ 取值约束（三者必须满足，否则手感断裂）：
#   折叠线 < _DEFAULT_PANEL_WIDTH < 展开线
#   即"默认展开宽度"必须落在折叠线**之上**、展开线**之下或之上**，且
#   折叠线必须低于默认展开宽度。此前把折叠线取到 186 而默认展开宽度是 187，
#   再加 6px 滞回区 → 展开线 192 > 187，用户从折叠态拉到"正常宽度"187px
#   仍判定为折叠态（截图 bug：左栏文字齐全但 tab 还是图标胶囊）。
#   现取 150：content 150 时标题已明显被压缩（约 11 个中文字以内），
#   低于它折叠合理；而默认 304 距折叠线有 154px 余量，手感自然。
_EXPANDED_MIN_CONTENT_WIDTH = 150

# ── frame 域展开最小宽度（px，frame 宽）──
# 仅用于 QSplitter.setSizes / 窗格宽度计算（那些地方用的是 frame 宽）。
_EXPANDED_MIN_FRAME_WIDTH = _EXPANDED_MIN_CONTENT_WIDTH + _FRAME_PADDING_X

# ── 侧边栏固定默认宽度（px，content 宽）──
# 全平台统一 304：macOS 的宽栏容纳品牌和横排页签，Windows 保持一致。
_DEFAULT_PANEL_WIDTH = 304

# ── 挤压折叠后自动展开的窗口增长阈值（px）──
# 窗口 resize 挤压折叠后，需比折叠时窗口总宽再宽出该值才自动展开，
# 避免"折叠刚完成条件恰满足就弹回展开"的抖动（绝对条件在窗口 ~760 时
# 折叠即满足展开条件，导致折叠态无法保持）。overlay 卡片关闭属布局恢复
# （窗口总宽未变），不走增长条件。
_AUTO_EXPAND_GROWTH = 80  # 自动展开的窗口增长门槛（原 200 过苛：挤压折叠后几乎永不恢复，保留滞后防"折叠完立刻弹回"）

# ── 聊天区最小可用宽度（px）──
# 判定"侧边栏是否真的被挤压"的下限：窗口总宽放得下
# 「常规展开宽度 + 该值」就不算挤压，侧边栏必须保持展开。
# 对齐 codefox MAIN_PANE_MIN_WIDTH=450：主区硬下限，工作台优先、侧栏让位。
_MIN_CHAT_WIDTH = 450
# 侧栏手动重开时主区的保底目标宽（codefox MAIN_PANE_REOPEN_TARGET_WIDTH）。
_MAIN_PANE_REOPEN_TARGET_WIDTH = _MIN_CHAT_WIDTH + 10

# ── 工作台撑满态宽度上限（px）──
# 撑满 = 吃掉除左栏外的全部宽度，820px 的拖拽上限（PANEL_WIDTH_MAX）不适用。
_WB_FULL_MAX_WIDTH = 16777215  # QWIDGETSIZE_MAX

# ── 侧边栏收起态宽度（px，content 宽；frame = 该值 + _FRAME_PADDING_X）──
# 仅容纳图标条的宽度（TabPanel._collapsed_min_width 同源引用）。
# macOS 图标栏与 4px 外框合计 84px。
_COLLAPSED_PANEL_WIDTH = 52 if sys.platform == "darwin" else 46

# ── 侧边栏卡片态编排基准宽（px，content 宽）──
# 无卡片时手动拖拽已不设上限（见 _PANEL_WIDTH_UNBOUNDED）；本常量仅作
# 卡片打开/关闭时 frame 目标宽的编排基准（_tab_frame_max_expanded）。
_TAB_PANEL_MAX_CONTENT_WIDTH = 400

# ── 折叠/展开滞回区宽度（px，★ content 宽）──
# 折叠线 = _EXPANDED_MIN_CONTENT_WIDTH；展开线 = 折叠线 + 本值。
# ★ 取值纪律：滞回区只用于吸收"拖拽途中宽度在阈值附近抖动"（手抖 1~2px、
#   Qt 量化误差），因此必须**明显小于**用户可感知的操作粒度。取 6px：
#   折叠 <186、展开 >=192。此前误用 frame 域的 10 并在错误的坐标系上叠加，
#   实际滞回区被撑到 24px content，用户拉宽 20px 仍等不到展开，手感即
#   "明显拉宽了却还是折叠态"。
_HYSTERESIS_WIDTH = 6

# ── left 卡片区最小可用宽度（px，frame 域）──
# 空间不足（工作台让位后仍放不下）时的卡片区保底：低于该值内容挤压不可读
# （2026-10 反馈：窄窗口开 UI 卡片被挤成竖排细条）。
_LEFT_CARD_MIN_VISIBLE_WIDTH = 240

# ── 聊天区绝对下限（px）──
# 「工作台让位后仍放不下卡片最小宽」的极端窄窗口下，聊天区最后的妥协线
# （低于 _MIN_CHAT_WIDTH 但保对话基本可读）。
_CHAT_ABSOLUTE_MIN_WIDTH = 300

# ── Qt 无上限宽度（= QWIDGETSIZE_MAX）──
# 侧栏手动拖拽不再设静态宽度上限：中间对话区要能被拖到任意窄，
# 唯一办法是让左侧栏吃掉空间（旧 400px 上限会把把手卡在 404）。
_PANEL_WIDTH_UNBOUNDED = 16777215


def _workbench_split_width(window, sizes: List[int]) -> int:
    """只有并排显示的工作台才额外占宽。全屏时工作台与对话共用主区域。"""
    if len(sizes) < 3 or getattr(window, "_wb_fullscreen", False):
        return 0
    # hide 后到布局刷新之前，QSplitter 仍可能报告上一次的宽度。
    frame = getattr(window, "_workbench_frame", None)
    if frame is not None and not frame.isVisible():
        return 0
    return sizes[2]


def _tab_frame_max_expanded(card_w: int = 0) -> int:
    """卡片态 #tabFrame 的最大宽度（frame 域）

    仅用于 left 卡片打开/关闭的宽度编排；无卡片时上限为
    _PANEL_WIDTH_UNBOUNDED（手动拖拽可把对话区压到任意窄）。
    卡片区展开：上限 = TabPanel 基准宽 + 卡片宽，使拖主 splitter 时 frame
    能被拖宽（增量全部落到卡片区，TabPanel 锁定收起宽，见
    _on_left_card_area_toggled）。
    """
    return _TAB_PANEL_MAX_CONTENT_WIDTH + _FRAME_PADDING_X + max(0, card_w)


# ── nativeEvent 热路径缓存（模块级，进程内只算一次）──
# 拖拽窗口时每秒有上千条原生消息进入 nativeEvent，
# 这里预先缓存平台判定与 ctypes cast 函数，避免 per-message 开销。
_IS_WINDOWS = sys.platform == "win32"
_IS_MAC = sys.platform == "darwin"

# ── Win32 绑定默认值 ──
# 非 Windows 平台（或绑定失败）保持占位值，调用方一律用 `_IS_WINDOWS and
# _user32 is not None` 守卫，避免 NameError 打断窗口构造。
_MSG_CAST = None
_MOVING_RECT_PTR = None
_user32 = None
_dwmapi = None
_GWL_STYLE = -16
_SNAP_STYLES = 0
_SWP_FRAMECHANGED = 0
_HTCLIENT = 1
_HTLEFT = _HTRIGHT = _HTTOP = 0
_HTTOPLEFT = _HTTOPRIGHT = 0
_HTBOTTOM = _HTBOTTOMLEFT = _HTBOTTOMRIGHT = 0

# ── DWM 窗口外观（Win11 build 22000+）──
# DWMWA_WINDOW_CORNER_PREFERENCE(33)：窗口圆角偏好
# DWMWA_BORDER_COLOR(34)：窗口最外圈描边颜色
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWA_BORDER_COLOR = 34
_DWMCP_ROUND = 2  # DWM_WINDOW_CORNER_PREFERENCE.DWMCP_ROUND
# ★ DWMWA_COLOR_NONE：让 DWM「跳过」描边绘制（不是画成透明色）。官方文档：
#   可得到"有圆角但无边框"的窗口。与之相对，DWMWA_COLOR_DEFAULT(0xFFFFFFFF)
#   是**恢复系统默认描边** —— 即那条会随激活状态变亮/变暗的 2px 白线，
#   所以千万不要用它来"复位"边框。
_DWMWA_COLOR_NONE = 0xFFFFFFFE

if _IS_WINDOWS:
    try:
        import ctypes as _ctypes
        from ctypes import wintypes as _wintypes

        # Windows 原生消息结构（nativeEvent 热路径用）。
        # 原定义于 app/tool_popup.py（随 ToolPopupDialog 一并下线），
        # 迁移到本模块避免 tool_popup 模块残留依赖。
        class _WINDOWS_MSG(_ctypes.Structure):
            _fields_ = [
                ("hwnd", _wintypes.HWND),
                ("message", _wintypes.UINT),
                ("wParam", _wintypes.WPARAM),
                ("lParam", _wintypes.LPARAM),
                ("time", _wintypes.DWORD),
                ("pt", _wintypes.POINT),
            ]

        _MSG_STRUCT_PTR = _ctypes.POINTER(_WINDOWS_MSG)
        _MOVING_RECT_PTR = _ctypes.POINTER(_wintypes.RECT)

        def _MSG_CAST(addr, _cast=_ctypes.cast, _ptr=_MSG_STRUCT_PTR):  # noqa: E731
            return _cast(addr, _ptr)

        # ── Win32 函数绑定（WM_NCHITTEST 边缘判定用，进程内绑定一次）──
        _user32 = _ctypes.windll.user32
        _user32.GetWindowRect.argtypes = [_wintypes.HWND, _ctypes.POINTER(_wintypes.RECT)]
        _user32.GetWindowRect.restype = _wintypes.BOOL
        _user32.ScreenToClient.argtypes = [_wintypes.HWND, _ctypes.POINTER(_wintypes.POINT)]
        _user32.ScreenToClient.restype = _ctypes.c_bool
        _user32.GetClientRect.argtypes = [_wintypes.HWND, _ctypes.POINTER(_wintypes.RECT)]
        _user32.GetClientRect.restype = _ctypes.c_bool
        _user32.IsZoomed.argtypes = [_wintypes.HWND]
        _user32.IsZoomed.restype = _ctypes.c_bool

        # 补回窗口样式位需要 GWL_STYLE / SetWindowPos
        _user32.GetWindowLongPtrW.argtypes = [_wintypes.HWND, _ctypes.c_int]
        _user32.GetWindowLongPtrW.restype = _ctypes.c_ssize_t
        _user32.SetWindowLongPtrW.argtypes = [_wintypes.HWND, _ctypes.c_int, _ctypes.c_ssize_t]
        _user32.SetWindowLongPtrW.restype = _ctypes.c_ssize_t
        _user32.SetWindowPos.argtypes = [
            _wintypes.HWND,
            _wintypes.HWND,
            _ctypes.c_int,
            _ctypes.c_int,
            _ctypes.c_int,
            _ctypes.c_int,
            _wintypes.UINT,
        ]
        _user32.SetWindowPos.restype = _ctypes.c_bool

        # ── DWM 绑定（Win11 圆角 / 压边框描边，见 _apply_win11_dwm_chrome）──
        # ★ 必须显式声明 argtypes：不声明时 ctypes 默认把 Python int 转成 C int
        #   （32 位），64 位进程里 HWND 有被截断的风险。
        _dwmapi = _ctypes.windll.dwmapi
        _dwmapi.DwmSetWindowAttribute.argtypes = [
            _wintypes.HWND,
            _wintypes.DWORD,
            _ctypes.c_void_p,
            _wintypes.DWORD,
        ]
        _dwmapi.DwmSetWindowAttribute.restype = _ctypes.c_long

        # GetWindowLongPtr 索引
        _GWL_STYLE = -16

        # 补回的窗口样式位（Qt 的 FramelessWindowHint 会连带清掉这些，
        # 详见 TabManagerWindow._ensure_native_window_styles 的说明）
        _WS_MINIMIZEBOX = 0x00020000
        _WS_MAXIMIZEBOX = 0x00010000
        _WS_SYSMENU = 0x00080000
        _WS_THICKFRAME = 0x00040000
        _SNAP_STYLES = _WS_THICKFRAME | _WS_SYSMENU | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX

        # SetWindowPos flags：NOSIZE | NOMOVE | NOZORDER | NOACTIVATE | FRAMECHANGED
        _SWP_FRAMECHANGED = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020

        # WM_NCHITTEST 返回值（边缘/角落 resize）
        _HTCLIENT = 1
        _HTLEFT = 10
        _HTRIGHT = 11
        _HTTOP = 12
        _HTTOPLEFT = 13
        _HTTOPRIGHT = 14
        _HTBOTTOM = 15
        _HTBOTTOMLEFT = 16
        _HTBOTTOMRIGHT = 17
    except Exception:
        _MSG_CAST = None
        _MOVING_RECT_PTR = None
        _user32 = None
        _dwmapi = None


class EmptyStateWidget(QWidget):
    """空状态页 — 最后一个 Tab 关闭时显示"""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setSpacing(16)

        from .ui_helpers import _ThemedIconLabel

        layout.addWidget(_ThemedIconLabel("tab切换", 48, self), 0, Qt.AlignCenter)

        self._text_label = QLabel("没有打开的窗口", self)
        self._text_label.setAlignment(Qt.AlignCenter)
        self._text_label.setFont(get_unified_font(14))
        self._text_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(14)}"
        )
        layout.addWidget(self._text_label)

    def refresh_style(self):
        """主题/字体变更后刷新样式

        原 QSS 含 Colors.TEXT_MUTED（构造时定格），只 setFont 不重建
        QSS 的话文字色不随主题切换。
        """
        Colors.refresh()
        self._text_label.setFont(get_unified_font(14))
        self._text_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(14)}"
        )

    def minimumSizeHint(self):  # noqa: N802
        # setMinimumWidth(0) 压不住 hint（QWidgetItem::minimumSize = hint.expandedTo(min)），
        # 文本宽 ~150px 会顶住整窗 resize 下限，必须从源头摘掉
        return QSize(0, 0)


def _sync_mac_window_level(window, enabled: bool, state) -> None:
    """失焦时浮在普通窗口之上，回到前台恢复正常层级，保留最小化和弹窗行为。"""
    if QApplication.platformName() != "cocoa" or not window.isVisible():
        return
    try:
        import Cocoa
        from qframelesswindow.utils.mac_utils import getNSWindow

        native = getNSWindow(int(window.winId()))
        floating = enabled and state != Qt.ApplicationActive and not window.isMinimized() and not window.isFullScreen()
        level = Cocoa.NSFloatingWindowLevel if floating else Cocoa.NSNormalWindowLevel
        if native.level() != level:
            native.setLevel_(level)
    except Exception as exc:
        logger.warning(f"[Topmost] macOS 窗口层级更新失败: {exc}")


def _apply_window_topmost(window):
    """macOS 避开会干扰最小化的 Qt 置顶标志，其他平台交由窗口管理器。"""
    enabled = base_settings().window_always_on_top.value

    # macOS 即使开启置顶也要摘除旧的原生 hint，恢复系统最小化按钮。
    flags = window.windowFlags()
    hint = Qt.WindowType.WindowStaysOnTopHint
    native = bool(enabled and not _IS_MAC)
    if bool(flags & hint) != native:
        was_visible = window.isVisible()
        window.setWindowFlags(flags | hint if native else flags & ~hint)
        if was_visible:
            window.show()
            window.raise_()
            window.activateWindow()
    if _IS_MAC:
        _sync_mac_window_level(window, enabled, QApplication.applicationState())


def _overlay_card_ids(registry) -> frozenset[str]:
    """内置全局卡和插件 full 卡共用对话区，显隐判断和会话切换使用同一份候选。"""
    try:
        cards = registry.get_floating_cards()
        return KNOWN_GLOBAL_REPLACE_CARDS.union(cid for cid, info in cards.items() if info.container == "full")
    except Exception:
        return KNOWN_GLOBAL_REPLACE_CARDS


def _show_overlay_card(manager, window_id, candidates, active=None, *, visible_only=False) -> None:
    """全局卡不自动互斥。先隐藏其他卡，切回聊天时不再显示新卡。"""
    # 隐藏事件可同步修改集合，先取快照。单个插件卸载不应打断其他卡的切换。
    for cid in tuple(candidates):
        try:
            if cid != active and (not visible_only or manager.is_card_visible(cid, window_id)):
                manager.hide_card(cid, window_id)
        except Exception:
            continue
    if active is not None:
        try:
            manager.show_card(active, window_id)
        except Exception:
            pass


def _view_alive(view) -> bool:
    try:
        return view is not None and not _sip.isdeleted(view)
    except (TypeError, RuntimeError):
        return False


def _cancel_history_jump(view) -> None:
    """显式选择当前页也要取消旧请求，避免后台读取完成后把视图切走。"""
    view._pending_history_load = None
    view._loading_session_id = ""
    view.__dict__.pop("_pending_history_message_id", None)
    view.__dict__.pop("_navigation_after_send", None)


def _flush_busy_sends(view) -> None:
    """切换会话前，在原会话内派发本次事件循环刚登记的排队或插话。"""
    for dispatch in tuple(view.__dict__.get("_pending_busy_sends", {}).values()):
        dispatch()


def _waiting_for_submit(view) -> bool:
    state = view.__dict__
    token = state.get("_reply_token")
    return bool(state.get("_deferred_send_pending")) or (
        token is not None and state.get("_submitting_reply_token") is token
    )


def _defer_navigation_for_send(view, navigate) -> bool:
    """编码附件、等待启动钩子或提交回执时，保留本轮最后一次导航。"""
    _flush_busy_sends(view)
    if not view.__dict__.get("_is_streaming") or not _waiting_for_submit(view):
        return False
    _cancel_history_jump(view)
    view._navigation_after_send = (view._reply_token, navigate)
    return True


def _update_tab_icon(tab_idx: int, project: str):
    """活动行按当前会话定位。未挂载活动条的宿主仍按窗口索引刷新团队或临时图标。"""
    tm = TabManagerWindow.get_instance()
    if tm is None:
        return
    try:
        strip = getattr(tm, "_activity_strip", None)
        if strip is not None:
            sid = tm._current_view_session_id()
            tab_idx = strip.index_of(sid) if sid else -1
            if tab_idx < 0:
                return
        elif 0 <= tab_idx < len(tm._windows):
            win = tm._windows[tab_idx]
            team_id = tm._resolve_tab_team_id(win)
            if team_id:
                # 同一运行的团队框和成员行共用项目图标；切换广播前用目标项目兜底。
                initials, color = tm._team_project_icon_data(win, fallback=project)
                tm._tab_panel.set_team_project(team_id, initials, color)
                if initials:
                    tm._tab_panel.update_tab_project(tab_idx, initials, color)
                return
            if getattr(win, "_is_temp_scope", False):
                # 临时会话用固定隐身紫与白字，避免亮度自适应把文字换成黑色。
                tm._tab_panel.update_tab_project(tab_idx, "临", "#8B5CF6", "#FFFFFF")
                return

        from ..dependencies import project_meta

        tm._tab_panel.update_tab_project(
            tab_idx, project_meta.extract_project_initials(project), project_meta.get_project_color(project, alpha=255)
        )
    except Exception:
        pass


class _DockRevealLayout(QVBoxLayout):
    """侧栏按目标宽度排版，外框逐帧裁剪，普通卡和堆叠卡都不必跟着反复换行。"""

    reveal_width = 0

    def set_reveal_width(self, width: int) -> None:
        if self.reveal_width != width:
            self.reveal_width = width
            self.invalidate()
            if not self.parentWidget().isHidden():
                self.activate()

    def setGeometry(self, rect):
        if rect.width() < self.reveal_width:
            rect = QRect(rect)
            rect.setWidth(self.reveal_width)
        super().setGeometry(rect)


class _DockSideWrapper(QWidget):
    """LEFT/RIGHT 停靠区侧 wrapper：子控件 visibility 联动 wrapper 与 splitter 大小

    默认收起（hide + splitter 分配 0 空间）；任一子 show 时恢复记忆展开宽度；
    全 hide 时记忆当前宽度并把 splitter 大小压回 0。解决 T3 接线后无卡片时
    splitter 默认均分空间导致空白 handle 显示的视觉 bug。

    ── 嵌入侧边栏模式（set_partner_pane） ──
    当宿主把本 wrapper 挂进 #tabFrame 内部的 sidebarSplitter（左卡片贴边栏右侧）时，
    可指定伙伴窗格（多为 TabPanel）：卡片显隐时同步收紧/恢复伙伴宽度，实现
    「卡片打开 → tab 列表让位收窄；卡片关闭 → tab 列表恢复」。
    未指定伙伴窗格时行为与旧版完全一致（对话区左停靠区模式）。
    """

    # 卡片区展开/收起状态变化（True=有可见卡片展开，False=已收起）。
    # 宿主（TabManagerWindow）监听：驱动 #tabFrame 整体宽度加宽/缩回、
    # 对话区让位/回收、TabPanel 折叠态同步（防 resizeEvent 回路）。
    expandedChanged = pyqtSignal(bool)

    DEFAULT_EXPANDED_WIDTH = 300  # 首展开无记忆时的默认宽度

    @staticmethod
    def _child_visible_intent(w: QWidget) -> bool:
        """子控件「显式可见意图」：被 show 过即算，不受祖先链遮蔽

        不能用 isVisible()：wrapper 默认 hide 时子控件 isVisible() 恒为
        False（祖先链中断），_sync 会永远走收起分支 → wrapper 死锁无法
        展开，左右侧浮动卡片不显示。也不能用 not isHidden()：从未
        show/hide 过的子控件 isHidden() 同样为 False，会把初始收起态
        误判为展开。WA_WState_ExplicitShowHide 区分「从未操作」与
        「显式 show/hide」，WA_WState_Hidden 即 isHidden() 的底层状态位。
        """
        if not w.testAttribute(Qt.WA_WState_ExplicitShowHide):  # pyright: ignore[reportAttributeAccessIssue]
            return False  # 从未显式 show/hide → 视为收起（初始态）
        return not w.testAttribute(Qt.WA_WState_Hidden)  # pyright: ignore[reportAttributeAccessIssue]

    def __init__(self, primary: QWidget, stack: QWidget, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._primary = primary
        self._stack = stack
        self._splitter: Optional[QWidget] = None  # QSplitter（类型注解避免循环引用）
        self._splitter_index: int = -1
        self._expanded_width: int = 0
        # ── 伙伴窗格联动（嵌入侧边栏模式；None = 旧行为）──
        self._partner_pane: Optional[QWidget] = None
        self._partner_splitter_index: int = -1
        self._partner_saved_size: int = 0  # 卡片打开前的伙伴宽（关闭时恢复）
        self._partner_collapsed_size: int = 0  # 卡片打开时伙伴收窄目标（0=用 min 宽）
        # 伙伴自动收窄开关产生的 setSizes 会被 splitterMoved 视为"用户拖拽"？
        # Qt 的编程式 setSizes 不发 splitterMoved（实测），无需额外守卫；
        # 但本 wrapper 自身 show/hide 会触发 _sync 重入，用标志位防环。
        self._syncing = False
        # 重入期又有显隐请求（置脏）→ 当前轮跑完后补跑一轮，保证状态收敛
        self._sync_dirty = False
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self._sync)
        lay = self._dock_layout = _DockRevealLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(primary)
        lay.addWidget(stack)
        primary.installEventFilter(self)
        stack.installEventFilter(self)
        # 开合动画期把最小尺寸提示归零（卡片内容最小宽会经 minimumSizeHint
        # 把 #tabFrame 顶在满宽，逐帧 setSizes 的中间值会被 QSplitter 钳掉）
        self._min_hint_disabled = False
        # 宿主开合动画接管内层 sidebarSplitter 分配时置 True（见
        # TabManagerWindow._animate_left_card_width）：本类不再自行 setSizes，
        # 只维护宽度记忆，否则动画首帧就被一次瞬切覆盖成「列表先拉宽再弹回」。
        self._host_animating = False
        self._pending_host_hide = False
        self.hide()  # 默认收起

    def set_reveal_width(self, width: int) -> None:
        self._dock_layout.set_reveal_width(width)

    def set_partner_pane(self, pane: QWidget, collapsed_size: int = 0) -> None:
        """指定伙伴窗格（嵌入侧边栏模式）：卡片打开时收窄它、关闭时恢复

        Args:
            pane: 伙伴窗格（同一 splitter 内的另一个直接子项，如 TabPanel/其 frame）
            collapsed_size: 卡片打开时伙伴收窄到的尺寸（px）；0 = 用其 minimumWidth()
        """
        self._partner_pane = pane
        self._partner_collapsed_size = int(collapsed_size)

    def attach_to_splitter(self, splitter: QWidget, index: int) -> None:
        """关联宿主 splitter：联动 setSizes 维持收起态"""
        self._splitter = splitter
        self._splitter_index = index
        if self._partner_pane is not None:
            try:
                self._partner_splitter_index = splitter.indexOf(self._partner_pane)
            except Exception:
                self._partner_splitter_index = -1
        # 立即同步：默认两子均 hide → 立即压回 splitter 0 大小，
        # 避免 addWidget 后 splitter 默认均分空间导致空白 handle 显示
        self._sync()

    def set_min_hint_disabled(self, disabled: bool) -> bool:
        """切换「最小尺寸提示归零」；幂等，切换后主动 updateGeometry 让 splitter 重算

        卡片区开合动画期间必须归零：卡片内容最小宽经 minimumSizeHint 把
        宿主窗格顶在满宽，宿主逐帧 setSizes 的中间值被钳掉 → 动画只剩首尾
        两帧（与 _WorkbenchFrame 同一手法）。
        """
        disabled = bool(disabled)
        if self._min_hint_disabled == disabled:
            return False
        self._min_hint_disabled = disabled
        self.updateGeometry()
        return True

    def minimumSizeHint(self):  # noqa: N802 (Qt 命名)
        if self._min_hint_disabled:
            return QSize(0, 0)
        return super().minimumSizeHint()

    def eventFilter(self, obj, ev):
        # Show/Hide（17/18）仅在父级可见时发出；父级（wrapper 自身）hidden 时
        # 子控件显式 show() 只发 ShowToParent/HideToParent（26/27）——必须同时
        # 监听，否则 wrapper 收起态下子显示状态变化收不到通知，_sync 永不触发，
        # 左右侧浮动卡片无法展开（ isVisible()/事件双死锁）。
        ev_types = (
            QEvent.Show,  # pyright: ignore[reportAttributeAccessIssue]
            QEvent.Hide,  # pyright: ignore[reportAttributeAccessIssue]
            QEvent.ShowToParent,  # pyright: ignore[reportAttributeAccessIssue]
            QEvent.HideToParent,  # pyright: ignore[reportAttributeAccessIssue]
        )
        kind = ev.type()
        if kind in ev_types:
            if self._pending_host_hide and kind == QEvent.ShowToParent:  # pyright: ignore[reportAttributeAccessIssue]
                # 退场中重开：子卡已完成 show，立即从当前宽度反向。若等到下一轮，
                # 排队中的退出动画可能抢先把槽位收到零，造成闪空并重新播放全程。
                self._sync_timer.stop()
                self._sync()
            elif not self._sync_timer.isActive():
                # 常规显隐仍合并到下一轮，避免和容器动画/尺寸变更相互覆盖。
                self._sync_timer.start(0)
        return super().eventFilter(obj, ev)

    def flush_pending_visibility(self) -> None:
        if self._sync_timer.isActive():
            self._sync_timer.stop()
            self._sync()

    def _sync(self) -> None:
        # ★ 重入处理：_sync 内部会 setSizes → 触发新一轮 hide/show 事件 →
        # 经 singleShot 回到 _sync。若直接丢弃（旧实现直接 return），在该时序下
        # 卡片显隐的最终状态可能永远不被处理（实测关闭 left 卡片后 wrapper
        # 停在展开态、卡片槽位不归 0）。改为置脏标记：当前跑完后若期间又有
        # 请求，立即补跑一轮，保证最终状态一定收敛。
        if self._syncing:
            self._sync_dirty = True
            return
        self._syncing = True
        self._sync_dirty = False
        try:
            any_visible = self._child_visible_intent(self._primary) or self._child_visible_intent(self._stack)
            if self._splitter is None or self._splitter_index < 0:
                # 未关联 splitter 时只切自身 visibility（测试 / 单实例场景）
                self.setVisible(any_visible)
                return
            sizes = self._splitter.sizes()
            idx = self._splitter_index
            if any_visible:
                self._on_expand(sizes, idx)
            else:
                self._on_collapse(sizes, idx)
        finally:
            self._syncing = False
        # 期间又有显隐请求 → 立即补跑（最多收敛若干轮，状态稳定后自然停止）
        if self._sync_dirty:
            self._sync_dirty = False
            self._sync()

    def preferred_width(self) -> int:
        """普通卡优先采用自身的目标宽度，堆叠区沿用外框记忆。"""
        if self._child_visible_intent(self._primary):
            target = getattr(self._primary, "_last_expand_target", 0)
            if target > 0:
                return max(_LEFT_CARD_MIN_VISIBLE_WIDTH, target)
        return max(_LEFT_CARD_MIN_VISIBLE_WIDTH, self._expanded_width or self.DEFAULT_EXPANDED_WIDTH)

    def _on_expand(self, sizes: List[int], idx: int) -> None:
        """卡片可见：展开自身；伙伴窗格（若指定）同步收窄让位

        ★ 信号时序纪律：expandedChanged(True) 必须在改内部分配之前同步发出，
        宿主回调里先把 TabPanel 置入收起态（静默 set_collapsed，不 emit）——
        随后本方法把伙伴收窄到 46px 时，TabPanel.resizeEvent 因 _collapsed
        已为 True 而不再发 sidebarToggled(True)，阻断「伙伴收窄 → 宿主把
        frame 压到收起宽 → 卡片被挤没」的回路。
        """
        # 退场途中 wrapper 仍然可见。再次打开必须让宿主从当前宽度反向展开，
        # 否则旧动画会继续把仍在显示的卡片压到零宽。
        reopening = self._pending_host_hide
        if self.isHidden() or reopening:
            self._pending_host_hide = False
            expand_w = self.preferred_width()
            # 在 Qt 给子卡发送首次 Resize/Show 之前确定内容宽，避免先排版成窄条。
            if self._partner_pane is not None:
                self.set_reveal_width(expand_w)
            self.show()
            if idx < len(sizes) and (reopening or sizes[idx] == 0):
                self.expandedChanged.emit(True)  # 宿主先备 TabPanel 收起态
                if self._host_animating:
                    # 宿主动画逐帧接管：此处只记伙伴宽度（关闭时恢复基准）
                    if self._partner_saved_size <= 0:
                        pane_idx = self._partner_splitter_index
                        if 0 <= pane_idx < len(sizes) and sizes[pane_idx] > 0:
                            self._partner_saved_size = sizes[pane_idx]
                    return
                sizes[idx] = expand_w
                self._shrink_partner(sizes)
                sp = self._splitter
                if sp is not None:
                    sp.setSizes(sizes)
            self.set_reveal_width(0)
        else:
            # 同一轮互斥切卡时保持已展开的槽位，只保证伙伴已收窄。
            self._pending_host_hide = False
            if self._host_animating:
                return
            if self._partner_pane is not None and idx < len(sizes) and sizes[idx] > 0:
                before = list(sizes)
                self._shrink_partner(sizes)
                sp = self._splitter
                if sizes != before and sp is not None:
                    sp.setSizes(sizes)

    def _on_collapse(self, sizes: List[int], idx: int) -> None:
        """卡片全隐：收起自身；伙伴窗格（若指定）恢复打开前宽度

        ★ 信号时序同 _on_expand：expandedChanged(False) 先发，宿主在回调里
        静默恢复 TabPanel 打开卡片前的形态，随后伙伴恢复宽度时不会误 emit。
        """
        if self.isHidden() or self._pending_host_hide:
            # 宿主已开始恢复侧栏，只是延后隐藏 wrapper，不能再次消费折叠快照。
            return
        sp = self._splitter
        if idx < len(sizes) and sp is not None:
            if self._partner_pane is None and sizes[idx] > 0:
                self._expanded_width = sizes[idx]
            self.expandedChanged.emit(False)  # 宿主先恢复卡片打开前的侧栏状态
            if self._host_animating:
                # 宿主动画接管：延后 hide（要占住内层窗格，否则卡片区让出的
                # 宽度会全被 TabPanel 吃掉——列表被拉宽再弹回），内层由它逐帧落位
                self._partner_saved_size = 0
                self._pending_host_hide = True
                return
            sizes[idx] = 0
            self._restore_partner(sizes)
            sp.setSizes(sizes)
        self.hide()

    def _shrink_partner(self, sizes: List[int]) -> None:
        """把伙伴窗格收窄到目标尺寸，差额转给本 wrapper 槽位"""
        pane_idx = self._partner_splitter_index
        if self._partner_pane is None or pane_idx < 0 or pane_idx >= len(sizes):
            return
        target = self._partner_collapsed_size
        if target <= 0:
            target = self._partner_pane.minimumWidth()
        cur = sizes[pane_idx]
        if cur <= target:
            return
        if self._partner_saved_size <= 0:
            # 首次收窄：记忆打开前宽度（供关闭恢复）
            self._partner_saved_size = cur
        delta = cur - target
        sizes[pane_idx] = target
        if self._splitter_index < len(sizes):
            sizes[self._splitter_index] += delta

    def _restore_partner(self, sizes: List[int]) -> None:
        """把伙伴窗格恢复到卡片打开前的宽度（从本 wrapper 槽位归还）"""
        pane_idx = self._partner_splitter_index
        if self._partner_pane is None or pane_idx < 0 or pane_idx >= len(sizes):
            return
        if self._partner_saved_size <= 0:
            return
        cur = sizes[pane_idx]
        if cur >= self._partner_saved_size:
            return
        delta = self._partner_saved_size - cur
        if self._splitter_index < len(sizes) and sizes[self._splitter_index] >= delta:
            sizes[self._splitter_index] -= delta
            sizes[pane_idx] = self._partner_saved_size
        self._partner_saved_size = 0


class _ThemedPanel(QFrame):
    """自绘主题面板：圆角半透明底 + 1px 边框，颜色实时取 Colors

    为什么要自绘（2026-10-30）：三个顶层容器的主题色原先写在 QSS 串里，
    主题一变串就变 → `setStyleSheet` 触发**整子树 repolish**（三容器合计
    实测 1.5s 级，见 ThemeRefresh-SLOW 的 tm_qss 段）。改成 paintEvent 自绘后
    主题切换只需 `update()`（重绘一个矩形），QSS 只剩 margin/radius 这类静态
    属性，串恒定 → 同串短路天然命中。

    默认面板的背景色/边框色/圆角值与原 QSS 逐项相同（CARD_BG alpha=150、
    BORDER 1px、8px 圆角）。顶层窗格可以按相邻关系设置方角，避免接缝处
    重复出现圆角。
    """

    # 主题刷新协议：ThemeManager 派发时优先调 refresh_style
    _theme_needs_refresh: bool = False

    def __init__(
        self,
        parent=None,
        *,
        radius: int = 8,
        bg_alpha: int = 150,
        border: bool = True,
    ):
        super().__init__(parent)
        self._panel_radius = radius
        self._panel_bg_alpha = bg_alpha
        self._panel_border = border
        # 四角顺序为左上、右上、右下、左下。默认保持原来的完整圆角，
        # 顶层三窗格按相邻关系改成方角后，内部接缝不会出现两组弧线。
        self._panel_corner_radii = (radius, radius, radius, radius)
        # 边顺序为上、右、下、左。内部相邻边交给 splitter 中心线绘制，
        # 外侧边仍由面板自身保留。
        self._panel_border_sides = (True, True, True, True)

    def set_corner_radii(self, radii: tuple[int, int, int, int]) -> None:
        """设置四角半径，保持默认圆角面板的绘制路径不变。"""
        normalized = tuple(max(0, int(value)) for value in radii)
        if normalized == self._panel_corner_radii:
            return
        self._panel_corner_radii = normalized
        self.update()

    def set_border_sides(self, sides: tuple[bool, bool, bool, bool]) -> None:
        """设置四条边是否绘制，顺序为上、右、下、左。"""
        normalized = tuple(bool(value) for value in sides)
        if normalized == self._panel_border_sides:
            return
        self._panel_border_sides = normalized
        self.update()

    def _corner_path(self, rect, radii: tuple[int, int, int, int]) -> QPainterPath:
        """构造支持方角与圆角混合的面板路径。"""
        left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
        max_radius = min(rect.width(), rect.height()) / 2.0
        top_left, top_right, bottom_right, bottom_left = (min(float(value), max_radius) for value in radii)
        path = QPainterPath()
        path.moveTo(left + top_left, top)
        path.lineTo(right - top_right, top)
        path.quadTo(right, top, right, top + top_right)
        path.lineTo(right, bottom - bottom_right)
        path.quadTo(right, bottom, right - bottom_right, bottom)
        path.lineTo(left + bottom_left, bottom)
        path.quadTo(left, bottom, left, bottom - bottom_left)
        path.lineTo(left, top + top_left)
        path.quadTo(left, top, left + top_left, top)
        path.closeSubpath()
        return path

    def _border_path(self, rect, radii: tuple[int, int, int, int]) -> QPainterPath:
        """构造按边绘制的描边路径，避免相邻窗格重复画内侧边框。"""
        left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
        max_radius = min(rect.width(), rect.height()) / 2.0
        top_left, top_right, bottom_right, bottom_left = (min(float(value), max_radius) for value in radii)
        top_enabled, right_enabled, bottom_enabled, left_enabled = self._panel_border_sides
        path = QPainterPath()
        if top_enabled:
            path.moveTo(left + top_left, top)
            path.lineTo(right - top_right, top)
            if right_enabled and top_right:
                path.quadTo(right, top, right, top + top_right)
        if right_enabled:
            path.moveTo(right, top + (top_right if top_enabled else 0))
            path.lineTo(right, bottom - bottom_right)
            if bottom_enabled and bottom_right:
                path.quadTo(right, bottom, right - bottom_right, bottom)
        if bottom_enabled:
            path.moveTo(right - (bottom_right if right_enabled else 0), bottom)
            path.lineTo(left + bottom_left, bottom)
            if left_enabled and bottom_left:
                path.quadTo(left, bottom, left, bottom - bottom_left)
        if left_enabled:
            path.moveTo(left, bottom - (bottom_left if bottom_enabled else 0))
            path.lineTo(left, top + top_left)
            if top_enabled and top_left:
                path.quadTo(left, top, left + top_left, top)
        return path

    def refresh_style(self) -> None:
        """主题切换入口：只重绘（不碰 QSS，零 repolish）"""
        self.update()

    def paintEvent(self, event):  # noqa: N802 (Qt 命名)
        from PyQt5.QtGui import QPainter

        self._paint_panel(QPainter(self), event.rect())

    def _paint_panel(self, painter, exposed):
        from PyQt5.QtCore import QRectF
        from PyQt5.QtGui import QPainter, QPen

        from ..utils.design_tokens import Colors, _rgba_to_qcolor

        bounds = self.rect()
        radii = self._panel_corner_radii
        sides = self._panel_border_sides
        # 只保留当前几何的矢量路径。滚动、悬停和流式更新不改变外框，换肤仍实时取色。
        background = _rgba_to_qcolor(Colors.CARD_BG.format(alpha=self._panel_bg_alpha))
        inset = max(radii) + 2
        if bounds.adjusted(2, inset, -2, -inset).contains(exposed):
            painter.fillRect(bounds, background)
            return
        painter.setRenderHint(QPainter.Antialiasing, True)
        key = (bounds, radii, sides, self._panel_border)
        if self.__dict__.get("_panel_geometry") != key:
            # 1px 描边落在像素中心。三栏布局的中间窗格四角均为零，不能退回默认圆角。
            rect = QRectF(bounds).adjusted(0.5, 0.5, -0.5, -0.5)
            uniform = radii.count(radii[0]) == 4
            self._panel_rect = rect
            self._panel_fill = None if uniform else self._corner_path(rect, radii)
            self._panel_outline = (
                self._border_path(rect, radii)
                if self._panel_border and any(sides) and not (uniform and all(sides))
                else None
            )
            self._panel_geometry = key

        painter.setBrush(background)
        if self._panel_border and all(sides) and self._panel_fill is None:
            painter.setPen(QPen(_rgba_to_qcolor(Colors.BORDER), 1))
        else:
            painter.setPen(Qt.NoPen)
        if self._panel_fill is None:
            painter.drawRoundedRect(self._panel_rect, radii[0], radii[0])
        else:
            painter.drawPath(self._panel_fill)
        if self._panel_outline is not None:
            painter.setPen(QPen(_rgba_to_qcolor(Colors.BORDER), 1))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(self._panel_outline)


class _ChatPanel(_ThemedPanel):
    """缓存静态窗口底色、壁纸及面板色。场景、视频和消息仍由子控件逐帧绘制。"""

    _backdrop = None
    _cache_key = None

    def __init__(self, parent):
        super().__init__(parent, radius=0, border=False)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._compose)

    def invalidate_background(self):
        if self._backdrop is not None:
            self._backdrop = self._cache_key = None
            self.setAttribute(Qt.WA_OpaquePaintEvent, False)
            self.update()
        if self.isVisible():
            self._settle.start(70)

    def refresh_style(self):
        self.invalidate_background()
        super().refresh_style()

    def hideEvent(self, event):  # noqa: N802
        self.invalidate_background()
        self._settle.stop()
        super().hideEvent(event)

    def moveEvent(self, event):  # noqa: N802
        self.invalidate_background()
        super().moveEvent(event)

    def resizeEvent(self, event):  # noqa: N802
        self.invalidate_background()
        super().resizeEvent(event)

    def _background_key(self):
        from ..utils.design_tokens import Colors

        window = self.window()
        label = window.__dict__.get("_window_bg_label")
        if (
            label is None or _sip.isdeleted(label) or not label.isVisible()
            or window.__dict__.get("_window_anim_layer") is not None
            or label.geometry() != window.rect() or any(self._panel_corner_radii)
        ):
            return None
        image = label.pixmap()
        if image is None or image.isNull():
            return None
        rect = QRect(self.mapTo(window, QPoint()), self.size())
        scale = self.devicePixelRatioF()
        if (
            not scale.is_integer() or not window.rect().contains(rect)
            or not 0 < rect.width() * rect.height() * scale**2 <= 3 * 1024 * 1024
        ):
            return None
        return (rect, scale, id(label), image.cacheKey(), label.size(), Colors.CONTENT_BG, Colors.CARD_BG)

    def _compose(self):
        from PyQt5.QtGui import QPainter, QPixmap

        from ..utils.design_tokens import _rgba_to_qcolor

        if not self.isVisible() or (key := self._background_key()) is None:
            return
        rect, scale = key[:2]
        color = _rgba_to_qcolor(key[-2])
        if color.alpha() != 255:
            return
        pix = QPixmap(self.size() * scale)
        if pix.isNull():
            return
        pix.setDevicePixelRatio(scale)
        pix.fill(color)
        painter = QPainter(pix)
        try:
            # QLabel 原生缩放与透明混合，不能让 render 另铺一层调色板背景。
            self.window()._window_bg_label.render(painter, QPoint(), QRegion(rect), QWidget.RenderFlags())
            self._paint_panel(painter, self.rect())
        finally:
            painter.end()
        if self._background_key() == key:
            self._backdrop = pix
            self._cache_key = key
            self.setAttribute(Qt.WA_OpaquePaintEvent)
            self.update()

    def paintEvent(self, event):  # noqa: N802
        from PyQt5.QtGui import QPainter

        key = self._background_key()
        if self._backdrop is not None:
            if key == self._cache_key:
                QPainter(self).drawPixmap(0, 0, self._backdrop)
                return
            self.invalidate_background()
        if key is not None and not self._settle.isActive():
            self._settle.start(70)
        super().paintEvent(event)


class _WindowBaseLayer(QWidget):
    """窗口本体底色层（替代 #tabManagerWindow 的 QSS 背景）

    QSS 里写窗口底色会让主题切换触发**整窗** repolish（实测 600~800ms）；
    改由铺满窗口的底层控件自绘，主题切换只 update()。层级必须在所有内容
    之下（lower），且鼠标穿透，不参与任何交互。
    """

    _theme_needs_refresh: bool = False

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setObjectName("windowBaseLayer")

    def refresh_style(self) -> None:
        self.update()

    def paintEvent(self, event):  # noqa: N802 (Qt 命名)
        from PyQt5.QtGui import QPainter

        from ..utils.design_tokens import Colors, _rgba_to_qcolor

        painter = QPainter(self)
        painter.fillRect(self.rect(), _rgba_to_qcolor(Colors.CONTENT_BG))


class _WorkbenchFrame(_ThemedPanel):
    """工作台外框：动画期间可临时把 minimumSizeHint 归零

    QSplitter 经 QWidgetItemV2::minimumSize() 取窗格下限：显式 minimum 为
    0 / 无效时会回落到 minimumSizeHint()，所以 setMinimumWidth(0) 压不住
    内容最小宽——面板内容（页签条 / 正文页 / 任务区）把窗格硬顶在 ~230px。收起动画后半程宽度
    被钳在 230px 完全静止（实测约占 160ms 动画中的 96ms），最后一帧才
    frame.hide() 瞬间消失 → 用户感知「中途卡顿一会，然后才收起」。

    动画期间覆写 minimumSizeHint 返回 (0,0)，从源头摘掉内容最小宽，
    窗格才能真正收到 0；动画结束立刻恢复，不影响拖拽下限。
    """

    # [T30] 主题切换时不可见即置脏（_apply_theme_stylesheet 跳过重刷），
    # 由 _refresh_theme_dirty_frames 在可见性恢复点补刷
    _theme_needs_refresh: bool = False
    # 嵌入态内容与圆角外框的间隙，让不透明页签（浏览器等）不盖住圆角。
    NORMAL_INSET = 4

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent, radius=8)
        self._min_hint_disabled = False

    def set_preview_style(self, preview: bool) -> None:
        self._panel_radius = 12 if preview else 8
        self._panel_bg_alpha = 255 if preview else 150
        if preview:
            self.set_corner_radii((self._panel_radius,) * 4)
            self.set_border_sides((True, True, True, True))
        else:
            # 回挂主 splitter 后，左侧接缝使用方角，右侧保留外轮廓圆角。
            self.set_corner_radii((0, self._panel_radius, self._panel_radius, 0))
            self.set_border_sides((True, True, True, False))
        # 预览浮层借出时留 7px；回挂嵌入态用 NORMAL_INSET，避免内容盖住圆角。
        inset = 7 if preview else self.NORMAL_INSET
        self.layout().setContentsMargins(inset, inset, inset, inset)
        self.update()

    def set_min_hint_disabled(self, disabled: bool) -> None:
        """宽度动画只改变外框，正常结束和中途打断都要恢复内容布局。"""
        disabled = bool(disabled)
        if self._min_hint_disabled == disabled:
            return
        self._min_hint_disabled = disabled
        # setUpdatesEnabled(False) 只停绘制，内部页和 Web 视图仍会逐帧收到 resize。
        layout = self.layout()
        layout.setEnabled(not disabled)
        if not disabled:
            layout.invalidate()
            if self.isVisible():
                layout.activate()
        self.updateGeometry()

    def minimumSizeHint(self):
        if self._min_hint_disabled:
            return QSize(0, 0)
        return super().minimumSizeHint()


class _SettingsFullWindowHost(QWidget):
    """系统设置整窗宿主：铺满整个窗口（窗口控制浮层保持在上方）。

    右侧工作台展开时宿主让出工作台窗格（几何由 owner._settings_host_rect 计算），
    设置页与工作台并列可见，不必先关闭设置页再展开工作台。
    """

    def __init__(self, parent: "TabManagerWindow"):
        super().__init__(parent)
        self._edge = QPainterPath()
        self._reveal = QVariantAnimation(self)
        self._reveal.valueChanged.connect(self._clip)
        self._progress = 0.0
        self.closing = False
        self._owner = parent
        self.setObjectName("settingsFullWindowHost")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self.setVisible(False)
        parent.installEventFilter(self)

    def sync_geometry(self) -> None:
        owner = self._owner
        rect = owner._settings_host_rect()
        # 动画中用全宽画布，只裁到工作台实际左边缘。静止后再让网页按最终宽度排版。
        anim = owner._wb_anim
        moving = anim is not None and anim.state() == QVariantAnimation.Running
        canvas = owner.rect() if moving else rect
        old_mask = self.mask()
        old_width = old_mask.boundingRect().width() if not old_mask.isEmpty() else self.width()
        if self.geometry() != canvas:
            self.setGeometry(canvas)
        inset = owner._splitter.handleWidth() if rect.width() < owner.width() else 0
        if not moving and self._layout.contentsMargins().right() != inset:
            self._layout.setContentsMargins(0, 0, inset, 0)
        edge = rect.width() - inset
        if 0 < edge < self.width():
            bounds = QRect(0, 0, edge, self.height())
            if old_mask.boundingRect() != bounds:
                self.setMask(QRegion(bounds))
        elif not old_mask.isEmpty():
            self.clearMask()
        if edge > old_width and self.isVisible():
            self._update_exposed(QRegion(old_width, 0, edge - old_width, self.height()))

    def _update_exposed(self, region: QRegion) -> None:
        """补画裁剪刚刚放开的区域。整窗卡和宿主的坐标原点都在窗口左上角。"""
        card = self._owner._settings_fullwindow_card
        if region.isEmpty() or card is None or _sip.isdeleted(card) or not card.isVisible():
            return
        # Qt 会从父控件的重绘区扣除不透明子控件。设置页的外层、导航和正文
        # 都有独立的实底滚动内容，单独 update 卡片会留下底层对话和前一帧阴影。
        # 首帧布局后才显示的滚动区也要覆盖，不能在 show 时缓存可见列表。
        for scroll in card.findChildren(QAbstractScrollArea):
            if not scroll.isVisible():
                continue
            surface = scroll.widget() if isinstance(scroll, QScrollArea) else scroll.viewport()
            if surface is None:
                continue
            local = region.translated(-surface.mapTo(card, QPoint())).intersected(surface.rect())
            if not local.isEmpty():
                surface.update(local)

    def animate(self, opening: bool) -> None:
        """只裁剪卡片，宿主仍接收未展开区域的点击，底下保留真实对话画面。"""
        self.closing = not opening
        target = float(opening)
        duration = Animations.ENTER_MS if opening else Animations.EXIT_MS
        if self.isVisible() and retarget(
            self._reveal,
            self._progress,
            target,
            duration=round(duration * abs(target - self._progress)),
            curve=Animations.EASE_ENTER if opening else Animations.EASE_EXIT,
            epsilon=0.001,
            on_finished=self._settle,
        ):
            self._owner._set_settings_backdrop(True)
            self._clip(self._progress)
        else:
            self._settle()

    def _clip(self, progress: float) -> None:
        self._progress = progress
        card = self._owner._settings_fullwindow_card
        if card is None or _sip.isdeleted(card):
            return
        previous = card.mask()
        if progress >= 1:
            self._edge = QPainterPath()
            card.clearMask()
            if not previous.isEmpty():
                self._update_exposed(QRegion(card.rect()).subtracted(previous))
            return
        # 左下角固定，只给向外运动的右上角留圆角，收尾时贴合窗口边缘。
        width = round(32 + (card.width() - 32) * progress)
        height = round(32 + (card.height() - 32) * progress)
        radius = min(22, round((1 - progress) * 100))
        path = QPainterPath()
        path.addRoundedRect(-radius, card.height() - height, width + radius, height + radius, radius, radius)
        # 避免反向收回时在原边界留下阴影，只补绘新旧边缘的窄带。
        for edge in (self._edge, path):
            if not edge.isEmpty():
                bounds = edge.boundingRect().toAlignedRect()
                self.update(0, bounds.top() - 8, bounds.right() + 9, 32)
                self.update(bounds.right() - 23, bounds.top(), 32, bounds.height())
        self._edge = path
        visible = QRegion(path.toFillPolygon().toPolygon()).intersected(card.rect())
        card.setMask(visible)
        if not self.closing:
            self._update_exposed(visible.subtracted(previous))

    def paintEvent(self, event):
        if self._edge.isEmpty():
            return
        from PyQt5.QtGui import QColor, QPainter, QPen

        # 白底设置页经过白底对话时，沿裁剪边界给一条轻阴影，无需整页离屏合成。
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for width, alpha in ((14, 5), (8, 8), (3, 14), (1, 25)):
            painter.setPen(QPen(QColor(12, 21, 41, alpha), width))
            painter.drawPath(self._edge)

    def _settle(self) -> None:
        if self.closing:
            card = self._owner._settings_fullwindow_card
            if card is not None and not _sip.isdeleted(card):
                card._on_close()
            self._owner._sync_settings_fullwindow_visibility()
        else:
            self._clip(1.0)
            self._owner._set_settings_backdrop(False)

    def cancel(self) -> None:
        self._reveal.stop()
        self._clip(1.0)
        self._progress = 0.0
        self.closing = False

    def request_settings_back(self) -> None:
        if not self.closing:
            self.animate(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._reveal.state() == QVariantAnimation.Running:
            self._clip(self._progress)

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() in (QEvent.Resize, QEvent.Show):
            self.sync_geometry()
        return super().eventFilter(obj, event)


class _ChatWidthLayout(QHBoxLayout):
    """Qt 会先排子控件再通知 wrapper 缩放。分配几何前就按新宽度留白，避免正文先变宽再缩回。"""

    _limit = 0
    _last_width = -1

    def _center(self, width: int) -> bool:
        self._last_width = width
        extra = max(0, width - self._limit) if self._limit else 0
        left = extra // 2
        # 奇数差额留给右边，拖动中正文宽度不在上限和上限 + 1 间跳动。
        right = extra - left
        margins = self.contentsMargins()
        if margins.left() == left and margins.right() == right:
            return False
        self.setContentsMargins(left, 0, right, 0)
        return True

    def set_width_limit(self, limit: int, width: int) -> None:
        self._limit = limit
        if self._center(width):
            self.activate()

    def setGeometry(self, rect):
        if self._limit and rect.width() != self._last_width:
            self._center(rect.width())
        super().setGeometry(rect)


class _ContentStack(QWidget):
    """对话区覆盖层堆栈（叠放实现 + 方向性滑动切换）：覆盖层页首次 show 后永不 hide。

    为什么不用 QStackedWidget（2026-09-08 排查，见
    docs/superpowers/specs/2026-09-08-content-stack-overlay-switch-design.md）：
    QStackedWidget 切到覆盖层页 = 整棵覆盖层子树 hidden→visible 的 show 传播
    （polish + 逐控件 Show 事件），实测 270-335ms，每次从对话切走都重付。
    叠放实现下覆盖层页首次 show 后常驻 visible（被对话页遮住），切换只
    raise_/lower + hide/show 对话页（双向 <12ms）。

    QStackedLayout::minimumSize 取**所有页**的最大值：page0 聊天页的最小宽会
    透过 splitter 链顶住把手。本实现 minimumSizeHint 只取**当前顶层可见页**，
    语义更准；`set_min_hint_disabled` 归零逻辑保留。

    布局：绝对定位（无布局管理器）。页级 push 滑动要求动画期间两页同时可见
    且水平错位，QGridLayout 同格叠放会在每次布局激活时把子项几何拉回原位，
    故改手动 setGeometry：resizeEvent / addWidget / 动画收尾统一归位。
    """

    currentChanged = pyqtSignal(int)

    SLIDE_MS = Animations.ENTER_MS

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._min_hint_disabled = False
        self._pages: List[QWidget] = []
        self._current = -1
        # ── 页级滑动状态（push 切页 / over 覆盖层内整页滑入共用）──
        self._slide_anim = QVariantAnimation(self)
        self._slide_anim.valueChanged.connect(self._on_slide_tick)
        self._slide_progress = 0.0
        self._slide_old: Optional[QWidget] = None  # push=旧页 / over=垫底页
        self._slide_new: Optional[QWidget] = None  # push=新页 / over=滑动顶层页
        self._slide_dir = 0  # +1 新页从右侧进入（视口右移）/ -1 从左侧进入
        self._slide_kind = ""  # "push" / "over" / "swap"，驱动 tick 位移与收尾
        self._swap_cb: Optional[Callable[[], None]] = None  # swap 段间内容切换回调

    # ── 几何管理（无布局，resizeEvent 全量同步）──

    def resizeEvent(self, event: QResizeEvent) -> None:
        """容器 resize → 全部页铺满新 rect。

        ★ 动画在途**不收尾**：切页后宿主的 _sync_chat_wrapper_width 会在同一
        事件循环内改 wrapper margins，本栈随之 resize。早期版本在此直接
        _finish_slide(interrupted=True)，等于第一帧就把动画杀掉（实测「动画
        没了」的根因）。现在改为：更新记录的目标几何，下一页 tick 按新宽度
        重新计算位移；动画自身节奏不变。
        """
        super().resizeEvent(event)
        r = self.rect()
        if self.slide_in_progress():
            # 动画在途：只同步几何基准，位移由 _on_slide_tick 用新宽度接着算
            self._sync_slide_baseline(r)
            return
        for w in self._pages:
            w.setGeometry(r)

    def _sync_slide_baseline(self, r) -> None:
        """在同一次 resize 内保持可见比例，不能让两页先叠放一帧。"""
        for w in (self._slide_old, self._slide_new):
            if w is not None:
                w.resize(r.size())
        self._on_slide_tick(self._slide_progress)

    # ── QStackedWidget 兼容 API ──

    def addWidget(self, w: QWidget) -> int:
        """加入堆栈。首页可见并置顶；后续页可见但在下层（被首页遮住）。"""
        idx = len(self._pages)
        self._pages.append(w)
        w.setParent(self)
        w.setGeometry(self.rect())
        if idx == 0:
            w.setVisible(True)
            self._current = 0
        else:
            w.setVisible(True)
            w.lower()  # 压到首页之下，不遮对话区
        return idx

    def widget(self, i: int) -> Optional[QWidget]:
        if 0 <= i < len(self._pages):
            return self._pages[i]
        return None

    def currentIndex(self) -> int:
        return self._current

    def currentWidget(self) -> Optional[QWidget]:
        return self.widget(self._current)

    def setCurrentIndex(self, i: int, direction: int = 0, *, defer_cover: bool = False) -> None:
        """切换当前页（长条模型：页面按 tab 顺序左右平铺，切换 = 视口在长条上滑动）。

        direction：+1 视口右移（新页从右侧进入、旧页向左退出，如点对话右侧的
        卡片 tab）、-1 视口左移（新页从左侧进入，如回最左的「对话」）、0 直接
        切换（初始化等场景）。非 0 且系统动效开启时走双页 push 滑动；
        动画期间页状态（_current / currentChanged）立即落定，仅旧页 hide
        延后到滑动结束。
        """
        if i == self._current or not (0 <= i < len(self._pages)):
            return
        new = self._pages[i]
        old = self._pages[self._current] if self._current >= 0 else None
        self._current = i
        if direction and self.isVisible() and Animations.motion_enabled() and old is not None and old is not new:
            self._start_slide(old, new, direction)
        else:
            # 直切分支同样必须先快进在途动画（over/swap 收尾 _settle 会把旧顶层页
            # raise 归位，若放任其在直切之后收尾，覆盖层页会被顶到对话页之上——
            # 对话页被空覆盖层遮住，表现为「切回对话后整个对话区空白，切走再切回
            # 才恢复」）。_start_slide 自带重入快进，只有本分支此前裸奔。
            if self.slide_in_progress():
                self._finish_slide(interrupted=True)
            # 回对话：show 对话页（实测 ~10ms）+ raise 盖住覆盖层。
            # ⚠️ 覆盖层页**不 hide**——保活不变式，消灭下次切换的 show 传播。
            # ⚠️ show 前先归位几何：动画在途期 resize 只同步动画参与页
            # （_sync_slide_baseline），hide 态的对话页会停留在旧尺寸，
            # 直接 show 会以旧几何上屏（右侧漏出一条旧宽度的空白）。
            if i == 0:
                if old is not None:
                    old.lower()
                new.setGeometry(self.rect())
                new.show()
                new.raise_()
            elif not defer_cover:
                # 整窗设置展开期间仅切换逻辑索引，等宿主完全盖住对话后再隐藏。
                # 去覆盖层：覆盖层 raise 到顶；对话页 hide（实测 ~11ms，
                # 省布局 + 杜绝焦点穿透到被遮的对话区）
                new.setGeometry(self.rect())
                new.show()
                new.raise_()
                if old is not None:
                    old.hide()
        self.currentChanged.emit(i)

    def setCurrentWidget(self, w: QWidget) -> None:
        i = self._pages.index(w) if w in self._pages else -1
        if i >= 0:
            self.setCurrentIndex(i)

    # ── 页级滑动（push 切页 / over 覆盖层内整页滑入）──

    def slide_in_progress(self) -> bool:
        """是否有滑动动画在途（供调用方避免叠加动画）"""
        return self._slide_anim.state() == QVariantAnimation.Running

    def swap_pending(self) -> bool:
        """新页尚未交接时，外部不能从旧页可见性推断选中项。"""
        return self._swap_cb is not None

    def _start_slide(self, old: QWidget, new: QWidget, direction: int) -> None:
        """双页 push 滑动：长条模型下视口在两页间平移（旧页滑出 + 新页滑入等速）。

        连点回原页时对调两页角色，沿当前位移返回，避免先闪到终点。
        """
        if self.slide_in_progress() and self._slide_kind == "push" and self._slide_old is new:
            self._slide_old, self._slide_new = old, new
            self._slide_dir *= -1
            new.raise_()
            self._start_anim(1.0 - self._slide_progress)
            return
        if self.slide_in_progress():
            self._finish_slide(interrupted=True)
        self._slide_old = old
        self._slide_new = new
        self._slide_dir = 1 if direction > 0 else -1
        self._slide_kind = "push"
        r = self.rect()
        # 两页同时可见；新页置顶，起点在进场侧整宽外（+dir 侧）
        old.show()
        new.show()
        new.raise_()
        old.setGeometry(r)
        new.setGeometry(r.translated(r.width() * self._slide_dir, 0))
        self._start_anim()

    def slide_over(self, direction: int = 1) -> None:
        """已切好卡片时只做短距离进场。保持聊天页隐藏，不为过渡激活后台页面。"""
        top = self.widget(self._current)
        if top is None or not self.isVisible() or not Animations.motion_enabled():
            return
        if self.slide_in_progress():
            self._finish_slide(interrupted=True)
        self._slide_old = None
        self._slide_new = top
        self._slide_dir = 1 if direction > 0 else -1
        self._slide_kind = "over"
        r = self.rect()
        top.raise_()
        top.setGeometry(r.translated(tab_slide_distance(r.width()) * self._slide_dir, 0))
        self._start_anim()

    def slide_swap(self, direction: int, swap) -> None:
        """同层卡片与工作台共用短距离退让和进场。中断时也必须交接一次。"""
        top = self.widget(self._current)
        if self.slide_in_progress():
            self._finish_slide(interrupted=True)
        if top is None or not self.isVisible() or not Animations.motion_enabled():
            swap()
            return
        self._slide_old = None
        self._slide_new = top
        self._slide_dir = 1 if direction > 0 else -1
        self._slide_kind = "swap"
        self._swap_cb = swap
        top.raise_()
        self._start_anim()

    def _start_anim(self, start: float = 0.0) -> None:
        self._slide_progress = start
        outgoing = self._slide_kind == "swap"
        if self._slide_kind == "push":
            duration = round(self.SLIDE_MS * (1.0 - start))
        else:
            duration = Animations.PRESS_MS if outgoing else Animations.HOVER_MS
        if not retarget(
            self._slide_anim,
            start,
            1.0,
            duration=duration,
            curve=Animations.EASE_IN if outgoing else Animations.EASE_ENTER,
            epsilon=1 / max(1, self.width()),
            on_finished=self._finish_slide,
        ):
            self._finish_slide()

    def _on_slide_tick(self, t: float) -> None:
        """双页推移共用接缝。同层卡片只移动小段距离，重排时按新宽度续接。"""
        old, new = self._slide_old, self._slide_new
        if new is None:
            return
        self._slide_progress = t
        w = self.width() if self._slide_kind == "push" else tab_slide_distance(self.width())
        d = self._slide_dir
        if self._slide_kind == "swap":
            new.move(round(w * d * -t), 0)
            return
        # 同一条接缝只取整一次，奇数宽度也不会漏出背景。
        edge = round(w * d * (1.0 - t))
        new.move(edge, 0)
        if self._slide_kind == "push" and old is not None:
            old.move(edge - w * d, 0)

    def _finish_slide(self, interrupted: bool = False) -> None:
        """动画交接时消费回调。新动画或切页已接管时，不再重复归位。"""
        self._slide_anim.stop()
        old, new = self._slide_old, self._slide_new
        if self._slide_kind == "swap" and new is not None:
            # 回调内部检查目标是否仍是用户最后选择的卡片。
            cb = self._swap_cb
            self._swap_cb = None
            self._slide_kind = "over"
            if cb is not None:
                cb()
            # 回调可以同步切回对话，或者接管新动画；旧段不能重新盖住当前页。
            if self.slide_in_progress():
                return
            if self.currentWidget() is not new:
                new.setGeometry(self.rect())
                new = None
            elif not interrupted and self.isVisible() and Animations.motion_enabled():
                new.setGeometry(self.rect().translated(tab_slide_distance(self.width()) * self._slide_dir, 0))
                self._start_anim()
                return
        self._slide_kind = ""
        self._slide_old = None
        self._slide_new = None
        self._slide_dir = 0
        self._swap_cb = None
        self._settle(new, old)

    def _settle(self, new, old) -> None:
        """统一归位：new 置顶归位；old 按 _current 决定 hide 或 lower 保活"""
        if new is not None:
            new.setGeometry(self.rect())
            new.raise_()
        if old is None:
            return
        old.setGeometry(self.rect())
        if self._current == 0:
            # 回对话：旧覆盖层页保持 visible + lower（保活不变式，被对话页遮住）
            old.lower()
        else:
            # 去覆盖层：对话页 hide（省布局 + 杜绝焦点穿透）
            old.hide()

    def set_min_hint_disabled(self, disabled: bool) -> None:
        """切换「最小尺寸提示归零」；幂等，切换后主动 updateGeometry 让布局重算"""
        disabled = bool(disabled)
        if self._min_hint_disabled == disabled:
            return
        self._min_hint_disabled = disabled
        self.updateGeometry()

    def minimumSizeHint(self):
        if self._min_hint_disabled:
            return QSize(0, 0)
        w = self.currentWidget()
        return w.minimumSizeHint() if w is not None else QSize(0, 0)


def _session_is_team_context(view, session) -> bool:
    """当前会话是否带团队身份（团队会话即使 0 条消息也不是空白新建页）。"""
    try:
        from ..dependencies import teams, tools_team_members

        if tools_team_members.session_team_meta(session):
            return True
        sid = str(getattr(session, "session_id", "") or "")
        if sid and teams().is_team_member(sid):
            return True
    except Exception:
        pass
    return bool(getattr(view, "_team_agent_name", "") or getattr(view, "_team_run_id", ""))


class _BottomSlotDivider(QWidget):
    """下插槽分割线补绘层：按 handle 的 y 在 chat_frame 全宽画 2px 线。

    分割线本体画在 chatVsplitter 的 handle 顶边，但 splitter 位于 chat_frame
    布局边距内，左右两侧各缺一截；本控件直接挂 chat_frame 并按 handle 位置
    铺满全宽，颜色（含 hover 强调色）跟随 handle 的 splitterHot 属性。
    """

    _hot_source = None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.hide()

    def paintEvent(self, event):  # noqa: N802 (Qt 命名)
        from PyQt5.QtGui import QPainter
        from ..utils.design_tokens import Colors, _rgba_to_qcolor

        hot = False
        handle = self._hot_source
        if handle is not None:
            try:
                hot = bool(handle.property("splitterHot"))
            except RuntimeError:
                self._hot_source = None
        color = Colors.BORDER_ACCENT if hot else Colors.BORDER
        painter = QPainter(self)
        painter.fillRect(self.rect(), _rgba_to_qcolor(color))


class TabManagerWindow(_MacTrafficLightCenterMixin, FramelessWindow):
    """Tab 管理器宿主窗口（单例）"""

    _instance: Optional["TabManagerWindow"] = None
    # 热更新不会重跑旧窗口的构造函数，接管桌面记忆之前仍然允许操作侧栏和工作台。
    _desktop_state: Optional["DesktopState"] = None
    # 批5 5b/5c：壳先行（首窗构造中）状态标记
    _first_window_ready: bool = False
    _pending_new_tab_request: bool = False
    # 标题栏拖拽由 Windows 原生管理（HTCAPTION + WS_CAPTION），Python 不干预
    # Windows 原生移动/缩放模态循环消息：拖拽起止的权威信号，
    # 用于替代 moveEvent + 防抖定时器的"猜测式"拖拽检测
    _WM_ENTERSIZEMOVE = 0x0231
    _WM_EXITSIZEMOVE = 0x0232
    _WM_SIZING = 0x0214
    _WM_MOVING = 0x0216  # 仅"移动"触发；"缩放"发 WM_SIZING，二者互斥，可精确区分
    _WM_NCHITTEST = 0x0084  # 边缘/角落 resize 热区判定（自建，见 _native_hit_test）
    # ── 非客户区（NC）消息：切窗白框闪的抑制点（见 nativeEvent 说明）──
    _WM_NCACTIVATE = 0x0086  # 窗口激活状态变化 → 系统按默认外观重画非客户区（白框闪的来源）
    _WM_NCPAINT = 0x0085  # 要求绘制非客户区（帧/标题栏）
    _WM_ERASEBKGND = 0x0014  # 用窗口类背景刷擦除客户区（默认刷 = 白）
    # 焦点消息：基类 qframelesswindow 在注册表 DWM\ColorPrevalence=1（"在标题栏和
    # 边框上显示强调色"）时，会借它们把边框染成强调色 / 复位为系统默认描边，
    # 故仍在此拦截（本机 ColorPrevalence=0，该分支不会触发）。
    _WM_SETFOCUS = 0x0007
    _WM_KILLFOCUS = 0x0008

    # resize 热区宽度（逻辑 px，按窗口 DPI 缩放）。系统默认无边框热区为 0，
    # 基类 qframelesswindow 固定 5px 不随 DPI 变化，高 DPI 下几乎抓不到。
    _RESIZE_BORDER = 6
    # 顶边热区高度：只在窗口最上沿开一条窄带，避免吞掉标题栏主体及其按钮
    _TOP_RESIZE_BAND = 5

    tabCountChanged = pyqtSignal(int)
    teamMembershipChanged = pyqtSignal(str)
    activeTabChanged = pyqtSignal(int)
    activity_changed = pyqtSignal(str, object)  # 活动会话条（ConversationService 活动表变化 → 主线程 UI 槽）

    @classmethod
    def get_instance(cls) -> Optional["TabManagerWindow"]:
        return cls._instance

    @classmethod
    def create_instance(cls, parent=None) -> "TabManagerWindow":
        if cls._instance is None:
            cls._instance = cls(parent)
        return cls._instance

    def __init__(self, parent=None):
        super().__init__(parent)
        if TabManagerWindow._instance is not None:
            raise RuntimeError("TabManagerWindow 是单例，请使用 get_instance() 获取")
        TabManagerWindow._instance = self

        # 启动分段打点（DEBUG）：定位 __init__ 内部耗时段（TrayManager 单例等）
        import time as _sm_time

        _sm_t0 = _sm_time.perf_counter()

        self._windows: List = []  # List[OpenAIChatToolWindow]
        # 唯一新建页草稿（未发送消息的新建态）：不进 _windows / 左侧标签列表，
        # 发送第一条消息时 promote_draft 转正为普通标签页
        self._draft_window = None
        self._draft_active: bool = False
        # 最近一次顶部 tab 激活变化推断出的滑动方向（+1/-1/0）：
        # 点击切换时按 old/new 在 titleBar 的位置差缓存，切页消费后清零；
        # 无事件路径（关卡补位、程序切换）消费时端点兜底（开卡 +1 / 回对话 -1）
        self._pending_slide_direction = 0
        # ── 窗口拖拽检测：moveEvent 持续触发时视为拖拽中，100ms 无新事件视为结束 ──
        self._window_dragging_timer = QTimer(self)
        self._window_dragging_timer.setSingleShot(True)
        self._window_dragging_timer.setInterval(100)
        self._window_dragging_timer.timeout.connect(self._on_window_drag_end)
        # 编程式移动（如 _restore_geometry）期间跳过拖拽检测，避免误触
        self._suppress_drag_detection: bool = False
        # ── window → index O(1) 映射（替代 _windows.index() O(n) 查找） ──
        self._window_to_index: Dict[int, int] = {}
        # 只有桌面入口接入本地状态。运行中从托盘重新显示时不重复恢复。
        self._desktop_state = None
        self._geometry_applied: bool = False
        # ── 上次图标缩放值，主题切换时用于判断是否需要重绘图标 ──
        self._last_icon_scale: int = -1
        # ── 侧边栏展开/折叠宽度动画 ──
        self._sidebar_anim: Optional[QVariantAnimation] = None
        # 动画方向（True=收起），供 valueChanged 里判断跨阈值时机
        self._sidebar_anim_collapsing: bool = False
        self._sidebar_anim_ui_switched: bool = False  # 动画中是否已跨阈值切换 UI
        # ── 工作台显隐宽度动画（复用对象 + 挂起的收尾回调） ──
        self._wb_anim: Optional[QVariantAnimation] = None
        self._wb_anim_finished_cb: Optional[Callable[[], None]] = None

        # ── Resize 动画节流：100ms 无 resize 事件后退出节流模式 ──
        self._resize_blocking: bool = False  # 标记连续缩放，布局仍逐帧跟随
        # 窗口状态切换（最大化/还原/最小化）期的预览抑制开关（见 _begin_window_state_guard）
        self._window_state_preview_guard: bool = False
        self._last_layout_window_state = self.windowState()
        self._last_layout_window_size = self.size()
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(100)
        self._resize_timer.timeout.connect(self._on_resize_finished)
        self._resize_drag_owner = None
        self._resize_waiting_for_drag = False

        # ── splitter 拖拽/动画防抖：松手后 ~120ms 落定折叠态 + 恢复节流 ──
        # 超时回调合并折叠态落定 + _tab_panel.set_resizing(False)。
        self._splitter_idle_timer = QTimer(self)
        self._splitter_idle_timer.setSingleShot(True)
        self._splitter_idle_timer.setInterval(120)
        self._splitter_idle_timer.timeout.connect(self._on_splitter_idle)
        # ── splitter 角点联动 + handle 延迟高亮（VSCode 式）──
        # 实例在 _reapply_splitter_handle_styles 首次调用时创建（全局事件过滤器）
        self._splitter_corners: Optional[SplitterCornerController] = None

        # 只在首次进入团队时创建抽屉。成员状态由信号驱动，无周期轮询。
        self._team_tray = self._active_drawer = None
        self._drawer_controllers = {}

        # ── 侧边栏内 left 卡片区（嵌入 sidebarSplitter）──
        # 卡片打开前的 TabPanel frame 宽（卡片关闭时恢复）与「卡片占位期间」标记
        self._left_card_saved_panel_frame_w: int = 0
        # 卡片打开期拖主把手：起点 tab 宽（保持不动）/ 目标 frame 宽 / 本次拖拽脏标记
        self._left_card_tab_w_keep: int = 0
        self._left_card_frame_target_w: int = 0
        self._left_card_drag_dirty: bool = False
        # 卡片打开前 TabPanel 是否处于折叠态（关闭卡片时按其恢复，避免
        # 「折叠态 → 开插件 → 关插件」意外展开侧边栏）
        self._left_card_prev_collapsed: bool = False
        # 卡片区开合动画：外层 frame 宽与内层 TabPanel 槽宽同步插值（插件面板
        # 侧滑展开/收回）。_left_card_pending_wb_restore 记「关闭后需重开被挤压
        # 折叠的工作台」，等动画收尾再执行（避免两个动画抢同一 splitter）。
        self._left_card_anim: Optional[QVariantAnimation] = None
        self._left_card_anim_frame_from: int = 0
        self._left_card_anim_frame_to: int = 0
        self._left_card_anim_panel_from: int = _COLLAPSED_PANEL_WIDTH
        self._left_card_anim_panel_to: int = _COLLAPSED_PANEL_WIDTH
        self._left_card_pending_wb_restore: bool = False

        self.setWindowTitle("飘狐-DriFox")
        self.setObjectName("tabManagerWindow")
        self.setMinimumSize(600, 450)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        # 无边框窗口：显式 Qt.Window 顶级窗口标志（WS_OVERLAPPEDWINDOW 样式基础）——
        # 若缺省（Qt.Widget → WS_POPUP），系统级 Aero Snap（拖到屏幕边缘填充）与
        # NCHITTEST 边缘 resize 全部失效；随后 updateFrameless() 重新叠加
        # FramelessWindowHint + DWM 阴影/窗口动画
        self.setWindowFlags(Qt.Window)
        self.updateFrameless()

        # perf(startup): UI 构建段子打点（titlebar 段边界）
        startup_probe.mark("p4.titlebar.start")
        from .custom_title_bar import CustomTitleBar

        self.setTitleBar(CustomTitleBar(self, sidebar_pages=True))
        # 顶栏接线：侧栏开关 → 复用 TabPanel 折叠链（sidebarToggled → 宽度动画）
        # perf(startup): 两阶段构造壳期 _tab_panel 未建（complete_construction 前），
        # 侧栏按钮可点，lambda 需容缺失
        self.titleBar.sidebar_toggle_requested.connect(
            lambda: getattr(self, "_tab_panel", None) is not None and self._tab_panel._toggle_sidebar()
        )
        # 顶栏 tab 切换：「聊天」→ 对话视图；full 卡片 tab → 切换显示
        self.titleBar.tab_clicked.connect(self._on_titlebar_tab_clicked)
        # 顶栏 tab × 关闭（仅 full 卡片 tab 有）：真实隐藏卡片并从 open 集合移除
        self.titleBar.tab_close_clicked.connect(self._on_replace_tab_close_clicked)
        self.setWindowIcon(QIcon(":/icons/drifox.ico"))

        # perf(startup): UI 构建段子打点（titlebar 段收口）
        startup_probe.mark("p4.titlebar.end")
        # 确保 Colors 已刷新（主题色初始化）
        Colors.refresh()
        # perf(startup): UI 构建段子打点（Colors.refresh 段收口）
        startup_probe.mark("p4.colors_refresh.end")

        # 替换类型(full 容器)卡片标题栏 tab 状态
        # full 卡片 tab 状态按对话标签页隔离：{window_id: {card_id: title}}
        self._replace_open: "Dict[str, OrderedDict[str, str]]" = {}
        self._replace_active: "Dict[str, Optional[str]]" = {}
        # 工作台会话级上下文（scope=session_id，回退 window_id）：显隐与当前页签
        # 按会话独立（对齐 codefox workPanelContexts）；宽度是窗口布局偏好，全局一份。
        # 单窗口化后唯一对话视图被所有会话共享，记忆挂 window 属性会退化成全局共享。
        self._wb_visible_by_scope: Dict[str, bool] = {}
        self._wb_tab_by_scope: Dict[str, Optional[str]] = {}
        # 当前展开是否由程序自动触发（diff/撤销/网页等）：内容页签全关时自动收起
        self._wb_auto_expanded_by_scope: Dict[str, bool] = {}
        # 左侧边栏折叠意图按会话独立（scope=session_id 回退 window_id）：
        # 无记录继承最近一次人工开关状态；启动首会话从 ui_sidebar_collapsed 恢复
        self._sidebar_collapsed_by_scope: Dict[str, bool] = {}
        # 最近一次用户手动开关/拖拽落定的侧栏终态：新建会话 scope 无记录时
        # 继承它，不因新会话没有记录而被强制展开（挤压/让位等程序折叠不写）
        self._last_manual_sidebar_collapsed: Optional[bool] = None
        self._wb_width_memory: int = 0
        # 侧栏重开时工作台临时让出的宽度（对齐 codefox workPanelYieldedWidth）
        self._wb_yielded_width: Optional[int] = None
        # 侧栏因工作台展开被自动折叠（对齐 codefox autoCollapsedSidebarRef）
        self._sidebar_auto_collapsed_by_workbench: bool = False
        self._replace_timers: Dict[str, "QTimer"] = {}
        self._suppress_replace_close: bool = False
        # 插件注册的常驻标题栏 tab id 集合（插件卸载/刷新时移除用）
        self._plugin_titlebar_tab_ids: set = set()
        # tab_id → 上次挂载的 TitlebarTabInfo 对象：插件热重载后 registry 中是
        # 全新 info 对象，身份不同 → 摘除旧 tab 重建；否则 titleBar 上挂的还是
        # 旧模块的 on_click 闭包，插件代码改动不生效
        self._plugin_titlebar_tab_infos: dict = {}
        # 标题栏高亮重算合并标志（见 _schedule_replace_highlight）
        self._replace_highlight_pending = False
        # 一次只派发一项。插件可能在回调内进入嵌套事件循环。
        self._tab_switch_queue: list[str] = []
        self._tab_switch_timer: Optional[QTimer] = None
        self._tab_switch_dispatching = False

        startup_probe.mark("p4.setup_ui.start")
        self._setup_ui()
        # perf(startup): 两阶段构造阶段一止：重 UI（TabPanel/容器树/_setup_signals/
        # workbench）迁入 complete_construction()，由 main._show_popup 在壳可见后、
        # 首窗构造前同步驱动（singleShot 不可用：同拍内 add_window 需要完整 UI 树）
        startup_probe.mark("p4.shell_setup.end")
        # 第一次显示前再定位，避免先用构造期尺寸排版。

        # ── 应用级服务启动已挪至 main.py（壳显示后、首窗构造前）──
        # [PERF 2026-09-14] PluginHostService.ensure_started()
        # （插件发现 55 个 + tools/agents/hooks 注册，实测 ~1.1s）原先同步卡在
        # __init__ 里挡住壳窗口出现。挪出后本构造只负责 UI；时序约束不变：
        # 首个 ChatWindow 仍必须在 ensure_started 之后构造（由 main.py 保证），
        # 否则首窗 _load_all_ui_plugins 会因 pm 未就绪静默 return 且无人重试。
        _sm_t1 = _sm_time.perf_counter()
        logger.debug(f"[TabManager] __init__ UI 构建段耗时 {(_sm_t1 - _sm_t0) * 1000:.0f}ms")

        # app 级 API 会话处理器：始终路由到当前活跃 tab
        # 修复多 tab 下后建窗口静默覆盖先建窗口的问题（之前由 MainWidget
        # 在 _init_llm_api_service 注册 handler，绑死后建窗口的 widget；现改为
        # 每次调用实时查 _tab_panel.active_index 对应的活跃 ChatWindow）
        # perf(startup): API 会话/全局卡段（冷 import 级联 + 单例注册 +
        # refresh_ui_plugins，实测 ~230-330ms）延迟到事件循环首拍
        # （singleShot(0)），不再阻塞首窗构造。时序安全论证：
        # ① 闭包注册于 __init__，首拍顺序在 _show_popup / _deferred_startup 之后，
        #    执行时 _setup_ui / 单例注册 / 首窗构造均已完成；tm.repaint() 不处理
        #    事件队列（见 main._show_popup 注释），闭包不会在启动中途重入；
        # ② LLMAPIService 启动期不自启（唯一入口=设置卡手动开启 / open_docs），
        #    且 handler 为 None 时路由层 503 降级（api_server.py），
        #    set_session_handler 必然早于任何本地 API 请求到达；
        # ③ refresh_ui_plugins 读 UIPluginRegistry，全量注册在首窗 deferred 队列
        #    （init_ui_plugins_deferred）内，跑在本闭包之后——调用前后注册表
        #    同为空，空转等价；showEvent 与 _update_shared_launcher 均有补刷。
        def _deferred_api_wiring():
            if _sip.isdeleted(self):
                return
            # 异步打开可能跨越多帧。暂存一次回调，避免零延时定时器反复空转。
            if not getattr(self, "_construction_completed", False):
                self._pending_api_wiring = _deferred_api_wiring
                return
            from ..dependencies import session_handler
            from ..dependencies import local_service

            def _active_main_widget():
                w = self.get_current_window()
                if w is not None and not getattr(w, "_is_destroyed", False):
                    return w
                return None

            self._api_session_handler = session_handler.APISessionHandler(_active_main_widget)
            local_service.LLMAPIService.set_session_handler(self._api_session_handler)

            # 全局卡片控制器：系统设置/服务商编辑/Hook/MCP 卡片挂载在 Tab 窗口层
            # （单例在此处初始化，全局容器已随 _setup_ui 创建完毕）
            from .cards.global_card_controller import get_global_card_controller

            get_global_card_controller()

            # 刷新 Tab 面板内嵌的 UI 插件列表
            # （probe 针打在 _probe_dump 之后，不再入表；耗时改走本行日志）
            _t_api = _sm_time.perf_counter()
            startup_probe.mark("p4.refresh_ui_plugins.start")
            self._tab_panel.refresh_ui_plugins()
            startup_probe.mark("p4.refresh_ui_plugins.end")
            logger.debug(
                f"[TabManager] __init__ API 会话/全局卡段耗时（deferred 首拍）"
                f" {(_sm_time.perf_counter() - _t_api) * 1000:.0f}ms"
            )

        QTimer.singleShot(0, _deferred_api_wiring)
        # perf(startup): 两阶段构造：TrayManager/theme/workbench 段已迁入
        # complete_construction()（阶段二，壳可见后同步补建）

        # 初始加载全局背景图（延迟到首帧后，背景为纯装饰，不阻塞出现）
        QTimer.singleShot(0, self._apply_bg_from_theme)

        # 顶栏内置「聊天」常驻 tab（full 卡片 tab 由显隐事件动态增删，
        # 插件常驻 tab 由 _sync_plugin_titlebar_tabs 挂载）
        self.titleBar.add_tab(CHAT_TAB_ID, "编码", fallback_icon="code")
        self._sync_plugin_titlebar_tabs()

    def complete_construction(self) -> None:
        """两阶段构造·阶段二（壳先行，批5 同模式）：补建重 UI + signals + workbench。

        阶段一（__init__）只建基座/标题栏/空骨架，让 tm.show() 尽快可见；
        本方法由 main._show_popup 在壳可见后、首窗构造前显式同步驱动：
        - 不能用 singleShot(0)：同拍内 add_window 消费 UI 树，deferred 会时序倒挂；
        - 幂等：主路径与兜底路径（main_widget 惰性重建）重复调用安全。
        """
        import time as _sm_time  # 原 __init__ 局部 import，随段迁入

        if getattr(self, "_construction_completed", False):
            return
        self._construction_completed = True
        pending = getattr(self, "_pending_api_wiring", None)
        if pending is not None:
            self._pending_api_wiring = None
            QTimer.singleShot(0, pending)
        startup_probe.mark("p5.complete_setup.start")
        self._complete_setup_ui()
        # perf(startup): 阶段二接线段（原 __init__ _setup_signals 调用迁入）
        startup_probe.mark("p5.complete_signals.start")
        self._setup_signals()
        startup_probe.mark("p5.complete_signals.end")
        # 注册到 TrayManager（原 __init__ 段迁入）
        _sm_t2 = _sm_time.perf_counter()
        from ..tray_manager import TrayManager

        TrayManager.get_instance()._tab_manager_window = self
        logger.debug(
            f"[TabManager] complete_construction TrayManager 单例段耗时 {(_sm_time.perf_counter() - _sm_t2) * 1000:.0f}ms"
        )

        # 窗口统一负责侧栏和工作台的外观刷新。
        theme_manager.register_refresh_target(self)

        # ── 右侧工作台面板（**嵌入式**：对话区右侧第三窗格，与左侧 TabPanel 对称）──
        # 放弃悬浮：QWebEngineView 是原生 HWND，悬浮面板必然与之争 z-order
        # （child 盖不住 / WA_NativeWindow 吞主窗口边缘 resize / Tool 窗口跟随延迟）。
        # 嵌入式与对话区并列不重叠，从根上无遮挡，也不需要任何 HWND 技巧。
        self._mount_workbench_frame(create_panel=True)
        self.workbench_panel.close_requested.connect(self._hide_workbench)
        self.workbench_panel.refresh_requested.connect(self.refresh_workbench)
        # 🆕 页签按对话窗口独立记忆：页签变化 → 写入当前活跃窗口；切回窗口时恢复
        self.workbench_panel.current_tab_changed.connect(self._remember_workbench_tab)
        # 自动展开的工作台：内容页签全部关闭 → 自动收起（手动展开停在开始页）
        self.workbench_panel.tabs_exhausted.connect(self._on_workbench_tabs_exhausted)
        self.workbench_panel.user_content_requested.connect(self._on_workbench_user_content_requested)
        # 双击页签 = 切换工作台撑满/退出撑满（不必再点标题栏全屏按钮）
        self.workbench_panel.tab_double_clicked.connect(self.toggle_workbench_fullscreen)
        self._wire_workbench_chat_tab()
        # 页面请求切换工作目录 → 转发给当前活跃窗口（实例缓存/分支标签/团队广播）
        self.workbench_panel.workingDirChanged.connect(self._on_workbench_working_dir_changed)
        self.titleBar.workbench_toggle_requested.connect(self.toggle_workbench)
        self.titleBar.workbench_fullscreen_toggle_requested.connect(self.toggle_workbench_fullscreen)

        # ── 侧边栏 hover 悬浮预览（见 sidebar_hover_preview）──
        # 标题栏 workbench 按钮 hover → 控制器 → 浮层 fade_in/out；
        # 浮层自身不发信号，由 eventFilter 转发 HoverEnter/Leave 给控制器。
        from .sidebar_hover_preview import (
            HoverPreviewOverlay,
            HoverPreviewController,
        )
        from .custom_title_bar import CustomTitleBar

        _tb_h = CustomTitleBar.MAC_HEIGHT if self.titleBar._is_mac else CustomTitleBar.HEIGHT
        # 路线 C（决策 D025）：浮层是 Qt.Tool 顶层 owned 窗口（独立 HWND，按需
        # show/hide），不占主窗口客户区 → 不破坏 frameless 边缘 resize；owned
        # z-order 恒在主窗口之上 → 盖得住 WebEngine。路线 A 的 WA_NativeWindow
        # 常驻子 HWND 已实测证伪（四边 resize 全废），勿回退。
        self._wb_overlay = HoverPreviewOverlay(self, side="right", titlebar_h=_tb_h)
        self._wb_overlay.installEventFilter(self)
        self._wb_preview_ctrl = HoverPreviewController(
            self._wb_overlay,
            can_preview=lambda: not self.is_workbench_visible(),
            on_enter=self._wb_preview_enter,
            on_leave=self._wb_preview_leave,
            # ★ 必须传按钮：_reconcile_hover 靠它判断光标是否仍在按钮上。
            #   缺省 None 时每 80ms 都把真实 hover 判成离开，挂起的展开被取消，
            #   表现为「hover 按钮没有预览」。
            button=self.titleBar._workbench_btn,
        )
        self.titleBar.workbench_hover_changed.connect(self._wb_preview_ctrl.on_button_hover)
        self._wb_collapsed_by_squeeze = False
        # 工作台撑满态（标题栏扩展按钮）：True 时对话区让位、工作台占满右侧
        self._wb_fullscreen = False
        self._wb_width_before_full = 0
        self._tab_switch_seq = 0
        self._wb_in_preview = False
        startup_probe.mark("p5.complete_setup.end")

    def activate_registered_titlebar_tab(self, tab_id: str) -> None:
        """命令和快捷键复用点击的高亮、排队与页面切换，并遵守当前窗口的可用页签。"""
        if tab_id not in self._plugin_titlebar_tab_infos:
            self._sync_plugin_titlebar_tabs()
        if tab_id in self._plugin_titlebar_tab_infos:
            self.titleBar.set_active_tab(tab_id)
            self._on_titlebar_tab_clicked(tab_id)

    def _on_titlebar_tab_clicked(self, tab_id: str):
        """顶栏 tab 点击：「聊天」→ 对话视图；full 卡片 tab → 切换/显示；
        插件常驻 tab 由注册回调展示内容，并同步左侧列表。

        指示器和页面交接并行。插件卡有切换开关语义，连点保持顺序。
        """
        logger.debug(f"[TitleBar] tab clicked: {tab_id}")
        # 普通常驻入口在没有待处理切页时保持即时响应；快速连点按点击顺序派发。
        info = self._plugin_titlebar_tab_infos.get(tab_id)
        if info is not None and not self._tab_switch_queue and not self._tab_switch_dispatching:
            self._dispatch_tab_switch(tab_id)
        else:
            self._enqueue_tab_switch_work(tab_id)
        self._schedule_replace_highlight()

    def _enqueue_tab_switch_work(self, tab_id: str) -> None:
        """退出当前点击栈后按顺序切页，避免插件回调重入。"""
        self._tab_switch_queue.append(tab_id)
        if not self._tab_switch_dispatching:
            self._schedule_tab_switch()

    def _schedule_tab_switch(self) -> None:
        if self._tab_switch_timer is None:
            self._tab_switch_timer = QTimer(self)
            self._tab_switch_timer.setTimerType(Qt.PreciseTimer)
            self._tab_switch_timer.setSingleShot(True)
            self._tab_switch_timer.timeout.connect(self._drain_tab_switch_work)
        if not self._tab_switch_timer.isActive():
            # 指示器和页面共用下一次事件循环，连点时不为每个操作额外排一帧。
            self._tab_switch_timer.start(0)

    def _drain_tab_switch_work(self) -> None:
        if self._tab_switch_queue and not self._tab_switch_dispatching:
            self._dispatch_tab_switch(self._tab_switch_queue.pop(0))

    def _dispatch_tab_switch(self, tab_id: str) -> None:
        self._tab_switch_dispatching = True
        try:
            if tab_id == CHAT_TAB_ID:
                self._show_conversation_view()
            elif info := self._plugin_titlebar_tab_infos.get(tab_id):
                self._activate_plugin_titlebar_tab(info)
            elif tab_id in self.titleBar._tabs:
                self._on_replace_tab_clicked(tab_id)
        finally:
            self._tab_switch_dispatching = False
            if self._tab_switch_queue:
                self._schedule_tab_switch()

    def _activate_plugin_titlebar_tab(self, info) -> None:
        """一次点击内完成右侧页面和配套列表的切换。"""
        from ..ui_plugin_registry import UIPluginRegistry

        if info.on_click is not None:
            UIPluginRegistry.dispatch_titlebar_callback(info)
        elif self._tab_panel.has_titlebar_list(info.tab_id):
            self._show_conversation_view()
        self._sync_titlebar_list(info.tab_id)
        if self._tab_panel.active_titlebar_list_id == info.tab_id:
            self.titleBar.set_active_tab(info.tab_id)

    def _sync_titlebar_list(self, tab_id: str) -> None:
        panel = self._tab_panel
        if panel.active_titlebar_list_id != tab_id and not panel.show_titlebar_list(tab_id):
            panel.show_conversation_list()

    def _apply_win11_dwm_chrome(self):
        """Win11 DWM 窗口外观：圆角 + **不画**边框描边（Win10 及更早静默跳过）

        - ``DWMWA_WINDOW_CORNER_PREFERENCE(33) = DWMCP_ROUND(2)`` → 窗口圆角；
        - ``DWMWA_BORDER_COLOR(34) = DWMWA_COLOR_NONE(0xFFFFFFFE)`` → DWM 跳过
          最外圈那 2px 描边的绘制。

        ★ 为什么必须压掉描边（2026-09-12 像素级实测）：
        本窗口为了边缘 resize / Aero Snap 补回了 ``WS_THICKFRAME``，DWM 因此把
        它当"有框窗口"，会在窗口最外圈画一条 ``DWMWA_VISIBLE_FRAME_BORDER_
        THICKNESS`` 像素宽的描边，且颜色随**激活状态**变化（失焦时变亮）。因此
        把它设为 ``DWMWA_COLOR_NONE``，消除稳定态下这条"会随焦点变色的描边"。
        注意描边**由 DWM 画**，与自建的 ``_native_hit_test`` 热区（纯判定、
        不绘制任何像素）无关。

        ★ 本方法**不能**消除"切窗时闪一下白框"：实测（焦点切换后逐帧抓屏）
        过渡帧仍会在最外圈画出纯白 #FFFFFF（左/上 13px、右/下 1px），下一帧
        即消失 —— 那是一次由系统在激活过渡帧完成的重画，只能在消息层拒掉，
        见 ``TabManagerWindow.nativeEvent`` 对 WM_NCACTIVATE / WM_NCPAINT /
        WM_ERASEBKGND 的拦截。

        ★ 为什么不设成"和背景同色的描边"：``DWMWA_BORDER_COLOR`` 只接受
        COLORREF，无 alpha 通道，画不出半透明描边；而 ``DWMWA_COLOR_NONE`` 是
        **跳过描边绘制**，视觉上等价于把描边彻底去掉，官方说明其可保留圆角，
        且不影响 DWM 投影阴影（实测确认：描边消失、窗口外侧阴影像素不变）。

        幂等、极廉价（两条 DwmSetWindowAttribute）；hwnd 会因 setWindowFlags /
        跨屏 DPI 变化重建，重建后 DWM 属性随之丢失，故挂在
        ``_ensure_native_window_styles`` 里随每次 showEvent 一起重设。
        """
        if not _IS_WINDOWS or _dwmapi is None or QApplication.platformName() != "windows":
            return
        try:
            hwnd = int(self.winId())
            if hwnd == 0:
                return
            pref = _ctypes.c_int(_DWMCP_ROUND)
            _dwmapi.DwmSetWindowAttribute(hwnd, _DWMWA_WINDOW_CORNER_PREFERENCE, _ctypes.byref(pref), 4)
            border = _ctypes.c_uint32(_DWMWA_COLOR_NONE)
            _dwmapi.DwmSetWindowAttribute(hwnd, _DWMWA_BORDER_COLOR, _ctypes.byref(border), 4)
        except Exception:
            pass

    def _on_theme_changed(self):
        """主题切换时刷新配色

        注意：调用方（dispatch_refresh / _execute_batched_theme_refresh）
        已执行 Colors.refresh()，此处不再重复调用。
        """
        from ..utils.theme_refresh import ThemeRefreshCoordinator

        ThemeRefreshCoordinator.timer_start("tab_manager")

        # 重建样式表
        ThemeRefreshCoordinator.timer_start("tm_qss")
        self._apply_theme_stylesheet()
        # 窗口底色层自绘：串恒定短路后靠 update() 换色
        _base_layer = getattr(self, "_window_base_layer", None)
        if _base_layer is not None:
            try:
                _base_layer.refresh_style()
            except RuntimeError:
                self._window_base_layer = None
        ThemeRefreshCoordinator.timer_end("tm_qss")

        # 刷新右侧工作台面板（页签条 / 任务区 / 内置页 / 插件页签 / 卡片 tab
        # 全在 workbench_panel.refresh_style 内逐页分发，独立于本窗口 QSS）
        try:
            ThemeRefreshCoordinator.timer_start("tm_wb")
            panel = getattr(self, "workbench_panel", None)
            if panel is not None:
                panel.refresh_style()
            ThemeRefreshCoordinator.timer_end("tm_wb")
        except Exception:
            logger.exception("[TabManagerWindow] workbench panel theme refresh failed")

        workspace = getattr(self, "_workspace_page_host", None)
        if workspace is not None:
            workspace.refresh_theme()

        if getattr(self, "_wb_in_preview", False):
            self._workbench_frame.update()

        # 刷新自绘顶栏（tab 胶囊/按钮样式随主题；Colors 已由调用方 refresh）
        ThemeRefreshCoordinator.timer_start("tm_titlebar")
        if hasattr(self.titleBar, "refresh_style"):
            self.titleBar.refresh_style()
        ThemeRefreshCoordinator.timer_end("tm_titlebar")
        # 刷新空状态页（字体/颜色随主题或字号刷新）
        ThemeRefreshCoordinator.timer_start("tm_empty")
        if hasattr(self, "_empty_state"):
            self._empty_state.refresh_style()
        ThemeRefreshCoordinator.timer_end("tm_empty")
        # 刷新所有 Tab 项（标题颜色/字体/图标尺寸随主题或字号刷新）
        # refresh_style 内部已执行 repaint，此处不再重复
        try:
            ThemeRefreshCoordinator.timer_start("tm_tabs")
            _tab_panel = getattr(self, "_tab_panel", None)
            if _tab_panel is not None:
                _tab_panel.refresh_style()
                if getattr(self, "_team_tray", None) is not None and not _sip.isdeleted(self._team_tray):
                    self._team_tray.refresh_style()
        except Exception:
            # 不能静默：此前 except pass 吞掉异常 → tm_tabs 计时缺失且侧栏停留旧主题
            logger.exception("[TabManagerWindow] tab panel theme refresh failed")
        finally:
            ThemeRefreshCoordinator.timer_end("tm_tabs")
        # 刷新全局卡片容器背景（主题色/边框随主题切换）
        ThemeRefreshCoordinator.timer_start("tm_containers")
        for _c in (
            getattr(self, "_global_top_container", None),
            getattr(self, "_global_bottom_container", None),
            getattr(self, "_global_left_container", None),
        ):
            if _c is not None:
                try:
                    _c.refresh_style()
                except Exception:
                    pass
        ThemeRefreshCoordinator.timer_end("tm_containers")
        # 刷新全局卡片本体（系统设置/服务商/Hook/MCP 编辑等挂在本窗口层，
        # 不在 main_widget widget 树内，主题/字号刷新链扫不到，需显式触发）
        try:
            from .cards.global_card_controller import get_global_card_controller

            ThemeRefreshCoordinator.timer_start("tm_cards")
            _controller = get_global_card_controller()
            if _controller is not None:
                _controller.refresh_theme_styles()
            ThemeRefreshCoordinator.timer_end("tm_cards")
        except Exception:
            logger.exception("[TabManagerWindow] global cards theme refresh failed")
        # 重画所有 tab 的项目图标：仅在 scale_icon_size 变化时才需重建
        # （纯主题色切换不影响图标，跳过可避免 QPainter 开销）
        from ..utils.design_tokens import scale_icon_size as _scale_size

        current_scale = _scale_size(20)
        if current_scale != self._last_icon_scale:
            self._last_icon_scale = current_scale
            for idx, win in enumerate(self._windows):
                try:
                    project = getattr(win, "_current_project", None) or ""
                    if project:
                        _update_tab_icon(idx, project)
                except Exception:
                    pass

        # 刷新全局背景图
        ThemeRefreshCoordinator.timer_start("tm_bg")
        self._apply_bg_from_theme()
        ThemeRefreshCoordinator.timer_end("tm_bg")

        # [PERF] 此处原有第二次无条件 self.titleBar.refresh_style()：本方法前部
        # 已刷过同一个顶栏，中间几步（tm_tabs/tm_cards/tm_bg）均不涉及顶栏
        # 控件，属纯重复（顶栏内部多次 setStyleSheet，实测几十 ms 级）。
        # 若未来把前部那次调用移走，记得在这里补回。

        ThemeRefreshCoordinator.timer_end("tab_manager")

    # ── 右侧工作台（嵌入式：toggle 显隐 / 数据刷新） ──

    def _splitter_sizes_with_left(self, left_w: int) -> List[int]:
        """按目标左侧宽度生成完整 splitter sizes（含工作台窗格）

        ★ setSizes 传值少于窗格数时，QSplitter 会把缺省窗格压到 0（实测：
        三窗格 [200,300,400] → setSizes([60,840]) → [59,819,0]）。三窗格布局
        下折叠左侧若只传两值，右侧工作台宽度会被清掉/回退到最小宽度。
        常规模式保留工作台宽度；撑满模式下，左栏以外的空间全部给工作台。"""
        try:
            sizes = self._splitter.sizes()
        except Exception:
            sizes = []
        total = sum(sizes) if sizes else self.width()
        if len(sizes) >= 3:
            if self.is_workbench_fullscreen():
                # 隐藏的页不参与 QSplitter 分配，另一页独占剩余空间。
                main = max(0, total - left_w)
                return [left_w, main, main]
            wb = sizes[2]
            lent = getattr(self, "_wb_yielded_width", None)
            if lent is not None and self.is_workbench_visible():
                # 跟着左栏本帧的位置借还宽度，反向点击也沿原路径返回。
                if (
                    self._sidebar_anim is not None
                    and self._sidebar_anim.state() == QVariantAnimation.Running
                    and (self._wb_anim is None or self._wb_anim.state() != QVariantAnimation.Running)
                ):
                    available = total - left_w - _MAIN_PANE_REOPEN_TARGET_WIDTH
                    wb = min(self._workbench_preferred_width(), max(lent, available))
                else:
                    wb = min(wb, lent)
            return [left_w, max(0, total - left_w - wb), wb]
        return [left_w, max(0, total - left_w)]

    def _set_windows_resize_preview_suppressed(self, suppressed: bool) -> None:
        """动画期抑制所有窗口卡片进入 resize 预览模式（WebView 保持可见）

        MainWidget.resizeEvent 默认会 _set_cards_resize_preview_mode(True)
        把 WebView 藏成静态预览——侧栏/工作台动画每帧 resize 对话区，
        若不抑制，动画全程中间区域都是被隐藏的状态。动画结束后解除，
        宽度同步由既有的防抖定时器一次完成。"""
        if not hasattr(self, "_content_area"):
            return
        # 左右侧栏及左卡共用聊天区，最后一个结束的动画才解除抑制。
        if not suppressed and any(
            anim is not None and anim.state() == QVariantAnimation.Running
            for anim in (self._sidebar_anim, self._left_card_anim, self._wb_anim)
        ):
            return
        for i in range(self._content_area.count()):
            w = self._content_area.widget(i)
            if w is not None:
                w._suppress_resize_preview = suppressed

    def _guard_windows_resize_settle(self) -> None:
        """把随后排入事件循环的异步布局重排也挡在 resize 预览之外

        setSizes / show-hide 之后 Qt 会再排一次 LayoutRequest，当拍解除预览抑制
        后这一拍延迟 resize 仍会把正文换成占位框（实测右栏收起后正文像素
        4131→0）。主窗口侧的同名守卫只封预览、不推迟宽度同步：几何静默 100ms
        后由 _sync_all_cards_width 清除并重排。逐窗口调用以覆盖后台页。
        """
        if not hasattr(self, "_content_area"):
            return
        for i in range(self._content_area.count()):
            w = self._content_area.widget(i)
            guard = getattr(w, "_guard_workbench_relayout", None)
            if guard is not None:
                guard()

    def toggle_workbench(self) -> None:
        """点击右侧按钮，在当前会话展开或收起工作台（手动展开，不自动收起）。"""
        self.set_workbench_visible(not self.is_workbench_visible(), persist=True, auto=False)

    def is_workbench_visible(self) -> bool:
        """工作台当前是否可见（动画期间返回目标状态，避免半途状态误判）"""
        if getattr(self, "_wb_visible_target", None) is not None:
            return bool(self._wb_visible_target)
        frame = getattr(self, "_workbench_frame", None)
        return bool(frame is not None and frame.isVisible())

    def is_workbench_previewing(self) -> bool:
        """工作台是否处于 hover 悬浮预览（浮层显示中，未常驻展开）。"""
        return bool(getattr(self, "_wb_in_preview", False))

    def is_workbench_shown(self) -> bool:
        """工作台当前是否正对用户显示：常驻展开或 hover 悬浮预览浮层。

        「确保工作台可见 / 打开页签」类路径以本方法判断是否还需
        ``set_workbench_visible(True)``：预览态下 ``is_workbench_visible()``
        恒为 False（预览不写显隐记忆），再调 True 会把浮层预览顶成常驻展开
        （悬浮预览里点浏览器 / 文件树开新页签时侧栏自动弹出的根因）。
        """
        return self.is_workbench_visible() or self.is_workbench_previewing()

    # ── 工作台撑满（标题栏扩展按钮）──

    def is_workbench_fullscreen(self) -> bool:
        return bool(getattr(self, "_wb_fullscreen", False))

    def _wire_workbench_chat_tab(self, undo=None) -> None:
        panel = self.workbench_panel
        # 存量窗口不会重跑 complete_construction 和 _ensure_view_registered。
        connections = [
            panel._chat_tab.clicked.connect(self._return_to_chat),
            self.windowTitleChanged.connect(self._sync_workbench_chat_tab),
        ]
        view = self.get_current_window()
        if view is not None and hasattr(view, "ai_state_changed"):
            connections.append(view.ai_state_changed.connect(self._sync_workbench_chat_tab))
        if undo is not None:
            for connection in connections:
                undo.callback(self.disconnect, connection)
            self._sync_workbench_chat_tab()

    def _return_to_chat(self) -> None:
        if self.is_workbench_fullscreen() and self.get_current_window() is not None:
            self._show_conversation_view()
            self._set_fullscreen_chat(True)
            editor = getattr(self.get_current_window(), "input_area", None)
            if editor is not None and editor.isVisible():
                editor.setFocus(Qt.OtherFocusReason)

    def _mount_workbench_tab_bar(self, on_chat: bool) -> None:
        self.workbench_panel.mount_tab_bar(self._chat_frame if on_chat else None)
        bar = getattr(self.get_current_window(), "_session_bar", None)
        if hasattr(bar, "set_title_in_tab"):
            bar.set_title_in_tab(on_chat)

    def _set_fullscreen_chat(self, chat: bool) -> None:
        """全屏时只让一个主页面参与布局，保留两个页面的控件树和分栏宽度记忆。"""
        if not self.is_workbench_fullscreen():
            return
        self._set_windows_resize_preview_suppressed(True)
        try:
            incoming, outgoing = self._chat_frame, self._workbench_frame
            if not chat:
                incoming, outgoing = outgoing, incoming
            # QSplitter 仍会为隐藏窗格写入零宽几何。冻结隐藏页的布局，避免
            # 输入框、消息及原生网页在后台按零宽重新排版。
            outgoing.layout().setEnabled(False)
            self._mount_workbench_tab_bar(chat)
            self._set_chat_frame_wb_hidden(chat)
            outgoing.hide()
            incoming.show()
            self._splitter.refresh()
            incoming.layout().setEnabled(True)
            incoming.layout().activate()
            self._refresh_theme_dirty_frames()
            self._sync_window_controls_geometry()
            self._sync_settings_host_geometry()
        finally:
            self._finish_wb_fullscreen_restore()

    def _sync_workbench_chat_tab(self) -> None:
        if not self.is_workbench_fullscreen():
            return
        view = self.get_current_window()
        if view is None:
            self.workbench_panel.set_chat_tab(None)
            return
        # 宿主标题已包含团队共享标题和临时会话前缀，可能早于子视图更新。
        title = self.windowTitle()
        if title == "飘狐-DriFox" and not view.windowTitle():
            title = "新对话"
        state = getattr(view, "_ai_state", "idle")
        # 切回正在后台运行的会话时，视图可能尚未收到新的流式事件。
        strip = getattr(self, "_activity_strip", None)
        if strip is not None:
            activity = strip.state_for(self._current_view_session_id())
            if activity == "waiting_answer":
                state = "question"
            elif activity == "error":
                state = "error"
            elif activity == "running" and state == "idle":
                state = "streaming"
        self.workbench_panel.set_chat_tab(title, state)

    def toggle_workbench_fullscreen(self) -> None:
        """扩展按钮：工作台撑满对话区 ↔ 退出撑满（左栏宽度不动）"""
        if not self.is_workbench_visible():
            # 未展开时点扩展：先展开再直接撑满，不跑宽度动画（手动展开）
            self.set_workbench_visible(True, animate=False, auto=False)
            self.set_workbench_fullscreen(True)
            return
        self.set_workbench_fullscreen(not self.is_workbench_fullscreen())

    def set_workbench_fullscreen(self, full: bool) -> None:
        """全屏只显示一个窗格，退出时按进入前的宽度恢复并排布局。"""
        frame = getattr(self, "_workbench_frame", None)
        panel = getattr(self, "workbench_panel", None)
        if frame is None or panel is None or bool(full) == self.is_workbench_fullscreen():
            return
        from .workbench_panel import PANEL_WIDTH_MIN

        if not full:
            self._reset_workbench_fullscreen()
            return
        if not self.is_workbench_visible():
            self.set_workbench_visible(True, animate=False)
        # 进入全屏时若展开动画尚未结束，记住终点，避免退出时恢复到半截。
        animating = self._wb_anim is not None and self._wb_anim.state() == QVariantAnimation.Running
        self._stop_wb_anim()
        panel.setUpdatesEnabled(True)
        frame.setMinimumWidth(PANEL_WIDTH_MIN + 14)
        panel.setMinimumWidth(PANEL_WIDTH_MIN)
        self._wb_width_before_full = self._workbench_target_width() if animating else frame.width()
        self._wb_fullscreen = True
        self.titleBar.set_workbench_fullscreen(True)
        self._sync_workbench_chat_tab()
        self._enter_fullscreen_layout(False)

    def _enter_fullscreen_layout(self, chat: bool) -> None:
        self._workbench_frame.setMaximumWidth(_WB_FULL_MAX_WIDTH)
        self.workbench_panel.setMaximumWidth(_WB_FULL_MAX_WIDTH)
        self._splitter.setStretchFactor(2, 1)
        # 对话隐藏时，Qt 把第三窗格前的把手留给左栏。
        self._splitter_right_handle.setToolTip(self._splitter_left_handle.toolTip())
        self._set_fullscreen_chat(chat)

    def _finish_wb_fullscreen_restore(self) -> None:
        """切换全屏页面或恢复分栏后，防止异步布局把正文切成预览占位。"""
        cur = self.get_current_window()
        if cur is not None and hasattr(cur, "_guard_workbench_relayout"):
            cur._guard_workbench_relayout()
        self._set_windows_resize_preview_suppressed(False)
        if cur is not None and hasattr(cur, "_set_cards_resize_preview_mode"):
            cur._set_cards_resize_preview_mode(False)

    def _restore_splitter_after_fullscreen(self, left: int) -> None:
        """用重新出现的分隔条扣除后的可用宽度，恢复退出前的左栏和进入前的工作台。"""
        available = sum(self._splitter.sizes()) - left
        if available <= 0:
            return
        target = self._wb_width_before_full or self._workbench_target_width()
        if available > _MIN_CHAT_WIDTH:
            target = min(target, available - _MIN_CHAT_WIDTH)
        wb = min(target, available, self._workbench_frame.maximumWidth())
        self._set_animated_splitter_sizes([left, available - wb, wb])
        self._sync_settings_host_geometry()

    def _reset_workbench_fullscreen(self) -> None:
        if not self.is_workbench_fullscreen():
            return
        from .workbench_panel import PANEL_WIDTH_MAX

        self._set_windows_resize_preview_suppressed(True)
        try:
            left = self._splitter.sizes()[0]
            self._wb_fullscreen = False
            self.titleBar.set_workbench_fullscreen(False)
            panel = self.workbench_panel
            self._mount_workbench_tab_bar(False)
            panel.set_chat_tab(None)
            self._splitter_right_handle.setToolTip("拖动调整宽度，双击收起工作台")
            self._splitter.setStretchFactor(2, 0)
            self._workbench_frame.setMaximumWidth(PANEL_WIDTH_MAX + 14)
            panel.setMaximumWidth(PANEL_WIDTH_MAX)
            visible = self.is_workbench_visible()
            self._set_chat_frame_wb_hidden(not visible)
            self._sync_chat_top_margin()
            self._workbench_frame.setVisible(visible)
            self._chat_frame.show()
            self._splitter.refresh()
            if visible:
                self._restore_splitter_after_fullscreen(left)
            for frame in (self._chat_frame, self._workbench_frame):
                frame.layout().setEnabled(True)
                if frame.isVisible():
                    frame.layout().activate()
            self._refresh_theme_dirty_frames()
            self._sync_window_controls_geometry()
        finally:
            self._finish_wb_fullscreen_restore()

    # ── 工作台显隐动画 ──

    def _set_animated_splitter_sizes(self, sizes: List[int]) -> None:
        self._splitter.setSizes(sizes)
        if _IS_MAC:
            self._sync_window_controls_geometry()

    def _apply_wb_width(self, w: float) -> None:
        """只更新右侧宽度。左右同时开合时保留左侧已落位的整数像素。"""
        frame = getattr(self, "_workbench_frame", None)
        if frame is None:
            return
        try:
            sizes = self._splitter.sizes()
            if len(sizes) < 3:
                return
            total, left = sum(sizes), sizes[0]
            wb = max(0, min(int(round(w)), frame.maximumWidth()))
            if self._wb_yielded_width is not None:
                wb = min(wb, self._wb_yielded_width)
            chat = max(0, total - left - wb)
            self._set_animated_splitter_sizes([left, chat, wb])
            if self._wb_anim is not None and self._wb_anim.state() == QVariantAnimation.Running:
                self._sync_settings_host_geometry()
        except Exception:
            pass

    def _workbench_preferred_width(self) -> int:
        from .workbench_panel import PANEL_WIDTH_DEFAULT

        width = int(getattr(self, "_wb_width_memory", 0) or 0)
        return width if width > 0 else PANEL_WIDTH_DEFAULT + 14

    def _sidebar_layout_width(self, current: int) -> int:
        """右栏开合按左栏目标宽度判断空间，避免采到动画中间帧。"""
        if self._sidebar_anim is not None and self._sidebar_anim.state() == QVariantAnimation.Running:
            return self._sidebar_anim_target_width
        return current

    def _workbench_target_width(self) -> int:
        """窄窗口临时压缩工作台，同时保留会话记住的拖拽宽度。"""
        from .workbench_panel import PANEL_WIDTH_MIN

        target = min(self._workbench_preferred_width(), self._workbench_frame.maximumWidth())
        sizes = self._splitter.sizes()
        if self.isVisible() and sizes and sum(sizes) > 0:
            target = min(target, sum(sizes) - self._sidebar_layout_width(sizes[0]) - _MIN_CHAT_WIDTH)
        return max(PANEL_WIDTH_MIN + 14, target)

    def _set_wb_width_now(self, w: int) -> None:
        """无动画直接落位工作台窗格宽度（per-tab 显隐瞬切路径专用）

        一次性 setSizes，无逐帧量化问题，直接读当前 sizes 即可。"""
        frame = getattr(self, "_workbench_frame", None)
        if frame is None:
            return
        try:
            sizes = self._splitter.sizes()
            if len(sizes) < 3 or sizes[2] == w:
                self._sync_settings_host_geometry()
                return
            wb = max(0, min(int(w), frame.maximumWidth()))
            total = sum(sizes)
            self._splitter.setSizes([sizes[0], max(0, total - sizes[0] - wb), wb])
            logger.debug(f"[TSW] wb瞬切 wb={wb} left={sizes[0]}->{self._splitter.sizes()[0]}")
            self._sync_settings_host_geometry()
        except Exception:
            pass

    def _start_wb_anim(self, start_w: int, end_w: int, on_finished=None) -> None:
        """启动工作台宽度动画（200ms OutCubic）；复用动画对象，stop 后重设起止值

        对齐侧栏 #31：动画期间不再冻结 _content_area 重绘（中间区域原样实时
        显示），改为抑制卡片 resize 预览模式，由 _on_wb_anim_finished 统一恢复。

        ★ 动画期间必须同时放开 panel 自身的最小宽度：frame.setMinimumWidth(0)
        管不住 minimumSizeHint——panel 的 setMinimumWidth(PANEL_WIDTH_MIN) 会把
        frame 实际下限顶在 334px，导致展开/收起动画前段被硬性钳住不动、尾段猛跳
        （用户感知的"动画卡顿"主因）。
        ★ 只放开 panel 显式最小宽还不够：面板内部内容（页签条 / 正文页 / 任务区）
        经由 minimumSizeHint 继续把窗格顶在 ~230px —— 收起动画后半程（实测
        160ms 中的 ~96ms）宽度卡在 230px 完全静止，最后一帧才 hide() 瞬间消失
        （"中途卡顿一会然后才收起"的真正根因）。故动画期间一并覆写
        frame.minimumSizeHint（见 _WorkbenchFrame）。"""
        self._set_windows_resize_preview_suppressed(True)
        panel = getattr(self, "workbench_panel", None)
        if panel is not None:
            panel.setMinimumWidth(0)
        frame = getattr(self, "_workbench_frame", None)
        anim = self._wb_anim
        if anim is None:
            anim = QVariantAnimation(self)
            anim.valueChanged.connect(self._apply_wb_width)
            anim.finished.connect(self._on_wb_anim_finished)
            self._wb_anim = anim
        # 中途反向重启时旧收尾回调直接丢弃，只执行最新一次的回调
        self._wb_anim_finished_cb = on_finished
        anim.stop()
        # ★ 系统「减少动态效果」：跳过插值直接落位，并走**同一条收尾路径**
        # （预览抑制、panel 最小宽度、frame 最小尺寸提示都靠它恢复），
        # 否则这几项开关会永久停在「动画中」状态。
        if not Animations.motion_enabled() or abs(end_w - start_w) < 1:
            self._apply_wb_width(float(end_w))
            self._on_wb_anim_finished()
            return
        # ★ 最小尺寸提示归零必须在 anim.stop() 之后：stop 不发射 finished，
        # 旧回调被丢弃，此处统一保证新动画从"无下限"状态起跑。
        if frame is not None:
            frame.set_min_hint_disabled(True)
        # ★ 曲线/时长按方向分离：Duration/曲线走全局 token —— 进入
        # ENTER_MS + EASE_ENTER（快速露出内容）；离场 EXIT_MS + EASE_EXIT。
        # 离场不能用 OutCubic：其尾段拖尾（后 12.5% 宽度要磨掉一半时间）
        # 观感为“收到一半顿一下才收完”（用户实测反馈）。
        collapsing = end_w < start_w
        # 整段配置都要屏蔽：换时长或缓动也会按上一拍的时间同步发出错误宽度。
        with QSignalBlocker(anim):
            anim.setDuration(Animations.EXIT_MS if collapsing else Animations.ENTER_MS)
            anim.setEasingCurve(QEasingCurve(Animations.EASE_EXIT if collapsing else Animations.EASE_ENTER))
            anim.setStartValue(float(start_w))
            anim.setEndValue(float(end_w))
            anim.setCurrentTime(0)
        self._apply_wb_width(float(start_w))
        anim.start()
        self._sync_settings_host_geometry()

    def _prepare_workbench_drag(self, splitter: QSplitter) -> None:
        """在把手和交点记录基准尺寸前，结束与拖动竞争的工作台展开动画。"""
        anim = self._wb_anim
        if anim is None or anim.state() != QVariantAnimation.Running:
            return
        if splitter is self._chat_vsplitter:
            # 只调高度，宽度按原有目标落定，避免一轮拖动里触发多次同高重排。
            anim.setCurrentTime(anim.duration())
        elif splitter is self._splitter and self.is_workbench_visible():
            # 横向接管时保留鼠标所在的当前宽度。stop 不发 finished，
            # 要主动解除内容冻结、恢复最小尺寸并消费本轮收尾回调。
            anim.stop()
            self._on_wb_anim_finished()

    def _on_wb_anim_finished(self) -> None:
        """动画结束：执行收尾回调 + 恢复卡片 resize 预览能力

        若本回调又同步启动了新动画（反向重启），则跳过恢复（预览抑制与
        panel 最小宽度、frame 最小尺寸提示都交由其 finished 恢复），
        避免动画中途解除。"""
        cb = getattr(self, "_wb_anim_finished_cb", None)
        self._wb_anim_finished_cb = None
        if cb is not None:
            cb()
        if self._wb_anim is not None and self._wb_anim.state() == QVariantAnimation.Running:
            return
        # 收尾回调已把 frame/panel 的显式最小宽恢复（PANEL_WIDTH_MIN + 14），
        # 此处解除 minimumSizeHint 覆写，拖拽下限回到内容最小宽。
        frame = getattr(self, "_workbench_frame", None)
        if frame is not None:
            frame.set_min_hint_disabled(False)
        cur = self.get_current_window()
        if cur is not None and hasattr(cur, "_guard_workbench_relayout"):
            cur._guard_workbench_relayout()
        self._set_windows_resize_preview_suppressed(False)
        # [T30] 动画结束可见性恢复点：补刷隐藏期置脏的顶层容器
        self._refresh_theme_dirty_frames()
        # 动画落定后按 frame 实际占位对齐整窗设置宿主（收起动画在此已 hide frame）
        self._sync_settings_host_geometry()

    # ── 右侧工作台 hover 悬浮预览：进入/退出回调 ──

    def _bind_workbench_splitter_handle(self) -> None:
        # 工作台预览会把 frame 移出 splitter；回挂时 Qt 创建新 handle，
        # 构造阶段装在旧 handle 上的拖动保护不会跟着 frame 一起回来。
        idx = self._splitter.indexOf(self._workbench_frame)
        self._splitter_right_handle = self._splitter.handle(idx)
        self._splitter_right_handle.setToolTip("拖动调整宽度，双击收起工作台")
        self._splitter_right_handle.installEventFilter(self)
        # 回挂会替换 handle，重新套用中心分隔线与 splitterHot hover 样式。
        # 构造期尚未创建样式控制器时由 _apply_theme_stylesheet 统一补刷。
        if getattr(self, "_splitter_corners", None) is not None:
            self._reapply_splitter_handle_styles()

    def _wb_preview_enter(self) -> None:
        """控制器 on_enter：把工作台 frame 摘到浮层做纯几何滑入。

        ★ 全程不调 set_workbench_visible：预览是浮层盖在**已稳定**的对话区上，
        frame 关闭态在 splitter 里本就 0 宽、摘出后 chatFrame 仍占满不 resize，
        也就不切 chatFrame margin、不写会话宽度记忆 → 消除消息卡闪 + 宽度重置。
        """
        frame = self._workbench_frame
        self._wb_in_preview = True
        self.titleBar.set_workbench_preview_hint(True)
        self._wb_visible_target = False  # 预览不改变常驻状态
        target = min(self._workbench_preferred_width(), self.width() - self._wb_overlay.EDGE_INSET)
        frame.set_preview_style(True)
        # 预览只移动裁剪边界，内部页面从首帧就按最终尺寸绘制。
        self._wb_overlay.set_content(frame, target_width=target)
        panel = self.workbench_panel
        panel.set_panel_visible(True)
        # 当前页仍在时直接揭示，停留到展开完成才让插件取数。离开会撤销该回调。
        # 切过会话或清单有变化时先定位，避免预览短暂露出其他页。
        saved = self._wb_tab_for_scope(self._wb_scope_key())
        reuse = saved is not None and saved == panel.current_tab_id()
        self._wb_overlay.slide_in(target, on_done=self.refresh_workbench if reuse else None)
        self._refresh_theme_dirty_frames()
        if not reuse:
            self.refresh_workbench()

    def _wb_preview_leave(self) -> None:
        """控制器 on_leave：浮层滑出后把 frame 以 0 宽 hide 回挂 splitter 第三窗格。

        非点击路径不复用 set_workbench_visible(False)——那会切 chatFrame margin（消息闪）。回挂后 frame
        保持隐藏 0 宽，chatFrame 宽度自始至终不变。仅点击转常驻才走嵌入展开动画。
        """
        if self._wb_in_preview:
            self._wb_in_preview = False
            self.titleBar.set_workbench_preview_hint(False)
            self._wb_overlay.slide_out(on_done=self._dock_workbench_preview)

    def _dock_workbench_preview(self) -> None:
        """收回浮层，并在切会话或显式开关前同步交还共享面板。"""
        frame = self._workbench_frame
        if frame.parentWidget() is not self._wb_overlay:
            return
        self._wb_overlay.clear_content()
        self.workbench_panel.set_panel_visible(False)
        self.workbench_panel.setUpdatesEnabled(True)
        frame.hide()
        self._wb_overlay.hide()
        frame.setParent(self._splitter)
        self._splitter.insertWidget(2, frame)
        self._bind_workbench_splitter_handle()
        frame.set_preview_style(False)
        self._wb_visible_target = False
        self._refresh_theme_dirty_frames()

    def _dismiss_workbench_preview(self) -> None:
        self._wb_preview_ctrl.reset()
        if self._wb_in_preview:
            self.titleBar.set_workbench_preview_hint(False)
        self._wb_in_preview = False
        self._dock_workbench_preview()

    def _stop_wb_anim(self) -> None:
        anim = getattr(self, "_wb_anim", None)
        if anim is not None:
            anim.stop()  # stop 不发射 finished；动画对象保留供复用，
            # 挂起的收尾回调由下一次 _start_wb_anim 覆盖或 _on_wb_anim_finished 丢弃
        # stop 不触发 finished → 最小尺寸提示覆写必须在此兜底恢复，
        # 否则用户可把手柄拖到 0（拖拽下限被永久摘除）。
        frame = getattr(self, "_workbench_frame", None)
        if frame is not None:
            frame.set_min_hint_disabled(False)

    def _set_chat_frame_wb_hidden(self, hidden: bool) -> None:
        """工作台隐藏后给对话区右侧补 4px 窗口边距（否则圆角矩形贴死窗口边）

        显示时 chatFrame 右侧靠 splitter handle 与 workbenchFrame 隔开（margin 右 0）;
        隐藏后没有 handle 兑底，需切到 margin 右 4px。用 QSS 属性选择器切换。
        """
        cf = getattr(self, "_chat_frame", None)
        if cf is None or cf.property("wbHidden") == hidden:
            return
        cf.setProperty("wbHidden", hidden)
        chat_radius = cf._panel_radius
        cf.set_corner_radii((0, chat_radius if hidden else 0, chat_radius if hidden else 0, 0))
        cf.set_border_sides((True, hidden, True, False))
        self._sync_window_controls_geometry()
        # 只给右上窗口按钮下方的窗格留空，悬停预览沿用自己的定位。
        self._sync_chat_top_margin()
        # 左右/底部保留 NORMAL_INSET：不透明页（浏览器等）直角铺满会盖住外框
        # 圆角与描边，这里若归零，前面 _wb_frame_layout 设的间隙会被抹掉。
        # 顶部不留整行空白：工作台 tab 栏与右上窗口按钮同在第一行，
        # 右侧避让按钮组由 _sync_workbench_tab_inset 负责。
        inset = _WorkbenchFrame.NORMAL_INSET
        self._workbench_frame.layout().setContentsMargins(inset, 0, inset, inset)
        st = cf.style()
        st.unpolish(cf)
        st.polish(cf)

    def _wb_scope_key(self) -> str:
        """工作台记忆作用域键：当前绑定会话 id，无会话回退窗口 id。"""
        try:
            return str(self._current_scope_key() or "")
        except Exception:
            return ""

    def _wb_visible_for_scope(self, scope: str) -> bool:
        """某会话的工作台展开记忆；无记录按空上下文处理 = 收起（对齐 codefox）。

        启动后首个会话的初始值由 ``_bind_session`` 从持久化偏好写入；
        之后新会话/从未打开过的会话默认收起，不继承其他会话状态。
        """
        return self._wb_visible_by_scope.setdefault(scope, False) if scope else False

    def _sidebar_collapsed_for_scope(self, scope: str) -> bool:
        """左侧边栏折叠意图按会话记忆；无记录继承最近一次人工开关状态。

        启动首会话的持久化偏好由 _bind_session 写入；之后新建会话没有自己的
        记录时沿用用户最后一次手动开关/拖拽落定的终态（缺省回退持久化偏好，
        默认展开），不再硬编码展开。
        """
        if not scope:
            return False
        if scope not in self._sidebar_collapsed_by_scope:
            collapsed = self._last_manual_sidebar_collapsed
            if collapsed is None:
                collapsed = bool(base_settings().ui_sidebar_collapsed.value)
                if (state := getattr(self, "_desktop_state", None)) is not None:
                    collapsed = state.sidebar_collapsed(collapsed)
            self._sidebar_collapsed_by_scope[scope] = bool(collapsed)
        return self._sidebar_collapsed_by_scope[scope]

    def _remember_sidebar_collapsed(self, collapsed: bool) -> None:
        """记录当前会话的用户侧栏折叠意图（挤压自动折叠/程序让位不写）。"""
        self._last_manual_sidebar_collapsed = bool(collapsed)
        scope = self._wb_scope_key()
        if scope:
            self._sidebar_collapsed_by_scope[scope] = bool(collapsed)
            if self._desktop_state is not None:
                self._desktop_state.schedule()

    def _wb_tab_for_scope(self, scope: str) -> Optional[str]:
        mem = getattr(self, "_wb_tab_by_scope", None) or {}
        saved = mem.get(scope)
        if isinstance(saved, int):
            panel = getattr(self, "workbench_panel", None)
            saved = panel._tab_id_at(saved) if panel is not None else None
        return saved

    def set_workbench_visible(
        self, visible: bool, animate: bool = True, persist: bool = False, auto: bool = True
    ) -> None:
        """记录当前会话的选择；persist=True 同时更新启动恢复偏好。

        auto=True（默认）表示程序展开（diff/撤销/网页/文件预览/命令/卡片等）：
        内容关闭后自动收起；只有用户手动点右侧工作台按钮/扩展按钮才传
        auto=False，关闭所有页签后停在开始页。
        """
        if getattr(self, "workbench_panel", None) is None:
            return
        if persist and (self._desktop_state is None or self._desktop_state.enabled):
            base_settings().ui_workbench_visible.value = visible
        scope = self._wb_scope_key()
        if scope:
            self._wb_visible_by_scope[scope] = visible
            if self._desktop_state is not None:
                self._desktop_state.schedule()
            if visible:
                self._wb_auto_expanded_by_scope[scope] = bool(auto)
            else:
                self._wb_auto_expanded_by_scope.pop(scope, None)
        cur = self.get_current_window()
        if cur is not None:
            cur._workbench_visible_memory = visible
        self._wb_collapsed_by_squeeze = False
        self._trace_mac_titlebar_state(f"workbench.set_visible.before:{visible}")
        self._apply_workbench_visible(visible, animate)
        self._trace_mac_titlebar_state(f"workbench.set_visible.after:{visible}")

    def _workbench_width_for_sidebar_reopen(self, total: int, sidebar_w: int) -> Optional[int]:
        """侧栏重开时工作台让出的临时宽度（对齐 codefox workPanelWidthForSidebarReopen）

        侧栏重开优先让工作台借宽，保持主区当前宽度；若会跌破主区硬下限，
        主区退到重开目标宽（_MAIN_PANE_REOPEN_TARGET_WIDTH），工作台让宽到
        剩余空间。不需要借宽时返回 None。
        """
        if not self.is_workbench_visible():
            return None
        from .workbench_panel import PANEL_WIDTH_MIN

        preferred = self._workbench_preferred_width()
        remaining = max(0, int(total) - int(sidebar_w))
        preserved_main = remaining - preferred
        target_main = preserved_main if preserved_main >= _MIN_CHAT_WIDTH else _MAIN_PANE_REOPEN_TARGET_WIDTH
        lent = max(PANEL_WIDTH_MIN + 14, min(preferred, remaining - target_main))
        return lent if lent < preferred else None

    def _maybe_auto_collapse_sidebar_for_workbench(self) -> None:
        """工作台展开时主区会低于最小宽 → 先自动折侧栏（对齐 codefox，面板优先）。"""
        panel = getattr(self, "_tab_panel", None)
        if panel is None or panel._collapsed:
            return
        if getattr(panel, "_left_card_present", False) or self._left_card_area_active():
            return
        try:
            sizes = self._splitter.sizes()
        except Exception:
            return
        if len(sizes) < 3 or not sum(sizes):
            return
        total = sum(sizes)
        left = self._sidebar_layout_width(sizes[0])
        preferred = self._workbench_preferred_width()
        if total - left - preferred >= _MIN_CHAT_WIDTH:
            return
        self._sidebar_auto_collapsed_by_workbench = True
        panel._collapsed = True
        panel._collapsed_by_squeeze = False
        panel.sync_collapsed_ui()
        self._on_sidebar_toggled(True, animate=False, auto=True)

    def _restore_sidebar_auto_collapsed_by_workbench(self) -> None:
        """工作台关闭：恢复因工作台展开被自动折叠的侧栏（对齐 codefox）。"""
        if not getattr(self, "_sidebar_auto_collapsed_by_workbench", False):
            return
        self._sidebar_auto_collapsed_by_workbench = False
        panel = getattr(self, "_tab_panel", None)
        if panel is None or not panel._collapsed:
            return
        if getattr(panel, "_left_card_present", False):
            # 右侧让位给新打开的左卡时，立即展开会被解释为点击侧栏按钮并关闭左卡。
            # 仍由左卡占用这段宽度，等它关闭再恢复侧栏。
            self._left_card_prev_collapsed = False
            return
        # 先同步目标形态，再改宽度，避免 resizeEvent 把恢复当成新的手动展开。
        panel.set_collapsed(False)
        self._on_sidebar_toggled(False, animate=False, auto=True)

    def _apply_workbench_visible(self, visible: bool, animate: bool, *, preserve_sidebar: bool = False) -> None:
        """将显隐状态应用到共享窗格，布局调整仅调用此方法。"""
        self._dismiss_workbench_preview()
        frame = self._workbench_frame
        panel = self.workbench_panel
        cur = self.get_current_window()
        animating = self._wb_anim is not None and self._wb_anim.state() == QVariantAnimation.Running
        self.titleBar.set_workbench_expanded(visible)
        same_target = visible == self.is_workbench_visible()
        self._wb_visible_target = visible
        if same_target and (animate or not animating):
            # 状态一致时仍要确保 panel 同步（panel 曾被显式 hide，
            # frame.show() 不会连带显示它）
            panel.set_panel_visible(visible)
            return
        from .workbench_panel import PANEL_WIDTH_MIN

        if animate and cur is not None and hasattr(cur, "_guard_workbench_relayout"):
            cur._guard_workbench_relayout()
        self._stop_wb_anim()
        if animating and not animate:
            self._set_windows_resize_preview_suppressed(False)
        try:
            sizes = self._splitter.sizes()
            start_w = sizes[2] if len(sizes) >= 3 else 0
        except Exception:
            sizes = []
            start_w = 0
        if visible:
            # 展开流程会重新分配宽度：旧撑满态先复位，避免按钮与几何不一致
            self._reset_workbench_fullscreen()
            # 显式打开仍优先工作台。空间恢复时已确认最小宽度能放下，
            # 只按剩余空间展开，不因记忆宽度更大而再次折叠刚恢复的左栏。
            if not preserve_sidebar:
                self._maybe_auto_collapse_sidebar_for_workbench()
            try:
                _sizes_after = self._splitter.sizes()
                start_w = _sizes_after[2] if len(_sizes_after) >= 3 else 0
            except Exception:
                pass
            frame.show()
            # ★ 必须显式 show panel：panel 构造后调过 hide()，
            #   Qt 中被显式 hide 的子 widget 不会因 parent.show() 自动恢复。
            panel.set_panel_visible(True)
            # [T30] 瞬切打开（animate=False：启动恢复 / 切窗 per-tab 恢复）不跑
            # 动画 → 没有动画结束补刷点，frame 若在隐藏期被主题刷新置脏，会带
            # 空 styleSheet 显示 → 无背景/边框/圆角。此处立即补刷；未置脏时
            # 本调用为 no-op，动画路径动画结束后另有一次（同串短路，零开销）。
            self._refresh_theme_dirty_frames()
            # ★ 不调 restore_last_tab：hide 期间 stack 当前页本就保持，
            #   重新 show 天然恢复用户上次选择的页签；首次默认第一个页签由
            #   面板 __init__ 保证。若在此恢复上次关闭时页签，会覆盖
            #   「隐藏状态下定向打开」刚设置的页签（如插件卡片 tab）。
            self._set_chat_frame_wb_hidden(False)
            # 动画期间放开最小宽度约束，QSplitter 才允许窗格拉到中间值
            frame.setMinimumWidth(0)
            target_w = self._workbench_target_width()
            if animate:
                # ★ 动画期冻结工作台内容渲染：新暴露区域显示背景色（空面板展开），
                # 内部页（历史列表/树等大量子控件）不再逐帧重绘重排 —— 开关卡顿主因。
                # 完全展开后再恢复渲染并填充数据（用户认可的“先不渲染后显示”）。
                panel.setUpdatesEnabled(False)

                def _wb_expand_finished() -> None:
                    panel.setUpdatesEnabled(True)
                    frame.setMinimumWidth(PANEL_WIDTH_MIN + 14)
                    panel.setMinimumWidth(PANEL_WIDTH_MIN)
                    # 数据填充推迟一帧：refresh_workbench（页签 reconcile + 树/列表刷新）
                    # 同步跑在动画收尾帧内会让结尾肉眼可见地顿一下，先让末帧绘制完成
                    QTimer.singleShot(0, self.refresh_workbench)

                self._start_wb_anim(
                    start_w,
                    target_w,
                    # 数据填充（refresh_workbench 含页签 reconcile + 树/列表刷新）
                    # 延后到动画结束，避免与首帧布局争抢主线程
                    on_finished=_wb_expand_finished,
                )
            else:
                # 瞬切（per-tab 显隐恢复）：直接落位，不动画不延帧。
                # ★ 若此前动画被 stop 打断（finished 未跑），冻结标志残留，
                # 必须在此恢复，否则面板内容永不重绘（空白面板）
                panel.setUpdatesEnabled(True)
                frame.setMinimumWidth(PANEL_WIDTH_MIN + 14)
                panel.setMinimumWidth(PANEL_WIDTH_MIN)
                self._set_wb_width_now(target_w)
                self.refresh_workbench()
        else:
            self._wb_yielded_width = None
            # 收起即退出撑满态：下次展开回到常规宽度，不残留放开的宽度上限。
            # 撑满态直接瞬切：宽度上限刚收回 820，动画首帧会把大宽度钳到上限
            # 再收，观感是「先跳一下再收」。
            if self.is_workbench_fullscreen():
                self._reset_workbench_fullscreen()
                animate = False
            frame.setMinimumWidth(0)
            if animate:
                # ★ 收起同样冻结内容渲染：面板显示最后一帧静态内容被逐渐裁剪，
                # 内部页不再逐帧重绘（与展开期冻结同源同收益）
                panel.setUpdatesEnabled(False)
                self._start_wb_anim(
                    start_w,
                    0,
                    # ★ 收尾顺序：先隐藏面板再恢复渲染标志——
                    # setUpdatesEnabled(True) 会调度一次全量重绘，若在面板仍可见时
                    # 恢复，收完瞬间会重绘一次大内容（感知为收尾顿一下）
                    on_finished=lambda: (
                        panel.set_panel_visible(False),
                        frame.hide(),
                        frame.setMinimumWidth(PANEL_WIDTH_MIN + 14),
                        panel.setMinimumWidth(PANEL_WIDTH_MIN),
                        self._set_chat_frame_wb_hidden(True),
                        panel.setUpdatesEnabled(True),
                        self._restore_sidebar_auto_collapsed_by_workbench(),
                    ),
                )
            else:
                # 瞬切收起：对齐动画收尾动作，一次性完成（含恢复冻结标志）
                panel.setUpdatesEnabled(True)
                panel.set_panel_visible(False)
                frame.hide()
                frame.setMinimumWidth(PANEL_WIDTH_MIN + 14)
                panel.setMinimumWidth(PANEL_WIDTH_MIN)
                self._set_chat_frame_wb_hidden(True)
                self._restore_sidebar_auto_collapsed_by_workbench()
                self._sync_settings_host_geometry()

    def _hide_workbench(self) -> None:
        """工作台关闭按钮：直接隐藏（实例保留，再次开启零重建）"""
        self.set_workbench_visible(False, persist=True)

    def _on_workbench_tabs_exhausted(self) -> None:
        """自动展开的工作台在内容页签全部关闭后自动收起；手动展开停在开始页。"""
        self.collapse_workbench_if_auto()

    def collapse_workbench_if_auto(self) -> bool:
        """自动展开的工作台：内容关闭后收起（手动展开不动）。返回是否收起。

        供内容页签全关（tabs_exhausted）与插件页内内容关闭（如文件树预览返回）
        调用；手动点右侧工作台按钮/扩展按钮展开的不受影响。
        """
        scope = self._wb_scope_key()
        if not self._wb_auto_expanded_by_scope.get(scope, False):
            return False
        self._wb_auto_expanded_by_scope.pop(scope, None)
        if not self.is_workbench_visible():
            return False
        self.set_workbench_visible(False, animate=True)
        return True

    def _on_workbench_user_content_requested(self) -> None:
        """用户主动点页签/开始页条目 = 手动使用工作台，之后不再自动收起。"""
        scope = self._wb_scope_key()
        self._wb_auto_expanded_by_scope.pop(scope, None)

    def _remember_workbench_tab(self, index: int) -> None:
        """用户主动切页回调：把页签记到当前活跃对话窗口（按窗口独立记忆）

        ★ 仅用户路径触发：current_tab_changed 已收窄为 set_current_tab(user=True)
        才发射（页签点击 / 定向入口 / 显式关闭），程序化切换（历史页换挂延续、
        切窗恢复 saved）不发射、不写记忆，避免后台切换覆盖活跃窗口的原记忆。
        无活跃窗口/面板未挂载时静默跳过（信号驱动，零轮询）。

        ★ 按 tab_id 记忆而非裸 index：各窗口的 tab 集合可能不同（卡片 tab
        per-tab 投影 / 历史页懒挂载 / 插件页），裸 index 在切窗恢复时会撞到
        别的页签或越界 → 「选中残留/丢失」根因。restore 侧按 id 重新定位。
        """
        win = self.get_current_window()
        if win is None:
            return
        try:
            panel = getattr(self, "workbench_panel", None)
            ids = panel._tab_ids if panel is not None else ()
            tab_id = ids[index] if 0 <= index < len(ids) else None
            scope = self._wb_scope_key()
            if scope:
                self._wb_tab_by_scope[scope] = tab_id
            win._workbench_tab_memory = tab_id
        except Exception:
            pass

    def refresh_workbench(
        self,
        force: bool = False,
        force_plugin: str = "",
    ) -> None:
        """从当前活跃窗口拉取数据填充工作台（项目记忆 + 插件注册页）

        数据源均为既有单一数据源：
        - 项目：win._current_project + _current_workdir → MemoryCardContent

        任务（todowrite）已迁至消息卡片内嵌看板（见 plugins/system-core/ui/todo_panel.py），
        不再属于工作台数据。

        force=True：插件页强制重建（ui 热重载后签名未变但实现已变）。

        ★ force_plugin：只定向重建归属该插件的工作台页（热重载单个插件时避免
        连带销毁其余插件的页）。留空时沿用 force 的全量语义。判定无状态，
        由面板按「已挂载页记录的归属」就地比对。
        """
        panel = getattr(self, "workbench_panel", None)
        if panel is None or not panel.isVisible():
            return
        # 插件工作台页签 reconcile（全部由插件注册）
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            panel.sync_plugin_pages(
                UIPluginRegistry.get_instance().get_workbench_tabs(),
                force=force,
                force_plugin=force_plugin,
            )
        except Exception:
            pass
        # 每次挂载完成后按当前会话的最新选择定位，含关闭后再打开及悬停预览。
        scope = self._wb_scope_key()
        if scope:
            saved = self._wb_tab_for_scope(scope)
            if saved is None or panel._tab_id_index(saved) is None:
                panel.apply_default_landing()
            elif saved != panel.current_tab_id():
                panel.set_current_tab_by_id(saved)
        # 当前页数据刷新：页面自拉（插件页可选协议 refresh_data()）。
        # ★ 宿主不再为具体页面推送数据（原 update_project / update_artifacts），
        #   页面自己从 context / 活跃窗口取数，面板保持零页面语义。
        try:
            panel.refresh_current_page_data()
        except Exception:
            logger.exception("[Workbench] 当前页数据刷新失败")

    def _on_workbench_working_dir_changed(self, file_path: str) -> None:
        """工作树页内工作目录变更 → 转发给当前活跃窗口

        右侧工作台是全局单例，workingDirChanged 来自共享的 MemoryCardContent；
        工作目录是窗口级状态（实例缓存/tool_resources/团队广播），由活跃窗口消费。
        """
        win = self.get_current_window()
        if win is not None and hasattr(win, "_on_working_dir_changed"):
            try:
                win._on_working_dir_changed(file_path)
            except Exception:
                logger.exception("[Workbench] 处理工作目录变更失败")

    def open_workbench_tab(self, page_id: str) -> bool:
        """展开工作台并打开指定插件页（插件工作台页命令的统一直达入口）

        浏览器式语义：已打开 → 切到该页签；未打开 → 加载到当前开始页页签
        （当前不是开始页时新开一个页签）。本方法不感知具体页语义，
        可被任意插件页命令（``register_workbench_tab`` 联动注册的 ``/{page_id}``）复用。

        Args:
            page_id: 工作台插件页 id（如 "file-tree" / 插件自定义 page_id）

        Returns:
            True 表示插件页已打开/激活；False 表示面板不可用或插件未注册
        """
        panel = getattr(self, "workbench_panel", None)
        if panel is None:
            return False
        if not self.is_workbench_shown():
            self.set_workbench_visible(True)
        # 同步注册表（含首开尚未 reconcile 的情形）并按窗口记忆定页；
        # 随后 open_plugin_page 对未打开的插件页会直接加载到当前开始页。
        self.refresh_workbench()
        return panel.open_plugin_page(page_id, activate=True)

    def open_workbench_history(self) -> None:
        """打开会话历史（已迁对话区左侧停靠区的常驻浮动卡）

        统一直达入口：底部工具栏历史按钮 / ``/history`` 命令都走这里。
        历史会话在 ``de49617c`` 从工作台页签迁为 ``plugins/history-manager``
        的 ``container="left"`` 浮动卡（``card_id="history-manager"``），工作台
        页签集合中已无 ``"history-manager"`` 页 —— 继续按 page_id 定位只会静默
        返回 False，表现为「历史会话点不开」，故改走浮动卡显示通道。

        卡片数据由 ``show_card()`` → ``HistoryPage.refresh()`` 自拉
        （``HistoryManager`` 单例），无需宿主补刷；再次调用为 toggle 语义。
        """
        win = self.get_current_window()
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().toggle_floating_card("history-manager", main_widget=win)
        except Exception:
            logger.exception("[Workbench] 打开历史会话失败")

    def refresh_theme(self):
        """ThemeManager 统一刷新入口（dispatch_refresh 调用）"""
        self._on_theme_changed()

    def _sync_bottom_slot_divider(self, *_args):
        """同步下插槽全宽分割线：跟随 handle 的 y 与显隐，宽度铺满 chat_frame。"""
        div = getattr(self, "_bottom_slot_divider", None)
        handle = getattr(self, "_bottom_slot_handle", None)
        frame = getattr(self, "_chat_frame", None)
        if div is None or handle is None or frame is None:
            return
        try:
            if not handle.isVisible() or handle.height() <= 0:
                div.hide()
                return
            y = handle.mapTo(frame, QPoint(0, 0)).y() + 2
            div.setGeometry(0, y, frame.width(), 2)
            div.show()
            div.raise_()
        except RuntimeError:
            return

    def _reapply_splitter_handle_styles(self):
        """把 splitter handle 样式下沉到 QSplitterHandle 自身

        [PERF] 原始实现用 ``QSplitter.setStyleSheet("...::handle...")``，会让
        QStyleSheetStyle 对整个 splitter 子树重建 + repolish。本窗口三个
        splitter 子树规模为 431 / 1470 / 1462，实测单次分别 332 / 319 / 313ms，
        合计近 1 秒，而它们的样式规则只作用于 2px 的 handle 线条。

        改为逐 handle ``setStyleSheet`` + ``WA_StyledBackground``：
        作用域收窄到 handle 自身（无子控件），实测 0.3ms 总计。

        handle 数量随 addWidget 变化，故本方法幂等可重复调用；样式串按当前
        Colors 生成，主题切换时重新调用即可刷新颜色。
        """
        specs = (
            (
                getattr(self, "_splitter", None),
                # 主窗格接缝：4px 热区由中心 1px 线承担视觉分区。
                f"""
                QSplitterHandle {{
                    background: {Colors.CARD_BG.format(alpha=255)};
                    border-left: 1px solid {Colors.BORDER};
                    margin: 0 1px;
                    border-radius: 0;
                }}
                QSplitterHandle[splitterHot="true"] {{
                    border-left: 1px solid {Colors.BORDER_ACCENT};
                }}
                """,
            ),
            (
                getattr(self, "_dock_splitter", None),
                # 停靠区：6px 热区中画 2px 居中线，hover 变强调色提示可拖拽
                f"""
                QSplitterHandle {{
                    background: transparent;
                    border-left: 2px solid {Colors.BORDER};
                    margin: 10px 2px;
                    border-radius: 1px;
                }}
                QSplitterHandle[splitterHot="true"] {{
                    border-left: 2px solid {Colors.BORDER_ACCENT};
                }}
                """,
            ),
            (
                getattr(self, "_sidebar_splitter", None),
                # 侧边栏内部分隔条（TabPanel ↔ left 卡片区）：4px 热区画 1px
                # 竖线，hover 变强调色提示可拖拽（卡片打开后此线可见、可拖动
                # 在两窗格间互借宽度）。
                # ★ 不留上下 margin（margin: 0）：卡片打开时卡片区与侧栏同高，
                #   分隔条应贯穿上下，与 #tabFrame 圆角内缘贴合；用 margin 收缩
                #   会在头尾留出空白段（用户反馈「没有完全连到上下」）。
                f"""
                QSplitterHandle {{
                    background: {Colors.CARD_BG.format(alpha=255)};
                    border-left: 1px solid {Colors.BORDER};
                    margin: 0 1px;
                    border-radius: 0;
                }}
                QSplitterHandle[splitterHot="true"] {{
                    border-left: 1px solid {Colors.BORDER_ACCENT};
                }}
                """,
            ),
            (
                getattr(self, "_chat_vsplitter", None),
                f"""
                QSplitterHandle {{
                    background: transparent;
                    border-top: 2px solid {Colors.BORDER};
                    margin: 2px 0;
                    border-radius: 1px;
                }}
                QSplitterHandle[splitterHot="true"] {{
                    border-top: 2px solid {Colors.BORDER_ACCENT};
                }}
                """,
            ),
        )
        for splitter, qss in specs:
            if splitter is None:
                continue
            try:
                for idx in range(splitter.count()):
                    handle = splitter.handle(idx)
                    if handle is None:
                        continue
                    # 不设该属性时 QSplitterHandle 的 paintEvent 不绘制 QSS 背景/边框
                    handle.setAttribute(Qt.WA_StyledBackground, True)
                    handle.setStyleSheet(qss)
            except RuntimeError:
                continue  # C++ 对象已销毁

        # 角点联动 / 延迟高亮控制器：全局事件过滤器，对本窗口与插件里的
        # splitter 一并生效（无需逐个注册）
        if getattr(self, "_splitter_corners", None) is None:
            self._splitter_corners = SplitterCornerController(self)
        # 主题切换/布局变化后同步下插槽补绘线（颜色由 paintEvent 实时取色）
        self._sync_bottom_slot_divider()
        div = getattr(self, "_bottom_slot_divider", None)
        if div is not None:
            div.update()

    def _apply_theme_stylesheet(self):
        """应用主题样式表

        使用 #objectName 选择器而非类选择器。PyQt5 中 Python QWidget 子类的
        metaObject().className() 统一返回 'QWidget'，类选择器（如
        'TabManagerWindow {...}'）无法匹配，导致样式失效。

        左侧 Tab 面板的右边框线由 splitter handle 区域绘制：
        QSplitter 自己的子控件绘制顺序会吞掉普通 widget 的 border-right，
        直接给 #tabPanel 设 border 看不到；用 4px handle + BORDER 颜色
        在视觉上约 1px 可见（两侧被 BORDER 着色），保留拖拽热区但视觉
        上仍接近细边框的观感。

        [PERF] 本串挂在窗口上，`setStyleSheet` 会 repolish 整窗 1500+ 子控件，
        实测 262~320ms。因此这里做**同串短路**：字号变化等场景会重复调用本方法
        而主题色未变，串相同时直接跳过（Qt 内部对同串同样全量 repolish，
        不会自身短路）。主题真变化时串必然不同，自然生效。
        另注：本串无法按 #objectName 拆到各子控件上——子控件子树重叠
        （chatFrame/chatManagerContent 各含 1400+，逐个设反而更慢，实测
        拆分合计 1245ms vs 整窗 320ms），且窗口自身设任意非空串都是全量 cost。

        [T30] 作用域拆分只拆**顶层三兄弟**（_tab_frame/_chat_frame/
        _workbench_frame）：它们互不重叠、各自子树规模可控；更深的子树
        重叠容器拆分实测反而更慢（1245ms 教训）。margin/radius 与 wbHidden
        margin 留在静态窗口串——它们与主题色无关且会被 wb 属性切换路径
        独立更新，拆走反而让该路径多一次容器串重刷。
        """
        # [T30] 窗口串缩为静态部分（几何/透明/圆角）；主题色值仅保留一处例外：
        # 窗口本体底色 #tabManagerWindow（无独立承载链，窗口串是唯一挂点），
        # 其余色值全部下沉到顶层三兄弟容器（_qss_tab_frame/_qss_chat_frame/
        # _qss_workbench_frame）的独立串上。字号变化/同主题场景串恒定 →
        # 同串短路直接跳过整窗 repolish（0ms）；真换主题时窗口串与三个可见
        # 容器各自重刷，隐藏者置脏由补刷点恢复。
        # 主题色值全部下沉到顶层三兄弟容器（_qss_tab_frame/_qss_chat_frame/
        # _qss_workbench_frame）的独立串上。字号变化/同主题场景串恒定 →
        # 同串短路直接跳过整窗 repolish（0ms）；真换主题时仅三个可见容器
        # 各自 repolish 自身子树，隐藏者置脏由补刷点恢复。
        # margin/radius 留在静态串的原因：wbHidden 属性切换只改 margin（
        # wb_hidden 路径独立成串重设窗口串即可，无需触碰色值容器串）。
        # 只拆**顶层三兄弟**的原因：子树重叠容器（chatFrame/chatManagerContent
        # 各含 1400+ 控件）逐个设反而更慢（拆分合计 1245ms vs 整窗 320ms，实测）。
        qss = """
            #tabManagerWindow {
                /* [2026-10-30] 窗口本体底色改由 _WindowBaseLayer 自绘承载：
                   原先这里写 f-string 色值 → 主题一变整串变 → setStyleSheet
                   触发整窗 1500+ 控件 repolish（实测 600~800ms）。改为
                   transparent 后本串恒定（同串短路直接命中），底色由铺满
                   窗口的底层控件绘制，主题切换只 update()。
                   ★ 顶层窗口不要设 border-radius：Qt 只会把"背景绘制"裁成圆角，
                   圆角外侧三角区不会被绘制，底层透出系统默认窗口色。窗口圆角
                   由 DWM 负责（_apply_win11_dwm_chrome）。 */
                background: transparent;
            }
            #tabFrame {
                /* 左侧圆角矩形容器，与右侧 #chatFrame 对称，提升呼吸感 */
                border-radius: 8px;
                margin: 4px 0 4px 4px;  /* 四边与窗口 4px 边距，右 0 让位 splitter handle */
            }
            #chatFrame {
                border-radius: 8px;
                /* 左右 margin 均 0，让位给 splitter handle：三窗格布局下
                   中间窗格两侧各有一个 4px handle，若此处保留右 4px margin，
                   右间距会变成 8px 而左间距只有 4px，两侧不对称。 */
                margin: 4px 0 4px 0;
            }
            /* 工作台隐藏后右侧 handle 消失，需补回窗口右边距，
               否则对话区圆角矩形贴死窗口边框 */
            #chatFrame[wbHidden="true"] {
                margin: 4px 4px 4px 0;
            }
            #tabManagerContent {
                background: transparent;
                border-radius: 8px;
            }
            #contentArea {
                background: transparent;
            }
            #contentStack {
                background: transparent;
            }
            #globalOverlay {
                /* 覆盖层页面透明：面板底由内部 CardContainer 按卡片状态自绘
                   （transparentOverlay 卡片 → 容器透明，透出 #chatFrame 半透明
                   面板与对话区无缝衔接；普通卡片 → 容器自画 alpha=246 面板底）。 */
                background: transparent;
                border-radius: 8px;
            }
        """
        from ..utils.theme_refresh import ThemeRefreshCoordinator as _TRC

        _TRC.timer_start("tm_qss_win")
        if qss != self.styleSheet():
            self.setStyleSheet(qss)
        _TRC.timer_end("tm_qss_win")
        _TRC.timer_start("tm_qss_frames")
        self._refresh_theme_dirty_frames(include_preview=True)
        _TRC.timer_end("tm_qss_frames")
        # ── splitter handle 样式：下沉到 QSplitterHandle 自身（性能关键）──
        # [PERF] QSplitter.setStyleSheet 会让 QStyleSheetStyle 重建并 repolish
        # **整棵子树**（本窗口三个 splitter 分别挂 431/1470/1462 个子控件）。
        # 实测：设 splitter 322ms/个，下沉到 handle 自身 0.1ms/个；
        # 三者合计从 ~970ms 降到 ~0.3ms。整窗逐像素比对：
        # _dock_splitter / _chat_vsplitter 常态与 hover 均 0/768000 差异
        # （probe_h3_window_diff.py 结论）。
        #
        # 要点：
        # - QSplitterHandle 继承 QWidget 且不设 WA_StyledBackground，不设该属性
        #   时 QSS 背景/边框根本不画；
        # - 选择器必须保留 `QSplitterHandle` / `QSplitterHandle:hover`
        #   （裸属性写法与 `*:hover` 均无法触发 hover 态）；
        # - handle 由 splitter 在 addWidget / setOrientation 时按需创建，
        #   故需 _reapply_splitter_handle_styles 在布局变化后补刷。
        _TRC.timer_start("tm_qss_handles")
        self._reapply_splitter_handle_styles()
        _TRC.timer_end("tm_qss_handles")

    def _qss_tab_frame(self) -> str:
        """#tabFrame 串：色值已改 paintEvent 自绘（tabFrame + tabPanel 双层），此处恒为空

        tabPanel 的背景同步改为 TabPanel.paintEvent 自绘；两层 alpha=150 叠加
        关系与原 QSS 一致。串恒为空 → 同串短路命中，主题切换零 repolish。
        """
        return ""

    def _qss_chat_frame(self) -> str:
        """#chatFrame 串：色值已改 paintEvent 自绘，此处恒为空

        返回空串时调用点会跳过 setStyleSheet（空串会触发一次无意义 repolish）。
        margin/圆角在静态窗口串里，不依赖本串。
        """
        return ""

    def _qss_workbench_frame(self) -> str:
        """#workbenchFrame 串：只剩静态的 radius/margin（色值已自绘）

        串与主题无关 → 始终同串 → 同串短路命中，主题切换零 repolish。
        margin 必须留在这里：静态窗口串不含 #workbenchFrame 规则。
        """
        return """
            #workbenchFrame {
                border-radius: 8px;
                /* 顶 0：面板从窗口顶起，tab 栏与右上窗口按钮同处第一行 */
                margin: 0 4px 4px 0;
            }
        """

    def _refresh_theme_dirty_frames(self, *, include_preview: bool = False) -> None:
        """补刷隐藏期置脏的顶层三容器（可见性恢复点：动画结束/预览离开/showEvent）

        [T30] hasattr/RuntimeError 防御：容器可能已销毁（窗口关闭竞态）。
        [T30-fix] 不再以 _theme_needs_refresh 作补刷门控：样式可能被旁路清空
        （_wb_preview_leave 回挂时 setStyleSheet("") 不置脏），门控会漏刷 →
        面板裸奔无背景。改为可见者无条件「串不一致就刷」，比对开销可忽略；
        不可见者置脏留给 _apply_theme_stylesheet 快速跳过（setStyleSheet 全量
        repolish 贵，隐藏期白刷）。
        """
        # [T30-P0] getattr 防御：本方法在构造期（_setup_ui）即被调用，
        # 此时 frame 属性可能尚未创建——未创建属正常态，跳过即可，
        # 后续主题切换 / showEvent / 动画结束等补刷点会兜住。
        for frame, qss_method in (
            (getattr(self, "_tab_frame", None), self._qss_tab_frame),
            (getattr(self, "_chat_frame", None), self._qss_chat_frame),
            (getattr(self, "_workbench_frame", None), self._qss_workbench_frame),
        ):
            if frame is None:
                continue
            # 主题切换同步预览颜色；普通显隐恢复时不干预正在预览的工作台。
            if (
                not include_preview
                and frame is getattr(self, "_workbench_frame", None)
                and getattr(self, "_wb_in_preview", False)
            ):
                continue
            try:
                if frame.isVisible():
                    frame_qss = qss_method()
                    if frame_qss != frame.styleSheet():
                        frame.setStyleSheet(frame_qss)
                    # 自绘容器（_ThemedPanel）：颜色已不在 QSS 里，必须 update()
                    # 重绘才会换色；无 refresh_style 的普通 QFrame 自动跳过。
                    if hasattr(frame, "refresh_style"):
                        frame.refresh_style()
                    frame._theme_needs_refresh = False
                else:
                    frame._theme_needs_refresh = True
            except RuntimeError:
                continue  # C++ 对象已销毁

    def _apply_bg_from_theme(self):
        """主题切换入口：刷新 4 个区域背景（window/sidebar/chat_area/scene）

        新 schema（yaml 的 `backgrounds:` 块）由 get_theme_backgrounds() 暴露；
        旧字段 `background.chat_list` 通过 PR1 自动映射到 `backgrounds.sidebar`，
        保持现有 17 套内置主题工作不变。

        scene 撑满整个右侧 _chat_frame 圆角矩形（含 tab bar / 对话区 / 输入框 /
        LEFT/RIGHT/BOTTOM 停靠区 / UI 插件槽位等），是 aurora 等主题的图片层；
        chat_area 是 _chat_frame 纯色底（向下兼容旧主题）。
        """
        try:
            bgs = theme_manager.get_theme_backgrounds(theme_manager.get_current_theme_id())
            self._apply_area_bg("window", self, bgs["window"])
            self._apply_area_bg("sidebar", getattr(self, "_tab_frame", None), bgs["sidebar"])
            self._apply_area_bg("chat_area", getattr(self, "_chat_frame", None), bgs["chat_area"])
            self._apply_scene_layer(bgs["scene"])
            self._apply_region_animation("window", self, bgs["window"])
            self._apply_region_animation(
                "sidebar", getattr(self, "_tab_frame", None), bgs["sidebar"]
            )
            self._apply_video_overlay(bgs.get("overlay"))
            self._apply_theme_music(bgs.get("music"))
        except Exception as e:
            logger.warning(f"[TabManagerWindow] 应用主题背景失败: {e}")
        finally:
            if isinstance(panel := getattr(self, "_chat_frame", None), _ChatPanel):
                panel.invalidate_background()
            # 动画源回收（保险丝）：正常回收走 AnimationSource 引用计数 ——
            # SceneLayer 换源/销毁时 release，计数归零立即 stop_prefetch + 摘除。
            # 此处只兜计数漏减的异常路径。必须在 finally：原实现挂在 try 尾部，
            # 前面任一 _apply_* 抛异常就被 except 跳过，旧动画源的预解码线程
            # 会一直留到下次成功切主题。
            try:
                from .anim_background import AnimationRegistry

                AnimationRegistry.instance().prune()
            except Exception:
                pass

    def _apply_theme_music(self, music_cfg):
        """应用 backgrounds.music 到主窗口级播放器

        播放器是主窗口级单例：多个 TabManagerWindow 不叠音。无配置（None）
        或 enabled=False 时停止播放并清空列表身份。
        """
        try:
            from ..utils import theme_music_store
            from .theme_music_player import ThemeMusicPlayer

            player = ThemeMusicPlayer.instance()
            # 单曲开关按主题存（plugin_data/<插件>/theme_music.json），
            # 只影响播放子集，不改变列表身份
            disabled = (
                theme_music_store.load_disabled(theme_manager.get_current_theme_id())
                if music_cfg
                else ()
            )
            player.apply_config(music_cfg, self._resolve_theme_image, disabled=disabled)
        except Exception as e:
            logger.warning(f"[TabManagerWindow] 应用主题音乐失败: {e}")

    def _apply_scene_layer(self, scene_cfg):
        """应用 scene 配置到 _scene_layer（撑满整个右侧 _chat_frame 圆角矩形）

        Args:
            scene_cfg: get_theme_backgrounds()["scene"] 返回的 dict 或 None
        """
        if not hasattr(self, "_scene_layer") or self._scene_layer is None:
            return

        # image 解析：复用 _resolve_theme_image（已在文件内）
        try:
            self._scene_layer.apply_config(scene_cfg, self._resolve_theme_image)
            anim = (scene_cfg or {}).get("animation")
            if anim and anim.get("canvas") == "shared":
                self._scene_layer.set_canvas_provider(
                    self._make_canvas_provider(getattr(self, "_chat_frame", None))
                )
            else:
                self._scene_layer.set_canvas_provider(None)
        except Exception as e:
            logger.warning(f"[TabManagerWindow] 应用 scene 背景失败: {e}")

    def _make_canvas_provider(self, region_widget):
        """共享画布求值函数：画布=整窗，返回区域左缘在窗口中的 x 偏移

        多个区域用同一张动画时，各自按画布尺寸绘制一块，父控件裁剪后只显示
        自己那段，左右分栏的接缝处图案严格连续（不用各自 cover 重排）。
        垂直方向以区域自身高度为画布高，与窗口层差一个标题栏高度，渐变动画
        里看不出来。
        """

        def provider():
            if region_widget is None:
                return None
            try:
                from PyQt5.QtCore import QPoint

                origin = region_widget.mapTo(self, QPoint(0, 0))
                return (self.width(), region_widget.height(), max(0, origin.x()), 0)
            except RuntimeError:
                return None

        return provider

    # overlay.target 合法值 → 宿主属性名（window 特判为 self）
    _OVERLAY_TARGETS = {
        "window": "_window_base_layer",
        "sidebar": "_tab_frame",
        "chat_area": "_chat_frame",
        "scene": "_chat_frame",
    }

    def _apply_region_animation(self, area, parent_widget, cfg):
        """给 window/sidebar 挂动画背景层

        静态图/纯色仍由 _apply_area_bg 的 QLabel 负责（路径不变、开销更低），
        动画另叠一个透明 SceneLayer：素材是动画 WebP，Qt 内置解码，
        不依赖系统媒体栈。素材、播放与布局参数相同时复用图层。
        """
        if parent_widget is None:
            return
        cfg = cfg or {}
        anim = cfg.get("animation") or {}
        active = cfg.get("enabled", True) and anim.get("enabled", True) and anim.get("src")
        key = None
        if active:
            # 使用已解析的路径：插件主题的同名相对路径可能指向不同素材。
            key = (
                self._resolve_theme_image(anim["src"]),
                anim.get("fps", 12),
                anim.get("canvas") or "independent",
                anim.get("opacity", 1.0),
                anim.get("fit", "cover"),
                anim.get("position", "center"),
            )
        attr = f"_{area}_anim_layer"
        key_attr = f"_last_{area}_anim_key"
        old = getattr(self, attr, None)
        if getattr(self, key_attr, None) == key and old is not None:
            return
        setattr(self, key_attr, key)

        if old is not None:
            try:
                old.clear()
                old.hide()
                old.deleteLater()
            except RuntimeError:
                pass
            setattr(self, attr, None)

        if not active:
            return

        try:
            from .scene_layer import SceneLayer

            layer = SceneLayer(parent_widget, radius=0 if area == "window" else 8)
            layer.apply_config({"animation": anim}, self._resolve_theme_image)
            if anim.get("canvas") == "shared":
                layer.set_canvas_provider(self._make_canvas_provider(parent_widget))
            layer.setGeometry(parent_widget.rect())
            # parent resize → SceneLayer.eventFilter 同步几何。动画层是绝对
            # 定位子控件、不参与布局，漏装 filter 时窗口/侧栏 resize 后动画
            # 背景停在创建时的尺寸（静态图走 _AutoGeometryLabel 有同步，
            # 动画层此前漏了，表现为 webp 背景不同步缩放）。
            parent_widget.installEventFilter(layer)
            layer.lower()
            if area == "window":
                base = getattr(self, "_window_base_layer", None)
                if base is not None:
                    base.stackUnder(layer)
            # 静态图（QLabel）垫在动画层之下，否则 image+animation 同时配置时
            # 动画会被静态图完全盖住
            static_label = getattr(self, f"_{area}_bg_label", None)
            if static_label is not None:
                try:
                    static_label.stackUnder(layer)
                except RuntimeError:
                    pass
            layer.show()
            setattr(self, attr, layer)
        except Exception as e:
            logger.warning(f"[TabManagerWindow] 应用 {area} 动画背景失败: {e}")


    def _overlay_target_widget(self, target: str):
        """按 target 取视频层挂载父 widget；window 挂窗口自身"""
        if target == "window":
            return self
        return getattr(self, self._OVERLAY_TARGETS.get(target, "_chat_frame"), None)

    def _apply_video_overlay(self, overlay_cfg):
        """应用 backgrounds.overlay 到 target 指定区域（scene 之上、UI 之下）

        target 决定挂载区域（window/sidebar/chat_area/scene，缺省 chat_area，
        非法值回落 chat_area）。一个主题只允许一处视频：切 target 时先停掉
        其它 target 的层，但保留下层实例不销毁（避免重复 installEventFilter）。

        懒创建：首次出现该 target 的 overlay 配置才构造；配置消失时停止播放并
        隐藏，不销毁 widget。Z 序：layer.lower() 后 scene_layer.stackUnder(layer)，
        最终 SceneLayer < VideoOverlayLayer < UI 控件。
        """
        layers = self.__dict__.setdefault("_video_overlay_layers", {})
        active = bool(overlay_cfg) and overlay_cfg.get("enabled", True) and overlay_cfg.get("video")

        if not active:
            for layer in layers.values():
                try:
                    layer.stop_video()
                    layer.hide()
                except RuntimeError:
                    pass  # C++ 对象已销毁
            return

        target = str(overlay_cfg.get("target") or "chat_area").lower()
        if target not in self._OVERLAY_TARGETS:
            target = "chat_area"

        # 一个主题只允许一处视频：其它 target 的层停掉并隐藏
        for name, layer in layers.items():
            if name == target:
                continue
            try:
                layer.stop_video()
                layer.hide()
            except RuntimeError:
                pass

        parent = self._overlay_target_widget(target)
        if parent is None:
            logger.warning(f"[TabManagerWindow] overlay.target={target} 无挂载点，跳过")
            return

        try:
            layer = layers.get(target)
            # 同 target 但父 widget 变了（窗口重建等）：弃旧建新
            if layer is not None and layer.parent() is not parent:
                try:
                    layer.stop_video()
                    layer.hide()
                    layer.deleteLater()
                except RuntimeError:
                    pass
                layer = None

            if layer is None:
                from .video_overlay_layer import VideoOverlayLayer

                layer = VideoOverlayLayer(parent)
                parent.installEventFilter(layer)
                layers[target] = layer

            layer.apply_config(overlay_cfg, self._resolve_theme_image)
            layer.show()
            layer.sync_geometry()
            layer.lower()
            scene = getattr(self, "_scene_layer", None)
            if scene is not None and scene.parent() is parent:
                try:
                    scene.stackUnder(layer)
                except RuntimeError:
                    pass  # scene 层已销毁
        except Exception as e:
            logger.warning(f"[TabManagerWindow] 应用动态背景失败: {e}")

    def _apply_area_bg(self, area, parent_widget, bg_cfg):
        """统一区域背景加载器（window/sidebar/chat_area 共用）

        Args:
            area: "window"/"sidebar"/"chat_area"（用作属性名前缀）
            parent_widget: 背景挂载的目标 widget（None 时跳过）
            bg_cfg: get_theme_backgrounds() 返回的单个区域配置（None 或 dict）
        """
        if parent_widget is None:
            return

        label_attr = f"_{area}_bg_label"
        opacity_attr = f"_{area}_bg_opacity"
        key_attr = f"_last_{area}_bg_key"

        bg_cfg = bg_cfg or {}
        image = bg_cfg.get("image")
        opacity = bg_cfg.get("opacity", 1.0)
        color = bg_cfg.get("color")
        visible = bg_cfg.get("enabled", True) and (image or color)
        resolved_image = self._resolve_theme_image(image) if visible and image else None
        bg_key = (resolved_image, opacity, color) if visible else None
        old = getattr(self, label_attr, None)
        if old is not None and _sip.isdeleted(old):
            old = None
        if old is not None and bg_key is not None and getattr(self, key_attr, None) == bg_key:
            return
        setattr(self, key_attr, bg_key)

        if old is not None:
            old.hide()
            old.deleteLater()
        setattr(self, label_attr, None)
        if area == "window":
            self._bg_label = None
        if not visible:
            return

        label = _AutoGeometryLabel(parent_widget)
        label.setAttribute(Qt.WA_TransparentForMouseEvents)

        if image:
            from .area_background import apply_area_image

            apply_area_image(label, resolved_image, opacity)

        # 解码期间先显示主题底色。
        if color:
            label.setStyleSheet(f"background-color: {color};")

        # Z 序：放到 parent 最底层
        label.lower()
        # ★ 窗口区域：背景 label 必须垫在 _WindowBaseLayer **之上**。
        # base layer 用不透明 CONTENT_BG 填充整窗（替代原 QSS 底色），
        # label.lower() 会把它压到 base 之下 → 背景图/底色被完全盖住
        # （实测 2026-10-30：窗口背景不显示，侧栏/对话区不受影响——
        # 它们的背景 label 挂在各自 frame 上，与此层不同父，Z 序无关）。
        if area == "window":
            base = getattr(self, "_window_base_layer", None)
            if base is not None:
                try:
                    base.stackUnder(label)
                except RuntimeError:
                    pass  # 底色层已销毁
        # 尺寸：撑满 parent
        label.setGeometry(parent_widget.rect())
        label.show()

        setattr(self, label_attr, label)

        # 兼容别名：window 区域的 label 同时赋值给 _bg_label（保留旧契约，
        # 不破坏 tests/widgets/test_tab_manager_resize_throttle.py 的 mock）
        if area == "window":
            self._bg_label = label
            self._bg_opacity = getattr(self, opacity_attr, None)

    @staticmethod
    def _resolve_theme_image(image: str) -> str:
        """解析图片路径：主题文件夹内相对路径基于主题目录；:/icons/... 走 qrc

        Args:
            image: 用户在 yaml 中写的图片路径

        Returns:
            解析后的绝对路径或 qrc 路径
        """
        import os as _os

        if not image or image.startswith(":") or _os.path.isabs(image):
            return image
        theme_dir = theme_manager.get_theme_dir(theme_manager.get_current_theme_id())
        if theme_dir:
            # normpath 清掉 `../` 段：跨主题共享资源（../shared/x.mp3）拼出的
            # 原始字符串带 "demo/../shared"，exists 能过，但 QUrl.fromLocalFile
            # 会把它原样带进 file:// URL，媒体后端不保证能解析
            abs_path = _os.path.normpath(str(theme_dir / image))
            if _os.path.exists(abs_path):
                return abs_path
        return image  # fallback 原值

    def _resize_bg_labels(self):
        """同步背景 label 与窗口底色层的尺寸（resize 阶段一/阶段二都用）"""
        base = getattr(self, "_window_base_layer", None)
        if base is not None:
            try:
                base.setGeometry(self.rect())
            except Exception:
                pass
        for attr in ("_bg_label", "_sidebar_bg_label", "_chat_area_bg_label"):
            lbl = getattr(self, attr, None)
            if lbl is None:
                continue
            try:
                parent = lbl.parent()
                if parent is not None:
                    lbl.resize(parent.size())
            except Exception:
                pass
        # 共享画布取决于多栏的总宽度，单栏尺寸不变时也需要更新内容层。
        for attr in ("_window_anim_layer", "_sidebar_anim_layer", "_scene_layer"):
            layer = getattr(self, attr, None)
            if layer is None or not hasattr(layer, "sync_geometry"):
                continue
            try:
                layer.sync_geometry()
            except RuntimeError:
                pass

    def _setup_ui(self):
        """阶段一（壳骨架，同步）：底色层 + 空内容容器。

        重 UI（TabPanel/容器树/splitter/样式）由 _complete_setup_ui 在壳可见后
        补建（complete_construction 驱动）；本段只保 tm.show() 能尽快画壳。
        """
        # macOS 标题行属于右侧会话内容，侧栏控制区叠在左栏上缘。
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # ── 窗口本体底色层（承载原 #tabManagerWindow 的 background）──
        # 必须先于内容创建并 lower() 到底层；几何由 resizeEvent 同步。
        self._window_base_layer = _WindowBaseLayer(self)
        self._window_base_layer.setGeometry(self.rect())
        self._window_base_layer.lower()
        self._window_base_layer.show()

        # ── 内容区（水平：TabPanel + QStackedWidget） ──
        # perf(startup): 两阶段构造阶段一仅建空骨架；阶段二（_complete_setup_ui）
        # 沿用本骨架挂载完整 UI 树
        content_widget = QWidget(self)
        content_widget.setObjectName("tabManagerContent")
        content_layout = QHBoxLayout(content_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self._shell_layout = main_layout
        self._shell_content = content_widget
        self.titleBar.raise_()

    def _mount_workbench_frame(self, *, create_panel: bool = False):
        from .workbench_panel import PANEL_WIDTH_MAX, PANEL_WIDTH_MIN

        # 圆角矩形容器（与 #tabFrame / #chatFrame 同款），作为 splitter 第三窗格。
        # 直接给 #workbenchPanel 设 border 会被 splitter handle 绘制顺序吞掉，
        # 故同左侧一样再包一层 QFrame 用 objectName 上样式。
        self._workbench_frame = _WorkbenchFrame()
        self._workbench_frame.setObjectName("workbenchFrame")
        self._workbench_frame.set_corner_radii(
            (0, self._workbench_frame._panel_radius, self._workbench_frame._panel_radius, 0)
        )
        self._workbench_frame.set_border_sides((True, True, True, False))
        # QSplitter 直接子项是 frame，宽约束必须设在 frame 上：
        #   min = panel min(320) + margins(12) + border(2) = 334
        #   max = panel max(820) + margins(12) + border(2) = 834
        # 显式 minimumSize（高度 1 使 QSize 非空）→ QSplitter 采用 334 作为下限，
        # 不再回落内容 minimumSizeHint；否则单个内容宽的插件页（团队任务板
        # 按钮行 minHint=624）会把工作台窗格下限顶大，中间对话区跟着被卡住。
        self._workbench_frame.setMinimumSize(PANEL_WIDTH_MIN + 14, 1)
        self._workbench_frame.setMaximumWidth(PANEL_WIDTH_MAX + 14)
        _wb_frame_layout = QVBoxLayout(self._workbench_frame)
        # 工作台内容与圆角外框之间留 4px 间隙：浏览器等不透明页直角铺满会盖住
        # 外框 8px 圆角（视觉上像顶出工作台），缩进后圆角与边框重新可见。
        # 边距落在外框 layout（直接包住 workbench_panel），一处生效、不叠加。
        # 注：下方 min/max 宽的 +14 是历史补偿（原 12 margins + 2 border），
        # 4px 边距对拖拽下限影响可忽略，数值保持不动。
        _wb_frame_layout.setContentsMargins(
            _WorkbenchFrame.NORMAL_INSET, _WorkbenchFrame.NORMAL_INSET,
            _WorkbenchFrame.NORMAL_INSET, _WorkbenchFrame.NORMAL_INSET,
        )
        _wb_frame_layout.setSpacing(0)
        self._workbench_frame.hide()  # 默认隐藏（标题栏「右侧边栏」按钮 toggle）
        # 挂到 splitter：不拉伸（与左侧 tabFrame 同策略），宽度由 handle 拖拽
        self._splitter.addWidget(self._workbench_frame)
        # 先挂空框，再在最终父控件下建面板，避免整棵控件树两次换父触发字体和样式刷新。
        # 布局热更新则沿用原面板及其打开的页签。
        if create_panel:
            from .workbench_panel import WorkbenchPanel

            self.workbench_panel = WorkbenchPanel(self._workbench_frame)
            self.workbench_panel.hide()
        _wb_frame_layout.addWidget(self.workbench_panel)
        self._workbench_frame.installEventFilter(self)
        self._bind_workbench_splitter_handle()
        self._splitter.setStretchFactor(2, 0)

    def _complete_setup_ui(self, *, handoff=None):
        """阶段二（重 UI 补建）：TabPanel/容器树/splitter/样式/工作区宿主。

        由 complete_construction() 驱动；main_layout/content_widget 沿用阶段一骨架。
        """
        main_layout = self._shell_layout
        content_widget = self._shell_content
        content_layout = content_widget.layout()

        # 左侧 Tab 面板（可拖拽调整宽度）
        from .tab_panel import TabPanel

        self._tab_panel = TabPanel(content_widget) if handoff is None else handoff.sidebar(self, content_widget)
        self._tab_panel.setObjectName("tabPanel")
        self.titleBar.mount_sidebar_pages(self._tab_panel)
        # 最小宽度取收起状态的窄宽度(46px)，展开时由 splitter 控制实际宽度
        self._tab_panel.setMinimumWidth(self._tab_panel._collapsed_min_width)
        # 手动拖拽不设宽度上限（见 _PANEL_WIDTH_UNBOUNDED）：
        # 旧 400px 上限会让「左栏 | 对话区」把手停在 404，中间再也压不下去。
        self._tab_panel.setMaximumWidth(_PANEL_WIDTH_UNBOUNDED)

        # ── 左侧 Tab 区域圆角矩形包裹框架（与右侧 #chatFrame 对称，提升呼吸感） ──
        # 在 splitter 里直接给 #tabPanel 设 border 会被 splitter handle 子控件
        # 绘制顺序吞掉，所以再包一层 QFrame 用 objectName 给样式。
        self._tab_frame = _ThemedPanel(content_widget, radius=14 if _IS_MAC else 8)
        self._tab_frame.setObjectName("tabFrame")
        self._tab_frame.set_corner_radii(
            (self._tab_frame._panel_radius, 0, 0, self._tab_frame._panel_radius)
        )
        self._tab_frame.set_border_sides((True, False, True, True))
        # QSplitter 控制的 child 是 _tab_frame 而非 _tab_panel，因此
        # _tab_frame 必须显式设最小宽度，否则 splitter 拖拽会绕过 panel 约束：
        #   frame min = 收起宽(46) + _FRAME_PADDING_X(4) = 50
        # 最大宽度不设限：让左把手能把对话区压到任意窄（卡片态由
        # _on_left_card_area_toggled 另行动态放宽，见 _tab_frame_max_expanded）。
        self._tab_frame.setMinimumWidth(_COLLAPSED_PANEL_WIDTH + _FRAME_PADDING_X)
        self._tab_frame.setMaximumWidth(_PANEL_WIDTH_UNBOUNDED)
        tab_frame_layout = QVBoxLayout(self._tab_frame)
        # 与 #chatFrame 内边距完全对齐：两侧容器内容均贴边（用户要求「填充」）
        tab_frame_layout.setContentsMargins(0, 0, 0, 0)
        tab_frame_layout.setSpacing(0)

        # ── 侧边栏内部横向 splitter：TabPanel | left 卡片区 ──
        # left 卡片（container="left"）由「对话区左停靠区」迁到此处：嵌入
        # #tabFrame 内部右侧，视觉上像从侧边栏里长出来，与对话区彻底解耦。
        # 拖拽语义（产品确认）：
        # - 卡片打开：TabPanel 自动收起让位（宿主在 expandedChanged 里驱动），
        #   卡片区展开（默认 300 / 按插件 per-card 记忆）；
        # - 拖主 splitter（tabFrame ↔ chatFrame）：增量只加卡片区宽度，
        #   TabPanel 锁定收起宽不动（宿主 _on_splitter_manually_moved 改写）；
        # - 拖内部分隔条（TabPanel ↔ 卡片区）：两者互借宽度，frame 总宽不变、
        #   对话区不动，可把 tab 列表重新拉开；
        # - 卡片关闭：卡片区收 0 + hide，TabPanel 恢复打开前宽度，frame 缩回。
        from PyQt5.QtWidgets import QSplitter as _SidebarSplitter

        self._sidebar_splitter = _SidebarSplitter(Qt.Horizontal, self._tab_frame)
        self._sidebar_splitter.setObjectName("sidebarSplitter")
        self._sidebar_splitter.addWidget(self._tab_panel)
        self._sidebar_splitter.setStretchFactor(0, 0)
        self._sidebar_splitter.setHandleWidth(4)
        self._sidebar_splitter.setChildrenCollapsible(False)
        if _IS_MAC:
            # 内部分隔条只改变卡片左缘，外层尺寸不变，标题栏收不到 resize。
            self._sidebar_splitter.splitterMoved.connect(self._sync_mac_sidebar_controls)
        tab_frame_layout.addWidget(self._sidebar_splitter)
        # 右侧内容区
        # perf: (#25) DeferredPaintStack：切页首绘推迟下一拍合并（paint 61.8ms 实测），
        # env DRIFOX_TAB_SWITCH_DEFERRED_PAINT=0 可回退原生 QStackedWidget 路径
        self._content_area = DeferredPaintStack(content_widget)
        self._content_area.setObjectName("contentArea")

        # 空状态页（索引 0）
        self._empty_state = EmptyStateWidget(content_widget)
        self._content_area.addWidget(self._empty_state)  # index 0

        # [L2] 多页 resize 编排：注册内容区 stack，使其接管 currentChanged ——
        # 页被激活时补跑该页此前被挂起的 resize 同步，消除切页空窗；
        # 后台页的恢复链则会被挂起，避免与前台页争抢主线程。
        from .resize_orchestrator import ResizeOrchestrator

        if handoff is None:
            ResizeOrchestrator.get_instance().register_stack(self._content_area)

        # ── 右侧对话区域圆角矩形包裹框架 ──
        self._chat_frame = _ChatPanel(content_widget) if _IS_MAC else _ThemedPanel(content_widget)
        self._chat_frame.setObjectName("chatFrame")
        # 中间窗格下限锁 1px：QSplitter 在 minimumSize 有效 (w,h>0) 时直接采用，
        # 不再回落 minimumSizeHint → 页面内容的最小宽（会话页 320 / 插件页动辄
        # 600+）无法再把把手顶住，对话区可拖到任意窄，内容由布局自行裁剪。
        self._chat_frame.setMinimumSize(1, 1)
        # 工作台默认隐藏：对话区先按“右侧无边距”以外的隐藏态样式渲染，
        # 首次展开时由 set_workbench_visible 切回三窗格 margin
        self._chat_frame.setProperty("wbHidden", True)
        # 工作台初始隐藏时，聊天区右侧属于外轮廓，左侧仍与侧栏连续。
        self._chat_frame.set_corner_radii(
            (0, self._chat_frame._panel_radius, self._chat_frame._panel_radius, 0)
        )
        self._chat_frame.set_border_sides((True, True, True, False))
        chat_frame_layout = QVBoxLayout(self._chat_frame)
        chat_frame_layout.setContentsMargins(6, 6, 42 if _IS_MAC else 6, 6)
        chat_frame_layout.setSpacing(0)

        # ── PR3：场景背景层（scene_layer）撑满整个右侧圆角矩形 ──
        # scene_layer 作为 _chat_frame 子 widget，绝对定位铺满 _chat_frame.rect()，
        # 覆盖整个右侧区域（含对话区 / LEFT/RIGHT/BOTTOM 停靠区 / UI 插件槽位等所有 _chat_frame 内的内容）。
        # 这是 aurora 等主题的 scene 图片/纯色底的真实挂载点。
        # 注意：scene_layer 在 _chat_frame 内部的其它 layout 之前创建，
        # 后续 .lower() 确保它在所有 UI 控件之下。
        from .scene_layer import SceneLayer

        self._scene_layer = SceneLayer(self._chat_frame)
        self._scene_layer.lower()
        try:
            self._chat_frame.installEventFilter(self._scene_layer)
        except Exception:
            pass

        # ── 全局卡片宿主容器（Tab 级系统卡片） ──
        # 系统配置 / 服务商编辑 / Hook 编辑 / MCP 编辑等全局卡片不再绑定
        # 单个对话窗口，统一挂在此容器（位于对话区上方，随卡片显隐展开/折叠）。
        # 对话级卡片（项目/会话/模型选择）仍留在各 OpenAIChatToolWindow 内部。
        if handoff is None:
            self._create_global_containers()

        # ── 停靠区双层 QSplitter：左/下占比均可拖拽调整 ──
        # 结构：chatVsplitter(纵向)
        #         ├─ dockSplitter(横向)：左停靠区 | 内容区(含覆盖层)
        #         └─ 下停靠区（bottom 容器）
        #
        # 内容区内嵌 QStackedWidget：
        #   Page 0: 对话区（_content_area）
        #   Page 1: 覆盖层（_global_overlay / _global_top_container）
        #   覆盖层仅替换对话区，LEFT/RIGHT/BOTTOM 不受影响、始终可见。
        #
        # CardContainer 停靠模式协议（enable_dock_mode）：
        #   展开动画结束 → 释放轴向 max、锁定最小尺寸，占比交给 splitter 拖拽；
        #   折叠 → 记忆占比、动画收 0 后 hide() 并显式归还空间给内容区；
        #   重开 → 恢复上次拖出的占比。
        # ── 覆盖层堆栈（QStackedWidget）：仅替换对话区，不覆盖 LEFT/RIGHT/BOTTOM ──
        # Page 0: 正常对话视图
        # Page 1: 系统卡片覆盖层（_global_top_container 内的全局卡片）
        self._content_stack = _ContentStack(self._chat_frame)
        self._content_stack.setObjectName("contentStack")
        self._content_stack.addWidget(self._content_area)  # index 0: 对话区

        # 覆盖层页面：包裹 _global_top_container，使其填满覆盖层空间
        self._global_overlay = QWidget(self._chat_frame)
        self._global_overlay.setObjectName("globalOverlay")
        _overlay_layout = QVBoxLayout(self._global_overlay)
        # ★ macOS fullSizeContentView：内容区从窗口顶开始，标题栏是透明浮层，
        #   右上工作台按钮（挂在窗口上，x = 宽 - 40，宽 30）会压在覆盖层卡片
        #   右上角（实测相交 22×28）。此处让出 24px 右侧留白让卡片「变瘦」避开
        #   按钮（不与卡片整体下移的 38px 让位叠加，避免突兀）；Windows/Linux
        #   标题栏是实体条，内容区本就在其下方，无需让位。
        _overlay_layout.setContentsMargins(0, 0, 24 if _IS_MAC else 0, 0)
        _overlay_layout.setSpacing(0)
        _overlay_layout.addWidget(self._global_top_container)
        self._content_stack.addWidget(self._global_overlay)  # index 1: 覆盖层

        # 默认显示对话区
        self._content_stack.setCurrentIndex(0)

        # ── 对话内容限宽居中：_chat_frame 矩形边框保持全宽填满 splitter，
        #    仅内容区（_content_stack：消息列表+输入区+覆盖层）限宽居中。
        #    wrapper 作为 _dock_splitter 的中间窗格与左右 dock 容器并列：
        #    dock 卡片展开时从 wrapper 借空间、可占满边框全宽；
        #    wrapper 内部 content_stack 按当前限宽档位动态居中留白。 ──
        self._chat_wrapper = QWidget(self._chat_frame)
        self._chat_wrapper.setObjectName("chatWrapper")
        self._chat_wrapper_layout = _ChatWidthLayout(self._chat_wrapper)
        self._chat_wrapper_layout.setContentsMargins(0, 0, 0, 0)
        self._chat_wrapper_layout.setSpacing(0)
        self._chat_wrapper_layout.addWidget(self._content_stack, 1)
        # 对话正文限宽居中后，两侧留白仍属于对话。相邻停靠区、工作台和侧栏独立处理。
        self._chat_wrapper.setAcceptDrops(True)
        self._chat_wrapper.installEventFilter(self)

        # dock_splitter: 左停靠区 | 内容区(wrapper) | 右停靠区
        if handoff is None:
            self._setup_global_docks(chat_frame_layout)
        else:
            handoff.docks(self, chat_frame_layout)

        # 使用 QSplitter 让左侧面板可拖拽
        from PyQt5.QtWidgets import QSplitter

        self._splitter = QSplitter(Qt.Horizontal, content_widget)
        self._splitter.addWidget(self._tab_frame)
        # 矩形边框（_chat_frame）保持全宽填满 splitter 右侧；
        # 内部对话内容限宽居中逻辑在 chat_frame 内的 _chat_wrapper 中处理
        self._splitter.addWidget(self._chat_frame)
        self._splitter.setStretchFactor(0, 0)  # 左面板不拉伸
        self._splitter.setStretchFactor(1, 1)  # 右侧内容区拉伸
        # handle 宽 4px：足够宽的拖拽热区确保交互稳定（Qt 中 1px handle
        # 配合 QSplitter::handle 样式表在某些版本下命中区域会被覆盖，
        # 导致拖拽不可靠）；由 _apply_theme_stylesheet 给它上 BORDER 颜色，
        # 形成清晰的"左边框线"视觉效果。
        self._splitter.setHandleWidth(4)
        self._splitter.setChildrenCollapsible(False)
        # ★ 把手双击 = 折叠/展开侧边栏（与标题栏按钮同语义）
        #   QSplitter 自带 handle 是内部 QSplitterHandle，无法直接 connect，
        #   用事件过滤器在 handle 上捕获 MouseButtonDblClick（splitter 自己的
        #   mouseDoubleClickEvent 在 handle 命中时不会到达，故必须过滤 handle）。
        _h = self._splitter.handle(1)
        if _h is not None:
            _h.setToolTip("拖动调整宽度，双击展开或收起侧边栏")
            _h.installEventFilter(self)
            self._splitter_left_handle = _h
        content_layout.addWidget(self._splitter)
        content_widget.setLayout(content_layout)
        if handoff is None:
            main_layout.addWidget(content_widget, 1)
        self.titleBar.raise_()
        self._chat_frame.installEventFilter(self)

        if handoff is not None:
            self._splitter.splitterMoved.connect(self._on_splitter_manually_moved)
            if self._tab_panel is not handoff.old["_tab_panel"]:
                self._connect_sidebar()
            self._mount_workbench_frame()
            return

        # 应用样式（使用 _apply_theme_stylesheet 以确保 objectName 选择器生效）
        self._apply_theme_stylesheet()
        # 壳已显示，但新挂入的 splitter 还没分到窗口宽度。先同步布局，
        # 再在首帧前按配置落位；不泵事件队列，避免启动流程重入。
        self._tab_panel.set_auto_collapse_suppressed(True)
        self._splitter.show()
        self._startup_sidebar_layout_pending = True
        if self.isVisible():
            self._finish_startup_sidebar_layout()
        QTimer.singleShot(0, self._restore_sidebar_collapsed)
        if self._splitter_corners is not None:
            from .servo_view import ServoView

            self._splitter_corners.dragStarted.connect(self._prepare_workbench_drag)
            self._splitter_corners.dragStarted.connect(self._global_bottom_container.prepare_dock_drag)
            self._splitter_corners.dragFinished.connect(ServoView.flush_splitter_resizes)
            self._splitter_corners.cornerDragChanged.connect(self._set_chat_splitter_drag)

        # 工作区页面宿主（Phase G）：插件 register_workspace_page 注册的主页面
        from .workspace_page_host import WorkspacePageHost

        self._workspace_page_host = WorkspacePageHost()
        self._workspace_page_host.attach_to(self)

        # 整窗系统设置宿主：系统设置卡显示时铺满整个窗口
        self._settings_fullwindow_host = _SettingsFullWindowHost(self)
        self._settings_fullwindow_host.sync_geometry()
        self._settings_fullwindow_active = False
        self._settings_fullwindow_card = None
        self._settings_fullwindow_sync_pending = False
        self._sync_plugin_titlebar_tabs()

    def _create_global_containers(self):
        from .cards.card_container import CardContainer
        from .cards.card_manager import (
            GLOBAL_WINDOW_ID,
            CardManager,
            ContainerType,
        )

        _card_mgr = CardManager.get_instance()
        _card_mgr.register_window(GLOBAL_WINDOW_ID)

        # 四向全局容器：上/下沿高度折叠，左/右沿宽度折叠（停靠区）
        self._global_top_container = CardContainer(ContainerType.TOP)
        self._global_top_container.setObjectName("globalCardContainer")
        # TOP 容器启用覆盖层模式：不再在 splitter 中展开，而是作为 QStackedWidget 覆盖层
        self._global_top_container.set_overlay_mode(True)
        self._global_bottom_container = CardContainer(ContainerType.BOTTOM)
        self._global_bottom_container.setObjectName("globalBottomContainer")
        self._global_left_container = CardContainer(ContainerType.LEFT)
        self._global_left_container.setObjectName("globalLeftContainer")
        for _c in (
            self._global_top_container,
            self._global_bottom_container,
            self._global_left_container,
        ):
            _c.bind_card_manager(_card_mgr, GLOBAL_WINDOW_ID)

        # 兼容别名：GlobalCardController 及旧代码通过 _global_card_container 访问 TOP 容器
        self._global_card_container = self._global_top_container
        # UIPluginRegistry 复用的鸭子类型属性（与 OpenAIChatToolWindow 对齐）
        self._card_manager = _card_mgr
        self._window_id = GLOBAL_WINDOW_ID
        self._top_card_container = self._global_top_container
        self._bottom_card_container = self._global_bottom_container
        self._left_card_container = self._global_left_container

        # 标记 LEFT/BOTTOM 为共存容器：各向区域可同时存在、互不关闭。
        # 覆盖层（TOP）通过 QStackedWidget 仅替换对话区，不影响 LEFT/BOTTOM。
        _card_mgr.mark_coexist_containers(
            GLOBAL_WINDOW_ID,
            frozenset({ContainerType.LEFT, ContainerType.BOTTOM}),
        )

    def _setup_global_docks(self, chat_frame_layout):
        from PyQt5.QtWidgets import QSplitter as _DockSplitter

        from .cards.card_manager import GLOBAL_WINDOW_ID, ContainerType

        self._dock_splitter = _DockSplitter(Qt.Horizontal, self._chat_frame)
        self._dock_splitter.setObjectName("dockSplitter")

        # 中间对话列：纵向 splitter 包 [对话区(wrapper) | 下停靠区]，
        # 使下插槽与对话区域同列，不再横跨左侧/右侧停靠区下方。
        self._chat_vsplitter = _DockSplitter(Qt.Vertical, self._chat_frame)
        self._chat_vsplitter.setObjectName("chatVsplitter")
        self._chat_vsplitter.addWidget(self._chat_wrapper)
        self._chat_vsplitter.addWidget(self._global_bottom_container)
        self._chat_vsplitter.setStretchFactor(0, 1)  # 对话区吃掉多余高度
        self._chat_vsplitter.setStretchFactor(1, 0)  # 下停靠区不随窗口拉伸
        self._chat_vsplitter.setHandleWidth(6)
        # 折叠依赖轴向 max=0 约束而非用户拖拽收起，禁止拖拽塌陷
        self._chat_vsplitter.setChildrenCollapsible(False)
        # 下插槽分割线补绘：handle 位于 chat_frame 布局边距内，两侧会留白，
        # 由覆盖 chat_frame 全宽的补绘层补齐（跟随 handle y / hover 色）。
        self._bottom_slot_divider = _BottomSlotDivider(self._chat_frame)
        self._bottom_slot_handle = self._chat_vsplitter.handle(1)
        if self._bottom_slot_handle is not None:
            self._bottom_slot_handle.installEventFilter(self)
            self._bottom_slot_divider._hot_source = self._bottom_slot_handle
        self._chat_vsplitter.splitterMoved.connect(self._sync_bottom_slot_divider)

        # 堆叠卡容器（Phase G）：与单卡 CardContainer 并行挂于同侧停靠区下方。
        # LEFT/RIGHT 侧用 wrapper（QVBoxLayout）包裹 [单卡容器, 堆叠容器]，
        # wrapper 作为宿主 splitter 直接子项——dock mode 协议依赖 CardContainer
        # 为 splitter 直接子项，故经 wrapper 承载二者（_splitter_index 兼容之）。
        from .cards.card_stack_container import CardStackContainer

        self._global_left_stack = CardStackContainer(self._tab_frame)
        self._global_left_stack.setObjectName("globalLeftStack")

        # 停靠区侧 wrapper：默认收起，子控件 visibility 联动 wrapper 与 splitter 大小
        # （避免无卡片时 splitter 均分空间显示空白 splitter handle）
        # ★ left 卡片宿主已从对话区 dock_splitter 迁到侧边栏内部 sidebarSplitter：
        #   卡片嵌在 #tabFrame 右侧、TabPanel 右侧，视觉上从侧边栏长出（产品确认形态）。
        #   伙伴窗格联动：卡片打开时 TabPanel 收到收起宽（_COLLAPSED_PANEL_WIDTH），
        #   卡片关闭时恢复打开前宽度。
        self._global_left_wrapper = _DockSideWrapper(
            self._global_left_container, self._global_left_stack, self._tab_frame
        )
        self._global_left_wrapper.setObjectName("globalLeftWrapper")
        self._global_left_stack.set_container_context(GLOBAL_WINDOW_ID, ContainerType.LEFT)
        self._global_left_container.set_stack_sibling(self._global_left_stack)

        self._sidebar_splitter.addWidget(self._global_left_wrapper)
        self._sidebar_splitter.setStretchFactor(1, 1)  # 卡片区吸收多余宽度
        self._sidebar_splitter.setStretchFactor(0, 0)  # TabPanel 不随宽度拉伸
        self._global_left_wrapper.set_partner_pane(self._tab_panel, collapsed_size=_COLLAPSED_PANEL_WIDTH)
        # wrapper 关联 splitter：联动 setSizes 维持收起态 + 伙伴窗格让位
        _sidebar_idx = self._sidebar_splitter.indexOf(self._global_left_wrapper)
        self._global_left_wrapper.attach_to_splitter(self._sidebar_splitter, _sidebar_idx)
        self._sidebar_splitter.splitterMoved.connect(self._remember_left_card_width)
        # 卡片显隐 → 宿主编排（tabFrame 加宽/缩回、对话区让位、TabPanel 收起态）
        self._global_left_wrapper.expandedChanged.connect(self._on_left_card_area_toggled)

        # dock_splitter：left 停靠区迁走后仅剩对话列一个窗格。
        # 保留该对象（外部按 objectName "dockSplitter" 探测 Tab 模式，见
        # main_widget.resizeEvent / test_card_container_priority），
        # 但不再承载左卡片区；handle 相应消失。
        self._dock_splitter.addWidget(self._chat_vsplitter)
        self._dock_splitter.setStretchFactor(0, 1)  # 对话列吃掉全部空间
        self._dock_splitter.setHandleWidth(6)
        # 折叠依赖轴向 max=0 约束而非用户拖拽收起，禁止拖拽塌陷
        self._dock_splitter.setChildrenCollapsible(False)
        # ── full 容器卡片标题栏 tab（替代原 ReplaceTabBar）──
        # full 卡片（UI 插件 full 卡 + 内置全局卡）打开时在标题栏 tab 区显示
        # （带 × 关闭钮，见 _on_card_visibility_changed）。这里仅订阅显隐事件。
        from ..dependencies import base_events, event_bus

        # Qt 对象可能先于 Python 引用销毁，直接 deleteLater 也应立即退订。
        bus = event_bus()
        owner = weakref.ref(self)

        def unsubscribe_window_events():
            if (window := owner()) is not None:
                bus.unsubscribe(base_events.EV_CARD_VISIBILITY_CHANGED, window._on_card_visibility_changed)
                bus.unsubscribe(base_events.EV_TEAM_MEMBERSHIP_CHANGED, window._queue_team_membership_changed)
                bus.unsubscribe(base_events.EV_COMPOSER_ENTRIES_CHANGED, window._drawer_entries_changed)
                bus.unsubscribe(base_events.EV_SESSION_BOUND, window._on_session_bound)

        self._unsubscribe_window_events = unsubscribe_window_events
        self.destroyed.connect(unsubscribe_window_events)
        bus.subscribe(base_events.EV_CARD_VISIBILITY_CHANGED, self._on_card_visibility_changed)
        self.teamMembershipChanged.connect(self._on_team_membership_changed)
        bus.subscribe(base_events.EV_TEAM_MEMBERSHIP_CHANGED, self._queue_team_membership_changed)

        chat_frame_layout.addWidget(self._dock_splitter, 1)

        # 全局容器启用停靠模式
        self._global_left_container.enable_dock_mode(self._sidebar_splitter, host_animates=True)
        # TOP 容器处于覆盖层模式，不启用 dock mode
        self._global_bottom_container.enable_dock_mode(self._chat_vsplitter)

        # ── 覆盖层状态切换 ──
        self._global_top_container.overlayStateChanged.connect(self._on_overlay_state_changed)

    def _connect_sidebar(self):
        self._tab_panel.tabSelected.connect(self._on_tab_selected)
        self._tab_panel.tabCloseRequested.connect(self._on_tab_close_requested)
        self._tab_panel.tabBranchRequested.connect(self._on_tab_branch_requested)
        self._tab_panel.tabSwitchSessionRequested.connect(self._on_tab_switch_session_requested)
        self._tab_panel.newTabRequested.connect(self._on_new_tab_requested)
        self._tab_panel.newTempTabRequested.connect(lambda: self._on_new_tab_requested(temp_scope=True))
        self._tab_panel.sidebarToggled.connect(self._on_sidebar_toggled)
        self._tab_panel.teamMembersChanged.connect(self._sync_team_tray)
        self._tab_panel.teamCloseRequested.connect(self._on_team_close_requested)
        self._tab_panel.teamAddMemberRequested.connect(self._on_team_add_member_requested)
        self._tab_panel.teamNewTaskRequested.connect(self._on_team_new_task_requested)
        # 工作区树模式：在项目 + 工作树下新建对话页 / 打开历史会话
        self._tab_panel.newSessionInWorkspaceRequested.connect(self._on_new_session_in_workspace)
        self._tab_panel.openSessionRecordRequested.connect(self._on_open_session_record)
        # 工作区树「工作区」标题行 + → 新建项目（选文件夹流程）
        self._tab_panel.newProjectRequested.connect(self._on_new_project_requested)
        # 让系统先结束拖放，再进入新建项目的模态事件循环。
        self._tab_panel.projectFoldersDropped.connect(self._on_new_project_requested, Qt.QueuedConnection)

    def _setup_signals(self):
        self._connect_sidebar()
        self.activeTabChanged.connect(self._on_active_tab_changed)
        from ..dependencies import base_events, event_bus

        event_bus().subscribe(base_events.EV_COMPOSER_ENTRIES_CHANGED, self._drawer_entries_changed)
        event_bus().subscribe(base_events.EV_SESSION_BOUND, self._on_session_bound)
        # Tab 增删后同步工作区树（会话归属/历史列表会变）
        self.tabCountChanged.connect(self._on_tab_count_changed_for_tree)
        # 用户手动拖拽 splitter 把手 → 折叠是用户主动，不标记挤压，
        # 关闭卡片/空间恢复时不得自动展开（尊重手动意图）
        if hasattr(self, "_splitter"):
            self._splitter.splitterMoved.connect(self._on_splitter_manually_moved)

        # 应用焦点变化 → 主题音乐失焦暂停（所有平台）
        _app_inst = QApplication.instance()
        if _app_inst is not None:
            _app_inst.applicationStateChanged.connect(self._on_application_focus_changed)
        # 系统设置和个人菜单修改同一个配置项，所有主窗口同步应用。
        from ..dispatch import watch_setting

        watch_setting(base_settings().window_always_on_top, self._on_topmost_changed)
        if _IS_MAC and _app_inst is not None:
            _app_inst.applicationStateChanged.connect(self._on_app_state_changed)

        # 对话区限宽档位变更（设置-外观）→ 立即重算 wrapper margins，
        # 无需等窗口 resize；同时通知已存在的消息卡按新宽度重新折行。
        try:
            base_settings().ui_chat_width.valueChanged.connect(self._on_chat_width_changed)
        except Exception:
            pass

        # 活动会话条：侧栏 tab 列表数据源 = ConversationService 活动表（替代「已打开的标签页」）
        self._init_activity_strip()

    def _on_chat_width_changed(self, *_args):
        """限宽档位变化 → 重算对话区/覆盖层留白 + 消息卡宽度"""
        # 先保护正文，再改变留白；守卫启动的收尾定时器会按最终宽度分帧同步。
        # 此处不能直接同步：它会提前清除守卫，漏掉 Qt 延迟投递的布局变化。
        self._guard_windows_resize_settle()
        self._sync_chat_wrapper_width()

    # ── 侧边栏内 left 卡片区：宿主编排（frame 加宽 / TabPanel 折叠态 / 对话区让位） ──

    def _remember_left_card_width(self) -> None:
        """只采纳用户拖动内外把手的宽度，不把挤压或切会话时的中间帧写入记忆。"""
        wrapper = self._global_left_wrapper
        if wrapper._host_animating or wrapper.width() < _LEFT_CARD_MIN_VISIBLE_WIDTH:
            return
        if self._global_left_stack.isVisible():
            wrapper._expanded_width = wrapper.width()
        self._global_left_container._on_dock_splitter_moved()

    def _left_card_area_active(self) -> bool:
        """left 卡片区当前是否已展开（wrapper 有可见意图）"""
        wrapper = getattr(self, "_global_left_wrapper", None)
        if wrapper is None:
            return False
        return _DockSideWrapper._child_visible_intent(wrapper._primary) or _DockSideWrapper._child_visible_intent(
            wrapper._stack
        )

    def _left_card_frame_extra(self) -> int:
        """卡片区占用的 frame 额外宽度（0 = 未展开）

        取值口径与 wrapper 槽位一致（splitter sizes），无槽位时回落到记忆/默认宽。
        """
        wrapper = getattr(self, "_global_left_wrapper", None)
        sp = getattr(self, "_sidebar_splitter", None)
        if wrapper is None or sp is None:
            return 0
        try:
            sizes = sp.sizes()
            idx = sp.indexOf(wrapper)
            if 0 <= idx < len(sizes) and sizes[idx] > 0:
                return sizes[idx]
        except Exception:
            pass
        return getattr(wrapper, "_expanded_width", 0) or 0

    def _on_left_card_area_toggled(self, expanded: bool) -> None:
        """left 卡片区展开/收起 → 编排 #tabFrame 宽度 + TabPanel 折叠态

        产品语义（已确认）：
        - 卡片打开：TabPanel 让位收窄到收起宽（46px 图标条），卡片区展开，
          #tabFrame 整体加宽（TabPanel + 卡片），对话区被挤窄；
        - 卡片关闭：卡片区收 0，TabPanel 恢复打开前宽度，#tabFrame 缩回，
          对话区回收空间。

        关键时序：本回调由 _DockSideWrapper 在**改内部分配之前**同步调用，
        此处先把 TabPanel 的 _collapsed/_collapsed_by_squeeze 置好（静默，
        不发信号），随后伙伴窗格收窄时 TabPanel.resizeEvent 不会再 emit
        sidebarToggled → 阻断「收窄 → 宿主把 frame 压到 60px → 卡片被挤没」回路。
        """
        if not hasattr(self, "_tab_frame") or not hasattr(self, "_splitter"):
            return
        panel = getattr(self, "_tab_panel", None)
        if panel is None:
            return
        sizes = self._splitter.sizes()
        if not sizes:
            return
        # 开合会改 #tabFrame 宽度 → 对话区 resize。全程抑制卡片 resize 预览，
        # 正文保持原样不切占位框；收尾再交 settle 守卫兜住随后排入的异步
        # LayoutRequest（当拍解抑制后仍可能有一拍 resize 把正文换成占位）。
        self._set_windows_resize_preview_suppressed(True)
        self._guard_windows_resize_settle()
        # 延迟到布局分配完成后再判定按钮让位：本回调在 _DockSideWrapper 改内部
        # 分配之前同步执行，当场读卡片几何拿到的是旧值。
        QTimer.singleShot(0, self._sync_mac_sidebar_toggle_visibility)
        tab_w = sizes[0]
        sidebar = getattr(self, "_sidebar_anim", None)
        if sidebar is not None and sidebar.state() == QVariantAnimation.Running:
            # 插件接管同一分隔条。保留用户点击的终态，卡片动画从当前几何续接；
            # 直接调用侧栏收尾会先跳到终点，还可能再次触发挤压恢复。
            sidebar.stop()
            panel._collapsed = self._sidebar_anim_collapsing
            tab_w = self._sidebar_anim_target_width
            self._finish_splitter_idle()

        self._set_left_card_minimum(False)
        if expanded:
            # 1) 记忆 TabPanel 当前宽度（关闭时恢复），并按收起态静默落位。
            #    ★ 同时记忆打开前的折叠态：卡片打开前侧边栏本就是折叠的（用户
            #      此前手动收起），关闭卡片后必须回到折叠态，不能无条件展开
            #      （否则「折叠态 → 开插件 → 关插件」会意外变成展开态）。
            self._left_card_prev_collapsed = bool(panel._collapsed)
            wrapper = getattr(self, "_global_left_wrapper", None)
            if not panel._collapsed and not getattr(wrapper, "_host_animating", False):
                self._left_card_saved_panel_frame_w = max(
                    tab_w, max(_EXPANDED_MIN_FRAME_WIDTH, _DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X)
                )
            panel._collapsed = True
            panel._collapsed_by_squeeze = False  # 卡片让位属程序行为，非挤压
            panel._left_card_present = True  # 占位期禁用面板宽度自治（防坍缩）
            panel.sync_collapsed_ui()
            # 与首帧排版共用目标宽度。此时 splitter 仍受旧 frame 限制，不读临时槽宽。
            card_w = wrapper.preferred_width() if wrapper is not None else _DockSideWrapper.DEFAULT_EXPANDED_WIDTH
            # 仅在并排布局放不下时临时收起工作台，插件关闭后再恢复。
            sizes = self._splitter.sizes()
            wb_width = _workbench_split_width(self, sizes)
            needed = _COLLAPSED_PANEL_WIDTH + _FRAME_PADDING_X + card_w + _MIN_CHAT_WIDTH
            if wb_width and sum(sizes) - wb_width < needed:
                self._collapse_workbench_by_squeeze()
            target = self._left_card_frame_target(card_w)
            # ★ 槽位→frame 换算补偿（+4）：_FRAME_PADDING_X(4) 已含 QSS
            #   margin-left；卡片态下内层还有 splitter handle(4) 未计——不补偿
            #   时卡片槽每次重开被压缩 4px（连续切页会逐轮递减，表现为
            #   「切页往返后卡片宽度越来越窄」）。
            target += _CARD_SLOT_CHROME_EXTRA
            # 3) 放宽 frame max（允许加宽）后逐帧过渡（侧滑展开）
            self._tab_frame.setMaximumWidth(max(_tab_frame_max_expanded(), target))
            self._animate_left_card_width(target, panel_to=_COLLAPSED_PANEL_WIDTH)
        else:
            # 1) TabPanel 恢复打开前的状态：折叠前是收起态就回收起态，
            #    展开态才恢复打开前的宽度（否则会意外把用户收起的侧边栏撑开）。
            #    ★ 例外：占位期用户拖内部分隔条把面板拉开了（宽度越过展开线、
            #      _collapsed 已被形态自治置 False），这是明确意图——此时不得
            #      再按打开前的折叠态收回去，改为按用户拖出的实际宽度落位。
            prev_collapsed = bool(getattr(self, "_left_card_prev_collapsed", False))
            self._left_card_prev_collapsed = False
            panel._left_card_present = False  # 卡片已退场：恢复面板宽度自治
            user_widened = not panel._collapsed and prev_collapsed
            panel._collapsed = prev_collapsed and not user_widened
            panel._collapsed_by_squeeze = False
            panel.sync_collapsed_ui()
            if panel._collapsed:
                target = panel._collapsed_min_width + _FRAME_PADDING_X
            elif user_widened:
                # 用户拖出的宽度即目标（下限保证不骑折叠线）
                _min_expand_w = max(_EXPANDED_MIN_FRAME_WIDTH, _DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X)
                cur_panel_w = 0
                sp = getattr(self, "_sidebar_splitter", None)
                if sp is not None:
                    sizes_in = sp.sizes()
                    tab_idx = sp.indexOf(panel)
                    if 0 <= tab_idx < len(sizes_in):
                        cur_panel_w = sizes_in[tab_idx]
                target = max(_min_expand_w, cur_panel_w + _FRAME_PADDING_X)
                self._saved_panel_frame_width = target
            else:
                target = getattr(self, "_left_card_saved_panel_frame_w", 0) or max(
                    _EXPANDED_MIN_FRAME_WIDTH, _DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X
                )
                # ★ 全局统一宽度（2026-11-02）：恢复基准以全局 saved 优先——
                #   所有页共享同一宽度真源，无 per-tab 读取；卡片打开期记忆的
                #   无卡宽兜底（saved 缺省时保持旧回落行为）。
                if int(getattr(self, "_saved_panel_frame_width", 0) or 0) > 0:
                    target = max(_EXPANDED_MIN_FRAME_WIDTH, int(self._saved_panel_frame_width))
            # 2) 收回 frame max（回到无卡片时的无上限）后逐帧收窄
            self._tab_frame.setMaximumWidth(_PANEL_WIDTH_UNBOUNDED)
            # 卡片关闭空间回收：卡片打开时挤压协调收的工作台，放得下则重开
            # （规则 2 反向；growth_required=False：布局性恢复，窗口总宽未变）。
            # ★ 先记账再动画：瞬时路径（无动效）会在动画调用内同步走完收尾。
            self._left_card_pending_wb_restore = bool(getattr(self, "_wb_collapsed_by_squeeze", False))
            # 内层 TabPanel 槽宽同步插值到恢复宽，卡片区槽位逐帧取剩余收到 0；
            # 不同步插值时多出的宽度会被 QSplitter 全分给 TabPanel（列表跳一下）。
            self._animate_left_card_width(target, panel_to=max(0, target - _FRAME_PADDING_X))

    def _animate_left_card_width(self, target: int, panel_to: int) -> None:
        """把 #tabFrame 宽与内层 TabPanel 槽宽按同一条进度过渡到终值（侧滑观感）

        两个 splitter 必须同步插值：内层 sidebarSplitter 铺满 #tabFrame，任一
        时刻都是 panel_w + 卡片区槽位 = frame_w − padding。只插值外层时，多出/
        缺少的空间会被 QSplitter 全分给剩余可见窗格——关闭方向卡片区已 hide，
        TabPanel 会先被拉宽再弹回（列表可见地跳一下）。

        预览抑制与 settle 守卫由调用方负责（见 _on_left_card_area_toggled）。
        """
        panel = getattr(self, "_tab_panel", None)
        wrapper = getattr(self, "_global_left_wrapper", None)
        try:
            sizes = self._splitter.sizes()
        except Exception:
            sizes = []
        start_w = sizes[0] if sizes else self.width()
        panel_from = 0
        sp = getattr(self, "_sidebar_splitter", None)
        if sp is not None and panel is not None:
            try:
                inner = sp.sizes()
                p_idx = sp.indexOf(panel)
                if 0 <= p_idx < len(inner):
                    panel_from = inner[p_idx]
            except RuntimeError:
                pass
        self._left_card_anim_frame_from = int(start_w)
        self._left_card_anim_frame_to = int(target)
        self._left_card_anim_panel_from = int(panel_from)
        self._left_card_anim_panel_to = int(panel_to)
        anim = self._left_card_anim
        if anim is None:
            anim = QVariantAnimation(self)
            anim.valueChanged.connect(self._on_left_card_anim_value)
            anim.finished.connect(self._on_left_card_anim_finished)
            self._left_card_anim = anim
        anim.stop()
        # 侧栏原先很宽时，展开卡片也可能让外框变窄。方向和行程都看卡片槽位。
        slot_from = max(0, start_w - panel_from - _FRAME_PADDING_X - _CARD_SLOT_CHROME_EXTRA)
        slot_to = max(0, target - panel_to - _FRAME_PADDING_X - _CARD_SLOT_CHROME_EXTRA)
        expanding = slot_to > 0
        # 瞬时路径（系统「减少动态效果」/ 两端几乎重合）：完全交回 wrapper 自行
        # 落位（与改动前一致），只做主窗口几何 + 收尾。
        if not Animations.motion_enabled() or (
            abs(start_w - target) < 3 and abs(panel_from - panel_to) < 3
        ):
            self._apply_left_card_geometry(target, panel_to)
            self._finish_left_card_toggle()
            return
        # 动画期摘掉内容最小宽 + 挂起 TabPanel 形态自治（中间宽度既不算折叠
        # 也不算展开，不抑制会被 resizeEvent 误判成用户拖拽而自动折叠）；
        # 同时让 wrapper 停手：内层分配改由本节拍逐帧驱动。
        if wrapper is not None:
            wrapper.set_min_hint_disabled(True)
            wrapper._host_animating = True
            wrapper.set_reveal_width(slot_to)
        if panel is not None:
            panel.set_animating(True, reveal_width=max(panel_from, panel_to))
        # 避免旧时间轴在更改时长时同步触发一次错误的 splitter 重排。
        with QSignalBlocker(anim):
            # 行程达到两张标准卡宽才使用完整时长，窄卡和中途反向按剩余距离缩短。
            distance = max(abs(slot_to - slot_from), abs(start_w - target), abs(panel_from - panel_to))
            fraction = min(1.0, distance / (2 * _DockSideWrapper.DEFAULT_EXPANDED_WIDTH))
            limit = Animations.ENTER_MS if expanding else Animations.EXIT_MS
            anim.setDuration(round(Animations.PRESS_MS + fraction * (limit - Animations.PRESS_MS)))
            anim.setEasingCurve(QEasingCurve(Animations.EASE_ENTER if expanding else Animations.EASE_EXIT))
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setCurrentTime(0)
        # 复用动画时第 0 帧可能没有 valueChanged。先覆盖内层 splitter
        # 在卡片隐藏期间记住的旧比例，避免首帧先变窄、下一拍又反弹。
        self._apply_left_card_geometry(start_w, panel_from)
        anim.start()

    def _on_left_card_anim_value(self, value) -> None:
        """动画每帧：按进度同时插值外层帧宽与内层 TabPanel 槽宽"""
        p = max(0.0, min(1.0, float(value)))
        f0 = self._left_card_anim_frame_from
        f1 = self._left_card_anim_frame_to
        p0 = self._left_card_anim_panel_from
        p1 = self._left_card_anim_panel_to
        self._apply_left_card_geometry(int(round(f0 + (f1 - f0) * p)), int(round(p0 + (p1 - p0) * p)))

    def _apply_left_card_geometry(self, frame_w: int, panel_w: int) -> None:
        """外层帧宽 + 内层 [TabPanel panel_w, 卡片区取剩余] 一次落位（几何自洽）"""
        self._splitter.setSizes(self._splitter_sizes_with_left(frame_w))
        sp = getattr(self, "_sidebar_splitter", None)
        panel = getattr(self, "_tab_panel", None)
        wrapper = getattr(self, "_global_left_wrapper", None)
        if sp is None or panel is None or wrapper is None:
            return
        try:
            sizes = sp.sizes()
            p_idx = sp.indexOf(panel)
            w_idx = sp.indexOf(wrapper)
        except RuntimeError:
            return
        if p_idx < 0 or w_idx < 0 or len(sizes) < 2:
            return
        panel_w = max(0, min(int(panel_w), frame_w - _FRAME_PADDING_X))
        sizes[p_idx] = panel_w
        sizes[w_idx] = max(0, frame_w - panel_w - _FRAME_PADDING_X)
        sp.setSizes(sizes)
        # setSizes 不发 splitterMoved；须在内层窗格落位后按本帧几何裁剪标题栏。
        if _IS_MAC and getattr(self.titleBar, "sidebar_pages", False):
            self._sync_mac_sidebar_controls()

    def _on_left_card_anim_finished(self) -> None:
        """动画收尾：精确落位到终值后走统一收尾"""
        self._on_left_card_anim_value(1.0)
        self._finish_left_card_toggle()

    def _finish_left_card_toggle(self) -> None:
        """开合收尾：恢复 wrapper/TabPanel 自治 + 解抑制 + 交 settle 守卫"""
        panel = getattr(self, "_tab_panel", None)
        if panel is not None:
            panel.set_animating(False)
        wrapper = getattr(self, "_global_left_wrapper", None)
        if wrapper is not None:
            wrapper.set_reveal_width(0)
            wrapper.set_min_hint_disabled(False)
            wrapper._host_animating = False
            # 关闭方向：wrapper 延到动画结束才 hide（动画期间它要占住内层窗格，
            # 否则让出的宽度会全被 TabPanel 吃掉）
            if getattr(wrapper, "_pending_host_hide", False):
                wrapper._pending_host_hide = False
                wrapper.hide()
        # 卡片区宽度变化会改 frame 上限，同步一次（拖拽增量全部给卡片）
        self._sync_tab_frame_cap()
        self._set_left_card_minimum(panel._left_card_present)
        # 若本回调又同步启动了新动画（反向开合），交由其收尾解锁
        if self._left_card_anim is None or self._left_card_anim.state() != QVariantAnimation.Running:
            # 先解抑制，再把随后排入的异步 LayoutRequest 交给 settle 守卫：
            # 否则下一拍 resize 仍会把正文换成占位框（右栏收起实测出现空帧）。
            self._set_windows_resize_preview_suppressed(False)
            self._guard_windows_resize_settle()
        if self._left_card_pending_wb_restore:
            self._left_card_pending_wb_restore = False
            self._maybe_restore_workbench_after_squeeze(growth_required=False)


    def _left_card_frame_target(self, card_w: int) -> int:
        """卡片打开时的 frame 目标宽：TabPanel 收起宽 + 卡片宽（含 padding）

        上限为窗口总宽减去并排工作台占宽和主区域最小宽。
        ★ 工作台让位后仍放不下理想宽时，保卡片最小可用宽
        （_LEFT_CARD_MIN_VISIBLE_WIDTH，否则卡片区被钳到接近 0、内容挤成
        竖条不可读），聊天区允许暂时低于理想宽但不低于绝对下限。
        """
        base = _COLLAPSED_PANEL_WIDTH + _FRAME_PADDING_X
        target = base + max(0, card_w)
        try:
            sizes = self._splitter.sizes()
            total = sum(sizes) if sizes else self.width()
            free = total - _workbench_split_width(self, sizes)
            cap = max(base + _LEFT_CARD_MIN_VISIBLE_WIDTH, free - _MIN_CHAT_WIDTH)
            if free - _CHAT_ABSOLUTE_MIN_WIDTH < cap:
                cap = max(base, free - _CHAT_ABSOLUTE_MIN_WIDTH)
            target = min(target, cap)
        except Exception:
            pass
        return target

    def _set_left_card_minimum(self, active: bool) -> None:
        """两层分隔条分别保护插件和整个左栏。开合动画期间允许槽位经过零宽。"""
        card = _LEFT_CARD_MIN_VISIBLE_WIDTH if active else 0
        rail = self._tab_panel._collapsed_min_width + _FRAME_PADDING_X
        handle = self._sidebar_splitter.handleWidth() if active else 0
        self._global_left_wrapper.setMinimumWidth(card)
        self._tab_frame.setMinimumWidth(rail + handle + card)

    def _sync_tab_frame_cap(self) -> None:
        """同步 #tabFrame 的 maximumWidth：卡片打开时放宽，关闭时回到静态上限

        拖主 splitter 时卡片区可被拖宽，frame 上限须同步放开，否则被钳住。
        上限 = TabPanel 最大内容宽 + 卡片当前槽位 + padding。
        """
        frame = getattr(self, "_tab_frame", None)
        if frame is None:
            return
        if not self._left_card_area_active():
            # 无卡片：不设上限（手动拖拽可自由拉宽，把对话区压到任意窄）
            frame.setMaximumWidth(_PANEL_WIDTH_UNBOUNDED)
            return
        card_w = self._left_card_frame_extra() or _DockSideWrapper.DEFAULT_EXPANDED_WIDTH
        frame.setMaximumWidth(_tab_frame_max_expanded(card_w))

    # ── 侧边栏收起/展开（宽度平滑动画） ──

    def _on_sidebar_toggled(self, collapsed: bool, animate: bool = True, *, auto: bool = False):
        """侧边栏收起/展开：通过 splitter 平滑动画调整面板宽度

        Args:
            collapsed: True=收起 False=展开
            animate: 是否走宽度动画（启动恢复配置时传 False 瞬时切换）
            auto: 布局自动折叠/恢复（保留自动折叠标记；用户操作清标记）
        """
        if not auto:
            self._sidebar_auto_collapsed_by_workbench = False
        # 展开按钮和双击分隔条都按请求的目标落位。点插件自身的关闭按钮
        # 仍恢复打开前的状态。只处理当前左侧停靠的卡片，保留弹出窗口。
        if self._tab_panel._left_card_present or self._left_card_area_active():
            from .cards.card_manager import ContainerType

            self._left_card_prev_collapsed = collapsed
            for cid in self._card_manager.get_visible_cards(self._window_id, ContainerType.LEFT):
                self._card_manager.hide_card(cid, self._window_id)
            return
        if self._global_left_wrapper._pending_host_hide:
            # 退场途中再点一次，重定向同一段动画，禁止把残留插件宽度存成列表宽度。
            self._left_card_prev_collapsed = collapsed
            self._on_left_card_area_toggled(False)
            return
        sizes = self._splitter.sizes()
        total_w = sum(sizes) if sizes else self.width()
        cur_w = sizes[0] if sizes else (self._tab_frame.width() if hasattr(self, "_tab_frame") else 250)

        anim = getattr(self, "_sidebar_anim", None)
        in_flight = anim is not None and anim.state() == QVariantAnimation.Running
        if collapsed:
            # 动画逐帧归还借宽，瞬切则直接清除记录。
            target_w = self._tab_panel._collapsed_min_width + _FRAME_PADDING_X
            if not animate or abs(cur_w - target_w) < 3:
                self._wb_yielded_width = None
            # 记录挤压折叠基准窗口总宽：自动展开需窗口比此刻更宽（相对增长），
            # 避免"折叠瞬间绝对空间恰满足→立刻弹回"（见 _maybe_auto_expand_after_squeeze）
            self._squeeze_total_width = total_w
            # 收起前保存当前宽度（供展开时恢复）
            if sizes and not in_flight:
                cur_frame_w = sizes[0]
                # 挤压折叠场景：resizeEvent 自动折叠时宽度已被压到折叠线
                # （panel._auto_collapse_width 是 **content 宽** → 换算到 frame 域）
                # 以下，此刻保存的"当前宽度"只剩窄条，点击展开只能恢复窄条。
                # 此时改用常规展开宽度（固定默认 _DEFAULT_PANEL_WIDTH）作为恢复
                # 目标，保证展开后可读；用户手动折叠时宽度正常，照常保存实际宽度。
                # ★ saved 单调不减：窄条折叠不得降级用户此前拖出的更大意图宽
                #   （实测 414 被压窄后折叠 → saved 被打成 201 → 切页恢复全失效）。
                #   prev_saved 已是 frame 域，保留时不得重复 +_FRAME_PADDING_X。
                if cur_frame_w < self._tab_panel._auto_collapse_width + _FRAME_PADDING_X:
                    _prev_saved = int(getattr(self, "_saved_panel_frame_width", 0) or 0)
                    if _prev_saved > cur_frame_w:
                        self._saved_panel_frame_width = _prev_saved
                    else:
                        self._saved_panel_frame_width = max(
                            _DEFAULT_PANEL_WIDTH, _EXPANDED_MIN_CONTENT_WIDTH
                        ) + _FRAME_PADDING_X
                else:
                    self._saved_panel_frame_width = cur_frame_w
                logger.debug(
                    f"[TSW] 折叠存意图 cur_frame_w={sizes[0]} saved->{self._saved_panel_frame_width}"
                )
        else:
            # 恢复用户拖出的宽度；挤压留下的窄宽无法稳定展开，才回退到默认值。
            target_w = getattr(self, "_saved_panel_frame_width", _DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X)
            if target_w <= _EXPANDED_MIN_FRAME_WIDTH + _HYSTERESIS_WIDTH:
                target_w = _DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X
            # 拖拽把手拉开的场景（当前宽度已远超收起最小宽度，说明用户
            # 手动拖到位）：保持用户拖出的宽度，不覆盖为保存值。
            # 按钮点击展开时 cur_w == 收起宽度(60)，不满足此条件。
            if not in_flight and cur_w > self._tab_panel._collapsed_min_width + _FRAME_PADDING_X + _HYSTERESIS_WIDTH:
                target_w = cur_w
            elif not in_flight and cur_w >= target_w - 4:
                target_w = cur_w
            # 手动重开先压缩工作台，压到下限仍放不下才暂收。保留会话显隐和页签，
            # 用户收回左栏或把窗口拉宽后，工作台可以原位恢复。
            if self.is_workbench_visible() and not self.is_workbench_fullscreen():
                from .workbench_panel import PANEL_WIDTH_MIN

                if not auto and total_w - target_w < _MIN_CHAT_WIDTH + PANEL_WIDTH_MIN + 14:
                    self._collapse_workbench_by_squeeze()
                elif self._wb_yielded_width is None:
                    # setSizes 可能同步触发第二次展开回调，保留首次算出的借宽。
                    self._wb_yielded_width = self._workbench_width_for_sidebar_reopen(total_w, target_w)

        if in_flight:
            # 常规往返沿当前时间线倒放，保留宽度、已走时间和用户原先拖出的展开宽。
            forward = anim.endValue() == target_w
            backward = anim.startValue() == target_w
            self._sidebar_anim_target_width = target_w
            self._sidebar_anim_collapsing = collapsed
            self._sidebar_anim_ui_switched = collapsed
            if animate and Animations.motion_enabled() and (forward or backward):
                anim.setDirection(anim.Forward if forward else anim.Backward)
                return
            anim.stop()
            if not animate or abs(cur_w - target_w) < 3:
                self._on_sidebar_anim_finished()
                return
        if not animate:
            # 启动恢复等瞬时路径：直接 setSizes
            self._splitter.setSizes(self._splitter_sizes_with_left(target_w))
            _wb_vis = getattr(self, "is_workbench_visible", None)
            _wb_full = getattr(self, "is_workbench_fullscreen", None)
            if collapsed and callable(_wb_vis) and _wb_vis() and not (callable(_wb_full) and _wb_full()):
                self._set_wb_width_now(self._workbench_target_width())
            return

        # 平滑动画过渡
        if abs(cur_w - target_w) < 3:
            # 距离过近（如拖拽已到位）：瞬时落位，省一次空动画
            self._splitter.setSizes(self._splitter_sizes_with_left(target_w))
            if hasattr(self, "_tab_panel"):
                self._tab_panel.sync_collapsed_ui()
            return

        # 平滑动画过渡
        self._start_sidebar_anim(cur_w, target_w, collapsing=collapsed)

    def _start_sidebar_anim(self, start_w: int, end_w: int, collapsing: bool):
        """启动侧边栏宽度动画（时长/曲线走全局 token，按方向分离）"""
        # 卡片区开合动画与侧栏动画同抢主 splitter 的 sizes：先把前者就地收尾
        # （含 wrapper 挂起标志/延后 hide 清理），否则两者逐帧互盖。
        if self._left_card_anim is not None and self._left_card_anim.state() == QVariantAnimation.Running:
            self._left_card_anim.stop()
            self._on_left_card_anim_finished()
        # ── #31 中间对话区原样实时显示：不再冻结 _content_area 重绘 ──
        # 改为抑制卡片进入 resize 预览模式（WebView 保持可见），动画期
        # 每帧 restart 的宽度同步防抖在动画结束后一次执行。
        self._set_windows_resize_preview_suppressed(True)
        anim = self._sidebar_anim
        if anim is None:
            anim = QVariantAnimation(self)
            anim.valueChanged.connect(self._on_sidebar_anim_value)
            anim.finished.connect(self._on_sidebar_anim_finished)
            self._sidebar_anim = anim
        # 动画期间抑制 TabPanel resizeEvent 自动展开（折叠途中宽度仍 > 阈值，
        # 若不抑制会在动画中途误触发"拖拽展开"打断动画）
        motion = Animations.motion_enabled()
        if hasattr(self, "_tab_panel"):
            # 两端之间反向仍沿用同一展开宽度，避免 Servo 反复切换标题省略位置。
            expanded = max(start_w, end_w) - _FRAME_PADDING_X if motion else 0
            self._tab_panel.set_animating(True, reveal_width=expanded)
        self._sidebar_anim_target_width = end_w
        self._sidebar_anim_collapsing = collapsing
        # ── 收起方向：整段动画不再中途切紧凑 ──
        # 旧实现在宽度掉到"收起宽+滞回"时就把整行切紧凑：外框放大 + margins
        # 归零 + 居中对齐一次生效，icon 中心从展开位(约 28)跳到紧凑位(23)，
        # 而宽度还在继续变小 → 视觉上 icon 先往右跑、再跟着宽度往左回。
        # 现在 `_sidebar_anim_ui_switched` 收起侧恒为 True（跨阈值不切），
        # 形态切换统一放到动画真正结束后（_on_sidebar_anim_finished）执行：
        # 此时宽度已落定，切换只剩一次、且不带位移方向反转。
        self._sidebar_anim_ui_switched = collapsing
        anim.stop()
        # ★ 系统「减少动态效果」：直接落位并走同一条收尾路径 —— 收拾动画
        # 结束标志 / 解除 TabPanel 抑制 / 恢复 resize 预览都靠它。
        if not motion:
            self._on_sidebar_anim_value(float(end_w))
            self._on_sidebar_anim_finished()
            return
        # 重用动画时 Qt 会在改端点时同步发 valueChanged，成对设置后才交回布局。
        blocked = anim.blockSignals(True)
        try:
            anim.setDirection(anim.Forward)
            # 跟随同一侧停靠卡的行程节奏。短距离吸附不用走完整个展开周期。
            fraction = min(1.0, abs(end_w - start_w) / (2 * _DockSideWrapper.DEFAULT_EXPANDED_WIDTH))
            limit = Animations.EXIT_MS if collapsing else Animations.ENTER_MS
            curve = Animations.EASE_EXIT if collapsing else Animations.EASE_ENTER
            if _IS_MAC:
                limit, curve = Animations.EXPAND_MS, Animations.EASE_IN_OUT
            anim.setDuration(round(Animations.PRESS_MS + fraction * (limit - Animations.PRESS_MS)))
            anim.setEasingCurve(QEasingCurve(curve))
            anim.setStartValue(float(start_w))
            anim.setEndValue(float(end_w))
            anim.setCurrentTime(0)
        finally:
            anim.blockSignals(blocked)
        anim.start()

    def _on_sidebar_anim_value(self, value):
        """动画每帧：更新 splitter 宽度；跨阈值时切换 TabPanel 紧凑/展开 UI"""
        w = int(round(value))
        # ★ 必须三值：缺工作台窗格会被 QSplitter 压到 0/最小宽度（见 helper 注释）
        self._set_animated_splitter_sizes(self._splitter_sizes_with_left(w))

        # 跨阈值切换 UI：展开途中宽度升到展开线（= 折叠线 + 滞回区）时切完整。
        # ★ 坐标系：本方法 w 是 **frame 宽**（直接喂给 setSizes），而
        #   panel._auto_expand_width 是 **content 宽** → 展开侧必须加 padding
        #   换算。展开侧与 resizeEvent 的展开线同源，避免"动画已切完整但
        #   resizeEvent 判定仍算折叠"的双标。
        #
        # ★★ 收起方向不再有跨阈值切换（_collapse_ui_w 已废弃保留注释说明）：
        #   动画途中切紧凑会让 icon 中心从展开位(约 28)跳到紧凑位(23)，而宽度
        #   仍在变小 → icon 先随切形态右移、再随宽度左移，出现"先右后左"的
        #   折返。收起形态一律等动画结束（_on_sidebar_anim_finished）执行一次。
        #   （曾把收起阈值写死 100：UI 在动画过大半时才切，收尾段闪一帧完整
        #   布局；直接前移到动画中段同样错，方向反了。）
        _expand_ui_w = self._tab_panel._auto_expand_width + _FRAME_PADDING_X
        if not self._sidebar_anim_ui_switched:
            # 仅展开方向保留跨阈值提前切（文字早于宽度就位，避免窄条挤字）；
            # 收起方向已置 switched=True，整段动画维持展开形态，切换留给收尾。
            if not self._sidebar_anim_collapsing and w >= _expand_ui_w:
                self._sidebar_anim_ui_switched = True
                self._tab_panel.sync_collapsed_ui()

    def _on_sidebar_anim_finished(self):
        """动画结束：恢复自动展开能力 + 精确落位最终宽度 + 保存配置"""
        try:
            # 沿用本次点击已解析的端点。落位后再解除 resizeEvent 抑制。
            self._tab_panel._collapsed = self._sidebar_anim_collapsing
            if self._sidebar_anim_collapsing:
                self._wb_yielded_width = None
            self._splitter.setSizes(self._splitter_sizes_with_left(self._sidebar_anim_target_width))
            # 先隐藏历史页再解除裁剪。展开已跨过阈值时，不再重复构建完整布局。
            try:
                if self._sidebar_anim_collapsing or not self._sidebar_anim_ui_switched:
                    self._tab_panel.sync_collapsed_ui()
            finally:
                self._tab_panel.set_animating(False)
            # 折叠动画结束：布局已稳定，若折叠是"挤压所致"（_collapsed_by_squeeze），
            # 补一次空间恢复检测——覆盖"折叠动画期间窗口已拉宽"的时序缺口
            # （resize 结束检测在动画中会被 _animating 跳过）。
            if self._sidebar_anim_collapsing:
                _wb_vis = getattr(self, "is_workbench_visible", None)
                _wb_full = getattr(self, "is_workbench_fullscreen", None)
                if (
                    callable(_wb_vis)
                    and _wb_vis()
                    and not (callable(_wb_full) and _wb_full())
                    and (self._wb_anim is None or self._wb_anim.state() != QVariantAnimation.Running)
                ):
                    self._set_wb_width_now(self._workbench_target_width())
                self._maybe_auto_expand_after_squeeze(growth_required=self._tab_panel._collapsed_by_squeeze)
            else:
                # ★ 展开动画结束：恢复内容区重绘（finally）会触发重排，chat 区
                #   sizeHint 恢复 → QSplitter 重排可能把左栏压穿折叠线，此时
                #   _animating 已复位，resizeEvent 误判"用户拖窄"而自动折叠
                #   （实测：拖宽 414 落定 1s 内被弹回图标条）。延迟两拍复检：
                #   压窄未折 → _evaluate_squeeze_collapse 恢复宽度；
                #   已挤压折叠 → _maybe_auto_expand 按意图宽展开（无窗口增长要求）。
                QTimer.singleShot(150, self._post_expand_squeeze_check)
                QTimer.singleShot(400, self._post_expand_squeeze_check)
        finally:
            # ── #31 动画结束恢复卡片 resize 预览能力 ──
            # 若本回调又同步启动了新动画（_maybe_auto_expand 走 _start_sidebar_anim
            # 重新抑制），则交由其 _on_sidebar_anim_finished 恢复，此处跳过。
            if not (self._sidebar_anim is not None and self._sidebar_anim.state() == QVariantAnimation.Running):
                self._set_windows_resize_preview_suppressed(False)
                # ★ 拖拽跨折叠阈值触发动画时，_finish_splitter_idle 因「动画在跑」
                # 跳过了会话收尾，解冻只能由这里补。漏掉则 _content_area 永久停在
                # setUpdatesEnabled(False)：右侧全部控件不再绘制，表现为拖一下
                # splitter 后对话区一片空白（切页/再拖一次才恢复）。
                if hasattr(self, "_content_area"):
                    self._content_area.setUpdatesEnabled(True)

    def _post_expand_squeeze_check(self):
        """展开动画收尾后的重排挤压复检（见 _on_sidebar_anim_finished 展开分支）"""
        panel = getattr(self, "_tab_panel", None)
        if panel is None or getattr(panel, "_left_card_present", False) or panel._dragging_splitter:
            return
        if self._evaluate_squeeze_collapse():
            return  # 真挤压：已走折叠动画
        # 未折叠压窄（上一调用已恢复）或已挤压折叠：按意图宽展开（无增长要求）
        self._maybe_auto_expand_after_squeeze(growth_required=False)

    def _evaluate_squeeze_collapse(self) -> bool:
        """按稳定后的几何判定"侧边栏确实被挤压"→ 自动折叠（含双面板协调）

        背景：resize 周期内（尤其 _deferred_resize_complete 的 _force_relayout
        全量重算）左面板宽度会瞬时跌到折叠阈值以下。TabPanel.resizeEvent
        只看宽度，会把最大化/还原、覆盖层 relayout 这类几何瞬变误判为"用户
        把面板拖窄"而折叠；而折叠后窗口总宽往往不增反减，自动展开的相对增长
        条件（≥ 折叠时总宽 + _AUTO_EXPAND_GROWTH）永不满足 → 折叠态永久残留。
        因此 resize 周期内置 _auto_collapse_suppressed 抑制该判定，改在这里
        基于收拢后的真实几何决定。

        判定标准（"被挤压"）：左面板最终宽度低于折叠阈值，且窗口总宽已放不下
        「常规展开宽度 + 聊天区最小可用宽度」。空间其实够的（纯 relayout 瞬时
        压窄）保持展开，不折叠。

        规则 2（右先折）：窗口放不下「左栏展开 + 聊天区最小宽 + 工作台」时，
        先瞬切收起工作台让位；释放后放得下「左栏展开 + 聊天区最小宽」则保持
        左栏展开；仍放不下才折叠左栏。协调折叠的工作台打 _wb_collapsed_by_squeeze
        标记，空间恢复时自动重开（手动关闭永不重开）。

        Returns:
            True 表示本次触发了折叠（调用方应跳过随后的自动展开检测，
            否则刚折叠就可能被 _maybe_auto_expand_after_squeeze 弹回）。
        """
        panel = getattr(self, "_tab_panel", None)
        if panel is None or panel._collapsed or panel._animating:
            return False
        # ★ 卡片占位期：面板与卡片区共享 sidebarSplitter，宽度语义由卡片编排
        #   独占（拖内把手 = 两窗格互借，不代表窗口挤压）。此时若照常按宽度
        #   判定，会把用户拖窄的 tab 判成"被挤压"再弹回/折叠，破坏内拖手感。
        #   拖拽会话中同理（松手由 _on_splitter_idle 统一落定）。
        if getattr(panel, "_left_card_present", False) or getattr(panel, "_dragging_splitter", False):
            return False
        if not hasattr(self, "_splitter") or self._splitter.count() == 0:
            return False
        try:
            sizes = self._splitter.sizes()
        except Exception:
            return False
        if not sizes:
            return False
        total = sum(sizes)
        left = sizes[0]
        # ★ 坐标系：sizes[0] 是 **frame 宽**，panel._auto_collapse_width 是
        #   **content 宽**（= TabPanel.width()）→ 比较前必须先换算，否则折叠线
        #   被隐性抬高 padding。统一折算到 frame 域比较（本方法其余判定都在 frame 域）。
        collapse_frame_w = panel._auto_collapse_width + _FRAME_PADDING_X
        if total <= 0 or left >= collapse_frame_w:
            return False  # 宽度正常：没有挤压，无需折叠
        # 空间仍放得下"常规展开宽度 + 聊天区最小宽度" → 只是瞬时压窄，不折叠：
        # 把左面板恢复到常规展开宽度，避免停留在被压扁的窄条上。
        needed = max(_EXPANDED_MIN_FRAME_WIDTH, getattr(self, "_saved_panel_frame_width", _EXPANDED_MIN_FRAME_WIDTH))
        wb_w = sizes[2] if len(sizes) >= 3 else 0
        # 完整布局放不下才让工作台先收起；两种情况共用左栏宽度恢复。
        frame = getattr(self, "_workbench_frame", None)
        if (
            total < needed + _MIN_CHAT_WIDTH + wb_w
            and frame is not None
            and frame.isVisible()
            and not frame.isHidden()
        ):
            self._collapse_workbench_by_squeeze()
            wb_w = 0
        # total 已包含工作台。让位只释放它的占位，不能再给总宽加一次。
        # 左栏尚能显示完整布局时只临时缩窄，不改用户记住的展开宽度。
        available = total - wb_w - _MIN_CHAT_WIDTH
        if available >= collapse_frame_w:
            tab_frame = getattr(self, "_tab_frame", None)
            cap = tab_frame.maximumWidth() if tab_frame is not None else needed
            frame_w = min(needed, available, cap)
            if frame_w > 0 and frame_w != left:
                self._splitter.setSizes(self._splitter_sizes_with_left(frame_w))
                panel.sync_collapsed_ui()
            return False
        # 确实被挤压：交接给折叠动画（与 TabPanel.resizeEvent 折叠路径一致）
        panel._collapsed = True
        panel._collapsed_by_squeeze = True
        panel._update_toggle_button()

        # 下一拍执行前用户可能已经重新展开或切换了会话。
        def settle_collapse():
            if panel._collapsed and panel._collapsed_by_squeeze and not getattr(panel, "_dragging_splitter", False):
                self._on_sidebar_toggled(True)

        QTimer.singleShot(0, settle_collapse)
        return True

    def _collapse_workbench_by_squeeze(self) -> None:
        """挤压协调第一步：瞬切收起工作台并打标记（animate=False 避开动画互打断）"""
        self._wb_squeeze_width = sum(self._splitter.sizes())
        self._wb_squeeze_scope = self._wb_scope_key()
        self._wb_collapsed_by_squeeze = True
        self._apply_workbench_visible(False, animate=False)

    def _tab_switch_baseline_width(self, cur_left_w: int, collapsed: bool) -> int:
        """切页保宽的恢复基准宽

        折叠态：取即时宽（折叠宽即意图）；展开态：取用户意图宽
        （_saved_panel_frame_width）——即时宽度可能已被其他标签页的工作台
        挤压污染，切回后空间释放，意图宽可达。saved 缺省（从未拖拽）时
        退化为即时宽。
        """
        if collapsed:
            return cur_left_w
        return max(cur_left_w, int(getattr(self, "_saved_panel_frame_width", 0) or 0))

    def _restore_tab_frame_after_tab_switch(self, prev_left_w: int, prev_collapsed: bool, seq: int = 0) -> None:
        """切页保宽恢复：切页后把左栏宽度/折叠态还原到切页前

        背景：工作台显隐按 per-tab 记忆在 _on_tab_selected 瞬切恢复，QSplitter
        重分配空间时窗口放不下会压窄左栏；TabPanel.resizeEvent 同步折叠
        （_collapsed_by_squeeze 置位）后，切回释放的空间全部归对话区，左栏
        宽度被永久污染——挤压自动展开要求窗口总宽增长 ≥_AUTO_EXPAND_GROWTH，
        布局性释放空间不触发。此处以「切页前后左栏不变」为原则还原。

        ★ 一致性守卫：prev 是切页瞬间的快照，若执行时（尤其动画 250ms 重试）
          saved 已被中间发生的新拖拽/挤压恢复/卡片编排改写，说明切页快照
          已过时，直接放弃（新意图优先，实测覆盖用户刚拖出的宽度）。
        """
        panel = getattr(self, "_tab_panel", None)
        if (seq and seq != self._tab_switch_seq) or panel is None or prev_left_w <= 0:
            return
        # 解除切页期折叠抑制（_on_tab_selected 切页前置位，防瞬切挤压被
        # 误判为用户拖窄；先解除，后续分支不得提前 return 跳过）
        try:
            panel.set_auto_collapse_suppressed(False)
        except Exception:
            pass
        # 切换后立刻点按钮时，迟到的恢复不得撤销该会话刚记录的新选择。
        if (
            seq
            and not panel._left_card_present
            and self._sidebar_collapsed_for_scope(self._wb_scope_key()) != prev_collapsed
        ):
            return
        # ★ 启动期快照守卫：快照可能拍在启动恢复折叠之前（当时面板是默认
        #   展开态），迟到执行会把刚恢复的折叠态翻成展开（实测启动日志：
        #   「restore 执行 prev=191 collapsed=False 50->191」）。判据 = 当前
        #   折叠态正是启动恢复目标、而快照折叠态与之相反 → 快照早于启动恢复，
        #   作废。用户运行期手动操作后当前态已偏离目标，不拦。
        _startup_target = getattr(self, "_startup_sidebar_target", None)
        if (
            _startup_target is not None
            and bool(panel._collapsed) == bool(_startup_target)
            and prev_collapsed != bool(_startup_target)
        ):
            logger.debug(
                f"[TSW] restore 放弃 prev={prev_left_w} 启动恢复目标={_startup_target} 快照折叠态={prev_collapsed}"
            )
            return
        _snapshot = getattr(self, "_tab_switch_saved_snapshot", None)
        if _snapshot is not None:
            _val = _snapshot[1]
            _cur = getattr(self, "_saved_panel_frame_width", None)
            if _cur is not None and (_val is None or int(_cur) != int(_val)):
                logger.debug(
                    f"[TSW] restore 放弃 prev={prev_left_w} 基准已变 {_val}->{_cur} (saved)"
                )
                return  # 切页后有新的宽度编排（含 saved 从无到有）：快照过时，不覆盖
        # ★ 卡片态守卫：left 卡片显隐是 per-tab 的，切页投影会让卡片态翻转
        #   （如「A 开卡 → B 无卡 → 切回 A」）。目标页卡片活跃时宽度语义由
        #   卡片编排独占（重开卡片时编排自己会把 frame 落位到卡片态宽），
        #   restore 携的 prev 是旧页语义（含/不含卡片槽），覆盖即把卡片区
        #   挤成残条（实测：无卡宽 201 覆盖卡片态 412）。卡片态未变（卡片
        #   常驻，切页挤压仍需 restore 还原）或目标页无卡（宽度回归普通左栏
        #   语义，per-tab 记忆照常恢复）时放行。
        _snap_card = getattr(self, "_tab_switch_card_active_snapshot", None)
        if _snap_card is not None:
            _fn = getattr(self, "_left_card_area_active", None)
            if callable(_fn):
                try:
                    _card_now = bool(_fn())
                except Exception:
                    _card_now = None
                if _card_now is not None and _card_now != bool(_snap_card):
                    logger.debug(
                        f"[TSW] restore 放弃 prev={prev_left_w} 卡片态已变 {bool(_snap_card)}->{_card_now}"
                    )
                    return  # 卡片态翻转（开→关同样放弃）：宽度归卡片编排落位，
                    # 旧页基准含卡片槽总宽，迁到无卡页会把 TabPanel 拉到卡片态宽
                    # （实测：A 开卡 460 切到 B，restore 把无卡的 B 拉到 460，
                    # resizeEvent 自动展开 → 全局折叠态被翻转 → 来回切横跳）
        if getattr(panel, "_animating", False):
            # 切页时上一动作的宽度动画仍在跑：等动画结束再恢复（动画 200ms）
            logger.debug(f"[TSW] restore 延迟(动画中) prev={prev_left_w}")
            QTimer.singleShot(250, lambda: self._restore_tab_frame_after_tab_switch(prev_left_w, prev_collapsed, seq))
            return
        # 卡片占位期：restore 仍执行——prev_left_w 是外层 frame 总宽（TabPanel+
        # 卡片），恢复它按切前比例还原内层分配，不破坏卡片编排；折叠态切前被
        # 编排锁定为折叠（prev_collapsed 一致），下方还原分支自然跳过。
        # （原实现一刀切跳过：用户环境 left 卡片常驻 → 切页保宽永不生效。）
        try:
            sizes = self._splitter.sizes()
        except Exception:
            return
        if not sizes:
            return
        if abs(sizes[0] - prev_left_w) <= 1 and bool(panel._collapsed) == prev_collapsed:
            return  # 未被挤压：零操作
        # 首次切页可能在主窗落位前拍到极窄的临时宽度。用它覆盖已展开的侧栏会触发
        # 一轮自动收起再展开，连带首页头像和输入框左右移动。
        if not prev_collapsed and prev_left_w <= _EXPANDED_MIN_FRAME_WIDTH < sizes[0]:
            return
        # ★ 空间守卫：当前已折叠、目标却是展开态时，若几何放不下「目标宽 +
        #   聊天最小宽 + 工作台」（或目标宽本身落在折叠区），放弃恢复。
        #   否则 setSizes 会被 QSplitter 钳回折叠区，TabPanel.resizeEvent
        #   同步折叠并启动一次 200ms 收起动画——用户可见「切页/新建先弹一下
        #   再缩回」（右侧工作台挤压折叠常驻时必现）。保持折叠与挤压标记，
        #   空间恢复后由 _maybe_auto_expand_after_squeeze 统一展开。
        if not prev_collapsed and panel._collapsed:
            _collapse_frame_w = panel._auto_collapse_width + _FRAME_PADDING_X
            _wb_w = sizes[2] if len(sizes) >= 3 else 0
            if prev_left_w <= _collapse_frame_w or sum(sizes) < prev_left_w + _MIN_CHAT_WIDTH + _wb_w:
                logger.debug(
                    f"[TSW] restore 放弃(空间不足) prev={prev_left_w} total={sum(sizes)} wb={_wb_w}"
                )
                return
        # 还原切前折叠态并清挤压标记（切页挤压痕迹一并抹掉，防后续
        # _maybe_auto_expand_after_squeeze 误触发自动展开）
        if bool(panel._collapsed) != prev_collapsed:
            panel._collapsed = prev_collapsed
            panel.sync_collapsed_ui()
        panel._collapsed_by_squeeze = False
        _before = sizes[0]
        self._splitter.setSizes(self._splitter_sizes_with_left(prev_left_w))
        _after = self._splitter.sizes()[0] if self._splitter.sizes() else -1
        logger.debug(
            f"[TSW] restore 执行 prev={prev_left_w} collapsed={prev_collapsed} {_before}->{_after}"
        )
        if not prev_collapsed:
            # 展开态恢复值即意图宽：回写全局 saved（宽度全局单份，无 per-tab）
            self._saved_panel_frame_width = prev_left_w

    def _maybe_auto_expand_after_squeeze(self, growth_required: bool = True, _retried: bool = False):
        """挤压折叠后空间恢复：自动展开回常规宽度（含工作台反向恢复）

        规则 3 确认项：手动折叠（无挤压标记）永不自动展开——只有 _collapsed_by_squeeze
        标记的挤压折叠才参与自动恢复。原实现的 growth_required 豁免（手动折叠后
        拉宽窗口也展开）已按用户确认删除。

        触发点：窗口 resize 结束、overlay 卡片关闭、折叠动画结束。
        空间判定（两条件都满足才展开）：
        1. 相对增长（growth_required=True）：当前窗口总宽 ≥ 折叠时总宽 + 80。
           防止"折叠刚完成绝对条件恰满足就弹回"。仅当窗口比折叠时更宽
           （有新增空间）才自动展开，语义即"再有剩余空间时自动展开"。
        2. 展开后的左栏、聊天区和工作台能同时放下。图标条在展开后不再单独占宽。

        规则 2 反向（先左后右）：左栏展开完成后检查协调折叠的工作台，
        空间再有富余则自动重开（_maybe_restore_workbench_after_squeeze）。

        动画时序兜底：若检测时折叠/展开动画仍在进行（_animating），延迟 250ms
        重试一次（动画 200ms 后必然结束），避免"用户快速开关卡片 → 折叠动画
        未结束 → 检查被跳过 → 折叠态残留"的恢复丢失。
        """
        if not hasattr(self, "_tab_panel"):
            return
        panel = self._tab_panel
        # ★ 卡片占位期：面板宽度语义由卡片编排独占（见 _evaluate_squeeze_collapse
        #   同款注释）。此时不得按"挤压恢复"逻辑自动展开面板——那会把用户拖出的
        #   内部分配覆盖掉。
        if getattr(panel, "_left_card_present", False):
            self._maybe_restore_workbench_after_squeeze(growth_required=growth_required)
            return
        if not panel._collapsed:
            # 左栏已展开：只查工作台的挤压恢复（规则 2 反向，先左后右由调用序保证）
            self._maybe_restore_workbench_after_squeeze(growth_required=growth_required)
            return
        # 规则 3 确认项：手动折叠永不自动展开，只有挤压标记的折叠才恢复
        if not panel._collapsed_by_squeeze:
            self._maybe_restore_workbench_after_squeeze(growth_required=growth_required)
            return
        if panel._animating:
            # 动画中：延迟重试一次（等动画结束，覆盖快速开关卡片的时序缺口）
            if not _retried:
                QTimer.singleShot(
                    250,
                    lambda: self._maybe_auto_expand_after_squeeze(growth_required=growth_required, _retried=True),
                )
            return
        _sizes = self._splitter.sizes() if hasattr(self, "_splitter") else []
        total = sum(_sizes) if _sizes else self.width()
        # ★ 工作台窗格当前占位必须计入空间判定（同 _evaluate_squeeze_collapse
        #   的 `needed + _MIN_CHAT_WIDTH + wb_w` 口径）：漏扣时右栏开着但
        #   chat 已被挤到最小宽以下的布局会被误判为"放得下"，展开请求随即
        #   被打回折叠（用户可见弹动）。
        _wb_w = _sizes[2] if len(_sizes) >= 3 else 0
        # ★ 展开目标下限须明显高于折叠线（同 _on_sidebar_toggled 注释）
        _min_expand_w = max(_EXPANDED_MIN_FRAME_WIDTH, _DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X)
        target_w = max(_min_expand_w, getattr(self, "_saved_panel_frame_width", _min_expand_w))
        chat_min = _MIN_CHAT_WIDTH  # 聊天区最小可用宽度
        # 条件1：相对增长（仅窗口 resize 类触发需要；overlay 布局恢复传 False）
        if growth_required:
            base = getattr(self, "_squeeze_total_width", None)
            if base is not None and total < base + _AUTO_EXPAND_GROWTH:
                return  # 窗口未比折叠时更宽，不自动展开
        # 条件2：绝对下限
        if total < target_w + chat_min + _wb_w:
            return  # 空间不足，保持折叠（含工作台占位）
        # 空间足够：自动展开（先清标记防重入）
        panel._collapsed_by_squeeze = False
        panel.set_collapsed(False)
        self._saved_panel_frame_width = target_w
        self._on_sidebar_toggled(False)
        # 左栏刚展开完成：再查工作台是否也能恢复（规则 2 反向）
        self._maybe_restore_workbench_after_squeeze(growth_required=growth_required)

    def _workbench_fits(self) -> bool:
        """按左栏当前占宽判断聊天与工作台能否并排；卡片动画取落定宽度。"""
        from .workbench_panel import PANEL_WIDTH_MIN

        sizes = self._splitter.sizes()
        if not sizes or not sum(sizes) or not self.isVisible():
            return True  # 首次显示前 Qt 尚未分配有效尺寸
        left = sizes[0]
        if self._left_card_anim is not None and self._left_card_anim.state() == QVariantAnimation.Running:
            left = self._left_card_anim_frame_to
        elif not self._tab_panel._collapsed or self._tab_panel._collapsed_by_squeeze:
            left = max(left, getattr(self, "_saved_panel_frame_width", 0))
        return sum(sizes) - left >= _MIN_CHAT_WIDTH + PANEL_WIDTH_MIN + 14

    def _maybe_restore_workbench_after_squeeze(self, growth_required: bool = True) -> None:
        """规则 2 反向：挤压折叠的工作台在空间恢复后自动重开

        左栏因挤压折叠时优先恢复左栏；用户主动收起左栏时按收起宽度判定。
        1. 仅 _wb_collapsed_by_squeeze=True（协调挤压折叠）——手动关闭永不重开；
        2. 相对增长（growth_required=True）：窗口比挤压时宽 _AUTO_EXPAND_GROWTH；
        3. 左栏占位后，聊天区和工作台仍能并排。
        """
        if not getattr(self, "_wb_collapsed_by_squeeze", False):
            return
        # 左卡退场或延迟重试期间可能已新建会话。旧会话的恢复请求不能
        # 把新会话的工作台弹出来，挤窄刚显示的欢迎页和输入框。
        owner = getattr(self, "_wb_squeeze_scope", None)
        if owner is not None and owner != self._wb_scope_key():
            self._wb_collapsed_by_squeeze = False
            return
        frame = getattr(self, "_workbench_frame", None)
        if frame is None or getattr(self, "workbench_panel", None) is None:
            self._wb_collapsed_by_squeeze = False
            return
        panel = self._tab_panel
        if panel._animating:
            # 左栏动画中：延迟重试一次（对齐左栏恢复的时序兜底）
            QTimer.singleShot(
                250,
                lambda: self._maybe_restore_workbench_after_squeeze(growth_required=growth_required),
            )
            return
        try:
            total = sum(self._splitter.sizes())
        except Exception:
            return
        if growth_required:
            base = getattr(self, "_wb_squeeze_width", None)
            if base is not None and total < base + _AUTO_EXPAND_GROWTH:
                return  # 窗口未比挤压时更宽，不重开
        if not self._workbench_fits():
            return  # 空间不足，保持折叠
        self._wb_collapsed_by_squeeze = False
        self._apply_workbench_visible(True, animate=True, preserve_sidebar=True)

    def _finish_startup_sidebar_layout(self):
        if not self.__dict__.pop("_startup_sidebar_layout_pending", False):
            return
        panel = self._tab_panel
        panel.set_auto_collapse_suppressed(True)
        try:
            self._shell_layout.activate()
            self._shell_content.layout().activate()
            self._apply_restored_panel_width()
        finally:
            panel.set_auto_collapse_suppressed(False)

    def _restore_sidebar_collapsed(self):
        """启动时按配置恢复侧边栏折叠态 + 面板宽度（规则 4：记住用户选择）

        多轮补射（80/200/400/700ms）机制保留：对抗启动期多轮 relayout 弹跳，
        恢复目标从「固定展开」改为「存档折叠态」。工作台在会话激活时恢复。
        """
        if not hasattr(self, "_splitter"):
            return
        # 实时读 cfg：补射窗口（80~700ms）内用户已折叠/展开的，跟随最新意图
        # 落位，不得用启动快照覆盖（旧实现读启动快照，启动后 0.7s 内的折叠
        # 被静默翻回，探针 WATCH 栈实锤）。
        self._apply_restored_panel_width()
        for delay in (80, 200, 400, 700):
            QTimer.singleShot(delay, self._apply_restored_panel_width)

    def _apply_restored_panel_width(self):
        """按存档折叠态恢复左面板宽度 + 解除启动误折叠（启动兜底）"""
        if not hasattr(self, "_splitter") or self._splitter.count() == 0:
            return

        # ★ left 卡片区展开期间跳过：该状态下 TabPanel 收起、frame 加宽均为
        #   卡片编排的主动结果，启动补射（80/200/400/700ms）若照常按存档态
        #   落位会把卡片编排冲掉（表现为卡片打开后 TabPanel 又弹回展开态）。
        if (
            self._left_card_area_active()
            or self._tab_panel._animating
            or getattr(self._tab_panel, "_dragging_splitter", False)
        ):
            return
        # 启动补刷不能把已为工作台让位的左栏撑开，关闭工作台时会自行恢复。
        if getattr(self, "_sidebar_auto_collapsed_by_workbench", False) and self.is_workbench_visible():
            return
        # 实时读当前会话的折叠意图（补射跟随最新操作）；尚无会话 scope 记录时
        # （启动早期）回退持久化偏好。
        _sb_mem = getattr(self, "_sidebar_collapsed_by_scope", None) or {}
        if _sb_mem:
            saved_collapsed = bool(_sb_mem.get(self._wb_scope_key(), False))
        else:
            saved_collapsed = bool(base_settings().ui_sidebar_collapsed.value)
            if (state := getattr(self, "_desktop_state", None)) is not None:
                saved_collapsed = state.sidebar_collapsed(saved_collapsed)
        # 留档启动恢复目标态：切页保宽的快照可能拍在本方法生效之前（启动期
        # 面板还是默认展开态），迟到执行会把手动折叠态翻回展开。守卫见
        # _restore_tab_frame_after_tab_switch。
        self._startup_sidebar_target = saved_collapsed
        # ★ 先对齐存档折叠态再动 splitter（顺序不可对调）：setSizes 会同步
        #   触发 TabPanel.resizeEvent，若此刻 _collapsed 仍是展开态而宽度跌到
        #   折叠线以下（且抑制已解除），会走自动折叠分支误置
        #   _collapsed_by_squeeze=True——把"程序化恢复折叠"标成"被挤压"。
        #   残留的挤压标记让下一次切页/新建会话命中"挤压折叠非用户意图 →
        #   恢复展开"分支，侧边栏被弹开（实测：存档折叠启动 → 新建会话自动
        #   展开）。先 set_collapsed 再 setSizes，resizeEvent 看到的已是折叠态。
        if self._tab_panel._collapsed != saved_collapsed:
            self._tab_panel.set_collapsed(saved_collapsed)
        frame_w = (
            (self._tab_panel._collapsed_min_width + _FRAME_PADDING_X)
            if saved_collapsed
            else getattr(self, "_saved_panel_frame_width", _DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X)
        )
        sizes = self._splitter.sizes()
        total = sum(sizes) if sizes else self.width()
        if total <= frame_w:
            return
        # 已在目标宽度附近则不重设（避免覆盖用户手动拖宽）
        if sizes and abs(sizes[0] - frame_w) <= 10:
            return
        frame_w = min(frame_w, total)
        self._splitter.setSizes(self._splitter_sizes_with_left(frame_w))
        self._tab_panel.sync_collapsed_ui()

    # ── 覆盖层状态切换 ──

    def _consume_slide_direction(self, fallback: int) -> int:
        """取走缓存方向（消费即清零）：0 时用 fallback（开卡 +1 / 回对话 -1）

        fallback 对应 tab 栏静态布局的两个端点：对话 tab 恒在最左，
        无精确方向时回对话左滑、开卡右滑永远合理。
        """
        d = self._pending_slide_direction
        self._pending_slide_direction = 0
        return d if d != 0 else fallback

    def _top_card_widget(self, card_id: str):
        container = getattr(self, "_global_top_container", None)
        cards = getattr(container, "_cards", None) if container is not None else None
        if not isinstance(cards, dict):
            return None
        widget = cards.get(card_id)
        if widget is None:
            return None
        try:
            if _sip.isdeleted(widget):
                return None
        except Exception:
            pass
        return widget

    def dismiss_settings_overlay(self) -> None:
        """从通知进入其他页面时，避免全屏设置继续盖住目标。"""
        if self._settings_card_is_visible():
            self._settings_fullwindow_host.request_settings_back()

    def _settings_card_is_visible(self) -> bool:
        widget = self._top_card_widget("settings")
        if widget is None:
            return False
        try:
            return not widget.isHidden()
        except RuntimeError:
            return False

    def _any_top_card_visible(self) -> bool:
        container = getattr(self, "_global_top_container", None)
        cards = getattr(container, "_cards", None) if container is not None else None
        if not isinstance(cards, dict):
            return False
        for widget in list(cards.values()):
            try:
                if not _sip.isdeleted(widget) and not widget.isHidden():
                    return True
            except RuntimeError:
                continue
        return False

    def _settings_host_rect(self) -> QRect:
        """可见区域跟随分隔条的真实位置，悬停预览始终悬浮，不占用设置页宽度。"""
        rect = self.rect()
        if not self.__dict__.get("_settings_fullwindow_active", False):
            return rect
        frame = self._workbench_frame
        if frame.parentWidget() is self._splitter and not frame.isHidden():
            left = frame.mapTo(self, QPoint()).x()
            if 0 < left < rect.width():
                rect.setWidth(left)
        return rect

    def _sync_settings_host_geometry(self) -> None:
        """按当前工作台占位同步整窗设置宿主几何（非整窗态 no-op）。

        工作台撑满时设置页暂时隐藏让位（退出撑满恢复显示）。
        """
        if not self.__dict__.get("_settings_fullwindow_active", False):
            return
        host = getattr(self, "_settings_fullwindow_host", None)
        if host is None:
            return
        try:
            if _sip.isdeleted(host):
                return
        except Exception:
            return
        if self.is_workbench_fullscreen() and self.is_workbench_visible():
            if not host.isHidden():
                host.hide()
            return
        host.sync_geometry()
        if host.isHidden():
            host.show()
            host.raise_()

    def _set_settings_backdrop(self, visible: bool) -> None:
        """展开或返回时露出对话，整窗覆盖后恢复原有隐藏与焦点约束。"""
        if self._content_stack.currentIndex() != 1:
            return
        if visible:
            self._content_area.setGeometry(self._content_stack.rect())
            self._content_area.show()
            self._content_area.raise_()
        else:
            self._global_overlay.raise_()
            self._content_area.hide()

    def _schedule_settings_fullwindow_sync(self) -> None:
        if self.__dict__.get("_settings_fullwindow_sync_pending", False):
            return
        self._settings_fullwindow_sync_pending = True
        QTimer.singleShot(0, self._sync_settings_fullwindow_visibility)

    def _sync_settings_fullwindow_visibility(self) -> bool:
        """返回本次是否已经处理了覆盖层切页，避免重复排版。"""
        self._settings_fullwindow_sync_pending = False
        want = self._settings_card_is_visible()
        if want and not self.__dict__.get("_settings_fullwindow_active", False):
            self._enter_settings_fullwindow()
            self._apply_overlay_state(True)
            return True
        if not want and self.__dict__.get("_settings_fullwindow_active", False):
            self._exit_settings_fullwindow()
            self._apply_overlay_state(self._any_top_card_visible(), direct=True)
            return True
        if want:
            self._sync_settings_host_geometry()
        return False

    def _enter_settings_fullwindow(self) -> None:
        host = getattr(self, "_settings_fullwindow_host", None)
        card = self._top_card_widget("settings")
        if host is None or card is None:
            return
        container = getattr(self, "_global_top_container", None)
        self._settings_fullwindow_active = True
        self._settings_fullwindow_card = card
        try:
            container_layout = getattr(container, "_layout", None)
            if container_layout is not None and container_layout.indexOf(card) >= 0:
                container_layout.removeWidget(card)
        except Exception:
            pass
        try:
            if host._layout.indexOf(card) < 0:
                host._layout.addWidget(card)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[TabManager] 系统设置整窗宿主接管失败: {e}")
            self._settings_fullwindow_active = False
            self._settings_fullwindow_card = None
            return
        setter = getattr(card, "set_fullwindow_mode", None)
        if callable(setter):
            try:
                setter(True)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[TabManager] 系统设置整窗模式切换失败: {e}")
        host.sync_geometry()
        if self.is_workbench_fullscreen() and self.is_workbench_visible():
            host.hide()
        else:
            host.show()
            host.raise_()
        try:
            card.show()
        except RuntimeError:
            pass
        tb = getattr(self, "titleBar", None)
        if tb is not None:
            tb_setter = getattr(tb, "set_fullwindow_mode", None)
            if callable(tb_setter):
                try:
                    tb_setter(True)
                except Exception:
                    pass
        host.animate(True)
        self._clear_focus_outside_settings(card)
        self._sync_window_controls_geometry()
        if tb is not None:
            tb.raise_()
        QTimer.singleShot(0, self._sync_window_controls_geometry)

    def _clear_focus_outside_settings(self, card) -> None:
        focus = QApplication.focusWidget()
        if focus is None:
            return
        try:
            if focus is card or card.isAncestorOf(focus):
                return
            if focus.window() is self:
                focus.clearFocus()
        except RuntimeError:
            pass

    def _exit_settings_fullwindow(self) -> None:
        if not self.__dict__.get("_settings_fullwindow_active", False):
            return
        self._settings_fullwindow_active = False
        host = getattr(self, "_settings_fullwindow_host", None)
        card = self.__dict__.get("_settings_fullwindow_card")
        container = getattr(self, "_global_top_container", None)
        if host is not None:
            host.cancel()
            host.hide()
        self._settings_fullwindow_card = None
        if self._any_top_card_visible():
            self._set_settings_backdrop(False)
        if card is not None:
            try:
                deleted = _sip.isdeleted(card)
            except Exception:
                deleted = True
            if not deleted:
                try:
                    # 注册和互斥由全局容器管理。卡片留在隐藏的整窗宿主内，
                    # 避免每次开关重复换父对象、传播样式并触发两轮 show/hide。
                    registered = container is not None and getattr(container, "_cards", {}).get("settings") is card
                    if not registered and host is not None:
                        host._layout.removeWidget(card)
                    setter = getattr(card, "set_fullwindow_mode", None)
                    if callable(setter):
                        setter(False)
                except RuntimeError:
                    pass
        tb = getattr(self, "titleBar", None)
        if tb is not None:
            tb_setter = getattr(tb, "set_fullwindow_mode", None)
            if callable(tb_setter):
                try:
                    tb_setter(False)
                except Exception:
                    pass
        self._sync_window_controls_geometry()
        if tb is not None:
            tb.raise_()
        QTimer.singleShot(0, self._sync_window_controls_geometry)

    def _on_overlay_state_changed(self, has_visible: bool):
        """系统卡片覆盖层显隐切换：同步整窗设置后走覆盖层页面 0←→1。"""
        if not self._sync_settings_fullwindow_visibility():
            self._apply_overlay_state(has_visible)

    def _apply_overlay_state(self, has_visible: bool, *, direct: bool = False):
        """系统卡片覆盖层显隐切换：QStackedWidget 页面 0←→1

        当 _global_top_container 报告有可见卡片时，切换到覆盖层页面（index 1），
        隐藏对话区、仅显示系统卡片；全部卡片关闭后切回对话区（index 0）。

        卡片打开时覆盖层页面可能引发布局 relayout 挤压左面板（宽度被压到
        < _auto_collapse_width），触发 TabPanel 自动折叠（_collapsed_by_squeeze=True）。
        卡片关闭后空间恢复：若折叠确为挤压所致（非用户手动），且可用宽度足够，
        则自动展开回常规宽度，避免折叠态残留。
        """
        # 覆盖层可见期间聊天页隐藏，其最小宽不应参与布局（否则顶住 splitter
        # 把手，覆盖层卡片无法被左右侧边栏挤压）。卡片自身下限已各自放开。
        self._content_stack.set_min_hint_disabled(has_visible)
        if has_visible:
            # 切页前按可见卡片同步容器内对齐：配置类居中限宽 / 内容型铺满
            #（CardContainer overlay 默认 AlignHCenter，会把 sizeHint=0 的 full 卡压成 0 宽）
            self._sync_overlay_content_alignment()
            # [PERF] 承接覆盖层容器隐藏期主题刷新门控的补刷（见
            # CardContainer.refresh_style）。覆盖层走 QStackedWidget 切页，
            # 不触发 showEvent，故补刷挂在此处；★必须在 setCurrentIndex 之前
            # 完成，否则会先显示旧主题背景再刷（闪一帧）。
            _top_c = getattr(self, "_global_top_container", None)
            if _top_c is not None and getattr(_top_c, "_theme_needs_refresh", False):
                _top_c._theme_needs_refresh = False
                try:
                    _top_c._apply_background_style()
                except RuntimeError:
                    pass
            if self._content_stack.currentIndex() != 1:
                direction = self._consume_slide_direction(fallback=1)
                if self.__dict__.get("_settings_fullwindow_active", False):
                    # 整窗设置宿主铺满对话区，覆盖层滑动动画被完全遮住：
                    # 直切省掉 300ms 双页逐帧位移的无谓重排。
                    direction = 0
                revealing = (
                    self._settings_fullwindow_active
                    and self._settings_fullwindow_host._reveal.state() == QVariantAnimation.Running
                )
                self._content_stack.setCurrentIndex(1, direction=direction, defer_cover=revealing)
        else:
            if self._content_stack.currentIndex() != 0:
                direction = self._consume_slide_direction(fallback=-1)
                self._content_stack.setCurrentIndex(0, direction=0 if direct else direction)
            # 卡片关闭 → 布局恢复：延迟到下一事件循环（等 relayout 完成）再检测。
            # growth_required=False：overlay 挤压时窗口总宽未变，不适用相对增长
            # 条件（否则窗口没变宽永远不会自动展开），此处仅按绝对空间下限判断。
            QTimer.singleShot(0, lambda: self._maybe_auto_expand_after_squeeze(growth_required=False))
        # 覆盖层切换会改变 wrapper 限宽策略（page=1 取消限宽，page=0 恢复限宽），
        # wrapper resize 事件不会因此重发，立即同步一次让 margins 即时生效。
        QTimer.singleShot(0, self._sync_chat_wrapper_width)
        # 覆盖层卡片占据左上角时隐藏 mac 侧栏开关（延迟一拍等切页布局落定）
        QTimer.singleShot(0, self._sync_mac_sidebar_toggle_visibility)

    # ── 替换类型(full 容器)卡片顶部居中切换栏 ──

    def _on_card_visibility_changed(self, payload: Dict[str, Any]) -> None:
        """同步左侧插件选中态与覆盖对话区的 replace 卡片页签。

        左卡跟随实际显隐，其余只处理 full 浮动卡和已知全局卡。
        shown → 加入 open 集合并高亮（标题栏 tab 带 × 关闭钮）；hidden → 120ms 去抖区分
        「互斥切换」与「用户关闭」：窗口内仍有其他 replace 卡片可见则为切换（保留），否则移除。
        """
        from .cards.card_manager import GLOBAL_WINDOW_ID

        card_id = payload.get("card_id")
        visible = payload.get("visible", False)
        if not card_id or card_id == CHAT_TAB_ID:
            return
        # 仅处理全局对话区（GLOBAL_WINDOW_ID）作用域的 replace 卡片
        if payload.get("window_id") and payload.get("window_id") != GLOBAL_WINDOW_ID:
            return
        # 顶栏全局卡切换时，延后一拍同步系统设置整窗宿主（同一 tick 内可能 hide→show 连发）
        if card_id in KNOWN_GLOBAL_REPLACE_CARDS:
            self._schedule_settings_fullwindow_sync()

        # 解析 replace 卡片与标题：full 浮动卡优先取注册标题，否则取已知全局卡标题
        from ..ui_plugin_registry import UIPluginRegistry

        info = UIPluginRegistry.get_instance().get_floating_cards().get(card_id)
        if info is not None:
            if info.container == "left":
                self._tab_panel.set_left_card_visible(card_id, visible)
                return
            if info.container != "full":
                return
            title = info.title
        elif card_id in KNOWN_GLOBAL_REPLACE_CARDS:
            title = GLOBAL_REPLACE_TITLES.get(card_id, card_id)
        else:
            return

        cur_wid = self._current_scope_key()
        if visible:
            pages = getattr(self, "_workspace_page_host", None)
            if pages and not self._suppress_replace_close:
                pages.forget_team_view(cur_wid)
            # 取消该卡片的关闭计时（若是互斥切换后的恢复）
            self._cancel_replace_timer(card_id)
            # 卡片按「事件到达时的当前活跃对话」归属到对应窗口的 open 集合
            open_dict = self._replace_open.setdefault(cur_wid, OrderedDict())
            if card_id not in open_dict:
                open_dict[card_id] = title
                self.titleBar.add_tab(card_id, title, closable=True, plugin_name=getattr(info, "plugin_name", ""))
            elif open_dict[card_id] != title:
                # 卡片隐藏期间注册表 title 变过
                open_dict[card_id] = title
                self.titleBar.set_tab_text(card_id, title)
            # 行尾胶囊：新挂的 tab 与运行期计数变化都走这里（文本不进 title）
            from ..contracts.ui_slots import parse_sidebar_badge

            self.titleBar.set_tab_badge(card_id, parse_sidebar_badge(getattr(info, "metadata", None)))
            self._set_replace_active(card_id)
            # 覆盖层内互斥切换（页已在前台且无在途切换动画）：按 tab 位置差
            # 方向滑入（助手→左侧的轨迹 tab = 从左滑出），无事件时兜底右滑。
            # 首次从对话进覆盖层由 push 动画负责（在途检测跳过），
            # 事件先于切页到达时 currentIndex 仍为 0，同样自然跳过。
            if (
                self._content_stack.currentIndex() == 1
                and not self._content_stack.slide_in_progress()
                and not self.__dict__.get("_settings_fullwindow_active", False)
            ):
                # 整窗设置宿主盖住对话区时跳过整页滑入（被完全遮住的白跑动画）
                self._content_stack.slide_over(direction=self._consume_slide_direction(fallback=1))
        else:
            if getattr(self, "_suppress_replace_close", False):
                # 点「聊天」主动隐藏 replace 卡片：保留 open（标题栏 tab 常驻聊天项），仅取消其关闭计时
                self._cancel_replace_timer(card_id)
            else:
                # 120ms 去抖：紧接的 shown(其他) 会保留本卡片；无则视为关闭
                self._schedule_replace_close(card_id)
        # 覆盖层互斥切换（如 settings ↔ diff_viewer）stack 页不变、wrapper 不 resize，
        # 限宽策略随可见卡片类型变化，主动刷新一次 pad
        if self._content_stack.currentIndex() == 1:
            QTimer.singleShot(0, self._sync_chat_wrapper_width)
        # 卡片被隐藏后高亮若还停在它身上，原本要等 120ms 去抖走完才纠正；
        # 这里额外插一次 0ms 收敛，让高亮即时跟随真实可见性。
        self._schedule_replace_highlight()

    def _schedule_replace_close(self, card_id: str) -> None:
        """启动/重置某卡片的关闭去抖计时器（区分切换与关闭）"""
        timer = self._replace_timers.get(card_id)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: self._on_replace_close_timeout(card_id))
            self._replace_timers[card_id] = timer
        timer.start(120)

    def _cancel_replace_timer(self, card_id: str) -> None:
        timer = self._replace_timers.pop(card_id, None)
        if timer is not None:
            timer.stop()
            # Qt 父对象持有单次定时器，移出字典后也要释放计时器和信号闭包。
            timer.deleteLater()

    def _on_replace_close_timeout(self, card_id: str) -> None:
        self._cancel_replace_timer(card_id)
        if not self._has_other_visible_full(card_id) and self.detach_replace_tab(card_id):
            self._activate_remaining_replace_card()

    def _activate_remaining_replace_card(self) -> None:
        """当前对话 open 集合非空时，自动激活（互斥显示）最近一个 full 卡片，避免关掉
        当前后剩余卡片停在隐藏态（无论关闭来自 tab × 还是卡片自身按钮）。

        🛡️ 常驻 titlebar tab（插件 register_titlebar_tab 注册，如团队看板：常驻 tab
        与 full 浮动卡共用同一 card_id）不属于「临时可关闭 tab」：从剩余集合中
        排除，不自动激活——关闭最后一个临时 tab 后回到聊天，而不是自动弹出
        常驻插件的页面（用户需要时手动点击其常驻 tab）。
        """
        cur_wid = self._current_scope_key()
        opened = self._replace_open.get(cur_wid, {})
        nid = next((cid for cid in reversed(opened) if cid not in self._plugin_titlebar_tab_ids), None)
        if nid is None:
            self._set_replace_active(CHAT_TAB_ID)
            return
        from .cards.card_manager import CardManager, GLOBAL_WINDOW_ID

        cm = CardManager.get_instance()
        wid = getattr(self, "_window_id", None) or GLOBAL_WINDOW_ID
        if cm is not None and cm.is_card_visible(nid, wid):
            self._set_replace_active(nid)
            return
        from ..ui_plugin_registry import UIPluginRegistry

        # 乐观置活：不等 shown 事件，胶囊从被关 tab 直接滑向补位 tab（shown/显隐
        # 事件到达后同 target 幂等）；显示失败由 _schedule_replace_highlight 收敛
        # 兜底。不置活的话高亮悬空，等卡片创建完才从原处长滑过去。
        self._set_replace_active(nid)
        if nid in KNOWN_GLOBAL_REPLACE_CARDS:
            # 内置全局卡：toggle_floating_card 对其无效，走 CardManager 对称显示
            cm.show_card(nid, wid)
        else:
            UIPluginRegistry.get_instance().toggle_floating_card(nid)

    def _has_other_visible_full(self, exclude_id: str) -> bool:
        """窗口内是否有其他 replace 卡片当前可见（用于区分切换/关闭）"""
        from ..ui_plugin_registry import UIPluginRegistry
        from .cards.card_manager import CardManager, GLOBAL_WINDOW_ID

        cm = CardManager.get_instance()
        wid = getattr(self, "_window_id", None) or GLOBAL_WINDOW_ID
        candidates = _overlay_card_ids(UIPluginRegistry.get_instance())
        return any(cid != exclude_id and cm.is_card_visible(cid, wid) for cid in candidates)

    def _set_replace_active(self, card_id: str) -> None:
        cur_wid = self._current_scope_key()
        # 长条模型方向：按 old/new 在 titleBar 的位置差缓存，页切换/nudge 消费
        self._cache_slide_direction(self._replace_active.get(cur_wid), card_id)
        self._replace_active[cur_wid] = card_id
        self.titleBar.set_active_tab(card_id or CHAT_TAB_ID)
        self._sync_titlebar_list(card_id or CHAT_TAB_ID)

    def _cache_slide_direction(self, old_tab_id, new_tab_id) -> None:
        """按 old/new 在 titleBar 的位置差缓存滑动方向（+1 右滑 / -1 左滑 / 0 未知）

        长条模型：页面按 tab 顺序平铺，切到右边 tab = 视口右移 = 新页从右进。
        收口在宿主自身激活方法（_set_replace_active/_show_conversation_view），
        不依赖 titleBar 信号链；old 已删（关卡补位）或相等时存 0，
        消费端（_consume_slide_direction）用端点兜底。
        """
        self._pending_slide_direction = self._direction_between(old_tab_id, new_tab_id)

    def _direction_between(self, old_tab_id, new_tab_id) -> int:
        """两 tab 的滑动方向（不落缓存）：new 在 old 右侧 +1 / 左侧 -1 / 未知 0"""
        if not old_tab_id or not new_tab_id or old_tab_id == new_tab_id:
            return 0
        tabs = list(getattr(self.titleBar, "_tabs", {}).keys())
        if old_tab_id in tabs and new_tab_id in tabs:
            return 1 if tabs.index(new_tab_id) > tabs.index(old_tab_id) else -1
        return 0

    def _is_replace_visible(self, card_id: str) -> bool:
        """replace 卡片在当前窗口是否**真实**可见（权威判定）

        走 CardManager 的 ``visible_cards`` 快照而非任何本地缓存标志：
        ``show_card`` / ``hide_card`` 都是在发布显隐事件**之前**更新它，
        所以在事件回调里读到的就是最新值。
        """
        try:
            from .cards.card_manager import GLOBAL_WINDOW_ID, CardManager

            cm = CardManager.get_instance()
            if cm is None:
                return False
            wid = getattr(self, "_window_id", None) or GLOBAL_WINDOW_ID
            return bool(cm.is_card_visible(card_id, wid))
        except Exception:
            return False

    def _sync_replace_highlight(self) -> None:
        """按卡片真实可见状态纠正标题栏高亮（自愈收敛点）

        ★ 背景：高亮原本由 6 处命令式写入（显隐事件 / tab 点击 / 关闭去抖 /
        切标签页 / tab × / 插件常驻 tab）各自维护，任何一处时序错位都会留下
        「高亮停在已经关掉的 tab 上」。这里改成从事后可见性反推并纠正。

        只做**降级**：高亮所指的 tab 已被移除、或对应卡片已不可见时，退回
        当前仍可见的最后一个，都没有则回「对话」。

        刻意不做升级——显示卡片必经显隐事件，那里已经同步置活；若在此处
        反向提升，``_show_conversation_view`` 里被静默吞掉的 hide_card 失败
        会把用户刚点下的「对话」又顶回卡片。
        """
        cur_wid = self._current_scope_key()
        open_dict = self._replace_open.get(cur_wid, {})
        active = self._replace_active.get(cur_wid)
        if active == CHAT_TAB_ID:
            return
        # 换位、销毁可以直接摘掉活动页签，没有后续的关闭事件负责补位。
        # 同一拍里若已切到其他页（含常驻插件），不要抢回高亮。
        if not active and self.titleBar._active_id is not None:
            return
        tabs = getattr(self.titleBar, "_tabs", {})
        if active and active in open_dict and active in tabs and self._is_replace_visible(active):
            return
        target = next(
            (cid for cid in reversed(open_dict) if cid in tabs and self._is_replace_visible(cid)), CHAT_TAB_ID
        )
        self._set_replace_active(target)

    def _schedule_replace_highlight(self) -> None:
        """合并同一事件循环内的高亮重算请求（延迟一拍等卡片状态落定）"""
        if self._replace_highlight_pending:
            return
        self._replace_highlight_pending = True
        QTimer.singleShot(0, self._run_replace_highlight)

    def _run_replace_highlight(self) -> None:
        self._replace_highlight_pending = False
        # 退让段内目标卡还未显示，不能按旧页面把指示器拉回。
        if not self._content_stack.swap_pending():
            self._sync_replace_highlight()

    def _current_window_id(self) -> str:
        """当前活跃对话标签页的 window_id（用于隔离 replace tab 栏状态）"""
        from .cards.card_manager import GLOBAL_WINDOW_ID

        win = self.get_current_window()
        wid = getattr(win, "_window_id", None)
        return wid or GLOBAL_WINDOW_ID

    def _current_scope_key(self) -> str:
        """replace 卡片状态分桶键：当前绑定会话 id（无会话时回退窗口 id）

        统一会话架构下标签页=会话：同一窗口内切会话应各自记忆 full 卡片的
        打开/激活状态，不得把一个会话的覆盖层带到另一个会话。
        """
        sid = self._current_view_session_id()
        if sid:
            return sid
        return self._current_window_id()

    def _refresh_titlebar_cards(self) -> None:
        """按当前活跃对话标签页重建标题栏 full 卡片 tab（打开列表 + 高亮独立）

        全量同步：移除不在 open 集合的卡片 tab（保留「聊天」与插件常驻 tab），
        补齐缺失项，最后同步高亮。"""
        cur_wid = self._current_scope_key()
        open_dict = self._replace_open.get(cur_wid, {})
        active = self._replace_active.get(cur_wid)
        for cid in list(self.titleBar._tabs.keys()):
            if cid != CHAT_TAB_ID and cid not in self._plugin_titlebar_tab_ids and cid not in open_dict:
                self.titleBar.remove_tab(cid)
        cards = None
        for cid, title in open_dict.items():
            if cid not in self.titleBar._tabs:
                from ..contracts.ui_slots import parse_sidebar_badge

                if cards is None:
                    from ..ui_plugin_registry import UIPluginRegistry

                    cards = UIPluginRegistry.get_instance().get_floating_cards()
                info = cards.get(cid)
                self.titleBar.add_tab(cid, title, closable=True, plugin_name=getattr(info, "plugin_name", ""))
                self.titleBar.set_tab_badge(cid, parse_sidebar_badge(getattr(info, "metadata", None)))
        self.titleBar.set_active_tab(active or CHAT_TAB_ID)
        self._sync_titlebar_list(active or CHAT_TAB_ID)

    def _queue_team_membership_changed(self, payload: dict) -> None:
        # 工具线程增删成员时由 Qt 投递到 UI 线程。
        if not _sip.isdeleted(self):
            self.teamMembershipChanged.emit(payload["window_id"])

    def _on_team_membership_changed(self, member_id: str) -> None:
        if (view := self._single_view()) is not None:
            view.__dict__.pop("_activation_team_scope", None)
        # 会话化：payload 里的 window_id 字段承载成员身份（session_id）
        pages = getattr(self, "_workspace_page_host", None)
        if pages:
            pages.invalidate_team_scope(member_id)
            pages.forget_team_view(member_id)
        cur_sid = self._current_view_session_id()
        if member_id and (member_id == cur_sid or member_id == self._current_window_id()):
            self._sync_plugin_titlebar_tabs()
        self._sync_team_tray()

    def _on_session_bound(self, payload: dict) -> None:
        """会话绑定（含历史侧栏成员直选/恢复）→ 顶栏团队入口跟随当前成员身份刷新。

        延后一拍：_bind_session 先切换会话（发布本事件）再进 _apply_active_window_switch
        的 remember_team_view；立即同步会在记视图状态前就把看板页移走。
        """
        if _sip.isdeleted(self) or getattr(self, "_session_bound_sync_pending", False):
            return
        self._session_bound_sync_pending = True
        QTimer.singleShot(0, self._apply_session_bound_sync)

    def _apply_session_bound_sync(self) -> None:
        if _sip.isdeleted(self) or not getattr(self, "_session_bound_sync_pending", False):
            return
        self._session_bound_sync_pending = False
        if (state := getattr(self, "_desktop_state", None)) is not None:
            state.schedule()
        self._sync_plugin_titlebar_tabs()

    def _on_active_tab_changed(self, index: int) -> None:
        """切换对话标签页 → 同步覆盖层卡片显隐 + 重建标题栏 full 卡片 tab"""
        self._sync_team_tray()
        self._sync_overlay_cards_to_active_window()
        self._refresh_titlebar_cards()
        self._sync_plugin_titlebar_tabs()

    @contextlib.contextmanager
    def _preserve_replace_tabs(self):
        """临时隐藏全局卡时保留各会话页签，嵌套切换也要恢复外层保护。"""
        previous = self._suppress_replace_close
        self._suppress_replace_close = True
        try:
            yield
        finally:
            self._suppress_replace_close = previous

    def _sync_overlay_cards_to_active_window(self) -> None:
        """共享覆盖层按目标会话的打开记录投影，聊天视图隐藏全部卡片。"""
        from ..ui_plugin_registry import UIPluginRegistry
        from .cards.card_manager import GLOBAL_WINDOW_ID, CardManager

        cm = CardManager.get_instance()
        if cm is None:
            return
        wid = getattr(self, "_window_id", None) or GLOBAL_WINDOW_ID
        scope = self._current_scope_key()
        active = self._replace_active.get(scope)
        if active == CHAT_TAB_ID or active not in self._replace_open.get(scope, {}):
            active = None
        registry = UIPluginRegistry.get_instance()
        # 注册表也要保留原会话的可见集合，否则切回时会误触发关闭去抖。
        with self._preserve_replace_tabs(), registry.tab_sync_guard():
            _show_overlay_card(cm, wid, _overlay_card_ids(registry), active, visible_only=True)

    def _on_replace_tab_clicked(self, card_id: str) -> None:
        """同层内置卡交接可播放动画，插件卡由注册表决定显隐。"""
        scope = self._current_scope_key()
        previous = self._replace_active.get(scope)
        if card_id == previous:
            return
        if card_id not in KNOWN_GLOBAL_REPLACE_CARDS:
            from ..ui_plugin_registry import UIPluginRegistry

            # toggle 可能隐藏卡片，仅由显示事件置活，避免高亮停在已关闭的页签。
            UIPluginRegistry.get_instance().toggle_floating_card(card_id)
            self._schedule_replace_highlight()
            return

        from .cards.card_manager import CardManager, GLOBAL_WINDOW_ID

        cm = CardManager.get_instance()
        wid = getattr(self, "_window_id", None) or GLOBAL_WINDOW_ID
        animate = (
            self._content_stack.currentIndex() == 1
            and not self._content_stack.slide_in_progress()
            and not self._settings_fullwindow_active
            and Animations.motion_enabled()
        )

        def swap():
            # 交接期间可能换了会话，新会话也可能刚好高亮同名卡片。
            if animate and (
                self._current_scope_key() != scope or getattr(self.titleBar, "_active_id", None) != card_id
            ):
                return
            _show_overlay_card(cm, wid, self._replace_open.get(scope, {}), card_id)
            self._set_replace_active(card_id)
            if animate:
                self._schedule_replace_highlight()

        if not animate:
            swap()
            return
        direction = self._direction_between(previous, card_id) or 1
        self._pending_slide_direction = 0
        # 高亮立即跟随，段间再切换内容。
        self._replace_active[scope] = card_id
        self.titleBar.set_active_tab(card_id)
        self._content_stack.slide_swap(direction=direction, swap=swap)

    def _show_conversation_view(self) -> None:
        """回到对话区，保留标题栏上已打开的卡片。"""
        from .cards.card_manager import CardManager, GLOBAL_WINDOW_ID

        wid = getattr(self, "_window_id", None) or GLOBAL_WINDOW_ID
        with self._preserve_replace_tabs():
            cur_wid = self._current_scope_key()
            pages = getattr(self, "_workspace_page_host", None)
            if pages:
                pages.forget_team_view(cur_wid)
            active_window = self.get_current_window()
            if active_window is not None and self._content_area.currentWidget() is not active_window:
                self._content_area.setCurrentWidget(active_window)
            self._cache_slide_direction(self._replace_active.get(cur_wid), CHAT_TAB_ID)
            _show_overlay_card(CardManager.get_instance(), wid, self._replace_open.get(cur_wid, {}))
        self._replace_active[cur_wid] = CHAT_TAB_ID
        panel = getattr(self, "_tab_panel", None)
        if panel is not None:
            panel.show_conversation_list()
        self.titleBar.set_active_tab(CHAT_TAB_ID)

    def _on_replace_tab_close_clicked(self, card_id: str) -> None:
        """点 tab × → 真正关闭对应卡片并从 open 移除 tab 项（同 close_replace_card）"""
        self.close_replace_card(card_id)

    def detach_replace_tab(self, card_id: str) -> bool:
        """只摘除聊天区页签，返回它是否曾激活。卡片换位时保留控件和业务状态。"""
        self._cancel_replace_timer(card_id)
        # 卡片是全局单例：从所有对话的 open 集合中移除并清 active（避免切回其他对话仍显示已关卡片）
        cur_wid = self._current_scope_key()
        # 仅当关的是当前窗口的激活卡才补位激活剩余卡；后台 tab ×（对话视图
        # 或看其他卡时）不得触发自动切换（回归：胶囊从「对话」滑到最右）
        was_active_current = self._replace_active.get(cur_wid) == card_id
        owners = [wid for wid, od in self._replace_open.items() if card_id in od]
        for wid in owners:
            del self._replace_open[wid][card_id]
            if self._replace_active.get(wid) == card_id:
                self._replace_active[wid] = None
        if owners:
            # 常驻插件 tab 只清 open/active 不删 tab（同 _on_replace_close_timeout）
            if card_id not in self._plugin_titlebar_tab_ids:
                # 关的是激活卡时不自动激活第一个：高亮由补位激活接管
                self.titleBar.remove_tab(card_id, reactivate=not was_active_current)
        if was_active_current:
            self._schedule_replace_highlight()
        return was_active_current

    def close_replace_card(self, card_id: str) -> None:
        """真正关闭一张 replace 卡片并从 open 移除 tab 项（公共关闭入口）

        tab × 与「卡片内部关闭按钮」共用：卡片内部关闭（SystemCardFrame.closed）同样
        意味着用户关闭该卡片，必须移除 tab；若仅依赖 hide 事件的 120ms 去抖，
        会因其他 replace 卡片（如 settings）可见而被误判为互斥切换导致 tab 残留。

        内置全局卡（settings/diff_viewer 等）经 CardManager.hide_card(GLOBAL_WINDOW_ID)
        真正隐藏；full 浮动卡经 registry.hide_floating_card_globally 隐藏（该 API 仅对
        注册在 UI 插件注册表的浮动卡有效，对内置全局卡返回 False 不生效）。
        """
        from ..ui_plugin_registry import UIPluginRegistry
        from .cards.card_manager import CardManager, GLOBAL_WINDOW_ID

        was_active_current = self._replace_active.get(self._current_scope_key()) == card_id
        closed = UIPluginRegistry.get_instance().close_docked_workbench_tab(card_id)
        if isinstance(closed, bool):
            if closed and was_active_current:
                self._activate_remaining_replace_card()
            self._schedule_replace_highlight()
            return

        was_active_current = self.detach_replace_tab(card_id)
        try:
            if card_id in KNOWN_GLOBAL_REPLACE_CARDS:
                CardManager.get_instance().hide_card(card_id, GLOBAL_WINDOW_ID)
            else:
                UIPluginRegistry.get_instance().hide_floating_card_globally(card_id)
        except Exception:
            pass

        if was_active_current:
            self._activate_remaining_replace_card()
        # 关掉的是当前高亮项时，_activate_remaining_replace_card 未必命中
        # （例如剩余项都是常驻插件 tab），补一次收敛兜底
        self._schedule_replace_highlight()

    def _toggle_sidebar_from_handle(self) -> None:
        """双击左栏把手：切换侧边栏收起/展开（与标题栏按钮同语义）

        与标题栏按钮共用 _toggle_sidebar 路径，保证行为完全一致：
        收起 → 动画收到 46px 图标条；展开 → 恢复 _saved_panel_frame_width。
        手动切换会清除挤压标记（尊重手动意图，不自动回弹）。
        """
        panel = getattr(self, "_tab_panel", None)
        if panel is None:
            return
        panel._collapsed_by_squeeze = False
        panel._toggle_sidebar()

    def _set_chat_splitter_drag(self, splitter, active: bool) -> None:
        # 交点联动由应用级过滤器接管，不会再向把手派发按下和释放。
        if splitter is not self._splitter:
            return
        self._set_resize_drag_active(splitter, active)
        if active:
            owner = self._content_area.currentWidget()
            self._sidebar_drag_owner = owner if hasattr(owner, "_set_sidebar_drag_live") else None
        owner = getattr(self, "_sidebar_drag_owner", None)
        if not active:
            self._sidebar_drag_owner = None
        if owner is not None and not _sip.isdeleted(owner):
            owner._set_sidebar_drag_live(active)

    def _on_splitter_idle(self):
        """splitter 拖拽防抖超时：落定折叠态 + 恢复内容区绘制 + 解除节流

        真实把手拖动在释放时调用；未收到把手按键事件的移动由静默计时器兜底。

        ★★ 拖拽落定（抖动修复的收尾）：拖拽期 TabPanel 被置 _dragging_splitter
        抑制了 emit（否则逐帧跨阈值反复启停动画 = 抖动），因此折叠态与最终宽度
        必须在这里一次性落定：
          1. 解除 _dragging_splitter（后续 resizeEvent 恢复正常自治）；
          2. 按松手时的真实宽度决定目标态——低于折叠线则动画收到收起宽，
             否则动画恢复到当前拖出的宽度。用动画而非瞬切，保持与按钮切换
             一致的手感。
        合并恢复 _tab_panel.set_resizing(False) 与卡片 WebView 预览复位。
        """
        panel = getattr(self, "_tab_panel", None)
        # ── 卡片打开期拖主把手：增量全部转入卡片区（TabPanel 锁定收起宽）──
        # 用户拖出的 frame 宽 pos 已在 _on_splitter_manually_moved 登记
        # （_left_card_drag_extra = 超出 TabPanel 收起宽的余量）；此处把
        # frame 收回到「TabPanel 收起宽 + 拖出余量」，新增余量即卡片槽位宽。
        if panel is not None and self._left_card_area_active() and getattr(self, "_left_card_drag_dirty", False):
            panel.set_dragging_splitter(False)
            self._left_card_drag_dirty = False
            sp = getattr(self, "_sidebar_splitter", None)
            wrapper = getattr(self, "_global_left_wrapper", None)
            if sp is not None and wrapper is not None:
                tab_keep = max(
                    self._tab_panel._collapsed_min_width,
                    min(getattr(self, "_left_card_tab_w_keep", _COLLAPSED_PANEL_WIDTH), _TAB_PANEL_MAX_CONTENT_WIDTH),
                )
                # ★ 折叠态按 tab_keep 实际宽度决定，不硬写 True：用户可能已在
                #   占位期拖内把手把 tab 拉宽（形态自治置 _collapsed=False），
                #   此处硬写会把用户拖出的展开态压回图标条。
                panel._collapsed = tab_keep < panel._auto_expand_width
                panel._collapsed_by_squeeze = False
                panel.sync_collapsed_ui()
                # frame 目标宽：不小于「tab 保留宽 + 卡片下限」，且不挤压聊天区
                frame_target = max(
                    tab_keep + _FRAME_PADDING_X + _CARD_SLOT_CHROME_EXTRA + _LEFT_CARD_MIN_VISIBLE_WIDTH,
                    int(getattr(self, "_left_card_frame_target_w", 0)),
                )
                frame_target = self._left_card_frame_target(frame_target - tab_keep - _FRAME_PADDING_X) + (
                    tab_keep - _COLLAPSED_PANEL_WIDTH
                )
                card_w = max(
                    _LEFT_CARD_MIN_VISIBLE_WIDTH, frame_target - tab_keep - _FRAME_PADDING_X - _CARD_SLOT_CHROME_EXTRA
                )
                self._tab_frame.setMaximumWidth(max(_tab_frame_max_expanded(card_w), frame_target))
                # ★ 显式锁死内部分配 [tab=保留宽, 卡片=card_w]：
                #   外层 frame 宽变化会被 QSplitter 按内层窗格**比例**重排,
                #   仅改外层会让 tab 被摊窄（实测 46→19），必须一次 setSizes 同步。
                idx = sp.indexOf(wrapper)
                tab_idx = sp.indexOf(panel)
                sizes = sp.sizes()
                if 0 <= idx < len(sizes) and 0 <= tab_idx < len(sizes):
                    new_sizes = list(sizes)
                    new_sizes[tab_idx] = tab_keep
                    new_sizes[idx] = card_w
                    sp.setSizes(new_sizes)
                if abs(self._splitter.sizes()[0] - frame_target) > 1:
                    self._splitter.setSizes(self._splitter_sizes_with_left(frame_target))
                # 外把手移动时内层只收到编程式 setSizes，不会发出 splitterMoved。
                self._remember_left_card_width()
            self._finish_splitter_idle()
            return
        # ── 1+2. 拖拽落定：先解除抑制再判定，复用 _on_sidebar_toggled 的动画路径 ──
        if panel is not None and getattr(panel, "_dragging_splitter", False):
            panel.set_dragging_splitter(False)
            sizes = self._splitter.sizes()
            cur_frame_w = sizes[0] if sizes else 0
            # 以松手时的真实 frame 宽对照折叠线（content 口径 → frame 域换算）
            collapse_frame_w = panel._auto_collapse_width + _FRAME_PADDING_X
            if cur_frame_w < collapse_frame_w:
                # 拖到折叠线以下：落定收起态
                if not panel._collapsed:
                    panel._collapsed = True
                    panel._collapsed_by_squeeze = False  # 手动拖拽，尊重意图
                    panel._update_toggle_button(switch_ui=True)
                self._on_sidebar_toggled(True)
            else:
                # 拖到折叠线以上：落定展开态（宽度就位，动画把 UI 切回完整态）
                if panel._collapsed:
                    panel._collapsed = False
                    panel._update_toggle_button(switch_ui=True)
                    self._saved_panel_frame_width = cur_frame_w
                    self._on_sidebar_toggled(False)
                else:
                    # 本来就展开：记录用户拖出的意图宽（切页保宽恢复基准）
                    # + 同步 UI（拖拽期可能已按阈值切过紧凑态）
                    self._saved_panel_frame_width = cur_frame_w
                    logger.debug(f"[TSW] 拖拽落定(已展开) left={cur_frame_w} saved->{cur_frame_w}")
                    panel.sync_collapsed_ui()
        # 规则 4：拖拽把手属用户明确意图，松手落最终折叠态（值不变不写盘）

        _cfg = base_settings()
        if panel is not None and (self._desktop_state is None or self._desktop_state.enabled):
            if _cfg.ui_sidebar_collapsed.value != panel._collapsed:
                _cfg.ui_sidebar_collapsed.value = panel._collapsed
        if panel is not None:
            self._remember_sidebar_collapsed(panel._collapsed)
        # ── #14 收尾：折叠/展开动画仍运行则跳过恢复，交 #4 动画 finally 统一恢复 ──
        # 动画收尾由 _on_sidebar_anim_finished(try/finally) 恢复
        # _content_area(setUpdatesEnabled True) 与 _set_cards_resize_preview_mode(False)。
        self._finish_splitter_idle()

    def _finish_splitter_idle(self):
        """splitter 拖拽会话收尾：动画运行则跳过，否则恢复绘制兜底 + 复位节流"""
        if self._sidebar_anim is not None and self._sidebar_anim.state() == QVariantAnimation.Running:
            return
        if hasattr(self, "_content_area"):
            self._content_area.setUpdatesEnabled(True)
        if hasattr(self, "_tab_panel"):
            self._tab_panel.set_resizing(False)
        # ── #10 对齐恢复：与解冻同步显式恢复 WebView 预览（幂等） ──
        # 冻结期 MainWidget.resizeEvent 已自动 _set_cards_resize_preview_mode(True)
        # 隐藏 WebView，此处与 setUpdatesEnabled(True) 同步恢复，消除潜在空窗。
        mw = self._content_area.currentWidget() if hasattr(self, "_content_area") else None
        if mw is not None and hasattr(mw, "_set_cards_resize_preview_mode"):
            mw._set_cards_resize_preview_mode(False)

    def _on_splitter_manually_moved(self, pos: int, index: int):
        """用户手动拖拽 splitter 把手：标记拖拽会话 + 清除挤压折叠标记

        挤压折叠标记（_collapsed_by_squeeze）仅用于"被外部 relayout 压窄
        自动折叠后自动展开"场景。用户手动拖动把手瘦身到折叠阈值以下，
        视为手动意图——不自动展开，避免关闭卡片/窗口拉宽时把用户拖窄的
        面板再撑开。

        ★★ 抖动修复：本方法只负责**开启拖拽会话**（置 panel._dragging_splitter），
        折叠/展开的落定交给 _on_splitter_idle（真实把手释放或无按键移动的静默兜底）。
        此前在拖拽过程中就按 pos 判定并 QTimer.singleShot(0, _on_sidebar_toggled)
        启动动画，而 splitterMoved 是逐帧触发的 → 拖拽区跨阈值时反复启停
        200ms 动画，动画与拖拽同时写 setSizes 互相打断 = 抖动。
        """
        if not hasattr(self, "_tab_panel") or not hasattr(self, "_splitter"):
            return
        if _IS_MAC:
            self._sync_window_controls_geometry()
        # 全屏只有左栏分隔条可见，Qt 以可见主页面的索引上报把手。
        if self.is_workbench_fullscreen():
            index = 1
        elif index > 0 and self._splitter.widget(index) is getattr(self, "_workbench_frame", None):
            # Qt 仅在移动把手时发 splitterMoved，动画及布局 setSizes 不写记忆。
            cur = self.get_current_window()
            if cur is not None and self.is_workbench_visible():
                width = self._splitter.sizes()[index]
                self._wb_width_memory = width
                self._wb_yielded_width = None
                cur._workbench_width_memory = width
            # 单次拖动可能在同一拍收到多个位置。保留上面的实时宽度记忆，
            # 只让已展开的设置页在下一拍读取最终几何，避免逐事件排队。
            if self.__dict__.get("_settings_fullwindow_active", False):
                timer = self.__dict__.get("_settings_drag_timer")
                if timer is None:
                    timer = self._settings_drag_timer = QTimer(self)
                    timer.setSingleShot(True)
                    timer.timeout.connect(self._sync_settings_host_geometry)
                if not timer.isActive():
                    timer.start(0)
            return
        # ★ 门控按「把手位置」判定，不硬编码 index：splitterMoved 上报的 index
        #   是**被移动把手右侧**窗格索引（实测 [tabFrame|chatFrame] 两窗格时
        #   左把手 index=1）。旧实现写 index != 0 直接 return，导致本条路径
        #   从未生效（拖拽会话不开启、侧栏抖动修复与本文件的卡片占位期改写全部
        #   落空）。改为：仅当该把手左邻是 tab_frame（即左栏与聊天区之间那条）
        #   才接管。
        if 0 <= index - 1 < self._splitter.count() and self._splitter.widget(index - 1) is not self._tab_frame:
            return
        panel = self._tab_panel
        # 首次实际位移才接管，单击把手不会让动画停在半途。
        if self._sidebar_anim is not None and self._sidebar_anim.state() == QVariantAnimation.Running:
            self._sidebar_anim.stop()
            panel.set_animating(False)
            self._set_windows_resize_preview_suppressed(False)
        # 手动拖拽：清除挤压折叠标记（无论方向，尊重手动意图）
        panel._collapsed_by_squeeze = False
        self._sidebar_auto_collapsed_by_workbench = False
        # ★ 卡片打开期的拖拽改写（产品语义：拖主把手增量只加卡片宽度，
        #   TabPanel 保持它当时的宽度不动）。此处只登记本次拖拽的起点与目标：
        #   - _left_card_tab_w_keep：拖拽起点 TabPanel 宽（用户此前拖内把手
        #     拉开的宽度要保留，不能硬编码收起宽——那会把用户拉开的 tab 收回）；
        #   - _left_card_frame_target_w：用户拖出的 frame 目标宽（= 把手位置）。
        #   真正的落定（改 outer/inner 分配）统一在 _on_splitter_idle 执行。
        if self._left_card_area_active():
            if not getattr(self, "_left_card_drag_dirty", False):
                sp = getattr(self, "_sidebar_splitter", None)
                if sp is not None:
                    sizes = sp.sizes()
                    tab_idx = sp.indexOf(panel)
                    self._left_card_tab_w_keep = sizes[tab_idx] if 0 <= tab_idx < len(sizes) else _COLLAPSED_PANEL_WIDTH
                else:
                    self._left_card_tab_w_keep = _COLLAPSED_PANEL_WIDTH
            self._left_card_drag_dirty = True
            self._left_card_frame_target_w = max(_COLLAPSED_PANEL_WIDTH + _FRAME_PADDING_X, int(pos))
        # ★ 开启拖拽会话：拖拽期 resizeEvent 只跟随 UI 形态，不 emit 折叠信号
        panel.set_dragging_splitter(True)
        # 不冻结 _content_area：真实拖拽期间可见 WebView 原位跟宽。
        # 有把手按键事件就等释放；其他移动保留原防抖落定路径。
        if hasattr(self, "_splitter_idle_timer") and getattr(self, "_sidebar_drag_handle", None) is None:
            self._splitter_idle_timer.start()

    # ── 窗口管理 ──

    def add_window(self, window) -> int:
        """登记唯一对话视图（单窗口化：全应用仅一个 OpenAIChatToolWindow；标签行=活动会话条）。"""
        idx = self._ensure_view_registered(window)
        if idx < 0:
            return -1
        if getattr(window, "_workbench_visible_memory", None) is None:
            window._workbench_visible_memory = bool(base_settings().ui_workbench_visible.value)
        stack = self._content_area
        try:
            stack.setUpdatesEnabled(False)
            try:
                in_stack = stack.indexOf(window) >= 0
            except Exception:
                in_stack = False
            if not in_stack:
                stack.addWidget(window)
            placeholder = stack.widget(0)
            if placeholder is not None and placeholder is not window:
                placeholder.hide()
        finally:
            stack.setUpdatesEnabled(True)
            stack.updateGeometry()
            window.update()
        with self._suppress_fade_activation():
            self._apply_active_window_switch(window, -1)
        try:
            self.tabCountChanged.emit(len(self._windows))
        except Exception:
            pass
        return idx

    def _sync_team_title_to_view(self, window) -> None:
        """在激活成员页时把团队 run 标题投影到唯一可见的标题编辑器。"""
        if not getattr(window, "_team_agent_name", ""):
            return
        title = self._resolve_team_title(window)
        editor = getattr(window, "title_edit", None)
        if not title or editor is None:
            return
        try:
            if editor.text() != title:
                editor.setText(title)
        except (RuntimeError, AttributeError):
            pass

    def _detach_team_tray(self):
        """从旧输入区移出。关闭成员窗口前先交还给管理器，避免跟随父窗口销毁。"""
        tray = getattr(self, "_team_tray", None)
        if tray is None:
            return
        if _sip.isdeleted(tray):
            self._team_tray = None
            return
        previous = tray.parentWidget()
        if previous is not self:
            previous.unmount_members(tray)
            tray.setParent(self)

    def _drawer_entries_changed(self, _payload):
        if not _sip.isdeleted(self) and hasattr(self, "_tab_panel"):
            self._sync_team_tray()

    def _sync_team_tray(self):
        """共享抽屉由注册的控制器按优先级提供，跨会话移动同一套控件。"""
        from ..ui_plugin_registry import UIPluginRegistry

        panel = self._tab_panel
        if panel._batch_adding() or getattr(panel, "_batch_remove_depth", 0):
            return
        current = self.get_current_window()
        surface = getattr(current, "_composer_tray", None)
        entries = UIPluginRegistry.get_instance().get_region_entries("drawer:composer")
        for key, (factory, controller) in list(self._drawer_controllers.items()):
            if not any(e.entry_id == key and e.payload is factory for e in entries):
                if controller is self._active_drawer:
                    self._detach_team_tray()
                    self._team_tray = self._active_drawer = None
                controller.dispose()
                del self._drawer_controllers[key]
        tray = owner = None
        if surface is not None:
            for entry in entries:
                try:
                    if entry.entry_id not in self._drawer_controllers:
                        self._drawer_controllers[entry.entry_id] = (entry.payload, entry.payload(self))
                    controller = self._drawer_controllers[entry.entry_id][1]
                    tray = controller.resolve(current)
                    if tray is not None:
                        owner = controller
                        break
                except Exception as exc:
                    logger.warning(f"抽屉 {entry.entry_id} 加载失败: {exc}")
        if self._team_tray is not tray or (tray is not None and tray.parentWidget() is not surface):
            self._detach_team_tray()
        self._team_tray, self._active_drawer = tray, owner
        for _, controller in self._drawer_controllers.values():
            if controller is not owner:
                controller.release()
        if tray is not None and tray.parentWidget() is not surface:
            surface.mount_members(tray)
        set_recipient = getattr(getattr(current, "input_area", None), "set_team_recipient", None)
        if set_recipient:
            recipient = getattr(tray, "recipient", "")
            set_recipient(recipient)
            for button in getattr(current, "_plugin_input_buttons", ()):
                button.sync_plugin_caption(bool(recipient))
        if pages := getattr(self, "_workspace_page_host", None):
            pages.sync_return_action()

    def _toggle_team_drawer(self, team_id: str):
        tray = self._team_tray
        if tray is not None and tray.queue_open:
            tray.parentWidget().show_members()
            if not self._tab_panel.team_collapsed(team_id):
                return
        self._tab_panel.toggle_team_drawer(team_id)

    def _team_member_index(self, member_id: str) -> int:
        """成员在活动会话条上的行号（不在条上返回 -1）。

        会话化：成员身份 = session_id；活动条行=活动会话，故只在成员会话
        正在运行/待答/报错时才有行号。
        """
        strip = getattr(self, "_activity_strip", None)
        if strip is not None and member_id:
            return strip.index_of(str(member_id))
        return -1

    def _select_team_member(self, member_id: str):
        """点击团队抽屉成员卡片：切到该成员会话（统一视图绑定）。"""
        sid = str(member_id or "")
        # 再点当前成员也要取消上一次尚未完成的跳转。
        if sid and not self.defer_session_activation(sid, member=True) and sid != self._current_view_session_id():
            self._bind_session(sid)

    def _show_team_member_menu(self, member_id: str, pos: QPoint):
        index = self._team_member_index(member_id)
        if index >= 0:
            self._tab_panel.show_member_menu(index, pos)

    def _resolve_team_title(self, window) -> str:
        """团队统一任务标题：run 内最早生成的真实标题，未生成时回退团队名

        数据源优先级：
        1. 已打开成员窗口的会话标题（实时，无需落库；按会话创建时间取最早）
        2. 历史库该 run 的成员会话记录（成员窗口已关闭场景；saved_at=创建时间，
           带 5s TTL 缓存：刚建团队标题未生成时 windowTitleChanged 会反复触发）
        3. 团队名（标题未生成前用团队名占位——用户定案）
        """
        team_name = (getattr(window, "_team_name", "") or "").strip() or "default"
        run_id = TabManagerWindow._resolve_tab_team_id(window)
        if not run_id:
            return team_name
        projected = window.__dict__.get("_activation_team_title")
        if projected and projected[0] == run_id:
            return projected[1] or team_name
        try:
            from ..dependencies import chat_session
            is_default_title = chat_session.is_default_title
        except Exception:

            def is_default_title(_text: str) -> bool:  # noqa: ARG001
                return False

        try:
            from ..dependencies import teams

            team_manager = teams()
            shared_title = team_manager.get_team_title_for_run_id(run_id)
            if shared_title:
                return shared_title
        except Exception:
            team_manager = None

        best = None  # (created_at, title)；created_at 最早者胜
        tm = TabManagerWindow.get_instance()
        team_windows = list(getattr(tm, "_windows", ()) or ())
        if window not in team_windows:
            team_windows.append(window)
        for w in team_windows:
            try:
                if TabManagerWindow._resolve_tab_team_id(w) != run_id:
                    continue
                sm = getattr(w, "session_manager", None)
                session = sm.get_current_session() if sm is not None else None
                if session is None:
                    continue
                title = (getattr(session, "topic_summary", "") or "").strip()
                if not title or is_default_title(title):
                    continue
                created = str(getattr(session, "created_at", "") or "")
                if best is None or (created and created < best[0]):
                    best = (created, title)
            except Exception:
                continue
        if best is not None:
            if team_manager is not None:
                try:
                    team_manager.set_team_title_for_run_id(best[1], run_id)
                except Exception:
                    pass
            return best[1]
        # 成员窗口已关闭：回查历史库（团队会话可能被挤出内存前 500 条，
        # get_team_sessions_by_run_id 直查存储，不受内存上限影响）
        cache = getattr(self, "_team_title_hist_cache", None)
        if cache is None:
            cache = self._team_title_hist_cache = {}
        now = time.monotonic()
        hit = cache.get(run_id)
        if hit is not None and now - hit[0] < 5.0:
            return hit[1] or team_name
        try:
            from drifox_zero.application import service as _service

            history = _service("service.session_storage:history")()
            sessions = history.get_team_sessions_by_run_id(run_id) if history is not None else []
            for s in sessions:
                title = (s.get("title") or "").strip()
                if not title or is_default_title(title):
                    continue
                created = str(s.get("saved_at") or "")
                if best is None or (created and created < best[0]):
                    best = (created, title)
        except Exception:
            pass
        resolved = best[1] if best is not None else ""
        if resolved and team_manager is not None:
            try:
                team_manager.set_team_title_for_run_id(resolved, run_id)
            except Exception:
                pass
        cache[run_id] = (now, resolved)
        return resolved or team_name

    @staticmethod
    def _resolve_tab_team_id(window) -> str:
        """计算窗口的 Tab 团队分组 key

        方案 A：分组 key 优先用团队运行标识（_team_run_id）——同一次
        /team --load 的所有成员共享同一 run_id，同组；同一模板多次加载
        产生不同 run_id，不再混组。老窗口（无 _team_run_id）回落团队名
        （_team_name，模板名）兼容；非团队窗口返回 "" 留在独立区。
        """
        if not getattr(window, "_team_agent_name", ""):
            return ""
        run_id = getattr(window, "_team_run_id", "") or ""
        if run_id:
            return run_id
        return getattr(window, "_team_name", "") or "default"

    @staticmethod
    def _team_project_icon_data(window, fallback: str = "") -> tuple:
        """团队框 header 项目 icon 数据（缩写, 颜色）

        数据源**必须为按 run_id 粒度的团队级 project**（TeamManager.
        get_project_for_run_id）：tab_panel 团队框以 run_id（uuid）分组，
        用旧 get_team_project(team_name=DEFAULT_TEAM) 会读到所有团队共享
        的 DEFAULT_TEAM.project，导致多团队并存时 ``后建团队切项目 → 之前
        团队框 header icon 被覆盖`` 的 bug（#5a-fix Plan C）。

        团队级 project 为空（团队尚未统一设置项目）时：回退 fallback 参数
        （调用方传入的"正在切换的目标项目"——广播后团队级即写入，两者一致）；
        fallback 也为空则返回 ("", "")（header 不显示 icon）。
        """
        try:
            from ..dependencies import teams

            tm = teams()
            run_id = TabManagerWindow._resolve_tab_team_id(window)
            team_name = getattr(window, "_team_name", "") or tm.DEFAULT_TEAM
            project = tm.get_project_for_run_id(run_id, team_name=team_name) if run_id else ""
            if not project:
                project = fallback
            if not project:
                return ("", "")
            from ..dependencies import project_meta

            return (project_meta.extract_project_initials(project), project_meta.get_project_color(project, alpha=255))
        except Exception:
            return ("", "")

    def remove_window(self, window):
        """从 Tab 管理器移除窗口（外部 API：按 window 对象定位）"""
        idx = self._window_to_index.get(id(window), -1)
        if idx < 0 or idx >= len(self._windows):
            return
        self._close_window_at(idx)

    def _on_window_destroyed(self):
        # destroyed 传入的是临时 QObject 包装，不能用对象身份和原 QWidget 比较。
        # 旧草稿销毁时新草稿可能已就绪，只清除确实失效的当前引用。
        if self._draft_window is not None and _sip.isdeleted(self._draft_window):
            self._draft_window = None
            self._draft_active = False

    def _close_window_at(self, idx: int):
        """唯一对话视图不销毁，关闭时就地新建。"""
        if idx != 0 or not self._windows:
            return
        self._windows[0]._create_new_session(close_history=True, force_in_place=True)
        self.tabCountChanged.emit(len(self._windows))

    def notification_area(self) -> QRect:
        """让通知留在当前内容区，避开会话导航、输入区和设置侧栏。"""
        settings = getattr(self, "_settings_fullwindow_card", None)
        pages = getattr(settings, "_pages_stack", None)
        if pages is not None and pages.isVisibleTo(self):
            return QRect(pages.mapTo(self, QPoint()), pages.size()).intersected(self.rect())

        chat = self.get_current_window()
        scroll = getattr(chat, "chat_scroll_area", None)
        if scroll is not None and scroll.isVisibleTo(self):
            area = QRect(scroll.mapTo(self, QPoint()), scroll.size()).intersected(self.rect())
            # 原生首页问候语紧贴输入框。优先利用头像上方的留白，短窗至少保留确认按钮的空间。
            if getattr(chat, "_welcome_layout_active", False):
                from .message_card import _EmptyWelcomeViewer

                card = chat._welcome_card_cache.get(chat._window_id)
                viewer = getattr(card, "viewer", None)
                if isinstance(viewer, _EmptyWelcomeViewer) and not _sip.isdeleted(viewer) and viewer.isVisibleTo(self):
                    for anchor in (viewer._icon, viewer._title):
                        if anchor.isVisibleTo(self):
                            bottom = anchor.mapTo(self, QPoint()).y() - 1
                            if bottom - area.top() >= 120:
                                area.setBottom(min(area.bottom(), bottom))
                                return area
            # 全高消息视口延伸到标题和输入框背后。通知只占实际阅读区，
            # 多行草稿、附件托盘和上下卡片改变高度时跟随同一套边界。
            if not getattr(chat, "_welcome_layout_active", False):
                from .chat_viewport import reading_bounds

                top, bottom = reading_bounds(chat)
                viewport = scroll.viewport()
                origin = viewport.mapTo(self, QPoint()).y()
                if bottom > top:
                    area.setTop(max(area.top(), origin + top))
                    area.setBottom(min(area.bottom(), origin + bottom - 1))
            # 最后一条消息的复制、分支等操作紧邻输入区。
            session_bar = getattr(chat, "_session_bar", None)
            if session_bar is not None and session_bar.isVisibleTo(self) and area.height() > 152:
                area.adjust(0, 0, 0, -48)
            return area

        frame = getattr(self, "_chat_frame", None)
        if frame is not None and frame.isVisibleTo(self):
            return QRect(frame.mapTo(self, QPoint()), frame.size()).adjusted(0, 44, 0, -56)
        return self.rect()

    def get_current_window(self):
        """获取唯一对话视图（单窗口化：不再按 tab index 从 _windows 取窗口）。"""
        return self._single_view()

    def _build_ui_context(self) -> "Dict[str, Any]":
        """委托当前活跃聊天窗口构建 UI 上下文（window._build_ui_context 约定）。

        WorkspacePageHost / 内容渲染等路径以 ``window._build_ui_context()`` 取上下文；
        TabManagerWindow 本身不含项目/会话状态，转发给当前 OpenAIChatToolWindow。
        无活跃窗口或委托失败时返回空 dict，避免阻断页面装配。
        """
        win = self.get_current_window()
        if win is not None and hasattr(win, "_build_ui_context"):
            try:
                return win._build_ui_context()
            except Exception as e:
                logger.warning(f"[TabManagerWindow] _build_ui_context 委托失败: {e}")
        return {}

    @property
    def window_count(self) -> int:
        return len(self._windows)

    # ── Tab 回调 ──

    def _sync_window_title(self):
        """将标题同步为当前窗口的会话标题（系统标题栏）"""
        win = self.get_current_window()
        if win:
            # 团队窗口：宿主窗口标题保持会话标题（角色名只进胶囊），避免被角色名污染
            team_agent = getattr(win, "_team_agent_name", "") or ""
            if team_agent:
                t = self._resolve_team_title(win) or win.windowTitle()
            else:
                t = win.windowTitle()
            if t:
                self.setWindowTitle(t)
                return
        self.setWindowTitle("飘狐-DriFox")

    @contextlib.contextmanager
    def _suppress_fade_activation(self):
        """临时跳过旧页快照淡出（程序化激活）；可嵌套，异常安全复位。"""
        prev = getattr(self, "_suppress_tab_fade", False)
        self._suppress_tab_fade = True
        try:
            yield
        finally:
            self._suppress_tab_fade = prev

    def _activate_content_page(self, window) -> None:
        """切换内容区到目标窗口：程序化建页跳过旧页淡出快照。

        用户点击页签才需要淡出过渡；新建/分支标签页的程序化激活旧页快照会
        盖住新页并多一次整页 render（低配机单次可达百 ms），纯亏。

        ⚠️ `_suppress_fade_activation` 依赖 `set_active_index` 在同一调用栈内
        同步 emit tabSelected；若将来改成 queued 连接或 singleShot 延后触发，
        抑制会静默失效并回退到淡出路径。
        """
        if getattr(self, "_suppress_tab_fade", False):
            # 上一次用户点击的淡出可能还没结束：旧页快照会盖住新页，先拆掉
            self._content_area.abort_fade_overlay()
            self._content_area.setCurrentWidget(window)
        else:
            self._content_area.set_current_widget_faded(window)

    # ── 单窗口化：唯一对话视图 / 绑定会话 / 活动会话条 ──

    def _single_view(self):
        """唯一对话视图优先取已登记窗口，再回退到启动草稿。"""
        for view in getattr(self, "_windows", ()) or ():
            if _view_alive(view):
                return view
        draft = getattr(self, "_draft_window", None)
        return draft if _view_alive(draft) else None

    def _ensure_view_registered(self, view) -> int:
        """确保唯一视图登记进 _windows（草稿转正；单窗口列表至多 1 项）。"""
        if view is None:
            return -1
        existing = self._window_to_index.get(id(view), -1)
        if 0 <= existing < len(self._windows) and self._windows[existing] is view:
            return existing
        if view is getattr(self, "_draft_window", None):
            self._draft_window = None
            self._draft_active = False
            try:
                view._is_new_chat_draft = False
            except Exception:
                pass
        self._windows = [view]
        self._window_to_index = {id(view): 0}
        try:
            view.windowTitleChanged.connect(self._sync_window_title, Qt.ConnectionType.UniqueConnection)
            view.ai_state_changed.connect(self._sync_workbench_chat_tab, Qt.ConnectionType.UniqueConnection)
        except (AttributeError, TypeError, RuntimeError):
            pass
        return 0

    def _current_view_session_id(self) -> str:
        """唯一视图当前绑定的会话 id（无则空串）。"""
        view = self._single_view()
        if view is None:
            return ""
        try:
            sm = getattr(view, "session_manager", None)
            sess = sm.get_current_session() if sm is not None else None
            return str(getattr(sess, "session_id", "") or "")
        except Exception:
            return ""

    def defer_session_activation(
        self, session_id: str, message_id: str = "", *, after_bind=None, member: bool = False
    ) -> bool:
        """仅交互导航可延后绑定。分支、交接和插件同步调用仍能立即取得目标会话。"""
        view = self._single_view()
        if not view or not session_id:
            return False
        # 提交已经进入执行端时不可撤销其权威选择；仅保留最后一次交互意图。
        if activation := view.__dict__.get("_history_activation_pending"):
            if activation["request"].session_id == session_id:
                activation["request"].message_id = message_id
                activation["request"].after_bind = after_bind
                activation["next"] = None
            else:
                activation["next"] = lambda: self._request_history_activation(
                    session_id, message_id, after_bind=after_bind, member=member
                )
            return True
        # 连点同一会话只替换定位目标，不重复解压；点击当前会话则撤销跳转。
        pending = view.__dict__.get("_pending_history_load")
        if pending is not None and pending.session_id == session_id and pending.on_ready is not None:
            pending.message_id = message_id
            pending.after_bind = after_bind
            return True
        _cancel_history_jump(view)
        already_selected = self._current_view_session_id() == session_id
        if already_selected and after_bind is None and not message_id:
            return False

        def activate_after_send():
            if self._single_view() is not view:
                return
            if self.defer_session_activation(session_id, message_id, after_bind=after_bind, member=member):
                return
            if self._bind_session(session_id) is not None:
                if message_id:
                    view._jump_to_history_message(message_id)
                if after_bind is not None:
                    after_bind()

        if _defer_navigation_for_send(view, activate_after_send):
            return True
        if already_selected:
            return False
        if session_id in view.__dict__.get("_temp_sessions", {}):
            from .conversation.session_support import _HistoryLoadRequest

            request = _HistoryLoadRequest(session_id, None, message_id, after_bind)
            return self._submit_projected_history_activation(view, None, request, member=member, temporary=True)
        history = view.history_manager
        if not history:
            return False
        # 跨进程历史索引只读本地投影。即使索引缺项，也不能在鼠标事件内等待
        # 执行端 peek/header；后台准备会话时统一读权威快照。
        if callable(projected_revision := getattr(history, "navigation_revision", None)):
            initial = projected_revision(session_id)
            # 团队合并行可能不含成员索引，即使成员正文已落库。
            # 先让执行端后台准备；不能在点击成员时同步读取整段历史。
            if initial is None and not member:
                from ..dependencies import session_activity

                if any(row.session_id == session_id for row in session_activity.list_active()):
                    return False

            def activate_projected(prepared, request):
                if _sip.isdeleted(self) or self._single_view() is not view:
                    return
                latest = projected_revision(session_id)
                if initial is not None and latest is None:
                    # 已知目标被移出索引；保留当前视图，避免恢复已删除或归档的会话。
                    return
                if initial != latest:
                    from ..dependencies import session_activity

                    # 活跃会话在绑定时以执行器为准，避免持续写入造成重新读取自激。
                    if not any(row.session_id == session_id for row in session_activity.list_active()):
                        if self.defer_session_activation(
                            session_id, request.message_id, after_bind=request.after_bind, member=member
                        ):
                            return
                        prepared = None
                if self._submit_projected_history_activation(view, prepared, request, member=member):
                    return
                if self._bind_session(session_id, prepared=prepared) is None:
                    return
                if request.message_id:
                    view._jump_to_history_message(request.message_id)
                if request.after_bind is not None:
                    request.after_bind()

            def open_member_without_history(request):
                if _sip.isdeleted(self) or self._single_view() is not view:
                    return
                if self._bind_session(session_id) is not None:
                    if request.message_id:
                        view._jump_to_history_message(request.message_id)
                    if request.after_bind is not None:
                        request.after_bind()

            view._kick_load_history_messages(
                {},
                session_id,
                on_ready=activate_projected,
                on_missing=open_member_without_history if member and initial is None else None,
                message_id=message_id,
                after_bind=after_bind,
                guard_archive=True,
            )
            return True
        record = history.peek_session_record(session_id)
        # 旧会话可能已被挤出最近列表。只查导航信息，正文仍由后台读取。
        outside_index = record is None
        if outside_index:
            record = history.get_session_header(session_id, allow_full_read=False)
        if not record:
            return False
        from .ui_helpers import is_short_cached_history

        if is_short_cached_history(record):
            return False
        # 新成员刚建立即可输入，首轮以内的草稿切换保持同步。长会话仍交给后台。
        if member and not record.get("messages") and record.get("message_count", 0) in (0, 1):
            return False

        def revision(item):
            return tuple(item.get(key) for key in ("last_time", "message_count", "title", "name", "project"))

        initial = revision(record)

        def activate(prepared, request):
            if _sip.isdeleted(self) or self._single_view() is not view:
                return
            latest = history.peek_session_record(session_id)
            if latest is None and outside_index:
                latest = history.get_session_header(session_id, allow_full_read=False)
            if not latest or history.is_archiving(session_id):
                return
            # 读取期间发生重命名、项目移动或新消息落盘，按最新索引重取。
            # 活跃会话在绑定时会从 runner 取实时内容，持续流式更新不能反复重读。
            if revision(latest) != initial and not view._session_is_running(session_id):
                if self.defer_session_activation(session_id, request.message_id, after_bind=request.after_bind, member=member):
                    return
                prepared = None
            if self._bind_session(session_id, prepared=prepared) is None:
                return
            if request.message_id:
                view._jump_to_history_message(request.message_id)
            if request.after_bind is not None:
                request.after_bind()

        view._kick_load_history_messages(
            {}, session_id, on_ready=activate, message_id=message_id, after_bind=after_bind
        )
        return True

    def _request_history_activation(self, sid, message_id="", *, after_bind=None, member=False):
        if self.defer_session_activation(sid, message_id, after_bind=after_bind, member=member):
            return
        view = self._bind_session(sid)
        if view is not None:
            if message_id:
                view._jump_to_history_message(message_id)
            if after_bind is not None:
                after_bind()

    def _submit_projected_history_activation(self, view, prepared, request, *, member=False, temporary=False):
        """普通历史（含跨项目、工作树与运行中会话）走有回执的能力池；同步插件入口仍走 _bind_session。"""
        if prepared is None and not temporary:
            return False
        record = prepared[0] if prepared is not None else {}
        backend = view.backend
        supports = getattr(backend, "supports_history_activation", None)
        if not callable(supports) or not supports():
            return False
        old = view.session_manager.get_current_session()
        if (
            old is None or getattr(old, "_empty_history_cleanup_pending", False)
            or (view.__dict__.get("_is_streaming") and _waiting_for_submit(view))
        ):
            return False

        from uuid import uuid4
        from weakref import ref

        nonce = uuid4().hex
        pending = {"request": request, "previous": old, "navigation": nonce, "next": None}
        request.on_ready = None
        view._history_activation_pending = pending
        view._loading_session_id = request.session_id
        owner, window = ref(self), ref(view)

        def settled(receipt, error):
            host, live = owner(), window()
            if host is None or live is None or _sip.isdeleted(host) or live.__dict__.get("_is_destroyed"):
                return
            if live.__dict__.get("_history_activation_pending") is not pending:
                return
            try:
                current = live.session_manager.get_current_session()
                activated = (
                    error is None and isinstance(receipt, dict)
                    and receipt.get("status") == "activated" and receipt.get("navigation") == nonce
                    and current is not None and current.session_id == request.session_id
                )
                if activated:
                    backend.install_activation_projection(receipt)
                    if receipt["projection"].get("team_scope_known"):
                        live._activation_team_scope = (request.session_id, receipt["projection"]["team_scope"])
                    live._switch_to_session_by_id(
                        request.session_id, prepared=prepared,
                        activation={**receipt, "previous": old},
                    )
                    # 当前选中已是执行端回执；更新宿主的选中 UI，不重复恢复历史。
                    host._bind_session(request.session_id, activation_ticket=pending)
                    # 延后一拍释放展示快照，使同一事件循环内的侧栏/待办通知复用它。
                    def release_projection():
                        backend.clear_activation_projection(receipt)
                        if team := receipt.get("team_context"):
                            if live.__dict__.get("_activation_team_title") == (team["identity"].get("run_id", ""), team["title"]):
                                live.__dict__.pop("_activation_team_title", None)
                        if live.__dict__.get("_activation_team_scope") == (
                            request.session_id, receipt["projection"]["team_scope"]
                        ):
                            live.__dict__.pop("_activation_team_scope", None)

                    QTimer.singleShot(0, release_projection)
                    if pending["next"] is None:
                        if request.message_id:
                            live._jump_to_history_message(request.message_id)
                        if request.after_bind is not None:
                            request.after_bind()
                elif error is None and isinstance(receipt, dict) and receipt.get("status") == "legacy_team":
                    # 尚未登记的历史团队成员通过原入口完成生命周期；执行端未切换。
                    if prepared is not None:
                        prepared[0].pop("_open_ticket", None)
                    def legacy_bind():
                        if host._bind_session(request.session_id, prepared=prepared) is not None:
                            if request.message_id:
                                live._jump_to_history_message(request.message_id)
                            if request.after_bind is not None:
                                request.after_bind()

                    if pending["next"] is None:
                        pending["next"] = legacy_bind
                elif current is not None and current.session_id == request.session_id:
                    # 连接已提交选择但后续绑定步骤失败：以现有权威会话恢复可见状态，不重放命令。
                    live._switch_to_session_by_id(
                        request.session_id, prepared=prepared,
                        activation={"previous": old, "session_ids": None, "partial": True},
                    )
                else:
                    from ..qt.info_bar import InfoBar

                    logger.warning(
                        "[History] 异步激活未完成: status={}, error={}, current_matches={}, selected_matches={}",
                        (receipt or {}).get("status"), error,
                        (receipt or {}).get("current_matches"), (receipt or {}).get("selected_matches"),
                    )
                    InfoBar.warning("无法打开会话", "切换未完成，请重试。", parent=live.window())
            except Exception:
                logger.exception("异步历史绑定投影失败")
            finally:
                if live.__dict__.get("_history_activation_pending") is pending:
                    live._history_activation_pending = None
                    live._loading_session_id = ""
                if next_action := pending["next"]:
                    QTimer.singleShot(0, next_action)

        try:
            backend.activate_history_async(
                request.session_id, expected_session_id=old.session_id, navigation=nonce,
                ticket=record.get("_open_ticket"), settled=settled,
                dirty=bool(view.__dict__.get("_session_dirty")),
                pinned=getattr(old, "pin_on_first_save", False) is True,
                workdir_hint=view.__dict__.get("_current_workdir", {}).get(record.get("project") or "默认项目"),
                temporary_target=temporary,
            )
        except Exception as exc:
            settled(None, exc)
        return True

    def _bind_session(self, session_id: str, *, activate: bool = True, prepared=None, activation_ticket=None):
        """在唯一对话视图上绑定 session_id（切会话 = 在该视图上载入目标会话）。"""
        sid = str(session_id or "")
        view = self._single_view()
        if view is None or not sid:
            return None
        if (pending := view.__dict__.get("_history_activation_pending")) and activation_ticket is not pending:
            # 插件同步入口不接受未结算的目标；不能返回仍显示旧会话的窗口。
            return None
        try:
            self._ensure_view_registered(view)
            if not getattr(self, "_wb_startup_restored", False):
                # 启动后首个会话：恢复上次持久化的展开/折叠偏好；之后新会话默认收起/展开
                self._wb_startup_restored = True
                if self._desktop_state is None or self._desktop_state.enabled:
                    cfg = base_settings()
                    self._wb_visible_by_scope.setdefault(sid, bool(cfg.ui_workbench_visible.value))
                    self._sidebar_collapsed_by_scope.setdefault(sid, bool(cfg.ui_sidebar_collapsed.value))
            prev_sid = self._current_view_session_id()
            if prev_sid == sid and getattr(view, "_pending_history_load", None):
                _cancel_history_jump(view)
            if prev_sid != sid:
                _flush_busy_sends(view)
                # 同步调用方可能直接操作返回的会话。提交期间不能把原视图当成目标返回。
                if view.__dict__.get("_is_streaming") and _waiting_for_submit(view):
                    return None
                if prepared is None:
                    view._switch_to_session_by_id(sid)
                else:
                    view._switch_to_session_by_id(sid, prepared=prepared)
                if self._current_view_session_id() != sid:
                    return None
            if activate:
                with self._suppress_fade_activation():
                    self._apply_active_window_switch(view, -1)
                strip = getattr(self, "_activity_strip", None)
                if strip is not None:
                    strip.set_active_session(sid)
        except Exception:
            logger.exception(f"[TabManagerWindow] 绑定会话失败: {sid}")
            return None
        return view

    def _init_activity_strip(self) -> None:
        """初始化活动会话条：TabPanel 的 tab 列表改由 ConversationService 活动表驱动。"""
        if getattr(self, "_activity_strip", None) is not None:
            return
        try:
            from ..dependencies import session_activity
            from .activity_strip import ActivityStrip

            self._activity_strip = ActivityStrip(self._tab_panel, on_activate=self._on_activity_strip_activated)
            self.activity_changed.connect(self._on_activity_changed_ui)
            # 保持 Qt 接收者活到原生销毁，再从注册时的服务移除同一个回调。
            listener = self._on_service_activity_changed

            def unsubscribe():
                nonlocal listener
                if listener is not None:
                    try:
                        session_activity.remove_activity_listener(listener)
                    except Exception as exc:
                        logger.warning(f"[TabManager] 活动条退订失败: {exc}")
                    else:
                        listener = None

            session_activity.add_activity_listener(listener)
            self._unsubscribe_activity = unsubscribe
            self.destroyed.connect(unsubscribe)
            self._activity_strip.sync(session_activity.list_active())
            # 资源管控：定时冷却回收（释放无引用/切走会话的运行时与引擎）
            if getattr(self, "_service_sweep_timer", None) is None:
                self._service_sweep_timer = QTimer(self)
                self._service_sweep_timer.setInterval(30000)
                self._service_sweep_timer.timeout.connect(self._on_service_sweep)
                self._service_sweep_timer.start()
        except Exception:
            logger.exception("[TabManagerWindow] 活动会话条初始化失败")

    def _on_service_sweep(self) -> None:
        """定时清理：释放超过冷却 TTL 的无引用会话运行时，由会话服务执行释放钩子。"""
        try:
            from ..dependencies import session_activity

            session_activity.schedule_sweep()
        except Exception:
            logger.exception("[TabManagerWindow] 会话运行时冷却回收失败")

    def _on_service_activity_changed(self, session_id, row) -> None:
        """ConversationService 活动表监听（可能来自 worker 线程）→ 投回主线程 UI 槽。"""
        try:
            self.activity_changed.emit(str(session_id or ""), row)
        except Exception:
            pass

    def _on_activity_changed_ui(self, session_id: str, row) -> None:
        strip = getattr(self, "_activity_strip", None)
        if strip is None:
            return
        try:
            cur_sid = self._current_view_session_id()
            # 当前查看的会话 = 已读基准：后台会话运行结束才转未读滞留，
            # 正在看的那一行直接消失（见 ActivityStrip._on_removed）
            strip.set_active_session(cur_sid)
            strip.apply(session_id, row)
            if cur_sid == session_id:
                if row is not None:
                    strip.set_active_session(session_id)
                self._sync_workbench_chat_tab()
        except Exception:
            logger.exception("[TabManagerWindow] 活动会话条更新失败")
            return
        # 活动表是后台成员会话状态的权威来源：状态迁移（running/waiting_answer/
        # error/移出）不伴随切会话，须主动刷新共享团队抽屉，否则成员卡片停在旧状态。
        try:
            self._sync_team_tray()
        except Exception:  # noqa: BLE001 - 抽屉刷新失败不拦活动条更新
            logger.exception("[TabManagerWindow] 团队抽屉状态刷新失败")

    def _on_activity_strip_activated(self, session_id: str) -> None:
        """用户点了活动会话条上的会话 → 绑定到唯一对话视图。"""
        if not self.defer_session_activation(session_id):
            self._bind_session(session_id)

    def _on_tab_selected(self, index: int):
        """活动会话条选中：index 是条上行号（不再是窗口索引），译成 sid 后绑定。

        strip.muted 为真时的 tabSelected 是活动表投影（增删行）导致的自动选中，不是用户点击，忽略；
        已绑定的会话重复点击也不再重复载入。
        """
        strip = getattr(self, "_activity_strip", None)
        if strip is None or strip.muted:
            return
        self._draft_active = False
        sid = strip.session_at(index)
        if sid and not self.defer_session_activation(sid) and sid != self._current_view_session_id():
            self._bind_session(sid)

    def _apply_active_window_switch(self, win, index: int):
        """切换到目标窗口（普通标签页或唯一新建页草稿）：内容区/浮动卡/工作台/标题同步。

        index 为 Tab 索引；唯一新建页草稿不在 _windows 中，传 -1。
        """
        if win is not None:
            # ★ 切页保宽：工作台显隐是 per-tab 记忆，切页瞬切会重分配 splitter
            #   空间，窗口放不下时左栏被压窄且 TabPanel 同步折叠；切回后释放的
            #   空间全归对话区，左栏宽度被永久污染（挤压自动展开要求窗口总宽
            #   增长 ≥_AUTO_EXPAND_GROWTH，布局性释放不触发）。记录切前左栏
            #   宽度/折叠态并抑制切页期折叠，切页完成后按「切页前后不变」恢复。
            _prev_left_w = 0
            _prev_collapsed = False
            _target_collapsed = False
            try:
                _sizes = self._splitter.sizes()
                _prev_left_w = _sizes[0] if _sizes else 0
                # 左侧边栏折叠态按会话独立记忆（对齐右侧工作台）：目标会话意图
                # 决定切页后的折叠态；无记录默认展开。
                _target_collapsed = self._sidebar_collapsed_for_scope(self._wb_scope_key())
                _prev_collapsed = _target_collapsed
                # ★ 全局统一宽度（2026-11-02 语义定案，替代 per-tab 记忆）：
                #   所有标签页共享同一宽度真源 _saved_panel_frame_width，
                #   最后一次拖拽对每页生效，切页宽度恒定。
                #   展开态以意图宽为恢复基准：即时宽度可能已被工作台挤压
                #   污染（切回后空间释放，意图宽仍有效且可达）；saved 缺省
                #   （从未拖拽）时退化为即时宽。折叠态用折叠宽。
                # 左侧卡片的进退场由两个 splitter 同步控制。此时截到的宽度
                # 包含临时槽位，延迟还原会在退场后把 308px 的侧栏重新拉到 420px。
                wrapper = getattr(self, "_global_left_wrapper", None)
                if getattr(wrapper, "_host_animating", False):
                    _prev_left_w = 0
                elif getattr(self._tab_panel, "_left_card_present", False):
                    _prev_collapsed = bool(self._tab_panel._collapsed)
                elif _prev_collapsed:
                    _prev_left_w = self._tab_panel._collapsed_min_width + _FRAME_PADDING_X
                else:
                    _prev_left_w = self._tab_switch_baseline_width(_prev_left_w, False)
                # 快照切页时刻的意图宽：restore 执行时（含 250ms 动画重试）若
                # 基准已变（中间发生了新拖拽/挤压恢复/卡片编排），放弃恢复
                self._tab_switch_saved_snapshot = (
                    "saved",
                    getattr(self, "_saved_panel_frame_width", None),
                )
                logger.debug(
                    f"[TSW] 切页 idx={index} raw={_sizes[0] if _sizes else 0} collapsed={_prev_collapsed} "
                    f"baseline={_prev_left_w} saved={self._tab_switch_saved_snapshot}"
                )
                self._tab_panel.set_auto_collapse_suppressed(_prev_left_w > 0)
                # ★ 卡片态快照：记录切页瞬间（目标页投影前）left 卡片区显隐。
                #   restore 执行时与此刻不一致 → 宽度基准不可迁移（见守卫）。
                self._tab_switch_card_active_snapshot = bool(self._left_card_area_active())
            except Exception:
                pass
            self._tab_switch_seq += 1
            seq = self._tab_switch_seq
            workbench_was_hidden = self._workbench_frame.isHidden()
            self._dismiss_workbench_preview()
            self._wb_collapsed_by_squeeze = False
            self._sidebar_auto_collapsed_by_workbench = False
            self._wb_yielded_width = None
            # [ANIM #A4] 用户点击页签走淡出过渡；程序化/启动恢复直接切页。
            pages = getattr(self, "_workspace_page_host", None)
            if pages:
                pages.remember_team_view()
            self._activate_content_page(win)
            self._sync_team_title_to_view(win)
            self.activeTabChanged.emit(index)
            # 左侧边栏折叠态按目标会话意图瞬切（与右侧工作台同款会话独立）
            try:
                if getattr(self._tab_panel, "_left_card_present", False):
                    # 让位期间只记录关闭卡片后的目标，不能把切会话当成用户点击收起。
                    self._left_card_prev_collapsed = _target_collapsed
                elif bool(self._tab_panel._collapsed) != _target_collapsed:
                    self._tab_panel._collapsed_by_squeeze = False
                    self._tab_panel.set_collapsed(_target_collapsed)
                    wrapper = getattr(self, "_global_left_wrapper", None)
                    if getattr(wrapper, "_pending_host_hide", False):
                        # 退场途中换到不同折叠态的会话，重定向同一动画。
                        # 普通折叠入口会把尚含卡片槽位的当前宽度存成用户宽度。
                        self._left_card_prev_collapsed = _target_collapsed
                        self._on_left_card_area_toggled(False)
                    else:
                        self._on_sidebar_toggled(_target_collapsed, animate=False, auto=True)
            except Exception:
                pass
            # 卡片单实例挂全局容器，按目标会话的可见记录恢复。
            _wid = getattr(win, "_window_id", None)
            try:
                # [统一会话/P4b] 作用域键 = 当前绑定会话 session_id（回退 window_id）：
                # 工作台页签集合与浮动卡可见集合按会话独立记忆，切会话即切换作用域
                _scope = self._current_view_session_id() or _wid
                if _scope:
                    # 工作台页签集合同样 per-scope 独立：切走前快照、切回恢复；
                    # 新会话首次进入默认只有一个开始页（不继承上一个的 tab）
                    _wb = getattr(self, "workbench_panel", None)
                    if _wb is not None:
                        _wb.switch_scope(_scope)
                    from ..ui_plugin_registry import UIPluginRegistry

                    UIPluginRegistry.get_instance().sync_floating_cards_to_tab(_scope)
            except Exception:
                pass
            if seq != self._tab_switch_seq:
                return
            # 先合并卡片显隐，再确定槽位。切换会话要在首帧使用目标布局，
            # 不让上一会话的空槽和开合动画跟着新的正文一起移动。
            slot = self._global_left_wrapper
            was_hidden = slot.isHidden()
            self._global_left_container.flush_pending_layout()
            slot.flush_pending_visibility()
            if self._left_card_anim is not None and self._left_card_anim.state() == QVariantAnimation.Running:
                self._left_card_anim.stop()
                self._on_left_card_anim_finished()
            if was_hidden != slot.isHidden():
                # 同步计入或移除内层分隔条，防止下一帧图标列再偏移一个把手宽度。
                self._sidebar_splitter.refresh()
            if pages:
                pages.restore_team_view(self._current_view_session_id() or _wid)
            # Phase E：发布 Tab 切换事件
            try:
                from ..dependencies import base_events, event_bus

                event_bus().publish(
                    base_events.EV_TAB_SWITCHED,
                    tab_index=index,
                    window_id=_wid,
                )
            except Exception:
                pass
            # 同名会话切换不发 windowTitleChanged，仍需同步状态。
            self._sync_window_title()
            self._sync_workbench_chat_tab()
            # 🆕 会话数据即时同步：切回窗口时历史卡片/欢迎卡片可能已过期
            # （切走期间其他窗口对话/删除/重命名会话 → 本窗口 isVisible=False
            # 期间 refresh_history_card_if_visible 被跳过，且欢迎卡片缓存未失效）。
            # 仅刷新本窗口（broadcast=False），避免切换动作广播全窗口风暴。
            try:
                if hasattr(win, "_notify_history_data_changed"):
                    win._notify_history_data_changed(broadcast=False)
            except Exception:
                pass
            # 补刷新延迟的主题变更（Tab 模式下主题刷新跳过非可见窗口）
            if getattr(win, "_theme_needs_refresh", False):
                try:
                    # P5b（V2 方案 A）：按置位时记录的 scope 精确补刷——
                    # theme→只刷颜色、font_family→只刷字体、font_size→只刷字号、
                    # None→全量刷新。scope 取自 _theme_needs_refresh_scope
                    # （batched 路径记录 final_scope，dispatch_refresh 路径记录
                    # "theme"），补刷后清空避免残留。
                    scope = getattr(win, "_theme_needs_refresh_scope", None) or None
                    win._apply_runtime_ui_settings(scope=scope, _skip_global=True)
                    win._theme_needs_refresh = False
                    win._theme_needs_refresh_scope = None
                except Exception:
                    logger.exception("切回标签页时刷新外观失败")
            # 激活信号或插件回调可能同步切走，后续布局交给最新会话。
            if seq != self._tab_switch_seq:
                return
            # 切会话按目标会话上下文恢复工作台显隐（无记录 = 收起，对齐 codefox）
            if getattr(self, "workbench_panel", None) is not None:
                wanted = self._wb_visible_for_scope(self._wb_scope_key())
                self._wb_collapsed_by_squeeze = wanted and not self.is_workbench_fullscreen() and not self._workbench_fits()
                if self._wb_collapsed_by_squeeze:
                    self._wb_squeeze_scope = self._wb_scope_key()
                    self._wb_squeeze_width = sum(self._splitter.sizes())
                visible = wanted and not self._wb_collapsed_by_squeeze
                if visible != self.is_workbench_visible() or (
                    self._wb_anim is not None and self._wb_anim.state() == QVariantAnimation.Running
                ):
                    self._apply_workbench_visible(visible, animate=False, preserve_sidebar=True)
                elif visible:
                    if not self.is_workbench_fullscreen():
                        self._set_wb_width_now(self._workbench_target_width())
                    QTimer.singleShot(0, lambda: self.refresh_workbench() if seq == self._tab_switch_seq else None)
                # 恢复左侧插件时也可能提前收起工作台，外层把手须与显隐一起落位。
                if workbench_was_hidden != self._workbench_frame.isHidden():
                    self._splitter.refresh()
            # 切页完成：下一事件循环恢复切前左栏宽度并解除折叠抑制（等
            # QSplitter 重分配与工作台瞬切落位稳定后统一还原）
            if _prev_left_w > 0:
                QTimer.singleShot(
                    0,
                    lambda: self._restore_tab_frame_after_tab_switch(_prev_left_w, _prev_collapsed, seq),
                )

    def _on_tab_close_requested(self, index: int):
        """活动条行的关闭：报错行 → dismiss_error；运行/等待行 → stop + 移出活动表。

        唯一对话视图不销毁（单窗口化）。
        """
        strip = getattr(self, "_activity_strip", None)
        if strip is None:
            return
        sid = strip.session_at(index)
        if not sid:
            return
        from ..dependencies import conversation_activity
        from ..dependencies import session_activity

        svc = session_activity
        row = svc.activity(sid)
        if row is None:
            # 后台完成后活动表已移除，只清掉用户手动关闭的未读行。
            if strip.is_unread(sid):
                strip.discard(sid)
            return
        view = self._single_view()
        if view is not None:
            view._discard_session_requests(sid)
        if row.state == conversation_activity.ActivityState.ERROR:
            svc.dismiss_error(sid)
        else:
            if view is not None and self._current_view_session_id() == sid:
                view._on_stop_clicked()
            if svc.snapshot(sid).get("running") or svc.pending_count(sid):
                svc.stop(sid)
            self._drop_session_workspace_state(sid)

    def _drop_session_workspace_state(self, scope: str) -> None:
        """会话关闭/删除/归档：释放该会话的工作台上下文与插件占用（对齐 codefox）。

        - 工作台显隐/页签记忆、replace 卡片分桶；
        - 工作台页签集合（WorkbenchPanel.drop_scope）；
        - 浮动卡可见集合、工作台卡片打开集合、动态插件页签 widget、无引用卡片实例
          （UIPluginRegistry.drop_scope_state）；
        - 活动条未读滞留行（会话已删除/关闭，未读不能复活）。
        """
        scope = str(scope or "")
        if not scope:
            return
        strip = getattr(self, "_activity_strip", None)
        if strip is not None:
            try:
                strip.discard(scope)
            except Exception:
                pass
        for mem in (
            getattr(self, "_wb_visible_by_scope", None),
            getattr(self, "_wb_tab_by_scope", None),
            getattr(self, "_wb_auto_expanded_by_scope", None),
            getattr(self, "_sidebar_collapsed_by_scope", None),
        ):
            if isinstance(mem, dict):
                mem.pop(scope, None)
        pages = getattr(self, "_workspace_page_host", None)
        if pages is not None:
            try:
                pages.release_team_window(scope)
            except Exception:
                logger.exception(f"[TabManager] 释放团队页面失败: {scope}")
        try:
            self._replace_open.pop(scope, None)
            self._replace_active.pop(scope, None)
        except Exception:
            pass
        panel = getattr(self, "workbench_panel", None)
        if panel is not None:
            try:
                panel.drop_scope(scope)
            except Exception:
                pass
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().drop_scope_state(scope)
        except Exception:
            logger.exception(f"[TabManager] 清理会话工作区状态失败: {scope}")

    def _on_team_close_requested(self, team_id: str):
        """团队关闭按钮回调：解散整个团队（团队全部成员会话解绑成员身份，会话保留）。

        会话化：成员身份 = session_id。当前绑定会话走窗口完整离开路径
        （清投影标记/权限/默认智能体）；其余成员会话逐一解绑（后台成员离队）。
        """
        if not team_id:
            return
        from ..dependencies import teams

        tm = teams()
        try:
            members = tm.get_members(run_id=team_id) or []
            if not members:
                # 旧分组可能只有团队名。过期/重复的关闭请求绝不能落到其他运行。
                members = [
                    m for m in tm.get_members(run_id="") or []
                    if not m.get("run_id") and (m.get("team_label") or "default") == team_id
                ]
        except Exception as exc:
            logger.warning(f"[TabManager] 读取团队成员失败，取消解散 {team_id}: {exc}")
            return
        member_ids = [str(m.get("window_id") or "") for m in members if m.get("window_id")]
        if not member_ids:
            return

        cur_sid = self._current_view_session_id()
        cur_win = self.get_current_window()
        for mid in member_ids:
            if mid == cur_sid and cur_win is not None and hasattr(cur_win, "_handle_team_leave"):
                try:
                    cur_win._handle_team_leave(silent=True, batch_disband=True)
                    continue
                except Exception as e:  # noqa: BLE001
                    logger.error(f"[TabManager] 当前会话离开团队失败: {e}")
            try:
                leave_fn = getattr(cur_win, "_leave_team_member_session", None)
                if callable(leave_fn):
                    leave_fn(mid, save_now=False)
                else:
                    tm.leave_team(mid, save_now=False)
            except Exception as e:  # noqa: BLE001
                logger.error(f"[TabManager] 退出团队失败: {e}")

        try:
            tm.flush_pending_saves()
        except Exception:
            pass
        try:
            sync = getattr(cur_win, "_sync_active_windows_to_team_manager", None)
            if callable(sync):
                sync()
        except Exception as e:  # noqa: BLE001
            logger.error(f"[TabManager] 解散后同步活跃会话失败: {e}")
        try:
            rearm = getattr(cur_win, "_start_team_watcher", None)
            if callable(rearm) and tm.get_members():
                rearm()
            self._sync_team_tray()
        except Exception as exc:
            logger.warning(f"[TabManager] 解散后刷新团队失败: {exc}")
        notify = getattr(cur_win, "_notify_history_data_changed", None)
        if callable(notify):
            notify()

    def _on_team_add_member_requested(self, team_id: str):
        self._dispatch_team_action(team_id, "_handle_team_add_member", "新建成员")

    def _on_team_new_task_requested(self, team_id: str):
        self._dispatch_team_action(team_id, "_handle_team_new_task", "新建任务")

    def _dispatch_team_action(self, team_id: str, method: str, action: str) -> None:
        """优先使用匹配团队的窗口，单视图下也可从当前成员会话确认所属运行。"""
        if not team_id:
            return

        ref_win = None
        for win in self._windows:
            try:
                if self._resolve_tab_team_id(win) == team_id:
                    ref_win = win
                    break
            except Exception:
                continue

        if ref_win is None:
            try:
                from ..dependencies import teams

                cur = self.get_current_window()
                sid = self._current_view_session_id()
                if cur is not None and sid and teams().get_member_run_id(sid) == team_id:
                    ref_win = cur
            except Exception:
                pass
        if ref_win is None:
            logger.warning(f"[TabManager] {action}：未找到 team_id={team_id} 的窗口")
            return

        handler = getattr(ref_win, method, None)
        if not callable(handler):
            logger.warning(f"[TabManager] {action}：窗口缺少 {method} 处理器")
            return
        try:
            handler()
        except Exception as exc:
            logger.error(f"[TabManager] {action}失败: {exc}")

    def _apply_view_project(self, view, project: str) -> None:
        """把项目上下文写到唯一视图（单窗口化替换旧 _build_new_window 的项目复制段）。"""
        proj = str(project or "").strip()
        if not proj or proj == getattr(view, "_current_project", None):
            return
        try:
            view._current_project = proj
            backend = getattr(view, "backend", None)
            if backend is not None:
                backend.current_project = proj
                te = getattr(backend, "tool_resources", None)
                if te is not None:
                    te.set_current_project(proj)
            label = getattr(view, "_project_label", None)
            if label is not None:
                label.setText(proj)
            if hasattr(view, "_refresh_project_branch_style"):
                view._refresh_project_branch_style()
            # 单窗口化复用同一视图：旧 _build_new_window 由新窗口构造期同步工作目录，
            # 这里只换项目字段，流式保护分支切项目后新会话的 workdir 会残留旧项目
            # 根路径（欢迎卡/工具写入都对不上）→ 显式同步。
            if hasattr(view, "_sync_working_directory"):
                view._sync_working_directory()
        except Exception:
            pass

    def spawn_tab(
        self,
        source_window,
        *,
        new_session: bool = False,
        session_record: "dict | None" = None,
        project: "str | None" = None,
        branch: bool = False,
        branch_messages: "list | None" = None,
        branch_name: "str | None" = None,
        prepared_branch=None,
        temp_scope: bool = False,
    ) -> "OpenAIChatToolWindow | None":
        """单窗口化：不再新建窗口；把目标会话绑定到唯一对话视图并返回它。

        - session_record：在唯一视图上切到该会话（_switch_to_session_by_id）
        - branch：以当前会话/给定消息为源，在唯一视图上创建分支会话
        - 其它：在唯一视图上新建会话（_create_new_session，force_in_place）
        """
        view = self._single_view() or source_window
        if view is None:
            return None
        try:
            if not self.isVisible():
                self.show()
            self._ensure_view_registered(view)
            if session_record is not None and not branch:
                sid = str((session_record or {}).get("session_id") or "")
                if sid and self._current_view_session_id() == sid:
                    _cancel_history_jump(view)
                    strip = getattr(self, "_activity_strip", None)
                    if strip is not None:
                        strip.set_active_session(sid)
                    return view
                if sid and _defer_navigation_for_send(view, lambda: self._bind_session(sid)):
                    return None  # 尚未绑定，同步调用方不能立即在原会话定位消息。
                return self._bind_session(sid) if sid else None
            if branch:
                cur = getattr(source_window, "session_manager", None)
                cur_session = cur.get_current_session() if cur else None
                if getattr(cur_session, "is_temp", False) or getattr(source_window, "_is_temp_scope", False):
                    return None
                messages = (
                    list(branch_messages)
                    if branch_messages is not None
                    else list(getattr(cur_session, "messages", []) or [])
                )
                if messages:
                    _flush_busy_sends(view)
                    name = branch_name or (
                        ((cur_session.name or "对话") if cur_session is not None else "对话") + " [分支]"
                    )
                    if view.__dict__.get("_is_streaming") and _waiting_for_submit(view):
                        from copy import deepcopy

                        # 保留点击时的分支边界，原会话之后写入的提问不能混入分支。
                        snapshot = deepcopy(messages) if prepared_branch is None else messages
                        _defer_navigation_for_send(
                            view,
                            lambda: self.spawn_tab(
                                view,
                                branch=True,
                                branch_messages=snapshot,
                                branch_name=name,
                                project=project,
                                prepared_branch=prepared_branch,
                            ),
                        )
                        return view
                    view._create_branched_session(
                        messages,
                        name,
                        project=project or getattr(source_window, "_current_project", "") or "",
                        prepared_branch=prepared_branch,
                    )
                    with self._suppress_fade_activation():
                        self._apply_active_window_switch(view, -1)
                return view
            if _defer_navigation_for_send(view, lambda: self.enter_new_chat(temp_scope=temp_scope, project=project)):
                return view
            # 流式中切项目同样复用唯一视图，首帧要和普通切项目一致。
            project_switch = bool(project and project != getattr(view, "_current_project", ""))
            if project:
                self._apply_view_project(view, project)
            if temp_scope and hasattr(view, "set_temp_scope"):
                try:
                    view.set_temp_scope(True)
                except Exception:
                    pass
            view._create_new_session(close_history=True, force_in_place=True, project_switch=project_switch)
            return view
        except Exception as e:
            logger.warning(f"[TabManagerWindow] spawn_tab 失败: {e}")
            return None

    def _is_temp_session(self, sid: str) -> bool:
        view = self._single_view()
        if not sid or view is None:
            return False
        if sid in view.__dict__.get("_temp_sessions", {}):
            return True
        if self._current_view_session_id() == sid and getattr(view, "_is_temp_scope", False):
            return True
        session = view.backend.session_by_id(sid)
        return bool(getattr(session, "is_temp", False))

    def _on_tab_branch_requested(self, index: int):
        """活动条右键分支：以该行会话为源，在唯一对话视图上创建分支会话。"""
        strip = getattr(self, "_activity_strip", None)
        view = self._single_view()
        if strip is None or view is None:
            return
        sid = strip.session_at(index)
        if not sid or self._is_temp_session(sid):
            return

        def branch():
            if self._current_view_session_id() == sid and not view._prepare_large_branch():
                self.spawn_tab(view, branch=True)

        # 连点其它会话会撤销待执行的分支，避免对新选中的会话执行旧操作。
        if self.defer_session_activation(sid, after_bind=branch):
            return
        if self._current_view_session_id() == sid or self._bind_session(sid) is not None:
            branch()

    def _on_tab_switch_session_requested(self, index: int):
        """活动条右键「切换会话」：绑定该会话并展开左侧历史会话卡。"""
        strip = getattr(self, "_activity_strip", None)
        sid = strip.session_at(index) if strip is not None else ""
        if not sid:
            return
        try:
            if self.defer_session_activation(sid, after_bind=self._show_active_history):
                return
            if self._bind_session(sid) is not None:
                self._show_active_history()
        except Exception as e:
            logger.warning(f"[TabManagerWindow] 切换会话失败: {e}")

    def _show_active_history(self):
        """绑定完成后才展开历史会话卡，避免误开在原会话的工作台。"""
        registry = None
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry.get_instance()
        except Exception:
            registry = None
        if registry is None:
            return
        card_id = "history-manager"
        try:
            from .cards.card_manager import GLOBAL_WINDOW_ID

            card_manager = getattr(self, "_card_manager", None)
            wid = getattr(self, "_window_id", None) or GLOBAL_WINDOW_ID
            visible = False
            if card_manager is not None:
                visible = card_manager.is_card_visible(card_id, wid)
            if not visible and hasattr(self, "workbench_panel"):
                try:
                    visible = self.workbench_panel.has_card_tab(card_id)
                except Exception:
                    visible = False
            if not visible:
                registry.toggle_floating_card(card_id, main_widget=self.get_current_window())
        except Exception as e:
            logger.warning(f"[TabManagerWindow] 打开历史会话失败: {e}")
            return
        # 3) 按新活跃窗口重刷（当前会话高亮 / 分组定位跟随激活窗）
        service = registry.get_service("service.history-manager:history")
        if service is not None:
            try:
                service.refresh()
            except Exception as e:
                logger.warning(f"[TabManagerWindow] 刷新历史会话卡失败: {e}")

    def _on_new_session_in_workspace(self, project: str, worktree_path: str):
        """工作区树选择项目和工作树，两者分别由新建页同步。"""
        source = self.get_current_window()
        project = (project or "").strip() or getattr(source, "_current_project", "") or "默认项目"
        self.enter_new_chat(project=project, worktree_path=(worktree_path or "").strip())

    def _on_new_project_requested(self, folders: list[str] | None = None):
        """工作区树「工作区」标题行 + ：新建项目（名称 + 源文件夹卡片）

        复用当前窗口的 _on_project_open_folder_btn（新建项目弹窗 → 绑定源文件夹
        → 刷新项目选择面板），与拖拽建项目同一数据路径。
        """
        source = self.get_current_window()
        if source is None:
            return
        opener = getattr(source, "_on_project_open_folder_btn", None)
        if callable(opener):
            try:
                if folders:
                    opener(folders)
                else:
                    opener()
            except Exception as e:
                logger.warning(f"[TabManagerWindow] 新建项目失败: {e}")

    def activate_session_window(self, session_id: str) -> bool:
        """把唯一对话视图绑定到 session_id（已绑定则 no-op）。返回是否成功。"""
        return bool(session_id) and self._bind_session(session_id) is not None

    def _on_open_session_record(self, record):
        """工作区树只按 ID 绑定一次，未找到的会话不再经 spawn_tab 重试同一读取。"""
        sid = str(record.get("session_id") or "") if isinstance(record, dict) else ""
        if sid and not self.defer_session_activation(sid):
            self.activate_session_window(sid)

    def refresh_workspace_tree(self, force: bool = False):
        """刷新左侧工作区树（历史会话增删改后调用）

        批2：默认 250ms 防抖合并（连续新建/关闭 tab、批量数据变更时整树
        重建收敛为一次）；force=True 跳过防抖立即执行。
        """
        panel = getattr(self, "_tab_panel", None)
        if panel is None or not hasattr(panel, "refresh_tree"):
            return
        if force:
            panel.refresh_tree()
            return
        timer = getattr(self, "_tree_refresh_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(250)
            timer.timeout.connect(self._flush_tree_refresh)
            self._tree_refresh_timer = timer
        timer.start()

    def _flush_tree_refresh(self):
        """树刷新防抖到期：真正执行 refresh_tree"""
        panel = getattr(self, "_tab_panel", None)
        if panel is not None and hasattr(panel, "refresh_tree"):
            panel.refresh_tree()

    def _on_tab_count_changed_for_tree(self, _count: int):
        """Tab 数量变化 → 刷新工作区树（批2：250ms 防抖合并连续新建/关闭）"""
        panel = getattr(self, "_tab_panel", None)
        if panel is not None and getattr(panel, "current_mode", lambda: "list")() == "tree":
            self.refresh_workspace_tree()

    # ── 唯一新建页草稿（未发送的新建态，不占标签页）──

    def adopt_draft_window(self, window) -> None:
        """启动草稿只挂内容区，不占活动行，首次发送时再登记会话。"""
        if not _view_alive(window):
            return
        if getattr(window, "_workbench_visible_memory", None) is None:
            window._workbench_visible_memory = bool(base_settings().ui_workbench_visible.value)
        stack = getattr(self, "_content_area", None)
        if stack is not None and stack.indexOf(window) < 0:
            stack.addWidget(window)
        self._draft_window = window
        self._draft_active = True
        window._is_new_chat_draft = True
        window.destroyed.connect(self._on_window_destroyed)

        if getattr(self, "_construction_completed", False) and getattr(self, "_tab_panel", None) is not None:
            self._tab_panel.set_active_index(-1)
            if not self._first_window_ready:
                # 首屏先采用上次布局，历史正文在草稿初始化完成后加载。
                scope = self._wb_scope_key()
                collapsed = bool(base_settings().ui_sidebar_collapsed.value)
                if self._desktop_state is not None:
                    self._desktop_state.seed_layout(scope)
                    collapsed = self._desktop_state.sidebar_collapsed(collapsed)
                self._sidebar_collapsed_by_scope.setdefault(scope, collapsed)
            with self._suppress_fade_activation():
                self._apply_active_window_switch(window, -1)
            # 启动动画期间由 main 决定何时揭示主窗口。
            if not self.isVisible() and getattr(self, "_boot_placeholder", None) is None:
                self.show()
        self.tabCountChanged.emit(len(self._windows))

    def _activate_new_session(self, window) -> None:
        """新建完成后立即绑定工作台，覆盖启动、切项目和普通新建入口。"""
        if window is self._draft_window:
            # 首窗先挂草稿，延迟创建会话。两者是同一个新建页，保留现场。
            self._adopt_draft_workbench()
            self._sync_team_tray()
            return
        with self._suppress_fade_activation():
            self._apply_active_window_switch(window, -1)

    def _adopt_draft_workbench(self) -> None:
        """草稿获得会话 ID 后原地交接工作台，不摘挂或重建页签。"""
        from ..ui_plugin_registry import UIPluginRegistry

        sid = self._current_view_session_id()
        panel = getattr(self, "workbench_panel", None)
        if not sid or panel is None:
            return
        previous = panel.adopt_draft_scope(sid)
        if not previous:
            return
        for memory in (
            self._wb_visible_by_scope,
            self._wb_tab_by_scope,
            self._wb_auto_expanded_by_scope,
            self._sidebar_collapsed_by_scope,
        ):
            if previous in memory:
                # 若已在新会话 ID 下操作过，以最新的选择为准。
                memory.setdefault(sid, memory.pop(previous))
        if getattr(self, "_wb_squeeze_scope", None) == previous:
            self._wb_squeeze_scope = sid
        UIPluginRegistry.get_instance().adopt_draft_workbench(previous, sid)

    def promote_draft(self, window) -> int:
        """首发只登记已经显示的草稿，避免重复切页打断工作台布局和页签状态。"""
        if window is None or window is not self._draft_window:
            return -1
        self._adopt_draft_workbench()
        idx = self._ensure_view_registered(window)
        self._sync_window_title()
        self._sync_workbench_chat_tab()
        self.tabCountChanged.emit(len(self._windows))
        return idx

    def _new_chat_is_noop(
        self,
        view,
        *,
        project: "str | None" = None,
        worktree_path: "str | None" = None,
        temp_scope: bool = False,
        team_context: Optional[bool] = None,
    ) -> bool:
        """复用未改变项目、工作树或临时态的空白新建页，避免重建欢迎卡。"""
        try:
            if (
                (worktree_path or "").strip()
                or (project and project != getattr(view, "_current_project", ""))
                or bool(temp_scope) != bool(getattr(view, "_is_temp_scope", False))
                or getattr(view, "_is_streaming", False)
                or getattr(view, "_deferred_send_pending", 0) > 0
            ):
                return False
            manager = getattr(view, "session_manager", None)
            session = manager.get_current_session() if manager is not None else None
            # 空白团队成员页仍有角色和权限，不能当普通新建页复用。
            from .ui_helpers import is_session_empty

            if session is None or not is_session_empty(session):
                return False
            return not (_session_is_team_context(view, session) if team_context is None else team_context)
        except Exception as exc:
            logger.debug(f"[TabManagerWindow] 检查空白新建页失败: {exc}")
            return False

    def enter_new_chat(
        self,
        *,
        temp_scope: bool = False,
        project: "str | None" = None,
        worktree_path: "str | None" = None,
        interactive: bool = False,
        _team_check=None,
    ):
        """新建对话（单窗口化：复用唯一对话视图，就地新建会话；不再创建新窗口/草稿窗口）。"""
        try:
            view = self._single_view()
            if view is None:
                return None
            def retry():
                return self.enter_new_chat(temp_scope=temp_scope, project=project, worktree_path=worktree_path,
                                           interactive=interactive)

            if interactive and (pending := view.__dict__.get("_history_activation_pending")):
                pending["next"] = retry
                return view
            if _defer_navigation_for_send(view, retry):
                return view
            team_context = None
            query_scope = getattr(getattr(view, "backend", None), "query_workspace_team_scope", None)
            if interactive and callable(query_scope):
                sid = view._current_session_id
                if _team_check is not None and _team_check[0] == sid:
                    team_context = _team_check[1]
                elif sid and self._new_chat_is_noop(
                    view, project=project, worktree_path=worktree_path, temp_scope=temp_scope, team_context=False,
                ):
                    # 仅空白页复用需要团队归属；等待异步确认，不阻塞 Qt，也不清草稿。
                    from weakref import ref

                    _cancel_history_jump(view)
                    request = object()
                    view._new_chat_team_check = request
                    owner, window = ref(self), ref(view)

                    def settled(scope, error):
                        host, live = owner(), window()
                        if host is None or live is None or _sip.isdeleted(host) or live.__dict__.get("_is_destroyed"):
                            return
                        if live.__dict__.get("_new_chat_team_check") is not request:
                            return
                        live._new_chat_team_check = None
                        if (host._single_view() is live and live._current_session_id == sid
                                and not live.__dict__.get("_history_activation_pending")
                                and not live.__dict__.get("_pending_history_load")):
                            host.enter_new_chat(temp_scope=temp_scope, project=project, worktree_path=worktree_path,
                                                interactive=True, _team_check=(sid, error is not None or scope is not None))

                    try:
                        query_scope(sid, settled)
                    except Exception as exc:
                        settled(None, exc)
                    return view
                else:
                    team_context = True
            view.__dict__.pop("_new_chat_team_check", None)
            # 幂等：已在空白新建页且本次目标状态未变 → 复用当前页，不再
            # _create_new_session（否则每次点「新建」会销毁并重建欢迎卡片）。
            if self._new_chat_is_noop(
                view, project=project, worktree_path=worktree_path, temp_scope=temp_scope, team_context=team_context,
            ):
                # 空白页也是一次明确选择，撤销尚未完成的历史读取，避免稍后又跳走。
                _cancel_history_jump(view)
                # 旧版本延迟删除或插件卸载可能只留下输入区。保留草稿，补回缺失的首页。
                if (
                    view.__dict__.get("_welcome_layout_active")
                    and not view._first_run_enabled
                    and view.chat_layout.count() == 0
                ):
                    view._show_initial_welcome()
                # 普通新建复用空白页时取消旧的置顶意图，置顶入口会在新建成功后重新设置。
                draft = view.session_manager.get_current_session()
                if getattr(draft, "pin_on_first_save", False) or getattr(draft, "sidebar_section_draft", ""):
                    draft.pin_on_first_save = False
                    draft.sidebar_section_draft = ""
                    view._notify_history_data_changed()
                if hasattr(view, "_close_history_panel"):
                    try:
                        view._close_history_panel()
                    except Exception as e:
                        logger.warning(f"[TabManagerWindow] 新建页收起历史页签失败: {e}")
                return view
            self._ensure_view_registered(view)
            if (interactive and not worktree_path and callable(getattr(getattr(view, "backend", None), "bind_ui_session_async", None))
                    and (temp_scope or bool(getattr(view, "_is_temp_scope", False)) or project)):
                view._create_new_session(
                    close_history=True, force_in_place=True, interactive=True,
                    target_scope=(project or view._current_project, bool(temp_scope)),
                )
                return view
            project_session_created = False
            if project:
                cur_project = getattr(view, "_current_project", "") or ""
                if project != cur_project and hasattr(view, "_on_project_selected"):
                    try:
                        previous_id = self._current_view_session_id()
                        view._on_project_selected(project)
                        current_id = self._current_view_session_id()
                        project_session_created = bool(current_id and current_id != previous_id)
                    except Exception as e:
                        logger.warning(f"[TabManagerWindow] 新建页切换项目失败: {e}")
            worktree_path = (worktree_path or "").strip()
            if worktree_path and hasattr(view, "_switch_to_worktree"):
                try:
                    view._switch_to_worktree(worktree_path)
                except Exception as e:
                    logger.warning(f"[TabManagerWindow] 新建页切换工作树失败: {e}")
            if hasattr(view, "set_temp_scope"):
                try:
                    view.set_temp_scope(bool(temp_scope))
                except Exception as e:
                    logger.warning(f"[TabManagerWindow] 新建页切换临时态失败: {e}")
            # 普通切项目已经绑定了新会话，重复新建会再次清空刚显示的首页。
            if not project_session_created or worktree_path or temp_scope:
                if interactive:
                    view._create_new_session(close_history=True, force_in_place=True, interactive=True)
                else:
                    view._create_new_session(close_history=True, force_in_place=True)
            strip = getattr(self, "_activity_strip", None)
            if strip is not None:
                strip.set_active_session(self._current_view_session_id())
            return view
        except Exception as e:
            logger.warning(f"[TabManagerWindow] 进入新建页失败: {e}")
            return None

    def _on_new_tab_requested(self, temp_scope: bool = False):
        """「新建对话 / 新建临时对话页」→ 进入唯一新建页草稿（发送消息后才生成标签页）。

        Args:
            temp_scope: True 时草稿切换为临时会话态（页内会话不落盘、不进历史）。
        """
        # 批5 5b：壳期（首窗构造中）点击 + → 排队，ready 后由
        # _mark_first_window_ready 补执行恰一次
        if not getattr(self, "_first_window_ready", True):
            self._pending_new_tab_request = True
            self._pending_new_tab_temp_scope = bool(temp_scope)
            return
        self.enter_new_chat(temp_scope=temp_scope, interactive=True)

    def _mark_first_window_ready(self):
        """批5 5b：首窗就绪标记；壳期排队的 + 请求在此补执行恰一次"""
        self._first_window_ready = True
        if getattr(self, "_pending_new_tab_request", False):
            self._pending_new_tab_request = False
            self._on_new_tab_requested(bool(getattr(self, "_pending_new_tab_temp_scope", False)))

    # ── 批5 5a：壳期占位（首窗构造期间覆盖显示）──

    def show_boot_placeholder(self):
        """显示「正在准备会话…」空壳占位（覆盖在内容区上，不动 Tab 栈索引）"""
        if getattr(self, "_boot_placeholder", None) is not None:
            return
        from ..qt.controls import IndeterminateProgressRing

        ph = QWidget(self)
        ph.setObjectName("bootPlaceholder")
        lay = QVBoxLayout(ph)
        lay.setAlignment(Qt.AlignCenter)
        lay.setSpacing(16)
        ring = IndeterminateProgressRing(ph)
        ring.setFixedSize(36, 36)
        lay.addWidget(ring, 0, Qt.AlignCenter)
        text = QLabel("正在准备会话…", ph)
        text.setAlignment(Qt.AlignCenter)
        text.setFont(get_unified_font(14))
        text.setStyleSheet(f"color: {Colors.TEXT_MUTED}; background: transparent; {font_size_css(14)}")
        lay.addWidget(text)
        ph.setStyleSheet("background: transparent;")
        self._boot_placeholder = ph
        self._boot_status = text
        # perf(startup): 两阶段构造壳期 _content_area 未建（complete_construction 前），
        # 占位锚定回退到窗口内容区（标题栏以下全幅）；complete 后锚回真实内容区几何
        anchor = getattr(self, "_content_area", None)
        if anchor is not None:
            ph.setGeometry(anchor.geometry())
        else:
            _tb_h = self.titleBar.height()
            ph.setGeometry(0, _tb_h, self.width(), max(0, self.height() - _tb_h))
        ph.raise_()
        ph.show()

    def set_boot_status(self, message: str) -> None:
        label = getattr(self, "_boot_status", None)
        if label is not None:
            label.setText(message)

    def remove_boot_placeholder(self):
        """首窗就绪后移除壳期占位"""
        ph = getattr(self, "_boot_placeholder", None)
        if ph is None:
            return
        self._boot_placeholder = None
        self._boot_status = None
        ph.deleteLater()

    # ── Tab 面板 UI 插件列表 ──

    def _sync_plugin_titlebar_tabs(self) -> None:
        """同步插件注册的常驻标题栏 tab（无 × 关闭钮；点击走插件 on_click 回调自展示）

        幂等：info 对象未变（未重载）的已挂载 tab 跳过；插件热重载后 registry
        中是全新 info → 摘旧挂新；已卸载插件的 tab 移除。注册表为空时仅做清理。

        """
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry.get_instance()
            infos = registry.get_titlebar_tabs()
            list_infos = registry.get_titlebar_lists()
            team_tabs = [info for info in infos if getattr(info, "metadata", {}).get("team_only")]
            if team_tabs:
                pages = getattr(self, "_workspace_page_host", None)
                scope = pages.team_scope() if pages else None
                if pages:
                    pages.sync_team_pages(scope)
                if scope is None:
                    team_ids = {info.tab_id for info in team_tabs}
                    infos = [info for info in infos if info not in team_tabs]
                    list_infos = [info for info in list_infos if info.tab_id not in team_ids]
        except Exception:
            infos = []
            list_infos = []
        panel = getattr(self, "_tab_panel", None)
        if panel is not None:
            panel.sync_titlebar_lists(list_infos)
        active_list_id = getattr(panel, "active_titlebar_list_id", None) if panel is not None else None
        previous_info = self._plugin_titlebar_tab_infos.get(active_list_id)
        active_id = self.titleBar._active_id
        valid_ids = {info.tab_id for info in infos}
        # 移除已卸载或不再注册的常驻 tab
        for tab_id in list(self._plugin_titlebar_tab_ids):
            if tab_id not in valid_ids:
                self.titleBar.remove_tab(tab_id)
                self._plugin_titlebar_tab_ids.discard(tab_id)
                self._plugin_titlebar_tab_infos.pop(tab_id, None)
        for info in infos:
            mounted = self._plugin_titlebar_tab_infos.get(info.tab_id)
            if info.tab_id in self.titleBar._tabs:
                if mounted is info:
                    continue  # 未重载，幂等跳过
                # 插件热重载后 info 是全新对象（label/icon/on_click 均可能更新）
                # → 摘除旧 tab 再挂新，否则 titleBar 一直引用旧模块闭包
                self.titleBar.remove_tab(info.tab_id)
            self.titleBar.add_tab(
                info.tab_id,
                info.label,
                closable=False,
                icon_path=info.icon_path or "",
                plugin_name=info.plugin_name,
            )
            self._plugin_titlebar_tab_ids.add(info.tab_id)
            self._plugin_titlebar_tab_infos[info.tab_id] = info
        if active_list_id in valid_ids:
            current_info = self._plugin_titlebar_tab_infos[active_list_id]
            if previous_info is not None and current_info is not previous_info and current_info.card_id:
                # 热重载会同时销毁旧卡和列表；新列表需连接本次创建的卡片。
                registry.reveal_floating_card(current_info.card_id)
                panel.show_titlebar_list(active_list_id)
            self.titleBar.set_active_tab(active_list_id, animate=False)
        elif active_id in valid_ids and active_id != self.titleBar._active_id:
            self.titleBar.set_active_tab(active_id, animate=False)

    def _update_shared_launcher(self) -> None:
        """兼容旧调用方（main_widget.py 热重载和模式切换）并刷新内嵌列表"""
        self._tab_panel.refresh_ui_plugins()
        self._sync_replace_tab_titles()
        # 工作区页面刷新（Phase G）：注册集变化后重建 sidebar 入口 + 销毁被卸载页面
        if hasattr(self, "_workspace_page_host"):
            self._workspace_page_host.refresh_pages()
        self._sync_team_tray()
        self._sync_plugin_titlebar_tabs()

    def _sync_replace_tab_titles(self) -> None:
        """把注册表里最新的卡片标题 / 行尾胶囊同步到已挂的标题栏 tab

        replace 卡（插件 full 卡）的状态会随运行变化：标题在 add_tab 时固化，
        注册表变化不会自己传过去。这里按注册表现状逐个纠正：
        - title → set_tab_text（open 集合同步更新，供重建时复用）
        - metadata.sidebar_badge → set_tab_badge（纯文本胶囊，不进 title）
        """
        replace_open = getattr(self, "_replace_open", None)
        if not replace_open:
            return
        try:
            from ..contracts.ui_slots import parse_sidebar_badge
            from ..ui_plugin_registry import UIPluginRegistry

            cards = UIPluginRegistry.get_instance().get_floating_cards()
        except Exception:
            return
        for open_dict in replace_open.values():
            for card_id, old_title in list(open_dict.items()):
                info = cards.get(card_id)
                if info is not None:
                    new_title = (info.title or "").strip() or card_id
                else:
                    new_title = GLOBAL_REPLACE_TITLES.get(card_id, card_id)
                if new_title != old_title:
                    open_dict[card_id] = new_title
                    self.titleBar.set_tab_text(card_id, new_title)
                self.titleBar.set_tab_badge(card_id, parse_sidebar_badge(getattr(info, "metadata", None)))

    def enable_desktop_state(self):
        from .desktop_state import DesktopState

        if getattr(self, "_desktop_state", None) is not None:
            self._desktop_state.bind_settings()
            return
        self._desktop_state = DesktopState(self)
        # 旧进程通过热更新首次得到状态记忆时，启动队列已经结束。
        # 只接管当前现场，不重新布局、不创建草稿，也不跳转历史。
        if self._first_window_ready and self._geometry_applied and self.get_current_window() is not None:
            self._desktop_state.ready = True
            self._desktop_state.save()

    def _do_save_geometry(self):
        if self._desktop_state is not None:
            self._desktop_state.save()

    def show(self):
        # Qt 在 showEvent 前已给子树分发首次 Resize。提前确定窗口几何，
        # 避免所有页面先按构造尺寸排一次，随后立即重排到正式宽度。
        if not self._geometry_applied:
            self._restore_geometry()
            self._geometry_applied = True
        super().show()

    def _restore_geometry(self):
        """首显前恢复窗口，未启用桌面记忆的独立窗口沿用默认布局。"""
        if self._desktop_state is not None:
            self._suppress_drag_detection = True
            try:
                self._desktop_state.restore_geometry()
            finally:
                self._suppress_drag_detection = False
            return
        screen = QApplication.primaryScreen()
        screen_rect = screen.availableGeometry() if screen else None
        if not screen_rect:
            self.resize(1100, 800)
            return

        w, h = 1100, 800
        self._suppress_drag_detection = True
        self.setGeometry(
            screen_rect.x() + (screen_rect.width() - w) // 2,
            screen_rect.y() + (screen_rect.height() - h) // 2,
            w,
            h,
        )
        self._suppress_drag_detection = False

    def _trace_mac_titlebar_state(self, stage: str, details: str = "") -> None:
        """仅在 DRIFOX_TRACE_MAC_TITLEBAR=1 时记录 AppKit 标题栏状态。"""
        if not _IS_MAC or os.environ.get("DRIFOX_TRACE_MAC_TITLEBAR") != "1":
            return
        try:
            import Cocoa
            from qframelesswindow.utils.mac_utils import getNSWindow

            ns_window = getNSWindow(int(self.winId()))
            style_mask = int(ns_window.styleMask())
            full_size_flag = int(Cocoa.NSFullSizeContentViewWindowMask)
            window_number = int(ns_window.windowNumber())
            transparent = bool(ns_window.titlebarAppearsTransparent())
            title_visibility = int(ns_window.titleVisibility())
            frame = ns_window.frame()
            content_view = ns_window.contentView()
            content_frame = content_view.frame() if content_view is not None else None
            logger.info(
                "[mac-titlebar-probe] stage={} t_ns={} window={} style_mask={} full_size={} "
                "transparent={} title_visibility={} frame={} content_frame={} qt_geometry={} details={}",
                stage,
                time.monotonic_ns(),
                window_number,
                style_mask,
                bool(style_mask & full_size_flag),
                transparent,
                title_visibility,
                frame,
                content_frame,
                self.geometry(),
                details,
            )
        except Exception:
            logger.exception("[mac-titlebar-probe] state read failed at stage={}", stage)

    def showEvent(self, event):
        """首次显示时恢复几何，运行中保留用户的移动和缩放。"""
        super().showEvent(event)
        self._trace_mac_titlebar_state("main.show_event.after_super")
        # 原生窗口能力补全（边缘 resize + Aero Snap）+ Win11 DWM 圆角 / 压掉
        # 边框描边。hwnd 会因 setWindowFlags / 跨屏 DPI 变化重建，DWM 属性随之
        # 丢失，故每次显示都重设一遍（内部幂等）。
        self._ensure_native_window_styles()
        # 首次显示时按自定义标题栏的实际占位同步按钮。
        # setVisible / showNormal 等入口可能绕过 show()。
        if not self._geometry_applied:
            self._restore_geometry()
            self._geometry_applied = True
        self._sync_window_controls_geometry()
        # 对话区限宽居中：首次显示同步 wrapper margins（Resize 事件链可能晚到）
        if hasattr(self, "_chat_wrapper"):
            try:
                self._sync_chat_wrapper_width()
            except Exception:
                pass
        # ★ T3 修复：窗口重新显示时补刷 UI 插件列表。
        # 根因：插件热加载发生在窗口隐藏期间时，刷新被可见性门控跳过
        # （main_widget 仅对可见的 TabManagerWindow 刷新），showEvent 无补刷
        # → 列表停留在旧状态（全关重开才恢复）。重新显示时补刷一次。
        # perf(startup): 两阶段构造壳期 _tab_panel 未建（complete_construction 前），
        # 首次 showEvent 会先到，需容缺失
        if getattr(self, "_tab_panel", None) is not None:
            self._tab_panel.refresh_ui_plugins()
        # 插件常驻标题栏 tab 同步补刷（同 refresh_ui_plugins 的可见性门控根因）
        try:
            self._sync_plugin_titlebar_tabs()
        except Exception:
            pass
        # replace 卡 tab 文案补刷：隐藏期间注册表 title 变化（如侧栏计数）不丢
        try:
            self._sync_replace_tab_titles()
        except Exception:
            pass
        # macOS：close→show 循环后修复标题栏错位（见 _refresh_mac_fullsize_content）
        if _IS_MAC and QApplication.platformName() == "cocoa":
            self._refresh_mac_fullsize_content()
            # 窗口隐藏期间可能关闭了置顶；再次显示时也要清除残留层级。
            _sync_mac_window_level(self, base_settings().window_always_on_top.value, QApplication.applicationState())
        self._trace_mac_titlebar_state("main.show_event.after_refresh")
        # [T30] 窗口重新显示可见性恢复点：补刷隐藏期置脏的顶层容器
        self._refresh_theme_dirty_frames()
        self._finish_startup_sidebar_layout()

    def _refresh_mac_fullsize_content(self) -> None:
        """macOS：强制重算 NSWindow 的 fullSizeContentView 布局

        现象：窗口关闭（红绿灯，closeEvent accept → NSWindow orderOut，对象保留）
        后从 dock 唤起（show → orderFront），窗口整体退回原生样式：顶部出现
        原生标题栏行，自定义标题栏被压到第二行。

        根因：close→show 循环中 AppKit 会把 NSFullSizeContentViewWindowMask
        位清掉（或 Qt 重建 NSWindow），contentView 布局退回「标题栏之下」。
        库（MacFramelessWindow）只在 paintEvent/changeEvent 里用 ``styleMask |
        full`` 幂等置位——即使位从无到有加上，AppKit 也可能不再重算 contentView
        frame；且 qframelesswindow 缓存的 ``__nsWindow`` 若指向已重建前的旧
        窗口，库后续所有设置都会落空。

        状态与几何均正常时跳过修复。异常时：① ``updateFrameless()`` 让库重新绑定当前 NSWindow 并重置
        titlebar（幂等）；② 无条件确保 full 位戴上，并用「先摘后戴」制造一次
        真实变化，强制 AppKit 重算 contentView frame（对相同值 AppKit 是
        no-op，必须先摘后戴）。摘/戴在同一事件栈内完成，不经过绘制循环，无闪烁。
        """
        try:
            import Cocoa
            from qframelesswindow.utils.mac_utils import getNSWindow
        except ImportError:
            return

        def _apply(phase: str) -> None:
            try:
                if not self.isVisible():
                    return
                self._trace_mac_titlebar_state(f"mac.refresh.{phase}.before")
                # 正常首显和异步复核时，切换 styleMask 会让 AppKit 同步重排整窗。
                # 仅检查 mask 无法识别标题栏挤占内容的情况，还要核对实际可用高度。
                native = getNSWindow(int(self.winId()))
                content = native.contentView()
                if (
                    int(native.styleMask()) & int(Cocoa.NSFullSizeContentViewWindowMask)
                    and native.titlebarAppearsTransparent()
                    and native.titleVisibility() == Cocoa.NSWindowTitleHidden
                    and not native.isMovable()
                    and content is not None
                    and abs(content.frame().size.height - native.frame().size.height) < 0.5
                ):
                    self._trace_mac_titlebar_state(f"mac.refresh.{phase}.intact")
                    return
                # NSWindow 可能已被 Qt 重建：让库重新绑定当前窗口并重设
                # titlebar（含交通灯可见性，幂等，失败不阻断摘戴）
                try:
                    self.updateFrameless()
                except Exception:
                    pass
                ns_window = getNSWindow(int(self.winId()))
                mask = int(ns_window.styleMask())
                full = int(Cocoa.NSFullSizeContentViewWindowMask)
                # close→show 后 full 位可能已被 AppKit 清掉：无条件确保戴上；
                # 先摘后戴制造一次真实变化才能触发布局重算（相同值是 no-op）
                if mask & full:
                    ns_window.setStyleMask_(mask & ~full)
                ns_window.setStyleMask_(mask | full)
                # 与 MacFramelessWindow._hideSystemTitleBar 保持一致的重申（幂等）
                ns_window.setTitlebarAppearsTransparent_(True)
                ns_window.setTitleVisibility_(Cocoa.NSWindowTitleHidden)
                ns_window.setMovable_(False)
                self._trace_mac_titlebar_state(f"mac.refresh.{phase}.after")
            except Exception:
                logger.warning("[mac] 刷新 fullSizeContentView 失败", exc_info=True)

        _apply("immediate")
        # orderFront 后 AppKit 可能还有一次异步布局，事件循环空转后再兜底
        QTimer.singleShot(0, lambda: _apply("timer0"))
        QTimer.singleShot(100, lambda: _apply("timer100"))

    def moveEvent(self, event):
        super().moveEvent(event)
        # ── 窗口拖拽检测 ──
        # Windows：拖拽起止由系统原生消息 WM_ENTERSIZEMOVE / WM_EXITSIZEMOVE
        # 精确驱动（见 nativeEvent），不再用 moveEvent + 100ms 防抖定时器猜测。
        # 旧方案的缺陷：拖拽中途鼠标停顿 >100ms 会被误判为"拖拽结束"，
        # setUpdatesEnabled(True) 触发积压重绘轰炸主线程，手一动又重新禁用，
        # 造成周期性掉帧卡顿。
        # 非 Windows：无原生模态循环消息，保留防抖检测作为回退。
        if not _IS_WINDOWS:
            # _suppress_drag_detection 用于阻止编程式 setGeometry 误触。
            # FramelessWindow.__init__ 内部 resize/winId 会同步触发 move 事件，
            # 早于本类 __init__ 创建 _suppress_drag_detection/_window_dragging_timer，
            # 此时跳过。
            # Qt 首次显示前也会投递 moveEvent，此时还没有可拖动的窗口。
            # 误进节流会让首 100 ms 的系统卡片开合、输入框高度通知被丢弃。
            if (
                self.isVisible()
                and event.pos() != event.oldPos()
                and not getattr(self, "_suppress_drag_detection", True)
            ):
                if not self._window_dragging_timer.isActive():
                    self._on_window_drag_start()
                self._window_dragging_timer.start()  # 持续重置防抖
        # hover 浮层跟随（独立 Tool 顶层窗口，全局坐标手动同步）
        self._sync_wb_overlay_geometry()

    def hideEvent(self, event):
        # 隐藏到托盘或销毁时可能还在等待最后一次移动的防抖回调。
        timer = getattr(self, "_window_dragging_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
            self._on_window_drag_end()
        super().hideEvent(event)

    def _sync_wb_overlay_geometry(self) -> None:
        """主窗口 move/resize 后同步工作台 hover 浮层全局坐标（未装配/隐藏时跳过）

        浮层是独立 Tool 顶层窗口，不会随主窗口布局自动移动，须在宿主
        moveEvent/resizeEvent 里手动重定位（见 sidebar_hover_preview 跟随策略）。
        """
        ov = getattr(self, "_wb_overlay", None)
        if ov is not None:
            ov.sync_to_window()

    def _sync_dragged_chat_overlays(self, hwnd, target=None) -> None:
        chat = self.get_current_window()
        if chat is None or self.isMinimized() or not chat.isVisible():
            return
        offset = QPoint()
        if target is not None:
            # WM_MOVING 先于主窗实际移动。用目标外框与当前外框的物理像素差
            # 换算 Qt 位移；重复投递同一目标时不会在浮层的当前位置上累加。
            current = _wintypes.RECT()
            if not _user32.GetWindowRect(hwnd, current):
                return
            scale = self.devicePixelRatioF()
            offset = QPoint(round((target.left - current.left) / scale), round((target.top - current.top) / scale))
        edge = getattr(chat, "_question_edge", None)
        if edge is not None:
            edge.move_native_layers(offset)

    # ── 原生窗口能力：边缘/角落 resize + Aero Snap 分屏 ──

    def _sync_chat_top_margin(self) -> None:
        frame = self._chat_frame
        # 会话页自带标题条（SessionBar 挂在页面布局顶部）。它要与右上窗口按钮
        # 落在同一视觉带：按钮图标中线在 18~19，标题行 28 高时要贴住 chatFrame
        # 顶边才落到同带，故顶边距归零（原 6px 会把标题行整体压到 26 一线）。
        # 其他页面没有会话标题，仍需给落在中栏的窗口按钮留出高度。
        if self.is_workbench_fullscreen() and self.workbench_panel._chat_active:
            frame.layout().setContentsMargins(4, 0, 4, 6)
            return
        reserve_controls = (
            not _IS_MAC and frame.property("wbHidden") and getattr(self.titleBar, "session_backdrop", None) is None
        )
        frame.layout().setContentsMargins(6, self.titleBar.height() if reserve_controls else 0, 6, 6)

    def set_session_backdrop(self, backdrop) -> None:
        self.titleBar.session_backdrop = backdrop
        self._sync_chat_top_margin()
        self.titleBar.update()

    def _front_card_rects(self) -> list:
        """当前可见的左侧/覆盖层卡片矩形（全局坐标，供按钮让位判定用）"""
        rects = []
        for cont in (
            getattr(self, "_global_left_container", None),
            getattr(self, "_global_top_container", None),
        ):
            if cont is None or not cont.isVisible():
                continue
            for w in getattr(cont, "_cards", {}).values():
                try:
                    if not w.isVisible() or w.width() <= 0 or w.height() <= 0:
                        continue
                    rect = QRect(w.mapToGlobal(QPoint()), w.size())
                    if cont is self._global_left_container:
                        # 揭示动画保持卡片终态宽度，只有父容器内露出的部分会挡住按钮。
                        wrapper = self._global_left_wrapper
                        rect = rect.intersected(QRect(wrapper.mapToGlobal(QPoint()), wrapper.size()))
                    if not rect.isEmpty():
                        rects.append(rect)
                except RuntimeError:
                    continue
        return rects

    def _sync_mac_sidebar_toggle_visibility(self) -> None:
        """mac 全尺寸标题栏：卡片压到侧栏开关时让它让位

        停靠卡出现时开关靠对话区左缘，透明标题栏不能拦住插件和分隔条的点击。

        ★ 用「清空图标 + 透明底 + 禁用」而非 setVisible：隐藏标题栏按钮会在
        mac 上改变焦点/激活链，Qt.Tool 浮层（会话刻度 rail）随后被判定不可见，
        实测导致开卡后 rail surface 一直不显示
        （test_history_rail_stays_visible_with_left_card）。
        """
        if not _IS_MAC:
            return
        tb = getattr(self, "titleBar", None)
        btn = getattr(tb, "_sidebar_btn", None) if tb is not None else None
        if tb is None or btn is None or not getattr(tb, "sidebar_pages", False):
            return
        btn_rect = QRect(btn.mapToGlobal(QPoint(0, 0)), btn.size())
        cards = self._front_card_rects()
        should_hide = any(r.intersects(btn_rect) for r in cards)
        # 透明禁用的按钮及其父标题栏仍会截获点击。只裁掉与卡片重叠的部分，
        # 保留交通灯、其余拖动区和按钮原有布局，卡片移开后恢复完整命中区域。
        origin = tb.mapToGlobal(QPoint())
        full = QRegion(tb.rect())
        visible = full
        if tb.x() > 0:
            visible = QRegion(tb.rect().adjusted(tb.MAC_TRAFFIC_LIGHT_PAD, 0, 0, 0))
        for rect in cards:
            visible = visible.subtracted(QRegion(rect.translated(-origin)))
        if visible == full:
            if not tb.mask().isEmpty():
                tb.clearMask()
        elif visible != tb.mask():
            tb.setMask(visible)
        sync_occlusion = getattr(tb, "set_sidebar_toggle_occluded", None)
        if callable(sync_occlusion):
            was_occluded = bool(getattr(tb, "_sidebar_toggle_occluded", False))
            sync_occlusion(should_hide)
            if was_occluded and not should_hide:
                # 恢复时清理可能残留的焦点框。
                btn.clearFocus()
            return

        # 兼容旧标题栏实例，主程序的 CustomTitleBar 使用上面的持久遮挡状态。
        if btn.isEnabled() == (not should_hide):
            return
        if should_hide:
            btn.setIcon(QIcon())
            btn.setEnabled(False)
            btn.setStyleSheet("QPushButton { background: transparent; border: none; }")
            btn.setToolTip("")
        else:
            from ..utils.appearance import get_icon

            btn.setIcon(get_icon("侧边栏"))
            btn.setEnabled(True)
            tb.refresh_style()
            btn.clearFocus()
            btn.setToolTip("收起侧边栏")

    def _sync_mac_sidebar_controls(self) -> None:
        tb = self.titleBar
        left_width = self._tab_panel.width() if hasattr(self, "_tab_panel") else _DEFAULT_PANEL_WIDTH
        toggle_right = tb.MAC_TRAFFIC_LIGHT_PAD + tb._sidebar_btn.width() + 8
        # 窄栏旁停靠插件时，开关贴到插件外侧，与右上角按钮同排。
        # 不给插件加顶部空行，也不把搜索或关闭控件盖在透明标题栏下。
        wrapper = getattr(self, "_global_left_wrapper", None)
        offset = 0
        if left_width < toggle_right and wrapper is not None and not wrapper.isHidden():
            offset = max(0, self._tab_frame.width() + 8 - tb.MAC_TRAFFIC_LIGHT_PAD)
        tb.setGeometry(offset, 0, max(left_width, toggle_right), tb.height())
        self._sync_mac_sidebar_toggle_visibility()
        # 折叠宽度小于交通灯组，分隔条只在它们下方绘制，避免竖线穿过绿色按钮。
        for splitter in (getattr(self, "_splitter", None), getattr(self, "_sidebar_splitter", None)):
            if not isinstance(splitter, QSplitter) or splitter.count() < 2:
                continue
            handle = splitter.handle(1)
            if handle.isHidden():
                continue
            if handle.mapTo(self, QPoint()).x() < tb.MAC_TRAFFIC_LIGHT_PAD:
                clip = QRegion(handle.rect().adjusted(0, 28, 0, 0))
                if clip != handle.mask():
                    handle.setMask(clip)
            elif not handle.mask().isEmpty():
                handle.clearMask()
        # 侧栏接近收起时对话区可能只平移，标题行不会收到 resizeEvent。
        # 等分隔条与开关都落位，再按本帧的真实坐标修正项目按钮留白。
        header = getattr(tb, "session_backdrop", None)
        if header is not None and header.isVisible():
            header._sync_top_pad()

    def _sync_window_controls_geometry(self) -> None:
        """按实际占位同步标题栏和右上角按钮。"""
        tb = getattr(self, "titleBar", None)
        if tb is None:
            return
        if self.is_workbench_fullscreen():
            # 左侧插件和分隔条可单独改变主页面宽度，不能按整个窗口判断。
            frame = self._chat_frame if self.workbench_panel._chat_active else self._workbench_frame
            tb.sync_workbench_exit_label(frame.width())
        # mac 主窗控制栏仅覆盖左侧栏上缘
        if _IS_MAC and getattr(tb, "sidebar_pages", False):
            self._sync_mac_sidebar_controls()
            button = tb._workbench_btn
            button.setParent(self)
            button.move(self.width() - button.width() - 10, (tb.height() - button.height()) // 2)
            button.raise_()
            full_btn = getattr(tb, "_wb_full_btn", None)
            if full_btn is not None:
                full_btn.setParent(self)
                full_btn.move(button.x() - full_btn.width() - 4, (tb.height() - full_btn.height()) // 2)
                full_btn.raise_()
            tb.raise_()
            self._sync_workbench_tab_inset()
            return
        # 窗口按钮只占自身宽度。工作台的动画和中栏标题使用各自窗格的边界。
        width = min(self.width(), tb.window_controls.sizeHint().width()) if hasattr(tb, "window_controls") else tb.width()
        tb.setGeometry(self.width() - width, 0, width, tb.height())
        self._sync_workbench_tab_inset()

    def _sync_workbench_tab_inset(self) -> None:
        """工作台页签与两侧开关同排，按当前窗口坐标留出操作空间。"""
        panel = getattr(self, "workbench_panel", None)
        setter = getattr(panel, "set_header_insets", None)
        if not callable(setter):
            return
        tb = getattr(self, "titleBar", None)
        if tb is None:
            return
        left = None
        if _IS_MAC and getattr(tb, "sidebar_pages", False):
            button = getattr(tb, "_workbench_btn", None)
            if button is not None and button.parentWidget() is self:
                left = button.x()
                full_btn = getattr(tb, "_wb_full_btn", None)
                if full_btn is not None and full_btn.parentWidget() is self and not full_btn.isHidden():
                    left = min(left, full_btn.x())
        else:
            controls = getattr(tb, "window_controls", None)
            if controls is not None and controls.isVisible():
                left = tb.x()
        left_inset = 10
        if _IS_MAC and self.is_workbench_fullscreen() and not tb._sidebar_btn.isHidden():
            # 左栏折叠时，交通灯旁的开关会越过分隔条。只挪页签，不挪工作台内容。
            edge = tb._sidebar_btn.mapToGlobal(QPoint(tb._sidebar_btn.width(), 0)).x()
            left_inset = max(left_inset, edge + 8 - panel._tab_bar_host.mapToGlobal(QPoint()).x())
        right_inset = max(8, self.width() - left + 8 - _WorkbenchFrame.NORMAL_INSET) if left is not None else 8
        setter(left_inset, right_inset)

    def _ensure_native_window_styles(self) -> None:
        """补全无边框窗口丢失的原生能力（边缘 resize + Aero Snap）

        Qt 设置 ``Qt.FramelessWindowHint`` 时，Windows 端会一并清掉
        WS_THICKFRAME / WS_SYSMENU / WS_MINIMIZEBOX / WS_MAXIMIZEBOX。系统据此
        判定窗口"不可调整大小"，于是**边缘与角落的 resize 完全失效**，拖到屏幕
        边缘也不触发 Aero Snap / Win11 分屏布局。本方法把这些位补回来。

        ★ 不要再用 ``DWMWA_NCRENDERING_POLICY = DWMNCRP_DISABLED`` 去压边框。
        关闭 DWM 的非客户区渲染后，系统会退回**传统 GDI 路径**绘制非客户区，
        表现为 resize 时隐约闪出原生窗口边框（比不关时更明显）。正确做法是保留
        DWM 渲染，靠 ``DwmExtendFrameIntoClientArea(-1)``（qframelesswindow 的
        ``addShadowEffect``）把窗口框架吃进客户区——框架落在客户区里，DWM 就没有
        独立的位置可以画边框，阴影也还在。

        所以这里只做两件事：补样式位 + 确保框架扩展已生效。幂等。
        """
        if not _IS_WINDOWS or _user32 is None or not _SNAP_STYLES or QApplication.platformName() != "windows":
            return
        try:
            hwnd = _wintypes.HWND(int(self.winId()))

            style = _user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)
            if style & _SNAP_STYLES != _SNAP_STYLES:
                _user32.SetWindowLongPtrW(hwnd, _GWL_STYLE, style | _SNAP_STYLES)
                # ★ 只在样式位真的变了才 SetWindowPos(FRAMECHANGED)：该方法会
                # 强制系统重算整个非客户区并重绘窗口，无条件调用（例如每次
                # showEvent）会让窗口肉眼可见地"闪一下系统边框"。
                # 不带 ACTIVATE，避免抢焦点引发重入。
                _user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, _SWP_FRAMECHANGED)

            # 补回样式位后重新扩展框架（hwnd 重建 / DWM 状态变化都可能让它失效）
            if self.windowEffect is not None:
                self.windowEffect.addShadowEffect(self.winId())
        except Exception:
            pass

        # Win11 DWM 圆角 + 压掉稳定态的边框描边（过渡帧那次重画由 nativeEvent
        # 拦截 WM_NCACTIVATE / WM_NCPAINT / WM_ERASEBKGND 负责，见方法文档）。
        # 放在这里而非构造期：hwnd 重建后 DWM 属性会丢，必须随每次显示重设。
        self._apply_win11_dwm_chrome()

    def _system_buttons_left(self) -> int:
        """标题栏三个系统按钮的左边界 x（顶边热区需让开这段范围）"""
        btn = getattr(getattr(self, "titleBar", None), "minBtn", None)
        if btn is None or btn.isHidden():
            return self.width()
        return max(0, btn.mapTo(self, QPoint()).x())

    def _native_hit_test(self, hwnd: int, lparam: int):
        """WM_NCHITTEST 自建判定：四边 + 四角的 resize 热区

        ★ 为何不直接复用基类实现：基类用 ``win32api.GetCursorPos()`` 取坐标，
        拖到屏幕边缘时游标位置与消息自带的 lParam 不同步；且热区固定 5px 不随
        DPI 缩放，高 DPI 屏上几乎抓不到。这里改用消息自带的 lParam（光标屏幕
        坐标）换算，热区按窗口 DPI 放大。

        顶边只在最上沿 ``_TOP_RESIZE_BAND`` px 内生效，并让开标题栏右侧系统
        按钮的横向范围——否则返回 HTTOP/HTTOPRIGHT 会让按钮收不到点击。

        返回 None 表示"本层不判定"，交由基类与 Qt 继续处理。
        """
        if not _IS_WINDOWS or _user32 is None:
            return None
        try:
            if _user32.IsZoomed(_wintypes.HWND(hwnd)):
                return None  # 最大化 / 全屏态没有可拉伸的边缘
            pt = _wintypes.POINT(
                _ctypes.c_int16(lparam & 0xFFFF).value,
                _ctypes.c_int16((lparam >> 16) & 0xFFFF).value,
            )
            _user32.ScreenToClient(_wintypes.HWND(hwnd), _ctypes.byref(pt))
            rect = _wintypes.RECT()
            _user32.GetClientRect(_wintypes.HWND(hwnd), _ctypes.byref(rect))
            w, h = rect.right, rect.bottom
            if w <= 0 or h <= 0:
                return None

            # ★ 原生客户区坐标是物理像素，与 Qt 逻辑坐标之比是 DPR。
            # logicalDpiX() 在 Qt5 开启 AA_EnableHighDpiScaling 后恒为 96，
            # 用它算 scale 得到 1.0，热区不会按 DPI 放大。
            scale = max(1.0, self.devicePixelRatioF())
            side = max(3, int(round(self._RESIZE_BORDER * scale)))
            top_band = max(2, int(round(self._TOP_RESIZE_BAND * scale)))

            x, y = pt.x, pt.y
            # 标题栏系统按钮所在的一小条顶部区域：明确判为客户区，
            # 既让按钮可点击，也阻止基类按自己的固定 5px 规则再判成边缘。
            # _system_buttons_left() 返回 Qt 逻辑像素，x/w 是原生客户区物理
            # 像素：必须按 DPR 换算后再比，否则高 DPI 下阈值提前到窗口中部，
            # 顶边右半会被误判成 HTCLIENT 而无法 resize。
            buttons_left = self._system_buttons_left()
            if buttons_left >= self.width():
                buttons_left_px = w
            else:
                buttons_left_px = int(round(buttons_left * scale))
            if y < max(side, top_band) and x >= buttons_left_px:
                return _HTCLIENT

            left = x < side
            right = x >= w - side
            top = y < top_band
            bottom = y >= h - side

            if left and top:
                return _HTTOPLEFT
            if right and top:
                return _HTTOPRIGHT
            if left and bottom:
                return _HTBOTTOMLEFT
            if right and bottom:
                return _HTBOTTOMRIGHT
            if top:
                return _HTTOP
            if bottom:
                return _HTBOTTOM
            if left:
                return _HTLEFT
            if right:
                return _HTRIGHT
        except Exception:
            return None
        return None

    def nativeEvent(self, eventType, message):
        """Windows 原生消息处理：精确捕获拖拽/缩放模态循环的起止

        WM_ENTERSIZEMOVE / WM_EXITSIZEMOVE 是 OS 对"用户正在拖动/缩放窗口"
        的权威信号——标题栏拖拽由系统原生管理（WS_CAPTION），Qt 收不到
        mousePress/Release，只能靠这两条消息准确判定拖拽区间。

        另在此拦截非客户区（NC）消息：WM_NCACTIVATE / WM_NCPAINT /
        WM_ERASEBKGND。窗口补回 WS_THICKFRAME 后系统会把它当"有框窗口"，
        在激活状态变化的那一帧按默认外观重画一次非客户区 —— 表现为切窗 /
        重聚焦时窗口最外圈闪一圈白框。本层直接声明"已处理"拒掉这次重画。

        WM_SETFOCUS / WM_KILLFOCUS 也在拦截之列：基类在注册表
        DWM\\ColorPrevalence=1 时会借它们改边框颜色（见分支内注释）。
        """
        # ★ 热路径：拖拽时每秒有上千条原生消息经过这里（WM_MOUSEMOVE /
        # WM_NCHITTEST 等），任何 per-call 开销都会被放大。
        # 判定/结构体/cast 全部使用模块级缓存（_IS_WINDOWS / _MSG_CAST），
        # 禁止在此函数内做 import 或 platform.system() 调用。
        if _IS_WINDOWS and _MSG_CAST is not None and eventType == "windows_generic_MSG":
            try:
                msg = _MSG_CAST(int(message))[0]
                msg_id = msg.message
                if msg_id == 0x001A:  # WM_SETTINGCHANGE，辅助功能开关可在窗口可见时更改
                    Animations.refresh_reduce_motion()
                # ── 切窗白框闪的抑制点（2026-09-12 像素级实测）──
                # 实测：焦点切换后第一帧，窗口最外圈出现纯白 #FFFFFF ——
                # 左 / 上各 13px、右 / 下各 1px（合计 14px 一圈，本机 150% DPI），
                # 下一帧即消失。该圈由**系统**在激活过渡帧按默认窗口外观绘制，
                # 与本窗口自绘内容无关（自建的 `_native_hit_test` 只做命中判定，
                # 一个像素都不画）。DWMWA_BORDER_COLOR=NONE 只压掉了稳定态的
                # 描边，压不住过渡帧这一次重画，故从消息层直接拒掉：
                #   · WM_NCACTIVATE → TRUE：不触发默认的非客户区激活重画；
                #   · WM_NCPAINT    → 0：不绘制帧 / 标题栏；
                #   · WM_ERASEBKGND → 1：不让系统用窗口类默认刷（白）擦背景，
                #     客户区由 Qt 整块自绘，不需要系统代劳。
                # 三者都只作用于非客户区，不影响 Qt 的焦点链与客户区重绘。
                if msg_id == self._WM_NCACTIVATE:
                    return True, 1
                if msg_id == self._WM_NCPAINT:
                    return True, 0
                if msg_id == self._WM_ERASEBKGND:
                    return True, 1
                if msg_id == self._WM_SETFOCUS or msg_id == self._WM_KILLFOCUS:
                    # 基类 qframelesswindow 在注册表 DWM\ColorPrevalence=1
                    # （"在标题栏和窗口边框上显示强调色"）时，会把
                    # DWMWA_BORDER_COLOR 染成系统强调色、失焦时复位为
                    # DWMWA_COLOR_DEFAULT(0xFFFFFFFF) —— "默认"即那条随激活
                    # 状态忽明忽暗的描边。本窗口已把描边固定为 DWMWA_COLOR_NONE
                    # （见 _apply_win11_dwm_chrome），这里返回 (False, 0) 跳过的
                    # 只是基类的着色逻辑，Qt 的焦点消息处理完全不受影响。
                    # 注：本机 ColorPrevalence=0，基类该分支本就不会触发，
                    # 此处为跨机器防御（开启强调色边框的机器上才会生效）。
                    return False, 0
                if msg_id == self._WM_ENTERSIZEMOVE:
                    self._window_dragging_timer.stop()  # 原生信号权威，停用防抖回退
                    self._on_window_drag_start()
                elif msg_id == self._WM_NCHITTEST:
                    # 边缘/角落 resize：先于基类判定（基类热区固定 5px 且不
                    # 处理标题栏系统按钮让位）。返回 None 时落回 super() 链。
                    hit = self._native_hit_test(int(msg.hwnd), int(msg.lParam))
                    if hit is not None:
                        return True, hit
                elif msg_id == self._WM_SIZING:
                    # 在 Windows 应用新外框前平移按钮纹理；不等 Qt 的 resize 和重绘队列。
                    bar = self.titleBar
                    buttons = getattr(bar, "window_controls", None)
                    current = _wintypes.RECT()
                    if _user32.GetWindowRect(msg.hwnd, current):
                        target = _ctypes.cast(msg.lParam, _MOVING_RECT_PTR)[0]
                        if buttons is not None and buttons.isWindow() and buttons.isVisible():
                            scale = self.devicePixelRatioF()
                            offset = QPoint(
                                round((target.right - current.right) / scale),
                                round((target.top - current.top) / scale),
                            )
                            buttons.move(bar.mapToGlobal(QPoint()) + offset)
                elif msg_id == self._WM_MOVING:
                    # ★ 纯移动：客户区内容不随位置变化，禁用整窗重绘。
                    # DWM 仅平移已有纹理即可，无需 app 重绘；这能消除拖拽时标题栏
                    # SVG 按钮每次 paintEvent 现场 new QSvgRenderer
                    # 解析 SVG 的昂贵同步开销（见 [DRAG-PROF] 热点 #2），拖拽丝滑。
                    # 仅对"移动"生效；"缩放"走 _resize_blocking 独立机制，互不干扰。
                    self.setUpdatesEnabled(False)
                    self._sync_dragged_chat_overlays(msg.hwnd, _ctypes.cast(msg.lParam, _MOVING_RECT_PTR)[0])
                elif msg_id == self._WM_EXITSIZEMOVE:
                    self._sync_dragged_chat_overlays(msg.hwnd)
                    # 任何拖拽（移动/缩放）结束都恢复整窗重绘权。移动路径依赖此
                    # 恢复；缩放路径的子面板重绘由 _deferred_resize_complete 负责，
                    # 此处恢复顶层窗口不会与之冲突（顶层本就可重绘标题栏）。
                    self.setUpdatesEnabled(True)
                    if self._resize_blocking:
                        # 本次模态循环是"缩放"：布局/绘制恢复交给
                        # _on_resize_finished（防抖 100ms 后触发），
                        # 此处仅复位全局拖拽标志，避免双重恢复冲突
                        from ..utils import window_drag_state as _wds
                        from ..utils.drag_stall_profiler import drag_profiler

                        # ★ 必须写模块属性：from-import 后赋值只改局部名，
                        # 全局标志永远不变（拖拽节流失效的根因）
                        _wds.any_window_dragging = False
                        drag_profiler.stop_deferred()
                    else:
                        self._on_window_drag_end()
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    # ── 窗口拖拽节流 ──

    def _on_window_drag_start(self):
        """窗口拖拽开始：暂停动画定时器 + 通知各组件进入节流模式

        利用 any_window_dragging 全局标志（原 ToolPopupDialog._any_window_dragging
        类变量迁移而来，见 plugins/qt_frontend/utils/window_drag_state.py），
        使 Tab 模式下的嵌入窗口（main_widget/bottom_input_area/card_container）
        跳过耗时的布局重算和高度调整，与多窗口模式享受同等的拖拽性能优化。

        ★ 不再 setUpdatesEnabled(False)：纯移动窗口时 DWM 直接在新位置合成，
        客户区根本不需要重绘，禁用绘制毫无收益；而重新启用时 Qt 会把整棵
        控件树标脏 → 松手瞬间全窗口（含所有 MessageCard）一次性全量重绘，
        这正是"松手卡一下"的根因。缩放路径仍由 resizeEvent 的 blocking
        机制独立管理（缩放确实需要冻结绘制）。
        """
        from ..utils import window_drag_state as _wds
        from ..utils.drag_stall_profiler import drag_profiler

        # ★ 必须写模块属性：from-import 后赋值只改局部名，全局标志永远不变
        _wds.any_window_dragging = True
        if hasattr(self, "_tab_panel"):
            self._tab_panel.set_resizing(True)  # 暂停动画定时器
        # 诊断：拖拽期间抓取主线程阻塞现场（定位偶发卡顿元凶）
        drag_profiler.start()

    def _on_window_drag_end(self):
        """窗口拖拽结束：恢复动画定时器并解除节流

        无 setUpdatesEnabled(True) → 无积压重绘炸弹，松手零代价。
        """
        from ..utils import window_drag_state as _wds
        from ..utils.drag_stall_profiler import drag_profiler

        # ★ 必须写模块属性：from-import 后赋值只改局部名，全局标志永远不变
        _wds.any_window_dragging = False
        if hasattr(self, "_tab_panel"):
            self._tab_panel.set_resizing(False)  # 如有流式则恢复动画
        # 诊断：延迟 1.5s 停止采样，覆盖"松手瞬间卡顿"窗口期
        drag_profiler.stop_deferred()

    def showMaximized(self):
        if not self.isMaximized():
            self._begin_window_state_guard()
        super().showMaximized()

    def showNormal(self):
        if self.isMaximized() or self.isMinimized() or self.isFullScreen():
            self._begin_window_state_guard()
        super().showNormal()

    def changeEvent(self, event):
        """窗口状态变化：标准系统窗口的最大化/还原由 OS 处理，无需自定义逻辑"""
        if event.type() == QEvent.WindowStateChange:
            self._begin_window_state_guard()
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            # 最大化 / 还原 / 全屏由系统直接改窗口几何，Qt 不一定走完整的
            # resizeEvent 链，这里补一次，保证窗口按钮贴住右上角。
            self._sync_window_controls_geometry()
            # 几何瞬变保护：状态切换会连带改标题栏高度/窗口边距并触发额外
            # relayout（左面板被瞬时压窄）。抑制侧边栏自动折叠，避免把
            # 最大化/还原误判为"用户拖窄"。resize 周期结束会提前解除，
            # 这里的定时器只是兜底。
            # 最小化时 owned 浮层被系统连带隐藏：预览态需同步收场
            # （on_clicked 取消缓收并走非 promote 的 leave 路径）
            if self.isMinimized():
                ctrl = getattr(self, "_wb_preview_ctrl", None)
                if ctrl is not None and ctrl.is_previewing():
                    ctrl.on_clicked()

    def _begin_window_state_guard(self):
        """窗口状态切换（最大化/还原/全屏/最小化）期间抑制侧边栏折叠与卡片预览

        状态切换会连续改几何 → 对话区 resize：卡片一旦进入 resize 预览就被换成
        占位框，用户看到正文整体闪一下再淡回来。抑制到几何收拢
        （_deferred_resize_complete / 兜底定时器）再交既有防抖宽度同步。
        """
        self._window_state_preview_guard = True
        self._set_windows_resize_preview_suppressed(True)
        panel = getattr(self, "_tab_panel", None)
        if panel is None:
            return
        panel.set_auto_collapse_suppressed(True)
        guard = getattr(self, "_window_state_guard_timer", None)
        if guard is None:
            guard = QTimer(self)
            guard.setSingleShot(True)
            guard.timeout.connect(self._end_window_state_guard)
            self._window_state_guard_timer = guard
        guard.start(600)

    def _end_window_state_guard(self):
        """兜底解除状态切换抑制（resize 周期正常结束会先于此解除）"""
        # resize 周期仍在进行：抑制交由 _deferred_resize_complete 统一解除，
        # 此处不提前解除，否则后续 relayout 瞬变会重新误折叠。
        if getattr(self, "_resize_blocking", False):
            return
        self._release_window_state_preview_guard()
        panel = getattr(self, "_tab_panel", None)
        if panel is not None:
            panel.set_auto_collapse_suppressed(False)

    def _release_window_state_preview_guard(self):
        """解除状态切换期的预览抑制；随后排入的异步布局交 settle 守卫

        幂等：重复调用只在第一次生效（_window_state_preview_guard 已清）。
        """
        if not getattr(self, "_window_state_preview_guard", False):
            return
        self._window_state_preview_guard = False
        self._set_windows_resize_preview_suppressed(False)
        self._guard_windows_resize_settle()

    def _on_application_focus_changed(self, state):
        """应用激活态变化 → 转发给主题音乐播放器（失焦暂停 / 回焦续播）

        只在状态真正切换时同步音量，避免每次焦点变化都写一次 setVolume。
        """
        if state == Qt.ApplicationActive:
            Animations.refresh_reduce_motion()
        try:
            from .theme_music_player import ThemeMusicPlayer

            ThemeMusicPlayer.instance().set_app_active(state == Qt.ApplicationActive)
        except Exception as e:
            logger.debug(f"[TabManagerWindow] 同步主题音乐焦点状态失败: {e}")

    def _on_topmost_changed(self, item):
        _apply_window_topmost(self)

    def _on_app_state_changed(self, state):
        if base_settings().window_always_on_top.value:
            _sync_mac_window_level(self, True, state)

    def eventFilter(self, obj, event):
        """对话区 wrapper Resize → 动态调整左右 margins 实现限宽居中

        窗口超宽时：wrapper 宽度 > 当前限宽档位，左右各留
        (wrapper_w - 档位宽)/2 的空白，chat_frame 精确居中；
        窗口不足该宽度（或档位为 full）时 margins 归零，chat_frame 占满 wrapper。
        """
        if event.type() in (QEvent.Move, QEvent.Resize) and obj in (
            getattr(self, "_chat_frame", None), getattr(self, "_workbench_frame", None)
        ):
            # Qt 布局先分发子窗格事件，随后才进入主窗 resizeEvent。整窗缩放的
            # 按钮由主窗按最终几何同步一次，单独拖动分栏或动画仍在这里即时跟随。
            if self.size() == self._last_layout_window_size:
                self._sync_window_controls_geometry()
            if obj is getattr(self, "_chat_frame", None):
                self._sync_bottom_slot_divider()
            if obj is getattr(self, "_workbench_frame", None) and self.__dict__.get(
                "_settings_fullwindow_active", False
            ):
                # 同一帧中 splitter 可能再次分配宽度。动画尚未结束时也要跟随实际左边缘。
                if self._wb_anim is None or self._wb_anim.state() != QVariantAnimation.State.Running:
                    self._schedule_settings_fullwindow_sync()
                elif event.type() == QEvent.Type.Move:
                    self._sync_settings_host_geometry()
        # ── 右侧工作台浮层 hover 转发 ──
        # 浮层自身 WA_Hover 触发 HoverEnter/Leave，但不开信号；
        # 这里透传给控制器，让它在「光标停在浮层」时取消缓收计时。
        ov = getattr(self, "_wb_overlay", None)
        ctrl = getattr(self, "_wb_preview_ctrl", None)
        if ov is not None and ctrl is not None and obj is ov:
            t = event.type()
            if t == QEvent.HoverEnter:
                ctrl.on_overlay_hover(True)
            elif t == QEvent.HoverLeave:
                ctrl.on_overlay_hover(False)
            # 不 return：让既有 super().eventFilter 继续处理（不影响）
        # 左右分隔条双击与各自标题栏按钮共用同一路径。
        # ★ 必须在 handle 上过滤：QSplitter 命中 handle 时 MouseButtonDblClick
        #   不会冒泡到 QSplitter 自身，装在 splitter 上收不到。
        is_left = obj is getattr(self, "_splitter_left_handle", None)
        if is_left or obj is getattr(self, "_splitter_right_handle", None):
            is_left = is_left or self.is_workbench_fullscreen()
            kind = event.type()
            if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self._sidebar_drag_handle = obj
                if is_left:
                    self._splitter_idle_timer.stop()
                self._set_chat_splitter_drag(self._splitter, True)
            elif getattr(self, "_sidebar_drag_handle", None) is obj and (
                (kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton)
                or kind in (QEvent.UngrabMouse, QEvent.Hide, QEvent.WindowDeactivate)
            ):
                self._sidebar_drag_handle = None
                owner = self._sidebar_drag_owner
                try:
                    if is_left and self._tab_panel._dragging_splitter:
                        self._on_splitter_idle()
                finally:
                    self._set_chat_splitter_drag(self._splitter, False)
                    if not is_left and owner is not None and not _sip.isdeleted(owner):
                        owner._guard_workbench_relayout()
            elif kind == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
                if is_left:
                    self._toggle_sidebar_from_handle()
                else:
                    self.toggle_workbench()
                return True
        if obj is getattr(self, "_bottom_slot_handle", None):
            kind = event.type()
            if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self._set_resize_drag_active(obj, True)
            elif (kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton) or kind in (
                QEvent.UngrabMouse,
                QEvent.Hide,
                QEvent.WindowDeactivate,
            ):
                self._set_resize_drag_active(obj, False)
            if kind in (QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide):
                self._sync_bottom_slot_divider()
            elif kind == QEvent.Paint:
                # handle 的 splitterHot 属性切换会触发重绘，同步补绘层换色
                div = getattr(self, "_bottom_slot_divider", None)
                if div is not None and div.isVisible():
                    div.update()
        # 壳期其它子控件已安装过滤器，聊天 wrapper 尚未创建。
        wrapper = getattr(self, "_chat_wrapper", None)
        if wrapper is not None and obj is wrapper and event.type() == QEvent.Resize:
            # 纯高度变化不影响居中边距。切卡与宽度设置变化有独立的同步入口。
            if event.size().width() != event.oldSize().width():
                try:
                    self._sync_chat_wrapper_width()
                except Exception:
                    pass
        elif wrapper is not None and obj is wrapper and event.type() in FILE_DRAG_EVENTS:
            chat = self.get_current_window()
            if chat is not None and chat._handle_attachment_drag(obj, event):
                return True
        elif wrapper is not None and obj is wrapper and event.type() == QEvent.Wheel:
            # 限宽居中的左右留白区域没有子控件接收滚轮事件，
            # 转发给当前内容区（对话列表/覆盖层）的滚动区域。
            # ⚠️ 只转发真正落在留白上的滚轮：子控件（输入框 / 卡片内滚动体 /
            # WebView）滚到顶底未消费的 Wheel 会沿父链冒泡到 wrapper，无差别
            # 转发会让输入框滚到顶/底后带动消息列表滚动（2026-11-23 用户实测）。
            try:
                if wrapper.childAt(event.pos()) is None and self._forward_wheel_to_scroll_area(event):
                    event.accept()
                    return True
            except Exception:
                pass
        return super().eventFilter(obj, event)

    def _forward_wheel_to_scroll_area(self, event) -> bool:
        """把 wrapper 留白区的滚轮事件转发给当前可见内容区的滚动区域

        优先转发当前窗口的 chat_scroll_area（带平滑滚动）；覆盖层模式
        或找不到时，回退到当前内容下第一个可见滚动区域。
        """
        # 优先：当前窗口的对话滚动区域
        win = self.get_current_window()
        if win is not None:
            area = getattr(win, "chat_scroll_area", None)
            if area is not None and area.isVisible():
                return scroll_wheel_to(area, event)
        # 回退：当前内容（对话区/覆盖层）下第一个可见滚动区域
        root = self._content_stack.currentWidget()
        if root is None:
            return False
        for child in root.findChildren(QAbstractScrollArea):
            if child.isVisible():
                return scroll_wheel_to(child, event)
        return False

    def _sync_chat_wrapper_width(self):
        """按当前 wrapper 宽度设置左右 margins，实现限宽居中

        - 对话区（index 0）：按当前宽度档位限宽居中；full 档不限宽，margins 归零
        - 覆盖层（index 1）：配置类卡片（系统设置/服务商/Hook/MCP）按
          覆盖层宽度限宽居中；内容型卡片（diff_viewer、
          子智能体会话、full 浮动卡）铺满全宽
        """
        if self._content_stack.currentIndex() == 1:
            self._sync_overlay_content_alignment()
        wrapper = self._chat_wrapper
        w = wrapper.width()
        if w <= 0:
            return
        if self._content_stack.currentIndex() == 1 and not self.__dict__.get("_settings_fullwindow_active", False):
            limit = _current_overlay_width() if self._overlay_should_limit_width() else 0
        else:
            limit = _current_chat_width()
        self._chat_wrapper_layout.set_width_limit(limit, w)

    def _sync_overlay_content_alignment(self) -> None:
        """覆盖层卡片在容器内的水平对齐：配置类限宽居中，内容型铺满。

        与 `_sync_chat_wrapper_width` 共用 `_overlay_should_limit_width` 判据：
        容器 overlay 布局默认 AlignHCenter 仅适用于自身限宽的配置类卡片；
        内容型 full 浮动卡（尤其只有 WebView、sizeHint=0 的页面）需要铺满。
        """
        container = getattr(self, "_global_top_container", None)
        setter = getattr(container, "set_overlay_content_centered", None)
        if callable(setter):
            setter(self._overlay_should_limit_width())

    def _overlay_should_limit_width(self) -> bool:
        """覆盖层当前可见卡片是否为配置类（需限宽居中）

        系统设置/服务商编辑/Hook/MCP 等配置卡限宽；其余（diff_viewer、
        sub_agent_session、full 浮动卡）铺满。覆盖层卡片互斥，取可见者判断。
        """
        container = getattr(self, "_global_top_container", None)
        if container is None:
            return False
        for cid, card in getattr(container, "_cards", {}).items():
            if cid in _CONFIG_REPLACE_CARDS and not card.isHidden():
                return True
        return False

    def _set_resize_drag_active(self, source: QWidget, active: bool) -> None:
        """拖动分栏时暂缓窗口缩放的收尾，释放后按最新几何收拢一次。"""
        if active:
            self._resize_drag_owner = source
            return
        if self._resize_drag_owner is not source:
            return
        self._resize_drag_owner = None
        if self._resize_waiting_for_drag:
            self._resize_waiting_for_drag = False
            # 先让把手处理完释放事件，丢弃按下前的宽度快照。新一轮缩放由自身定时器收尾。
            QTimer.singleShot(0, lambda: self._deferred_resize_complete(None))

    def _on_resize_finished(self):
        """resize 结束后恢复布局 + 绘制 + 强制收拢

        防抖：连续 resize 事件后 100ms 无新事件时触发：
        - 解除 blocking，允许布局事件正常传播
        - 恢复 TabPanel 动画
        - 将全量布局重算延迟到下一事件循环迭代，**不阻塞 UI 主线程**

        ★ blocking 期间用户可能拖拽了 splitter handle 调整了左右面板宽度，
        需先保存 splitter sizes，延迟恢复时重新应用。
        """
        self._resize_blocking = False
        # Phase 1（同步）：恢复标志/动画，保存 splitter sizes（轻量）
        if hasattr(self, "_tab_panel"):
            self._tab_panel.set_resizing(False)
            # 保持 updates 禁用，等 deferred 阶段与 relayout 一起恢复，
            # 避免旧 geometry 被 paint 出一帧视觉闪烁
        _saved_splitter_sizes = None
        if hasattr(self, "_splitter") and self._splitter.count() > 0:
            _saved_splitter_sizes = list(self._splitter.sizes())

        # Phase 2（异步）：启用绘制 + 全量 relayout → 延迟到下一事件循环迭代
        collapsed = getattr(getattr(self, "_tab_panel", None), "_collapsed", None)
        QTimer.singleShot(0, lambda: self._deferred_resize_complete(_saved_splitter_sizes, saved_collapsed=collapsed))

    def _deferred_resize_complete(self, saved_splitter_sizes, *, saved_collapsed: bool | None = None):
        """延迟执行的全量布局恢复 — 不阻塞 UI 主线程

        在 _on_resize_finished 的同步阶段之后，于下一事件循环迭代执行：
        - 启用子控件绘制（setUpdatesEnabled=True）
        - 强制完整 relayout（layout.invalidate + activate）
        - 恢复用户拖拽设定的 splitter 面板宽度
        - 触发重绘

        ★ 守卫：如果新的 resize 循环已在 deferred 前启动（_resize_blocking 为 True），
        则跳过本次 deferred 执行，避免干扰新 resize 循环的 blocking 机制。
        """
        if self._resize_blocking:
            # 新的 resize 循环已开始，放弃本次延迟恢复
            return
        # 窗口/子控件已销毁（关闭窗口或测试 teardown 后 singleShot 才到）：
        # 直接放弃，避免对已删除 C++ 对象操作抛 RuntimeError
        from PyQt5 import sip

        if sip.isdeleted(self):
            return
        _tab_panel = getattr(self, "_tab_panel", None)
        if _tab_panel is not None and sip.isdeleted(_tab_panel):
            return
        # 缩放结束的 100ms 防抖可能落在下一次拖动中。此时恢复工作台宽度会让
        # 底部面板一帧收到两次 resize，交点拖动也会被旧的水平尺寸拉回。
        if self._resize_drag_owner is not None:
            self._resize_waiting_for_drag = True
            return
        # 缩放结束与排队的回调之间可能已切换界面（例如进入 Bot 收起左栏）。
        # 新的开合选择优先，仍然执行下面的布局与重绘收尾。
        if _tab_panel is not None and saved_collapsed is not None and _tab_panel._collapsed != saved_collapsed:
            saved_splitter_sizes = None
        if (
            saved_splitter_sizes
            and len(saved_splitter_sizes) >= 3
            and (
                self.is_workbench_fullscreen()
                or not saved_splitter_sizes[1]
                or bool(saved_splitter_sizes[2]) != self.is_workbench_visible()
            )
        ):
            saved_splitter_sizes = None
        # 启用子控件绘制
        if _tab_panel is not None:
            _tab_panel.setUpdatesEnabled(True)
        # ── P1 防竞态：若 splitter 拖拽防抖 timer 仍活跃，跳过本次 _content_area 释放 ──
        # 避免与 OPT-2 的 _on_splitter_idle 双重释放竞态/闪烁（拖拽松手由 timer 统一恢复）。
        if hasattr(self, "_content_area") and not (
            hasattr(self, "_splitter_idle_timer") and self._splitter_idle_timer.isActive()
        ):
            self._content_area.setUpdatesEnabled(True)

        # 收拢拖动时异步投递的布局请求，再检查分栏宽度。
        self._force_relayout()

        # 标题栏宽度收拢：节流期间的多次 resize 只保证最后一次与窗口同宽，
        # 这里再补一次，确保任何退出路径下系统按钮都贴在最右侧。
        self._sync_window_controls_geometry()

        # 恢复 splitter sizes（阻止 stretch factor 重算覆盖用户拖拽尺寸）
        if saved_splitter_sizes is not None and hasattr(self, "_splitter"):
            try:
                cur = self._splitter.sizes()
                # 只在 total width 一致或接近时才恢复（防止窗口尺寸变化后越界）
                if cur and cur != saved_splitter_sizes and abs(sum(cur) - sum(saved_splitter_sizes)) < 20:
                    self._splitter.setSizes(saved_splitter_sizes)
            except Exception:
                pass

        # 安全守卫：检查左面板宽度是否异常（被压缩到 ≤最小宽度的 80%）
        if hasattr(self, "_splitter") and self._splitter.count() > 0:
            try:
                sizes = self._splitter.sizes()
                tab_min = self._tab_panel.minimumWidth() if hasattr(self, "_tab_panel") else 120
                if sizes and sizes[0] < tab_min * 0.8 and saved_splitter_sizes:
                    self._splitter.setSizes(saved_splitter_sizes)
            except Exception:
                pass

        # 触发重绘：relayout 更新了 geometry 但不会自动 paint
        if hasattr(self, "_tab_panel"):
            self._tab_panel.update()
        if hasattr(self, "_content_area"):
            self._content_area.update()

        # 状态切换（最大化/还原/最小化）的预览抑制到此解除：几何已收拢，
        # 随后排入的异步 LayoutRequest 由 settle 守卫继续挡在预览之外。
        # ★ 必须在下面的挤压判定之前：它可能启动侧栏动画（自带抑制/释放）。
        self._release_window_state_preview_guard()

        # ── 几何已收拢：解除抑制 + 按最终宽度判定"是否真被挤压" ──
        # 整个 resize 周期（含 _force_relayout 瞬变）内 TabPanel 不自动折叠，
        # 这里基于稳定后的真实几何决定，避免最大化/还原这类几何瞬变把
        # 侧边栏误折叠（折叠后窗口总宽不增反减，自动展开条件永不满足）。
        if hasattr(self, "_tab_panel"):
            self._tab_panel.set_auto_collapse_suppressed(False)
        # 全屏由唯一可见的主页面自然伸缩，无需按双栏宽度做挤压判定。
        if self.is_workbench_fullscreen():
            return
        if self.is_workbench_visible():
            if not self._workbench_fits():
                self._collapse_workbench_by_squeeze()
            elif self._wb_anim is None or self._wb_anim.state() != QVariantAnimation.Running:
                self._wb_yielded_width = None
                self._set_wb_width_now(self._workbench_target_width())
                # 仅撤销工作台造成的临时折叠。两侧都能按偏好宽度显示时再展开。
                if self._sidebar_auto_collapsed_by_workbench and not self._tab_panel._animating:
                    left = getattr(self, "_saved_panel_frame_width", _DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X)
                    if sum(self._splitter.sizes()) >= left + _MIN_CHAT_WIDTH + self._workbench_preferred_width():
                        self._restore_sidebar_auto_collapsed_by_workbench()
        if not self._evaluate_squeeze_collapse():
            # 窗口 resize 结束：若左面板因挤压已自动折叠且空间已恢复，自动展开
            self._maybe_auto_expand_after_squeeze()

    def _force_relayout(self):
        """让本轮挂起的布局请求在读取分栏尺寸之前生效。"""
        layout = self.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()

    def resizeEvent(self, event):
        """窗口缩放时实时传播几何，暂停侧栏动画，静默 100 ms 后收拢布局。"""
        placeholder = getattr(self, "_boot_placeholder", None)
        if placeholder is not None and not getattr(self, "_construction_completed", False):
            top = self.titleBar.height()
            placeholder.setGeometry(0, top, self.width(), max(0, self.height() - top))
        if not hasattr(self, "_resize_blocking"):
            # FramelessWindow.__init__ 内部 resize(500,500) 同步触发的首个 Resize：
            # 本类节流状态尚未初始化，直接走基类布局（含顶栏宽度同步）并返回
            super().resizeEvent(event)
            if getattr(self, "_window_base_layer", None) is not None:
                self._window_base_layer.setGeometry(self.rect())
            self._sync_wb_overlay_geometry()
            return

        # Windows 可能先投递 Resize 再投递 WindowStateChange，两个入口均须在
        # 子树重排前识别状态变化，否则第一帧就会把聊天正文藏进占位框。
        state = self.windowState()
        if state != self._last_layout_window_state:
            self._last_layout_window_state = state
            self._begin_window_state_guard()
        guard = getattr(self, "_window_state_guard_timer", None)
        switching = guard is not None and guard.isActive()
        starting = not switching and not self._resize_blocking
        if starting and hasattr(self, "_tab_panel"):
            self._tab_panel.set_auto_collapse_suppressed(True)

        # FramelessWindow 在 QWidget 处理后会把标题栏拉到整窗宽，随后又被我们
        # 缩回侧栏或按钮组宽，每帧平白触发两次标题栏布局。直接按最终几何落位。
        self._last_layout_window_size = event.size()
        QWidget.resizeEvent(self, event)
        self._sync_window_controls_geometry()
        self._resize_bg_labels()
        if switching:
            self._sync_wb_overlay_geometry()
            # 状态切换不启动收尾计时，工作台撑满时须立即吸收新增宽度。
            if self.is_workbench_fullscreen():
                self._force_relayout()
            return

        if starting:
            if hasattr(self, "_tab_panel"):
                self._tab_panel.set_resizing(True)
            self._resize_blocking = True
        self._resize_timer.start()
        self._sync_wb_overlay_geometry()

    def closeEvent(self, event: QCloseEvent):
        """关闭 TabManagerWindow 时不销毁，仅隐藏到系统托盘

        对于标准系统窗口，必须 accept 事件让 Qt 正确更新内部状态；
        WA_DeleteOnClose=False 防止窗口被销毁，Qt 只会隐藏窗口。
        event.ignore() 在此场景下会导致 Qt 内部状态不一致，
        后续 show() 无法正常恢复窗口。
        """
        # 批5 5c：壳期（首窗构造中）关闭 → 最小关闭路径（几何落盘 + accept），
        # 跳过依赖首窗的清理链，避免半构造状态异常
        if not getattr(self, "_first_window_ready", True):
            try:
                self._do_save_geometry()
            except Exception:
                pass
            event.accept()
            if getattr(self, "_opening_database", False):
                self._opening_database = False
                QApplication.quit()
            return
        if "_reload_input_pending" in vars(self):
            # 隐藏会收起浮层并改变鼠标归属，先留下可与热重载后比对的现场。
            from ..live_ui import trace_window_input

            trace_window_input(self, "before_close")
        self._do_save_geometry()
        self._trace_mac_titlebar_state("main.close_event")
        event.accept()

    # ── 资源清理 ──

    def cleanup(self):
        """清理所有窗口和资源"""
        # 已投递的会话绑定回调可能在 close 之后才被 Qt 派发。
        self._session_bound_sync_pending = False
        # 热更新前创建的窗口可能还没有状态对象。写入或退订出错也要继续注销拖放区、关闭服务。
        desktop_state = getattr(self, "_desktop_state", None)
        self._desktop_state = None
        if desktop_state is not None:
            try:
                desktop_state.save()
            except Exception:
                logger.exception("[Desktop] 退出时保存窗口状态失败")
            try:
                desktop_state.stop()
            except Exception:
                logger.exception("[Desktop] 退出时停止窗口状态监听失败")
        wrapper = getattr(self, "_chat_wrapper", None)
        if wrapper is not None:
            wrapper.setAcceptDrops(False)
        panel = getattr(self, "_tab_panel", None)
        if panel is not None:
            panel.release_project_drop_targets()
        TabManagerWindow._instance = None
        if stop := getattr(self, "_unsubscribe_activity", None):
            stop()
            self._activity_strip = None
        if timer := getattr(self, "_service_sweep_timer", None):
            timer.stop()
        # 卸载全局 splitter 角点控制器（应用级事件过滤器，退出前必须在）
        try:
            if self._splitter_corners is not None:
                self._splitter_corners.stop()
                self._splitter_corners = None
        except Exception:
            pass
        try:
            from ..dependencies import ui_control

            ui_control.stop()
        except Exception:
            pass
        # ★ 关闭清理缺口（审计 #3 P1-1）：LSP 子进程 /
        #   LLM API 服务 / 云同步线程原先全凭 daemon 兜底，退出瞬间端口与
        #   线程未有序关闭。四者均幂等，未启动时为 no-op。
        try:
            from ..dependencies import lsp_settings

            lsp_settings.shutdown()
        except Exception as e:
            logger.warning(f"[TabManager] cleanup LspManager.shutdown 失败: {e}")
        try:
            from ..dependencies import local_service

            local_service.stop_llm_api_service()
        except Exception as e:
            logger.warning(f"[TabManager] cleanup stop_llm_api_service 失败: {e}")
        try:
            from ..dependencies import sync as _sync_service

            # clear_state=False：进程退出只停监听，保留磁盘上的 SHA 缓存与合并基准。
            # 传默认 True 会把它们当成解绑清掉，下次启动就误判为「新机首次同步」，
            # 本地配置整份交给云端裁决（实测：切好的主题重启后被云端旧值刷回）。
            _sync_service().disable(clear_state=False)
        except Exception as e:
            logger.warning(f"[TabManager] cleanup ConfigSyncService.disable 失败: {e}")
        # 正常退出时先退订，避免子窗口关闭过程反复刷新顶栏。壳期可能还未订阅。
        if unsubscribe := getattr(self, "_unsubscribe_window_events", None):
            unsubscribe()
        for w in list(self._windows):
            try:
                w.close()
            except Exception:
                pass
        draft = getattr(self, "_draft_window", None)
        if draft is not None:
            try:
                draft.close()
            except Exception:
                pass
        self._draft_window = None
        self._draft_active = False
        self._windows.clear()
        self._window_to_index.clear()
        self.close()
        # 应用退出也会直接走 cleanup，绕过移除最后一个标签页的分支。共享 profile
        # 仍存活时安排销毁池中页面，交给 Qt 的最后一轮 DeferredDelete。
        from .webview_pool import WebViewPool

        WebViewPool.get_instance().clear()


class _AutoGeometryLabel(QLabel):
    """背景 label：监听 parent 的 resize，自动同步 geometry

    用于 QSplitter 拖动 / parent 自身 resize 等场景。
    注：TabManagerWindow 整体 resize 走 _resize_bg_labels() 手动调用，
    此处只补齐 splitter 拖动（不触发顶层 resize）的同步路径。
    """

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        try:
            parent.installEventFilter(self)
        except Exception:
            pass

    def setPixmap(self, image):  # noqa: N802
        # 延迟解码也可能在静态面板已经合成之后完成。
        window = self.parentWidget()
        if window is not None and window.__dict__.get("_window_bg_label") is self:
            panel = window.__dict__.get("_chat_frame")
            if isinstance(panel, _ChatPanel) and not _sip.isdeleted(panel):
                panel.invalidate_background()
        super().setPixmap(image)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Resize and watched is self.parent():
            self.setGeometry(self.parent().rect())
        return super().eventFilter(watched, event)
