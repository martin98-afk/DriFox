"""自定义无边框窗口标题栏

布局：[侧栏开关][DriFox][版本号] ... [中央自定义 tab 区] ... [最小化][最大化][关闭]

设计要点
--------
- **系统按钮自绘**：不用 ``qframelesswindow`` 内置的 ``MinimizeButton``/
  ``MaximizeButton``/``CloseButton`` —— 那三个按钮图标颜色硬编码为纯黑，
  深色主题下完全不可见。本模块改为自绘（Win11 / Fluent 风格细线图标），
  前景/背景色全部取自 ``Colors`` 主题 token，深浅色自适应。
- **主题适配**：``Colors.refresh()`` 后由 ``refresh_style()`` 重建 qss 并重设
  自绘按钮的 QColor 属性。
- **拖拽**：Windows 走系统 ``WM_SYSCOMMAND/SC_MOVE``（原生 Aero Snap 分屏）。
  ★ ``qframelesswindow`` 的 ``startSystemMove`` 固定传 ``lParam=0``，Windows
  会把拖拽锚点当成屏幕左上角，拖到屏幕边缘不触发分屏填充。本模块自行发送
  带光标屏幕坐标的 lParam。
- macOS：隐藏三按钮（系统交通灯渲染于左上），左区预留 70px。
- 顶部 tab 为可注册扩展点：add_tab/remove_tab/set_active_tab + tab_clicked 信号。
"""

import sys
from typing import Callable, Dict, Optional

_IS_MAC = sys.platform == "darwin"

from PyQt5.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import QColor, QCursor, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from loguru import logger
from qframelesswindow.titlebar import TitleBarBase
from qframelesswindow.titlebar.title_bar_buttons import TitleBarButton, TitleBarButtonState

from app.utils.design_tokens import Animations, Colors, font_size_css, readable_text_on
from app.utils.main_thread_watchdog import resume_reporting, suspend_reporting
from app.utils.utils import get_font_family_css, get_icon

# ── Windows 原生消息常量（仅 win32 分支使用，模块级常量避免热路径重复定义）──
_WM_SYSCOMMAND = 0x0112
_SC_MOVE = 0xF010
_HTCAPTION = 0x0002

# SC_MOVE 模态循环进行中标志。模块级而非实例属性：titleBar 可能被 setTitleBar
# 替换，实例属性会随替换丢失；重入守卫必须跨实例可靠。
_system_move_active = False

# 白色（深色主题）图标的资源路径模板：关闭按钮在红底上必须用它，
# 浅色主题变体是 #333，红底上几乎不可见。
_WHITE_ICON_PATH = ":/icons/{name}.svg"

# 关闭按钮的 hover / pressed 底色（Windows 系统红，与主题无关）
_CLOSE_HOVER_BG = QColor(232, 17, 35)
_CLOSE_PRESSED_BG = QColor(241, 112, 122)


def _hover_tint() -> tuple:
    """按当前主题明暗给出 hover / pressed 的叠加底色（前景色低透明度）

    浅色主题 → 叠黑（淡灰）；深色主题 → 叠白（淡白）。这样在任何主题下
    都只是一层干净的明暗变化，不会出现"hover 发黑/发脏"的色块。
    """
    try:
        from app.utils.utils import _is_current_theme_light

        light = _is_current_theme_light()
    except Exception:
        light = False

    base = QColor(0, 0, 0) if light else QColor(255, 255, 255)
    hover = QColor(base)
    hover.setAlpha(8 if light else 12)
    pressed = QColor(base)
    pressed.setAlpha(14 if light else 18)
    return hover, pressed


def _qcolor(css: str, fallback: str) -> QColor:
    """把主题 token 的 CSS 颜色串转为 QColor

    token 可能是 ``#ffffff`` / ``rgba(255, 255, 255, 0.5)`` 等形式；解析失败时
    回退到 fallback，保证任何主题下按钮图标都可见（不出现黑叠黑）。

    ★ 必须用 ``qcolor_from_token``，不能直接 ``QColor(css)``：
    PyQt5 的 QColor 构造函数不认 CSS 的 ``rgba(r,g,b,a)`` 写法，会静默
    返回 invalid 的黑色 QColor，导致深色主题（text_secondary 为
    ``rgba(..., 0.74)``）下 tab 未选中的文字渲染成黑叠黑，肉眼"看不见"。
    """
    from app.utils.design_tokens import qcolor_from_token

    c = qcolor_from_token(css)
    # qcolor_from_token 在解析失败时返回 QColor(33, 33, 38, 246)（不会 invalid）
    # 但仍按 fallback 语义优先：解析失败时回退到 fallback
    if c.alpha() == 255 and c.red() == 33 and c.green() == 33 and c.blue() == 38:
        # 仅在主值"明显解析失败"时尝试 fallback（避免主题恰好用同色误判）
        try:
            # 主值若本身就是合法 CSS 颜色，qcolor_from_token 不会走到 fallback 分支
            # 简单判别：QColor(css).isValid() 为真就直接用主值
            if QColor(css).isValid():
                return c
        except Exception:
            pass
        fb = qcolor_from_token(fallback)
        # 同样：fallback 若 invalid，qcolor_from_token 也只会返回上面那个默认深灰
        # 这里再保险一次：如果两者都解析不出来，给一个不会黑叠黑的安全色
        if fb.alpha() == 255 and fb.red() == 33 and fb.green() == 33 and fb.blue() == 38:
            return QColor(255, 255, 255, 200)  # 浅灰半透明，保证不黑叠黑
        return fb
    return c


class _BaseWinButton(TitleBarButton):
    """系统按钮基类：SVG 图标渲染 + 主题 token 配色

    图标取自 ``icons/窗体-*.svg``（1024 视图），经 ``get_icon()`` 的
    ``_ThemeIconEngine`` 按当前主题自动选深色（白）或浅色（#333）版本，
    无需在代码里判断主题，主题切换后 Qt pixmap 缓存自动失效重取。

    ★ 为什么 ``ICON_SIZE=12``：SVG 的线宽约占视图 8.4%，12px 下正好
    ≈1px，与 Win11 标题栏图标的视觉重量一致；图标外接方框 ≈10px，
    与自绘时代的 10x10 视口保持同样的视觉尺寸。

    配色策略（对齐 Win11）：三态**图标同色**，状态差异只由背景色表达。
    浅色主题下若让 hover 切到 ``TEXT_PRIMARY``（如 #0f172a），图标会在
    hover 瞬间变成"全黑"块，观感很重；改为常态取 ``TEXT_SECONDARY``
    （主题里的柔和次级色），hover/pressed 只加深底色。
    """

    ICON_NAME = ""  # 图标名（不含扩展名），子类覆盖
    ICON_SIZE = 12  # 图标渲染边长（px）

    #: 按钮占满标题栏高度（不留上下边距），hover 区域才能贴齐窗口顶边，
    #: 关闭按钮的圆角也才能与窗口圆角同心。
    HEIGHT = 38
    #: 36：三按钮 + 0 间距时整组 108px，图标 12px 居中，观感紧凑（对齐 Win11 密度）
    WIDTH = 36

    def __init__(self, parent=None, *, danger: bool = False):
        super().__init__(parent)
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self._danger = danger
        self.apply_theme_colors()

    def apply_theme_colors(self) -> None:
        """按当前主题的明暗重设四态颜色

        ★ hover 底色**不用** ``Colors.HOVER_BG``：那是"内容区"的悬停色，
        各主题取值差异很大（深色主题里可能是带饱和度的蓝/紫的 12%），
        铺在窗口标题栏这块大面积上会显脏；而且部分主题给了接近黑的取值，
        直接表现为"hover 变黑块"。这里改为对齐 Win11 的做法——**用前景色的
        低透明度叠加**：浅色主题叠黑、深色主题叠白，任何主题下都是干净的
        一层轻灰/轻白。
        """
        fg = _qcolor(Colors.TEXT_SECONDARY, "rgba(255,255,255,0.65)")
        hover_bg, pressed_bg = _hover_tint()

        self.setNormalColor(fg)
        self.setHoverColor(fg)
        self.setPressedColor(fg)
        self.setNormalBackgroundColor(QColor(0, 0, 0, 0))
        if self._danger:
            # 关闭：hover/pressed 走系统红 + 纯白图标（保持 Windows 习惯）
            self.setHoverColor(QColor(255, 255, 255))
            self.setPressedColor(QColor(255, 255, 255))
            self.setHoverBackgroundColor(_CLOSE_HOVER_BG)
            self.setPressedBackgroundColor(_CLOSE_PRESSED_BG)
        else:
            self.setHoverBackgroundColor(hover_bg)
            self.setPressedBackgroundColor(pressed_bg)

    # ── 绘制工具 ──

    def _begin(self) -> tuple:
        """准备画笔：返回 (painter, color, bgColor, cx, cy)"""
        painter = QPainter(self)
        # SVG 图标缩放渲染依赖抗锯齿，否则斜边（关闭的 ×）会呈锯齿状
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        color, bg_color = self._getColors()
        return painter, color, bg_color, self.width() / 2.0, self.height() / 2.0

    def _draw_bg(self, painter: QPainter, bg_color: QColor) -> None:
        painter.setBrush(bg_color)
        painter.setPen(Qt.NoPen)
        painter.drawRect(self.rect())

    def paintEvent(self, e):  # pragma: no cover - 纯绘制
        painter, color, bg_color, cx, cy = self._begin()
        self._draw_bg(painter, bg_color)
        self._paint_icon(painter, color, bg_color, cx, cy)

    def _icon(self) -> QIcon:
        """当前应显示的图标

        ``get_icon()`` 内部用 ``_ThemeIconEngine``，按当前主题返回深色（白）
        或浅色（#333）版本；主题切换后 Qt 的 pixmap 缓存按 key 自动失效。
        """
        return get_icon(self._icon_name())

    def _icon_name(self) -> str:
        return self.ICON_NAME

    def _paint_icon(self, painter: QPainter, color: QColor, bg_color: QColor, cx: float, cy: float) -> None:
        s = self.ICON_SIZE
        target = QRect(int(cx - s / 2), int(cy - s / 2), s, s)
        self._icon().paint(painter, target, Qt.AlignCenter)


class MinimizeButton(_BaseWinButton):
    """最小化"""

    ICON_NAME = "窗体-最小化"


class MaximizeButton(_BaseWinButton):
    """最大化 / 还原：图标随窗口状态切换"""

    def __init__(self, parent=None, *, danger: bool = False):
        self._isMax = False
        super().__init__(parent, danger=danger)

    def _icon_name(self) -> str:
        # 图标表达"点击后会发生什么"：未最大化 → 显示最大化；已最大化 → 显示还原
        return "窗体-向下还原" if self._isMax else "窗体-最大化"

    def setMaxState(self, isMax: bool) -> None:
        """由 TitleBarBase.eventFilter 在 WindowStateChange 时调用"""
        if self._isMax == isMax:
            return
        self._isMax = isMax
        self.update()


class CloseButton(_BaseWinButton):
    """关闭：normal 用主题图标，hover/pressed（红底）强制白色图标

    额外处理圆角：本按钮紧贴窗口右上角，而窗口是 DWM 圆角。若 hover 底色
    画成直角矩形，右上角会"戳出"窗口圆角之外，看起来和窗口对不齐。
    这里把**右上角**裁成与窗口相同的圆角（最大化/全屏时窗口无圆角 → 直角）。
    """

    ICON_NAME = "窗体-关闭"

    #: 与 DWM 圆角（Win11 DWMCP_ROUND）一致
    WINDOW_CORNER = 8

    def _icon(self) -> QIcon:
        if self._state == TitleBarButtonState.NORMAL:
            return get_icon(self.ICON_NAME)
        # 红底上必须用白色版本：浅色主题的 #333 变体在红底上几乎看不见
        icon = QIcon(_WHITE_ICON_PATH.format(name=self.ICON_NAME))
        return icon if not icon.isNull() else get_icon(self.ICON_NAME)

    def _corner_radius(self) -> int:
        """窗口右上角的圆角半径（最大化 / 全屏时为 0）"""
        win = self.window()
        if win is not None and (win.isMaximized() or win.isFullScreen()):
            return 0
        return min(self.WINDOW_CORNER, self.width(), self.height())

    def _draw_bg(self, painter: QPainter, bg_color: QColor) -> None:
        if bg_color.alpha() == 0:
            return  # normal 态全透明，不必绘制
        r = self._corner_radius()
        if r <= 0:
            super()._draw_bg(painter, bg_color)
            return

        painter.setBrush(bg_color)
        painter.setPen(Qt.NoPen)
        path = QPainterPath()
        w, h = self.width(), self.height()
        path.moveTo(0, 0)
        path.lineTo(w - r, 0)
        # 右上角圆弧：外接正方形 (w-2r, 0, 2r, 2r)，从 90°(顶) 顺时针到 0°(右)
        path.arcTo(QRectF(w - 2 * r, 0, 2 * r, 2 * r), 90, -90)
        path.lineTo(w, h)
        path.lineTo(0, h)
        path.closeSubpath()
        painter.fillPath(path, bg_color)


class CustomTabButton(QWidget):
    """顶栏 tab（分段控件风格）：自绘胶囊底 + 状态过渡动画

    ★ 为什么自绘而不用 stylesheet：stylesheet 只能做离散状态切换，做不了
    进度插值，hover 淡入淡出只能靠 CSS transition（Qt 不支持）。这里把状态
    量化成两个 0..1 的进度（``_hover_t`` / ``_active_t``），由
    QVariantAnimation 驱动，paintEvent 按当前进度插值绘制。

    选中态的表达（三档拉开，不靠花哨的指示条）：

    ============  =====================================================
    未选中         透明底，文字 TEXT_SECONDARY，400 字重
    hover          前景色 6% 淡入，文字提亮到半程
    选中           前景色 14% 底，文字 TEXT_PRIMARY，600 字重
    ============  =====================================================

    可选关闭钮（closable=True）：右侧 × 子按钮；点击只发射 ``close_clicked``，
    不触发 tab 切换（对齐 ReplaceTabButton 的事件模式：子控件事件不传播给
    父 widget，× 点击天然不会触发整卡点击）。
    """

    clicked = pyqtSignal(str)  # tab_id（整卡点击）
    close_clicked = pyqtSignal(str)  # tab_id（× 关闭钮）

    HEIGHT = 28  # 标题栏 38，tab 容器上下各留 5
    MAC_HEIGHT = HEIGHT  # macOS 标题栏同为 38，tab 与 Win 统一

    #: 圆角取 BorderRadius.SM(6px)：窗口圆角是 8px，但那是相对整窗尺寸的；
    #: 放在 28px 高的 tab 上 8px 会显得过圆。6px 是"和窗口同一弧度语言、
    #: 但按控件尺寸收敛"的结果。
    RADIUS = 6

    # 叠加不透明度（相对前景色）：三档拉开，取消指示条后靠底+字重区分选中
    ALPHA_HOVER = 0.06
    ALPHA_ACTIVE = 0.14

    ANIM_MS = Animations.HOVER_MS

    #: 文字基准字号（pt）。顶栏用字体设置项的基础字号；嵌入卡片等更紧凑的
    #: 场景可传更小值，仍随系统字号 delta 缩放（见 font_size）。
    BASE_FONT_SIZE = 13

    def __init__(
        self,
        tab_id: str,
        text: str,
        parent: Optional[QWidget] = None,
        *,
        closable: bool = False,
        icon_path: str = "",
        indicator_managed: bool = False,
        font_size: Optional[int] = None,
    ):
        super().__init__(parent)
        self.tab_id = tab_id
        self._closable = closable
        #: 文字字号（未缩放基准）。refresh_style 每次据此重算，改系统字号后
        #: 由调用方重建设置即可生效（与顶栏一致的重建路径）。
        self._font_size = self.BASE_FONT_SIZE if font_size is None else int(font_size)
        self._active = False
        self._hovered = False
        #: True = 选中底色由外部滑动指示器（_TabIndicator）接管，按钮只画
        #: hover（CustomTitleBar 顶栏专用）；False = 自绘选中底（默认，兼容
        #: 工作台面板等直接复用方——它们没有指示器，选中表达不能被抽走）
        self._indicator_managed = indicator_managed
        # 动画进度（0..1），paintEvent 按此插值
        self._hover_t = 0.0
        self._active_t = 0.0
        # 文字色 QSS 缓存键（量化进度 + 字重 + 主题色），见 _apply_label_color
        self._label_css_key = None
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(self.MAC_HEIGHT if _IS_MAC else self.HEIGHT)
        self.setAttribute(Qt.WA_Hover, True)  # 确保 enter/leave 事件可达

        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 0, 4 if closable else 11, 0)
        layout.setSpacing(2)
        self._icon_label: Optional[QLabel] = None
        if icon_path:
            self._icon_label = QLabel(self)
            self._icon_label.setPixmap(QIcon(icon_path).pixmap(14, 14))
            self._icon_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            layout.addWidget(self._icon_label)
        self._label = QLabel(text, self)
        # 鼠标事件穿透到父 widget，使整卡点击触发切换
        self._label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._label)
        # 徽标（页签旁小圆标）：默认隐藏，set_badge 非空文本时显示。
        # 插件经 slot region "workbench:tab" 挂载（WorkbenchPanel._apply_badges）。
        self._badge_label: Optional[QLabel] = None
        self._badge_text = ""
        self._custom_widget: Optional[QWidget] = None
        self._close_btn: Optional[QPushButton] = None
        if closable:
            self._close_btn = QPushButton(self)
            self._close_btn.setIcon(get_icon("关闭"))
            self._close_btn.setIconSize(QSize(12, 12))
            self._close_btn.setToolTip("关闭标签页")
            self._close_btn.setFixedSize(16, 16)
            self._close_btn.setCursor(Qt.PointingHandCursor)
            self._close_btn.clicked.connect(lambda: self.close_clicked.emit(self.tab_id))
            layout.addWidget(self._close_btn)

        self._anim_hover = self._make_anim(self._on_hover_value)
        self._anim_active = self._make_anim(self._on_active_value)
        self.refresh_style()

    # ── 动画 ──

    def _make_anim(self, slot) -> QVariantAnimation:
        anim = QVariantAnimation(self)
        anim.setDuration(self.ANIM_MS)
        # hover 曲线不能用 InOutQuad：它两头都慢，手指快速划过一排 tab 时
        # 高亮明显滞后（发钝、拖影）。OutQuad 起步即到、收尾放缓。
        anim.setEasingCurve(QEasingCurve(Animations.EASE_HOVER))
        anim.valueChanged.connect(slot)
        return anim

    @staticmethod
    def _start(anim: QVariantAnimation, current: float, target: float) -> None:
        """从当前进度续接到目标进度（避免连续 hover 时跳变）

        系统「减少动态效果」时直接落终值：hover 仍要给出状态反馈（颜色变化
        必须可见），只是去掉过渡过程；落终值仍走动画自身的 valueChanged
        通路，调用方无需感知两条路径的差异。

        ★ 快速路径（current≈target）也必须先 ``anim.stop()``：enter 后不足
        一帧就 leave 时，``_hover_t`` 缓存还停在 0，但上一发 0→1 动画仍在
        跑——只 return 不 stop，旧动画会独自跑完把进度推到 1，hover 底色
        永久残留（快速扫过一排 tab 必现，是残留类问题的直接根因）。
        """
        anim.stop()
        if abs(current - target) < 0.001:
            return
        if not Animations.motion_enabled():
            # QVariantAnimation 没有 setValue（2026-10-16 崩溃根因）：落终值
            # 走「起止值同设 target + 推进到末尾」，valueChanged 以 target
            # 发射一次后停在 Stopped，与动画跑完的终态一致。
            anim.setStartValue(target)
            anim.setEndValue(target)
            anim.setCurrentTime(anim.duration())
            return
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.start()

    def _on_hover_value(self, value) -> None:
        self._hover_t = float(value)
        self._apply_label_color()
        self.update()

    def _on_active_value(self, value) -> None:
        self._active_t = float(value)
        self._apply_label_color()
        self.update()

    # ── 交互 ──

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.tab_id)
        super().mousePressEvent(event)

    def enterEvent(self, event) -> None:
        self.set_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.set_hover(False)
        super().leaveEvent(event)

    # ── 状态写入（幂等 + 可自愈）──
    #
    # 两个 set_* 都是「意图去重 + 进度收敛」，而不是早期版本的「值相同即
    # return」：动画可能被新事件打断而停在中途（_hover_t / _active_t 停在
    # 0.4 之类），此时若因为「意图没变」就什么都不做，视觉状态会永久错位
    # ——这正是「高亮/悬浮赖在 tab 上退不掉」的根因。
    # 用 Running 状态兜住：动画在跑时绝不重启，否则缓动曲线被反复重置，
    # 进度永远走不到 1.0（表现为 hover 淡入淡出永远差一口气）。

    @staticmethod
    def _settled(current: float, target: float) -> bool:
        """进度是否已就位（收尾误差 0.001 内视作到位）"""
        return abs(current - target) < 0.001

    def set_font_size(self, size: int) -> None:
        """更新文字字号（宿主在系统字号变化时调用，幂等）

        字号进 ``_label_style_key``；颜色 key 也含字号，这里显式失效后
        ``_apply_label_color`` 会同时刷新字体 QSS 与 palette。
        """
        size = int(size)
        if size == self._font_size:
            return
        self._font_size = size
        self._label_css_key = None
        self._apply_label_color()

    def set_text(self, text: str) -> None:
        """更新文案（宿主把外部状态同步到已挂 tab 时调用，幂等）

        宽度由 label 的 sizeHint 驱动，改完布局自行收敛；胶囊指示器由
        TabIndicatorController 监听 LayoutRequest 自动重钉，这里不碰几何。
        """
        text = str(text or "")
        if self._label.text() == text:
            return
        self._label.setText(text)
        self.updateGeometry()

    def set_hover(self, hovered: bool) -> None:
        """设置悬浮态（幂等；进度卡在中途会自动补一次收尾）"""
        target = 1.0 if hovered else 0.0
        if self._hovered == hovered and (
            self._anim_hover.state() == QAbstractAnimation.Running
            or self._settled(self._hover_t, target)
        ):
            return
        self._hovered = hovered
        self._start(self._anim_hover, self._hover_t, target)
        self._apply_label_color()

    def set_active(self, active: bool) -> None:
        """切换选中态：底色 / 文字 / 字重全部走动画（幂等 + 自愈）"""
        target = 1.0 if active else 0.0
        if self._active == active and (
            self._anim_active.state() == QAbstractAnimation.Running
            or self._settled(self._active_t, target)
        ):
            return
        self._active = active
        self._start(self._anim_active, self._active_t, target)
        self._apply_label_color()

    # ── 绘制 ──

    def _fg(self) -> QColor:
        """前景基色（用于叠加出 hover/active 底色与文字色插值）"""
        return _qcolor(Colors.TEXT_PRIMARY, "#ffffff")

    def _bg_alpha(self) -> float:
        """选中底色：indicator_managed 时由滑动指示器画，按钮只承担 hover；
        普通复用方（工作台面板）自绘选中底 + hover，行为同旧版"""
        if self._indicator_managed:
            return self._hover_t * self.ALPHA_HOVER
        return min(1.0, max(self._active_t * self.ALPHA_ACTIVE, self._hover_t * self.ALPHA_HOVER))

    def paintEvent(self, e):  # pragma: no cover - 纯绘制
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)

        # 只画 hover 底色；选中态的胶囊底已抽到 _TabIndicator（可滑动），
        # 按钮侧保留文字提亮 + 字重变化（由 _active_t 驱动）
        alpha = self._bg_alpha()
        if alpha > 0.002:
            c = self._fg()
            c.setAlphaF(alpha)
            painter.setBrush(c)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self.RADIUS, self.RADIUS)

    def set_badge(self, text: str, tooltip: str = "") -> None:
        """设置页签文本徽标（插件 slot region 挂载；text 空串隐藏）

        徽标固定在文字右侧、关闭钮左侧，随主题色刷新（refresh_style 统一设样式）。
        与 set_widget 互斥：设置文本徽标时清掉已挂的自定义 widget。
        """
        self._drop_custom_widget()
        if self._badge_label is None:
            self._badge_label = QLabel(self)
            self._badge_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self._badge_label.setVisible(False)
            layout = self.layout()
            # 插入到关闭钮之前（有 × 时徽标在文字与 × 之间）
            idx = layout.indexOf(self._close_btn) if self._close_btn is not None else layout.count()
            layout.insertWidget(idx, self._badge_label)
        text = str(text or "").strip()
        self._badge_text = text
        if text:
            # 超长截断：徽标是圆点性质的小元素，超过 3 字符会挤爆页签
            self._badge_label.setText(text if len(text) <= 3 else "…")
            self._badge_label.setToolTip(tooltip or "")
            self._badge_label.setVisible(True)
        else:
            self._badge_label.setVisible(False)
        self._apply_badge_style()

    def set_widget(self, widget: Optional[QWidget]) -> None:
        """挂载任意自定义 widget 到文字右侧（关闭钮左侧）；None = 移除。

        与文本徽标互斥（挂 widget 时清文本徽标）。所有权归按钮：替换/清空时
        deleteLater 旧 widget；按钮销毁时随父子链销毁。点击事件默认由自定义
        widget 自行处理（不穿透）——需要整卡点击切换的插件自行设置
        ``WA_TransparentForMouseEvents``。
        """
        self._drop_custom_widget()
        self._badge_text = ""
        if self._badge_label is not None:
            self._badge_label.setVisible(False)
        if widget is None:
            return
        widget.setParent(self)
        widget.setVisible(True)
        layout = self.layout()
        idx = layout.indexOf(self._close_btn) if self._close_btn is not None else layout.count()
        layout.insertWidget(idx, widget)
        self._custom_widget = widget

    def _drop_custom_widget(self) -> None:
        w = getattr(self, "_custom_widget", None)
        if w is not None:
            w.setParent(None)
            w.deleteLater()
            self._custom_widget = None

    def _apply_badge_style(self) -> None:
        if self._badge_label is None:
            return
        self._badge_label.setStyleSheet(
            f"QLabel {{ color: {readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT)};"
            f" background: {Colors.TEXT_ACCENT};"
            " border-radius: 6px; font-size: 9px; font-weight: 600;"
            " padding: 0 4px; min-height: 12px; }"
        )

    def refresh_style(self):
        """按当前主题 token 刷新（Colors.refresh() 由调用方负责）

        不重置动画进度——主题切换时保持当前 hover/active 视觉状态。
        """
        self._apply_label_color()
        self._apply_badge_style()
        if self._close_btn is not None:
            self._close_btn.setStyleSheet(
                f"QPushButton {{ color: {Colors.TEXT_MUTED}; background: transparent;"
                " border: none; border-radius: 8px; font-size: 13px; padding: 0; }"
                f"QPushButton:hover {{ color: {Colors.TEXT_PRIMARY};"
                f" background: {Colors.HOVER_BG}; }}"
            )
        self.update()

    #: 文字色插值量化步长。颜色走 palette（setPalette 只触发重绘，不重解析
    #: QSS），量化保留是为了减少无意义 update；1/64 色阶肉眼无差。
    COLOR_STEPS = 64

    def _apply_label_color(self) -> None:
        """按进度插值文字颜色：未选中 → hover(半程) → 选中(全程)

        颜色走 QPalette、不写进 QSS：``setStyleSheet`` 会触发整棵子树的 QSS
        重解析 + polish，hover 动画逐帧调用是标题栏掉帧的主要来源（低配机
        上表现为动画卡在半深色不动）。字体/字重变化频率低，仍走 QSS。

        结果按「量化进度 + 字重 + 主题色」缓存，key 不变则跳过更新。
        """
        if not hasattr(self, "_label"):
            return
        from_c = _qcolor(Colors.TEXT_SECONDARY, "rgba(255,255,255,0.65)")
        to_c = _qcolor(Colors.TEXT_PRIMARY, "#ffffff")
        t = min(1.0, max(self._active_t, self._hover_t * 0.5))
        weight = 600 if self._active else 400
        q = int(t * self.COLOR_STEPS + 0.5)
        key = (q, weight, from_c.rgb(), to_c.rgb(), self._font_size)
        if key == self._label_css_key:
            return
        self._label_css_key = key
        self._ensure_label_style(weight)
        t = q / self.COLOR_STEPS
        color = QColor(
            int(round(from_c.red() + (to_c.red() - from_c.red()) * t)),
            int(round(from_c.green() + (to_c.green() - from_c.green()) * t)),
            int(round(from_c.blue() + (to_c.blue() - from_c.blue()) * t)),
        )
        # QLabel 的文本色由 WindowText 角色绘制；Text 一并设置以兼容
        # 不同主题对 foregroundRole 的改写。QSS 不含 color，palette 才能生效。
        pal = self._label.palette()
        pal.setColor(QPalette.WindowText, color)
        pal.setColor(QPalette.Text, color)
        self._label.setPalette(pal)

    def _ensure_label_style(self, weight: int) -> None:
        """字体/字重 QSS 只在变化时重设（同样按 key 短路）。"""
        key = (int(weight), int(self._font_size))
        if key == getattr(self, "_label_style_key", None):
            return
        self._label_style_key = key
        self._label.setStyleSheet(
            f"background: transparent;"
            f" {get_font_family_css()} {font_size_css(self._font_size)}; font-weight: {weight};"
        )


class TabHoverSyncHost(QWidget):
    """tab 条宿主：兜底清理子按钮 hover 残留（CustomTabButton 列表容器）

    子按钮的 leaveEvent 在以下场景不保证到达（CustomTitleBar._clear_tab_hover
    同源教训）：
    - 拖到屏幕边缘触发分屏 / 系统菜单 / 被其它窗口抢走焦点
    - 布局重排（resize 折行 / 字重变化 invalidate）平移按钮后，鼠标不动则
      Qt 不重派发 enter/leave，旧按钮 hover 卡住、新命中按钮不亮

    宿主层兜底：Leave 清空全部 hover；Resize/LayoutRequest 延迟一拍按全局
    鼠标位置命中测试重算（延迟是必要的：此刻几何还没收敛）。
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._hover_resync_pending = False

    def _tab_buttons(self) -> list:
        """宿主下的全部 tab 按钮（滑动胶囊是纯 QWidget 不在 CustomTabButton
        之列，天然被 findChildren 类型过滤）"""
        try:
            return self.findChildren(CustomTabButton)
        except RuntimeError:
            return []

    def clear_tab_hover(self) -> None:
        """清空全部子按钮 hover"""
        for btn in self._tab_buttons():
            try:
                btn.set_hover(False)
            except RuntimeError:
                continue

    def sync_tab_hover(self) -> None:
        """按全局光标位置命中测试，重算所有子按钮 hover"""
        pos = QCursor.pos()
        for btn in self._tab_buttons():
            try:
                btn.set_hover(btn.isVisible() and btn.rect().contains(btn.mapFromGlobal(pos)))
            except RuntimeError:
                continue

    def _schedule_hover_sync(self) -> None:
        """合并同一事件循环内的多次重算请求（resize/折行常成串到达）"""
        if self._hover_resync_pending:
            return
        self._hover_resync_pending = True
        QTimer.singleShot(0, self._run_hover_sync)

    def _run_hover_sync(self) -> None:
        self._hover_resync_pending = False
        self.sync_tab_hover()

    def leaveEvent(self, event) -> None:
        # 光标离开宿主：子按钮的 leaveEvent 不保证到达，宿主层统一清空
        self.clear_tab_hover()
        super().leaveEvent(event)

    def event(self, e):
        # 布局重排（Resize/LayoutRequest）后按钮可能平移：延迟一拍按光标
        # 位置重算 hover（singleShot 落在布局收敛后，命中测试拿到新几何）
        if e.type() in (QEvent.Resize, QEvent.LayoutRequest):
            self._schedule_hover_sync()
        return super().event(e)


class _TabIndicator(QWidget):
    """tab 选中胶囊滑动指示器：单一 widget 承担选中底色，切换时由宿主驱动滑动

    ★ 为什么不留在按钮里画：选中底色若由各按钮自绘，切换只能「旧底淡出、
    新底淡入」的十字交叉，出不了「胶囊从 A 滑到 B」的连续位移。抽成单一
    widget，宿主对其 geometry 做 QVariantAnimation 插值，即标准分段控件
    （segmented control）的滑动指示器。

    层级约定：``_tab_container`` 的子控件但不进 layout，geometry 由宿主按
    active 按钮的 geometry 写入；构造时机早于任何 add_tab，天然垫在按钮之下
    （按钮底透明、只画 hover 与文字）。
    """

    RADIUS = CustomTabButton.RADIUS
    ALPHA_ACTIVE = CustomTabButton.ALPHA_ACTIVE

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        # 鼠标穿透：胶囊是纯视觉层，点击必须落到下面的 tab 按钮
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def paintEvent(self, e):  # pragma: no cover - 纯绘制
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        c = _qcolor(Colors.TEXT_PRIMARY, "#ffffff")
        c.setAlphaF(self.ALPHA_ACTIVE)
        painter.setBrush(c)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self.RADIUS, self.RADIUS)


class TabIndicatorController(QObject):
    """滑动胶囊指示器通用控制器：顶栏 tab（CustomTitleBar）与工作台页签共用

    封装指示器 widget + QVariantAnimation + 「动画运行中只重定向目标」的
    防瞬杀规则；宿主只需在切换激活 tab 时调 ``move_to(btn.geometry())``。

    ★ 布局跟随内建：自己监听指示器宿主的 LayoutRequest/Resize 并钉回当前
    active 位置（首次钉位时按钮 geometry 常是 sizeHint 初值，FlowLayout /
    QHBoxLayout 收敛晚于首帧，靠这条链路自愈）。宿主不再各自写监听。

    QObject 子类：需要 eventFilter；生命周期跟随宿主（动画 timer 与指示器
    的 parent 都是宿主 widget，宿主销毁时它们随之销毁，本对象随之失活）。
    """

    #: 滑动动画时长；宿主若有「动画结束后再做重活」的需求按此值 + 余量延迟
    ANIM_MS = Animations.NORMAL_MS

    def __init__(self, indicator_parent: QWidget, anim_parent: QObject, active_geometry: Callable[[], Optional[QRect]]):
        super().__init__(anim_parent)
        self._indicator = _TabIndicator(indicator_parent)
        self._anim = QVariantAnimation(anim_parent)
        self._anim.setDuration(self.ANIM_MS)
        self._anim.setEasingCurve(QEasingCurve(Animations.EASE_OUT))
        self._anim.valueChanged.connect(self._on_value)
        self._active_geometry = active_geometry
        self._layout_parent = indicator_parent
        self._snap_pending = False
        indicator_parent.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        # 布局收敛 / 宿主尺寸变化都会经过这两个事件（可能跨多拍）
        if obj is self._layout_parent and event.type() in (QEvent.LayoutRequest, QEvent.Resize):
            self._schedule_snap()
        return False

    def _schedule_snap(self) -> None:
        """延迟一拍钉位（pending 合并）

        ★ 不能在 filter 里立刻 snap：eventFilter 拦截在布局执行**之前**，
        此刻读按钮 geometry 还是旧值（实测钉回 sizeHint 初值）。singleShot(0)
        落在布局完成后，才能拿到收敛后的几何。
        """
        if self._snap_pending:
            return
        self._snap_pending = True
        QTimer.singleShot(0, self._run_snap)

    def _run_snap(self) -> None:
        self._snap_pending = False
        self.snap_to_active()

    def snap_to_active(self) -> None:
        """把胶囊钉到当前 active 按钮的几何（不动画；无效几何则跳过）"""
        target = self._active_geometry()
        if target is not None:
            self.move_to(QRect(target), animate=False)

    @property
    def indicator(self) -> "_TabIndicator":
        return self._indicator

    @property
    def running(self) -> bool:
        return self._anim.state() == QAbstractAnimation.Running

    def _on_value(self, value) -> None:
        self._indicator.setGeometry(value)

    def move_to(self, target: QRect, *, animate: bool) -> None:
        """把指示器放到 target（animate=True 时平滑滑过去）

        animate=False 用于布局平移场景（resize / 增删 / 折行平移）：按钮整组
        瞬移时胶囊跟随瞬移，只有显式切换激活 tab 才做滑动动画。

        ★ 动画运行中一律只重定向目标（setEndValue），绝不能瞬移：切换动画
        期间新 tab 的文字动画逐帧 setStyleSheet（字重 400→600），label 的
        sizeHint 变化会触发 layout invalidate → LayoutRequest → 宿主 hover
        sync 以 animate=False 回到这里。若此路径 stop+setGeometry，切换动画
        会被自己的副作用在第一帧就杀掉（真实平台必现；offscreen 无字体不触发）。
        """
        if target.width() <= 0:
            # 布局还没跑（首帧 / 刚 add），geometry 无效；一拍后由宿主
            # hover sync 兜底钉位
            return
        if self._anim.state() == QAbstractAnimation.Running:
            self._indicator.show()
            if QRect(self._anim.endValue()) != target:
                self._anim.setEndValue(target)
            return
        if not animate or not Animations.motion_enabled() or not self._indicator.isVisible():
            self._anim.stop()
            self._indicator.setGeometry(target)
            self._indicator.show()
            return
        if QRect(self._indicator.geometry()) == target:
            return
        # 从当前几何续接（连点两个 tab 时从中途位置拐向新目标，不跳变）
        self._anim.stop()
        self._anim.setStartValue(self._indicator.geometry())
        self._anim.setEndValue(target)
        self._anim.start()


class _MacTrafficLightCenterMixin:
    """macOS：把系统交通灯垂直居中到自定义标题栏高度

    qframelesswindow 的 ``_updateSystemButtonRect`` 以系统标准标题栏容器
    （~28pt）居中交通灯；自定义栏高超过它时交通灯会偏上。库每次重算
    （Resize / 窗口状态变化 / 显示）都会回调宿主的 ``systemTitleBarRect``，
    在此返回 MAC_HEIGHT 高的矩形即可让交通灯持续居中于自定义栏。
    非 mac 平台转发基类默认实现（win/linux 该方法本就仅 mac 生效）。
    """

    def systemTitleBarRect(self, size: QSize) -> QRect:  # noqa: N802
        if _IS_MAC:
            # 宽 75 沿用库默认（交通灯组宽 + 边距）；高度决定垂直居中位置
            return QRect(0, 0, 75, CustomTitleBar.MAC_HEIGHT)
        return super().systemTitleBarRect(size)


class CustomTitleBar(TitleBarBase):
    """无边框窗口自定义标题栏（现代化自绘版）

    TitleBarBase 已提供：双击最大化/还原、拖拽判定（``canDrag`` 自动排除
    右侧系统按钮区）。本类负责三区布局、自绘系统按钮与 tab 扩展 API。

    注意：基类的三个内置按钮（纯黑硬编码图标）在 ``__init__`` 中被本模块的
    自绘按钮替换；``minBtn`` / ``maxBtn`` / ``closeBtn`` 属性名保持不变，
    外部（含基类的 ``eventFilter``）无需改动。
    """

    HEIGHT = 38  # Windows / Linux / macOS（三平台统一）
    #: macOS 同为 38：旧版 28 对齐系统 NSWindow 标题栏但过于局促；抬高后
    #: 系统交通灯（AppKit 绘制）由宿主窗口挂 _MacTrafficLightCenterMixin
    #: 重定位到栏内垂直居中。
    MAC_HEIGHT = 38
    MAC_TRAFFIC_LIGHT_PAD = 70  # macOS 系统交通灯左侧留白

    tab_clicked = pyqtSignal(str)
    tab_close_clicked = pyqtSignal(str)
    sidebar_toggle_requested = pyqtSignal()
    workbench_toggle_requested = pyqtSignal()  # 右侧工作台浮层开关（按钮在最小化左侧）
    sidebar_hover_changed = pyqtSignal(bool)  # 左按钮：True=进入 False=离开
    workbench_hover_changed = pyqtSignal(bool)  # 右按钮：True=进入 False=离开

    #: 标题栏雾化遮罩纵向 alpha 系数（顶 / 中 / 底），以基色 alpha 为 1.0。
    #: 中段落在文字基线附近，决定最终对比度；底缘衰减保留与内容区的过渡，
    #: 避免顶栏像一条切开的实心带。
    SCRIM_ALPHA_STOPS = ((0.0, 1.15), (0.55, 1.0), (1.0, 0.5))

    def __init__(self, parent, minimal: bool = False):
        """自定义标题栏

        Args:
            parent: 宿主窗口
            minimal: 精简模式（插件独立弹窗用）：隐藏侧栏开关 / 工作台开关 /
                     tab 区，仅保留 icon 区与系统按钮（最小化/最大化/关闭）。
                     默认 False 保持主窗口（TabManagerWindow）现有完整布局。
        """
        self._is_mac: bool = sys.platform == "darwin"
        self._minimal = bool(minimal)
        super().__init__(parent)
        self._tabs: Dict[str, CustomTabButton] = {}
        self._active_id: Optional[str] = None
        # hover 重算合并标志（见 _schedule_tab_hover_sync）
        self._hover_sync_pending = False

        self.setFixedHeight(self.MAC_HEIGHT if self._is_mac else self.HEIGHT)

        # ── 用自绘主题按钮替换基类内置的黑色老式按钮 ──
        self._replace_system_buttons()

        # ── 左区：仅侧栏开关（透明无边框，图标主题感知） ──
        # 品牌（DriFox + 版本号）已移除：顶栏走极简，只保留功能控件。
        self._sidebar_btn = QPushButton(self)
        self._sidebar_btn.setIcon(get_icon("侧边栏"))
        self._sidebar_btn.setFixedSize(30, 28)
        self._sidebar_btn.setIconSize(QSize(17, 17))
        self._sidebar_btn.setCursor(Qt.PointingHandCursor)
        self._sidebar_btn.setToolTip("展开或收起会话列表")
        self._sidebar_btn.setAccessibleName("会话列表开关")
        self._sidebar_btn.clicked.connect(self.sidebar_toggle_requested.emit)
        # 点击不夺键盘焦点：原生 QPushButton 聚焦后由样式层补画焦点框（深色主题下
        # 是浅蓝描边，见 2026-11-15 反馈），标题栏控件不需要键盘焦点。
        self._sidebar_btn.setFocusPolicy(Qt.NoFocus)
        self._sidebar_btn.setAttribute(Qt.WA_Hover, True)
        self._sidebar_btn.installEventFilter(self)

        # ── 右区：工作台浮层开关（右侧边栏图标，位于最小化按钮左侧）──
        # mac 上系统交通灯由 NSWindow 提供且系统按钮隐藏，此按钮仍保留（浮层开关独立于系统按钮）
        self._workbench_btn = QPushButton(self)
        self._workbench_btn.setIcon(get_icon("右侧边栏"))
        self._workbench_btn.setFixedSize(30, 28)
        self._workbench_btn.setIconSize(QSize(17, 17))
        self._workbench_btn.setCursor(Qt.PointingHandCursor)
        self.set_workbench_expanded(False)
        self._workbench_btn.clicked.connect(self.workbench_toggle_requested.emit)
        self._workbench_btn.setFocusPolicy(Qt.NoFocus)  # 同上，避免点击后残留焦点框
        self._workbench_btn.setAttribute(Qt.WA_Hover, True)
        self._workbench_btn.installEventFilter(self)


        # ── 中央区：tab 容器 ──
        self._tab_container = QWidget(self)
        self._tab_container.setObjectName("titlebarTabSegment")
        self._tab_layout = QHBoxLayout(self._tab_container)
        self._tab_layout.setContentsMargins(3, 3, 3, 3)
        self._tab_layout.setSpacing(0)
        # 无 tab 时隐藏空容器（add/remove_tab 时同步）
        self._tab_container.hide()

        # ── 选中胶囊滑动指示器（与工作台页签共用 TabIndicatorController）──
        # 垫在所有 tab 按钮之下的独立 widget（构造早于任何 add_tab，天然在底层）。
        # 切换 tab 时滑动；布局平移（resize/增删/居中平衡）后由 _run_tab_hover_sync
        # 直接钉到 active 按钮上，不做动画。
        self._indicator_ctl = TabIndicatorController(
            self._tab_container,
            self,
            lambda: self._tabs[self._active_id].geometry() if self._active_id in self._tabs else None,
        )
        # 布局收敛可能跨多拍（deleteLater 分两拍生效），单次 singleShot 跟不完：
        # 监听 container 的 LayoutRequest/Resize，每次布局变化都重调度钉位
        self._tab_container.installEventFilter(self)

        # ── 左右平衡占位（见 _sync_tab_centering 的说明）──
        self._left_balance = QWidget(self)
        self._right_balance = QWidget(self)
        for w in (self._left_balance, self._right_balance):
            w.setFixedWidth(0)
            w.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        # ── 三区布局 ──
        # mac：左侧留白给系统交通灯，右侧留 8px 让工作台开关不贴窗口圆角；
        # Windows：右区四按钮 hover 底色无缝相连，右边距保持 0
        left_pad = self.MAC_TRAFFIC_LIGHT_PAD if self._is_mac else 8
        right_pad = 8 if self._is_mac else 0
        layout = QHBoxLayout(self)
        # 上下 margin 必须为 0：系统按钮高度 = 标题栏高度，hover 底色才能
        # 贴齐窗口顶边，关闭按钮的圆角也才能与窗口圆角同心（否则圆角差 3px，
        # 视觉上就是"hover 和窗口对不齐"）。
        layout.setContentsMargins(left_pad, 0, right_pad, 0)
        # 0：右区四按钮（工作台开关/最小化/最大化/关闭）hover 底色无缝相连，
        # 与 Win11 系统标题栏行为一致；间距由按钮自身宽度内的图标留白提供
        layout.setSpacing(0)
        # AlignVCenter 保证左侧 30x28 折叠钮在 38px 栏内垂直居中
        layout.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        layout.addWidget(self._sidebar_btn)
        layout.addWidget(self._left_balance)
        layout.addStretch(1)
        layout.addWidget(self._tab_container, 0, Qt.AlignVCenter)
        layout.addStretch(1)
        layout.addWidget(self._right_balance)
        if not self._is_mac:
            layout.addWidget(self._workbench_btn, 0, Qt.AlignRight)
            layout.addWidget(self.minBtn, 0, Qt.AlignRight)
            layout.addWidget(self.maxBtn, 0, Qt.AlignRight)
            layout.addWidget(self.closeBtn, 0, Qt.AlignRight)
        else:
            layout.addWidget(self._workbench_btn, 0, Qt.AlignRight)
            self.minBtn.hide()
            self.maxBtn.hide()
            self.closeBtn.hide()
            # ★ macOS 的系统交通灯（关闭/最小化/最大化）由 NSWindow 提供，
            # 但 qframelesswindow 的 updateFrameless() 默认把它关掉了
            # （_isSystemButtonVisible=False），必须显式打开才显示得出来。
            try:
                self.window().setSystemTitleBarButtonVisible(True)
            except Exception:
                pass

        # 标题栏按钮堆的 minimumSizeHint（~340px）会顶住整窗 resize 下限；
        # setMinimumWidth(0) 压不住 hint，必须覆写：宽度全放开，窄窗口下按钮被裁剪
        self.setMinimumWidth(0)

        # ── 精简模式（插件独立弹窗）：隐藏功能控件，仅保留系统按钮 ──
        if self._minimal:
            self._sidebar_btn.hide()
            self._workbench_btn.hide()
            self._tab_container.hide()  # 无 tab 时本就隐藏，显式声明语义
            self._left_balance.hide()
            self._right_balance.hide()
            # 左区：窗口图标 + 标题（主窗口靠 tab 表达标题，无此需求）
            self._plugin_icon = QLabel(self)
            self._plugin_icon.setFixedSize(20, 20)
            self._plugin_icon.setScaledContents(True)
            self._plugin_title = QLabel(self)
            self._plugin_title.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
            layout.insertWidget(0, self._plugin_icon)
            layout.insertWidget(1, self._plugin_title)
            self._apply_plugin_title_style()

        self.refresh_style()
        self._sync_tab_centering()

    def minimumSizeHint(self):  # noqa: N802
        # 宽度 0：允许主窗口缩到任意窄（窄时 tab/按钮被布局裁剪）
        return QSize(0, self.MAC_HEIGHT if self._is_mac else self.HEIGHT)

    def _emit_sidebar_hover(self, on: bool) -> None:
        """侧栏开关按钮 hover 状态变化：True=进入 False=离开"""
        self.sidebar_hover_changed.emit(bool(on))

    def set_workbench_expanded(self, expanded: bool) -> None:
        action = "收起当前会话的工作台" if expanded else "展开当前会话的工作台"
        self._workbench_btn.setAccessibleName(action)
        self._workbench_btn.setToolTip(action if expanded else f"{action}（悬停可预览）")

    def _emit_workbench_hover(self, on: bool) -> None:
        """工作台开关按钮 hover 状态变化：True=进入 False=离开"""
        self.workbench_hover_changed.emit(bool(on))

    def eventFilter(self, obj, event) -> bool:
        """拦截侧栏/工作台按钮的 HoverEnter/Leave，转为信号发出

        通过 ``super().eventFilter(obj, event)`` 链保留 ``TitleBarBase`` 原有
        的事件过滤逻辑（拖拽/系统按钮命中），避免破坏基类行为。
        """
        t = event.type()
        if obj is getattr(self, "_sidebar_btn", None):
            if t == QEvent.HoverEnter:
                self._emit_sidebar_hover(True)
            elif t == QEvent.HoverLeave:
                self._emit_sidebar_hover(False)
        elif obj is self._tab_container:
            if t in (QEvent.LayoutRequest, QEvent.Resize):
                # 布局重排（含增删 tab 的延迟删除）后胶囊需重新钉位到 active tab
                self._schedule_tab_hover_sync()
        elif obj is getattr(self, "_workbench_btn", None):
            if t == QEvent.HoverEnter:
                self._emit_workbench_hover(True)
            elif t == QEvent.HoverLeave:
                self._emit_workbench_hover(False)
        return super().eventFilter(obj, event)

    # ── 布局 ──

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_tab_centering()
        # 居中占位随宽度变化 → 整组 tab 平移，光标静止时 Qt 不补发 enter/leave
        self._schedule_tab_hover_sync()

    def _sync_tab_centering(self) -> None:
        """让中央 tab 容器真正落在窗口正中

        两个等分 stretch 只在**两侧固定占位等宽**时才能让中间控件居中。实际
        布局并不对称：左边是折叠钮（约 30，mac 上还要加上交通灯留白 70），
        右边是三个系统按钮（36×3，间距 0；mac 上为 0）。窄的一侧缺少的那一截
        会让 tab 中心整体偏向它——Windows 上约偏左 52px。

        这里给窄的一侧补一个等宽占位 widget，使两侧固定宽度相等。
        """
        if self._minimal:
            # 精简模式无 tab 容器，左右平衡无意义（系统按钮右对齐即可）
            return
        layout = self.layout()
        if layout is None:
            return
        spacing = layout.spacing()

        left = self._sidebar_btn.width() + layout.contentsMargins().left()
        right = self._workbench_btn.width() + layout.contentsMargins().right()
        if not self._is_mac:
            right += (
                self.minBtn.width() + self.maxBtn.width() + self.closeBtn.width() + spacing * 3
            )
        else:
            right += spacing

        if left < right:
            left_pad, right_pad = right - left, 0
        else:
            left_pad, right_pad = 0, left - right

        for widget, width in ((self._left_balance, left_pad), (self._right_balance, right_pad)):
            if widget.width() != width:
                widget.setFixedWidth(width)
        # 占位宽度变化会让整组 tab 平移，重算 hover
        self._schedule_tab_hover_sync()

    # ── 系统按钮 ──

    def _replace_system_buttons(self) -> None:
        """用自绘按钮替换 TitleBarBase 内置的纯黑图标按钮

        基类在 ``__init__`` 中创建了 ``MinimizeButton`` / ``MaximizeButton`` /
        ``CloseButton`` 并已连接 ``window().showMinimized/close``。此处整体替换，
        因此必须重新连线；旧的先 hide（``canDrag`` 的拖拽热区按可见按钮宽度
        计算，hide 后不再占位）再延迟销毁。
        """
        old = (self.minBtn, self.maxBtn, self.closeBtn)

        self.minBtn = MinimizeButton(self)
        self.maxBtn = MaximizeButton(self)
        self.closeBtn = CloseButton(self, danger=True)

        for btn in old:
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()

        self.minBtn.clicked.connect(self.window().showMinimized)
        self.maxBtn.clicked.connect(self._toggle_max_state)
        self.closeBtn.clicked.connect(self.window().close)

    def _toggle_max_state(self) -> None:
        """最大化 / 还原切换（基类同名方法为私有，无法复用）"""
        win = self.window()
        if win.isMaximized():
            win.showNormal()
        else:
            win.showMaximized()

    # ── 拖拽：修正 lParam，恢复原生 Aero Snap ──

    def mousePressEvent(self, e):
        if sys.platform == "win32" or not self.canDrag(e.pos()):
            return super().mousePressEvent(e)
        self._start_system_move(e.globalPos())

    def mouseMoveEvent(self, e):
        if sys.platform != "win32" or not self.canDrag(e.pos()):
            return super().mouseMoveEvent(e)
        # ★ 无左键按住不发起系统移动：双击最大化后的残留 move / 模态循环被
        # 弹窗或 Alt+Tab 打断后的 move 若在此触发 SC_MOVE，会导致窗口无按键
        # 跟随鼠标（经典"诡异移动"）。最大化态同理交给系统原生处理。
        if not (e.buttons() & Qt.LeftButton):
            return super().mouseMoveEvent(e)
        _win = self.window()
        if _win is not None and _win.isMaximized():
            return super().mouseMoveEvent(e)
        # ★ SC_MOVE 模态循环进行中的重入 move（每次鼠标移动都会派发到此处）
        # 属预期行为：静默忽略。此前未短路，每条重入都打到 _start_system_move
        # 的 warning → 拖拽全程数百条同步日志 IO 打在模态循环热路径上，
        # 窗口跟随滞后卡顿（2026-10-24 日志 3ms 内 9 条实证）。
        if _system_move_active:
            return
        self._start_system_move(e.globalPos())

    def _start_system_move(self, global_pos) -> None:
        """发起系统级窗口移动（支持拖到屏幕边缘触发分屏填充）

        ``qframelesswindow.utils.startSystemMove`` 固定传 ``lParam=0``，Windows
        会把拖拽锚点当作屏幕左上角，Aero Snap / 分屏布局因此失效。这里自行发送
        ``WM_SYSCOMMAND``，lParam 低 16 位=光标 x、高 16 位=光标 y（屏幕坐标），
        系统据此计算拖拽偏移并在边缘触发 snap。

        ★ 嵌套守卫：模态循环运行中 Qt 仍会派发 mouseMoveEvent（processEvents
        事件重入 / 消息泵嵌套，如 MCPListSettingCard._refresh 的 processEvents），
        若再次发起 SC_MOVE 会形成嵌套移动循环——两个循环互相踩位置状态，
        Windows 取消时窗口被弹回拖动起点（"拖完又跳回原位置"根因，
        [DRAG-POS] 日志 2026-09-01 两次连续 WM_EXITSIZEMOVE 实证）。
        """
        global _system_move_active

        if _system_move_active:
            logger.warning("[DRAG] 拦截嵌套 SC_MOVE（模态循环进行中，来自事件重入）")
            return

        _system_move_active = True
        # 模态移动循环期间暂停看门狗上报：SendMessageW 阻塞是 Windows 拖动的
        # 固有形态（循环内系统在泵消息、窗口正常跟随鼠标），心跳 QTimer 在
        # 循环内派发延迟会把拖动误报成 ≥500ms 阻塞（2026-10-30 实证 4 条中
        # 1 条）。finally 恢复，异常路径不漏。
        suspend_reporting()
        try:
            try:
                import ctypes
                from ctypes import wintypes

                win = self.window()
                if win is None:
                    return
                hwnd = int(win.winId())
                # ★ 用物理屏幕坐标（GetCursorPos）：e.globalPos() 是 Qt 逻辑坐标，
                # HiDPI（125%/150%）下与 WM_SYSCOMMAND 期望的物理像素错位，
                # 进入移动循环瞬间窗口跳变。GetCursorPos 失败时退回 Qt 坐标。lParam
                # 两侧都 & 0xFFFF：y 未 mask 时负坐标（上方副屏）会污染高位，
                # HIWORD 解析错乱 → 拖拽锚点错乱窗口跳飞。
                _pt = wintypes.POINT()
                if ctypes.windll.user32.GetCursorPos(ctypes.byref(_pt)):
                    _x, _y = _pt.x, _pt.y
                else:
                    _x, _y = global_pos.x(), global_pos.y()
                lparam = ((_y & 0xFFFF) << 16) | (_x & 0xFFFF)
                ctypes.windll.user32.ReleaseCapture()
                ctypes.windll.user32.SendMessageW(
                    wintypes.HWND(hwnd), _WM_SYSCOMMAND, _SC_MOVE | _HTCAPTION, wintypes.LPARAM(lparam)
                )
            except Exception:
                # 失败不阻断 UI；退化到基类行为（可移动但没有 snap）
                self._fallback_system_move(global_pos)
        finally:
            # SendMessageW 返回 = 模态循环结束（正常松手或被系统取消），必须复位
            _system_move_active = False
            resume_reporting()

    def _fallback_system_move(self, global_pos) -> None:
        """兜底：走 qframelesswindow 内置实现（无 snap，但保证能拖动）"""
        try:
            from qframelesswindow.utils import startSystemMove

            startSystemMove(self.window(), global_pos)
        except Exception:
            pass

    # ── tab 扩展 API ──

    def add_tab(
        self,
        tab_id: str,
        text: str,
        on_click: Optional[Callable] = None,
        *,
        closable: bool = False,
        icon_path: str = "",
    ) -> None:
        """注册顶部 tab；首个注册的 tab 自动激活

        Args:
            closable: True 时带 × 关闭钮（full 卡片等非常驻 tab）；
                      关闭钮点击发射 ``tab_close_clicked(tab_id)``，不切 tab。
            icon_path: 可选图标资源路径（按钮内左侧 14px 图标）。
        """
        if tab_id in self._tabs:
            return
        btn = CustomTabButton(
            tab_id,
            text,
            self._tab_container,
            closable=closable,
            icon_path=icon_path,
            indicator_managed=True,  # 选中胶囊由 _TabIndicator 滑动接管
        )
        btn.clicked.connect(self._on_tab_clicked)
        btn.close_clicked.connect(self.tab_close_clicked.emit)
        if on_click is not None:
            btn.clicked.connect(lambda _tid: on_click())
        self._tab_layout.addWidget(btn)
        self._tabs[tab_id] = btn
        btn.refresh_style()
        self._tab_container.setVisible(True)
        if self._active_id is None:
            self.set_active_tab(tab_id, animate=False)  # 首次落位不滑动
        # 新增 tab 会让后面的 tab 右移；若光标正好落在某个新位置上，
        # Qt 不会补发 enter/leave
        self._schedule_tab_hover_sync()

    def set_tab_text(self, tab_id: str, text: str) -> None:
        """更新已挂 tab 的文案（tab 不存在时静默跳过；新增仍走 add_tab）

        场景：插件市场把待更新数写进卡片 title（「插件市场 (N)」↔「插件市场」），
        已打开 tab 的文字在 add_tab 时固化，不跟随注册表变化。
        """
        btn = self._tabs.get(tab_id)
        if btn is None:
            return
        btn.set_text(text)

    def remove_tab(self, tab_id: str, *, reactivate: bool = True) -> None:
        """移除 tab；reactivate=True 且移除的是激活 tab 时自动激活剩余第一个

        reactivate=False 供「关闭 replace 卡后由补位逻辑接管高亮」的调用点：
        避免先把高亮甩回「对话」，再从那里长滑到补位 tab（中间态 + 二次动画）。
        """
        btn = self._tabs.pop(tab_id, None)
        if btn is None:
            return
        self._tab_layout.removeWidget(btn)
        btn.deleteLater()
        if not self._tabs:
            self._tab_container.setVisible(False)
        if self._active_id == tab_id:
            self._active_id = None
            if reactivate and self._tabs:
                # 增删后整组按钮在平移补位，胶囊跟随瞬移，不做滑动
                self.set_active_tab(next(iter(self._tabs)), animate=False)
        # 剩余 tab 会平移到光标下；被删的 tab 若正处于 hover 态，它的
        # leaveEvent 永远不会到达（对象已被 deleteLater）
        self._schedule_tab_hover_sync()

    def set_active_tab(self, tab_id: str, *, animate: bool = True) -> None:
        """设置激活 tab（滑动胶囊 + 高亮）

        全量遍历而非只改差异项：``CustomTabButton.set_active`` 自带「去重 +
        收敛」，重复设置同一项不会重启动画，但会把**卡在中途的进度**补回
        目标——这是高亮与当前状态错位后的自愈通道。
        """
        if tab_id not in self._tabs:
            return
        self._active_id = tab_id
        for tid, b in self._tabs.items():
            b.set_active(tid == tab_id)
        self._indicator_ctl.move_to(self._tabs[tab_id].geometry(), animate=animate)

    # ── hover 仲裁 ──

    def sync_tab_hover(self) -> None:
        """按光标真实位置重新仲裁 hover（自愈入口，可安全重复调用）

        ★ 为什么不能只靠 enter/leave：``add_tab`` / ``remove_tab`` /
        ``_sync_tab_centering`` 都会在**光标静止**时让整组 tab 平移，而 Qt
        既不为「被移到光标下」的 widget 补发 enterEvent、也不为「被移走」的
        widget 补发 leaveEvent。两种后果：

        - 鼠标压在新 tab 上却不亮（缺 enter → 与当前不同步）
        - 底色糊在被删掉的 tab 上 / 相邻 tab 一直亮着（缺 leave → 卡住）

        这里显式按 ``QCursor.pos()`` 做命中测试，天然保证任意时刻**至多一个**
        tab 处于 hover，并在每次布局变化后立刻重算。
        """
        if not self._tabs or not self._tab_container.isVisible():
            return
        global_pos = QCursor.pos()
        hit_id: Optional[str] = None
        if self._tab_container.rect().contains(self._tab_container.mapFromGlobal(global_pos)):
            for tab_id, btn in self._tabs.items():
                if btn.isVisible() and btn.rect().contains(btn.mapFromGlobal(global_pos)):
                    hit_id = tab_id
                    break
        for tab_id, btn in self._tabs.items():
            btn.set_hover(tab_id == hit_id)

    def _schedule_tab_hover_sync(self) -> None:
        """合并同一事件循环内的多次重算请求（resize / 增删 tab 常成串到达）

        延迟一拍是必要的：增删 tab 后要等布局真正跑完才能拿到新几何，
        立刻命中测试会读到旧 rect。
        """
        if self._hover_sync_pending:
            return
        self._hover_sync_pending = True
        QTimer.singleShot(0, self._run_tab_hover_sync)

    def _run_tab_hover_sync(self) -> None:
        self._hover_sync_pending = False
        self.sync_tab_hover()
        # 布局平移（resize / 增删 tab / 居中平衡）后把胶囊钉到当前 active tab
        if self._active_id in self._tabs:
            self._indicator_ctl.move_to(self._tabs[self._active_id].geometry(), animate=False)

    def _clear_tab_hover(self) -> None:
        """光标离开标题栏：清掉所有 hover"""
        for btn in self._tabs.values():
            btn.set_hover(False)

    def leaveEvent(self, event) -> None:
        # 拖到屏幕边缘触发分屏、或被系统菜单/其它窗口抢走焦点时，子 widget 的
        # leaveEvent 不保证到达 —— 在标题栏这一层兜底清空
        self._clear_tab_hover()
        super().leaveEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # show 之前 widget 无有效几何，命中测试无意义；首帧后再补一次
        self._schedule_tab_hover_sync()

    def set_window_icon(self, icon) -> None:
        """精简模式左区设置窗口图标（主窗口模式 no-op）"""
        label = getattr(self, "_plugin_icon", None)
        if label is not None:
            try:
                label.setPixmap(icon.pixmap(20, 20))
            except Exception:
                pass

    def set_window_title(self, text: str) -> None:
        """精简模式左区设置窗口标题文本（主窗口模式 no-op）"""
        label = getattr(self, "_plugin_title", None)
        if label is not None:
            label.setText(text or "")

    def _apply_plugin_title_style(self) -> None:
        """精简模式标题文字样式（主题 token，随 refresh_style 重刷）"""
        label = getattr(self, "_plugin_title", None)
        if label is None:
            return
        label.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY};"
            f" {get_font_family_css()} {font_size_css(13)}; font-weight: 600;"
            " background: transparent; border: none; padding: 0 6px;"
        )

    def _scrim_base_color(self) -> QColor:
        """标题栏雾化遮罩基色：主题 token 优先，缺省按明暗取白 / 黑雾。

        默认 alpha 按「最坏壁纸」标定：浅色主题白雾 0.60 叠纯黑壁纸仍有
        5.2:1，深色主题黑雾 0.58 叠纯白壁纸仍有 4.8:1，过 WCAG AA 正文线。
        """
        raw = (Colors.TITLEBAR_SCRIM or "").strip()
        # 只接受 CSS 颜色字面量：_qcolor 解析失败会静默返回不透明深灰，
        # 主题写坏时整条顶栏会直接变灰块，比不加雾更糟。
        if raw.lower().startswith(("#", "rgb")):
            c = _qcolor(raw, "")
            if c.alphaF() > 0.05:
                return c
        from app.utils.theme_manager import theme_manager

        light = theme_manager.is_light_theme()
        c = QColor(250, 251, 252) if light else QColor(14, 16, 20)
        c.setAlphaF(0.60 if light else 0.58)
        return c

    def paintEvent(self, e) -> None:
        """在子控件之下铺一层纵向渐变雾化底。

        标题栏自身透明、直接叠在窗口壁纸上；前景色只跟主题明暗走，壁纸局部
        亮暗与主题相反时（浅色主题 + 深色天空）对比度会跌到 1:1 附近。父 widget
        先于子控件绘制，这层雾天然垫在 tab 文字/图标之下，不改变壁纸层逻辑。
        """
        super().paintEvent(e)
        if getattr(self, "_minimal", False):
            return  # 插件独立弹窗无壁纸，避免整条发灰
        base = self._scrim_base_color()
        grad = QLinearGradient(0, 0, 0, self.height())
        for pos, factor in self.SCRIM_ALPHA_STOPS:
            c = QColor(base)
            c.setAlphaF(min(1.0, base.alphaF() * factor))
            grad.setColorAt(pos, c)
        painter = QPainter(self)
        painter.fillRect(self.rect(), grad)
        painter.end()

    def refresh_style(self) -> None:
        """主题切换后刷新样式（Colors.refresh() 由调用方先执行）"""
        for b in self._tabs.values():
            b.refresh_style()
        self._indicator_ctl.indicator.update()  # 胶囊色实时取 token，主题切换后触发重绘即可
        # tab 分段槽：整体透明，不画外围胶囊。
        # 早期版本给整组 tab 套了一层淡底 + 1px 边框的胶囊槽，反馈是"多了一圈
        # 多余的框"；现在改由每个 tab 自己的底色（hover 6% / 选中 14%）承担状态表达，
        # tab 直接浮在标题栏上，更干净也更接近 VS Code / Edge 的顶栏。
        self._tab_container.setStyleSheet(
            "QWidget#titlebarTabSegment { background: transparent; border: none; }"
        )
        # 系统按钮：自绘色取自主题 token（深色主题下不再是黑叠黑）
        for b in (self.minBtn, self.maxBtn, self.closeBtn):
            if hasattr(b, "apply_theme_colors"):
                b.apply_theme_colors()
        # 侧栏开关：透明背景无边框，仅 hover 显底（图标由 _ThemeIconEngine 主题感知）
        # ``outline: none`` 兜底：即便某条路径仍让按钮拿到键盘焦点
        # （Alt/Tab 导航、外部 setFocus），也不让样式层补画焦点框。
        self._sidebar_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 6px;"
            " padding: 3px; outline: none; }"
            f"QPushButton:hover {{ background: {Colors.TAB_HOVER_BG}; }}"
        )
        # 工作台开关：与侧栏开关同款（图标"右侧边栏"主题感知）
        self._workbench_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 6px;"
            " padding: 3px; outline: none; }"
            f"QPushButton:hover {{ background: {Colors.TAB_HOVER_BG}; }}"
        )
        # 精简模式标题样式随主题刷新
        if self._minimal:
            self._apply_plugin_title_style()
        # 品牌（DriFox + 版本号）已按极简要求移除，顶栏只留功能控件。
        # 雾化底色实时取 token / 主题明暗，切换主题后主动重绘一次
        self.update()

    # ── 内部 ──

    def _on_tab_clicked(self, tab_id: str) -> None:
        self.set_active_tab(tab_id)
        self.tab_clicked.emit(tab_id)
