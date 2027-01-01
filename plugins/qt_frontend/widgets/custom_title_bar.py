"""自定义无边框窗口标题栏

布局：[侧栏开关][DriFox][版本号] ... [中央自定义 tab 区] ... [最小化][最大化][关闭]

设计要点
--------
- 窗口按钮和侧栏开关使用 QPushButton 绘制，图标随主题切换，圆角悬停底色取自主题。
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
    QPoint,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import QColor, QCursor, QIcon, QImage, QLinearGradient, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from loguru import logger
from qframelesswindow.titlebar import TitleBarBase

from ..utils.design_tokens import (
    Animations,
    Colors,
    font_size_css,
    get_icon_button_style,
    get_sidebar_badge_style,
    scale_font_size,
    scale_icon_size,
)
from ..utils import main_thread_watchdog
from ..utils.motion import retarget
from ..utils.appearance import get_font_family_css, get_icon
from .elided_label import _ElidedLabel
from .grid_menu import GridEntry, GridMenu

# ── Windows 原生消息常量（仅 win32 分支使用，模块级常量避免热路径重复定义）──
_WM_SYSCOMMAND = 0x0112
_SC_MOVE = 0xF010
_HTCAPTION = 0x0002

# SC_MOVE 模态循环进行中标志。模块级而非实例属性：titleBar 可能被 setTitleBar
# 替换，实例属性会随替换丢失；重入守卫必须跨实例可靠。
_system_move_active = False

def _qcolor(css: str, fallback: str) -> QColor:
    """把主题 token 的 CSS 颜色串转为 QColor

    token 可能是 ``#ffffff`` / ``rgba(255, 255, 255, 0.5)`` 等形式；解析失败时
    回退到 fallback，保证任何主题下按钮图标都可见（不出现黑叠黑）。

    ★ 必须用 ``qcolor_from_token``，不能直接 ``QColor(css)``：
    PyQt5 的 QColor 构造函数不认 CSS 的 ``rgba(r,g,b,a)`` 写法，会静默
    返回 invalid 的黑色 QColor，导致深色主题（text_secondary 为
    ``rgba(..., 0.74)``）下 tab 未选中的文字渲染成黑叠黑，肉眼"看不见"。
    """
    from ..utils.design_tokens import qcolor_from_token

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

def _tint_pixmap(pm: QPixmap, color) -> QPixmap:
    """把图标像素整体染成 color（保留 alpha）；用于侧栏激活页签/主操作图标。"""
    img = pm.toImage().convertToFormat(QImage.Format_ARGB32)
    painter = QPainter(img)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.fillRect(img.rect(), QColor(color))
    painter.end()
    out = QPixmap.fromImage(img)
    out.setDevicePixelRatio(pm.devicePixelRatio())
    return out


class _WindowControls(QWidget):
    """会话页上独立合成的窗口按钮组。"""

    def paintEvent(self, event):
        if sys.platform == "win32" and self.isWindow():
            # Windows 对透明浮窗逐像素命中。为按钮的整个矩形保留最低非零 alpha，
            # 包括图标四周的留白；按钮之间的空白仍由下层标题栏处理。
            painter = QPainter(self)
            layout = self.layout()
            for i in range(layout.count()):
                button = layout.itemAt(i).widget()
                if button.isVisible():
                    painter.fillRect(button.geometry(), QColor(0, 0, 0, 1))


class _WindowButton(QPushButton):
    """用侧栏开关的图标样式绘制，保留贴边的窗口按钮点击区域。

    尺寸固定 36×38 贴满标题栏：hover 底色与窗口顶边/圆角同心，是 Windows
    窗口按钮的常规观感。会话标题行要向它靠拢，而不是反过来缩小按钮
    （2026-12-03 曾把按钮缩到 24px 试对齐，截图反馈「按钮大小不太对」）。
    """

    BUTTON_HEIGHT = 38

    def __init__(self, icon_name, label, parent):
        super().__init__(parent)
        self.setFixedSize(36, self.BUTTON_HEIGHT)
        self.setIconSize(QSize(17, 17))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAutoDefault(False)
        self._icon_name = icon_name
        self._hover_icon = None
        self.setIcon(get_icon(icon_name))
        self.setToolTip(label)
        self.setAccessibleName(label)

    def set_hover_icon(self, icon) -> None:
        """红底 hover 时需要白色图标（浅色主题的 #333 在红底上看不见）。"""
        self._hover_icon = icon

    def _set_icon_name(self, icon_name) -> None:
        self._icon_name = icon_name
        self.setIcon(get_icon(icon_name))

    def enterEvent(self, event):
        if self._hover_icon is not None:
            self.setIcon(self._hover_icon)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._hover_icon is not None:
            self.setIcon(get_icon(self._icon_name))
        super().leaveEvent(event)

    def hitButton(self, pos):
        # QSS 留白只缩小悬停底色，边缘仍可点击。
        return self.rect().contains(pos)


class MaximizeButton(_WindowButton):
    def setMaxState(self, isMax: bool) -> None:
        """TitleBarBase 在窗口状态变化时调用。"""
        label = "还原" if isMax else "最大化"
        self._set_icon_name("窗体-向下还原" if isMax else "窗体-最大化")
        self.setAccessibleName(label)
        self.setToolTip(label)


class _PageTabLabel(_ElidedLabel):
    """文件页签优先保留完整扩展名，避免 Qt 中间省略时只剩后两位。"""

    def _plain_elide(self, width: int) -> str:
        shown = super()._plain_elide(width)
        if shown == self._single_line:
            return shown
        stem, dot, ext = self._single_line.rpartition(".")
        if not stem or len(ext) > 8 or not ext.isalnum() or shown.endswith(dot + ext):
            return shown
        fm = self.fontMetrics()
        available = width - fm.horizontalAdvance(dot + ext)
        if available < fm.horizontalAdvance(stem[0] + "…"):
            return shown
        return fm.elidedText(stem, Qt.ElideRight, available) + dot + ext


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
    double_clicked = pyqtSignal(str)  # tab_id（整卡双击）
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
        icon_provider: Optional[Callable[[], QIcon]] = None,
        indicator_managed: bool = False,
        font_size: Optional[int] = None,
        max_width: Optional[int] = None,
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
        self._press_t = 0.0
        self._press_fade = None
        # 文字色 QSS 缓存键（量化进度 + 字重 + 主题色），见 _apply_label_color
        self._label_css_key = None
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(self.MAC_HEIGHT if _IS_MAC else self.HEIGHT)
        self.setAttribute(Qt.WA_Hover, True)  # 确保 enter/leave 事件可达

        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 0, 4 if closable else 11, 0)
        layout.setSpacing(2)
        self._icon_label: Optional[QLabel] = None
        self._icon_path = icon_path
        self._icon_provider = icon_provider
        #: 是否需要管图标像素（icon_path / icon_provider）。SidebarPageButton
        #: 自建图标标签（插件图标解析 + 激活染色），不参与这里的图标刷新。
        self._icon_managed = bool(icon_path or icon_provider is not None)
        if self._icon_managed:
            self._icon_label = QLabel(self)
            self._refresh_icon()
            self._icon_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            layout.addWidget(self._icon_label)
        #: 页签最大宽度（None = 不限制，宽度由文本 sizeHint 决定）。设置后
        #: 超长标题走 _ElidedLabel 省略，完整文案挂到按钮 tooltip。
        self._max_width = int(max_width) if max_width else None
        if self._max_width is not None:
            self.setMaximumWidth(self._max_width)
            self._label = _PageTabLabel(text, self) if closable else _ElidedLabel(text, self, elide_mode=Qt.ElideRight)
            # _ElidedLabel 构造时自动 setToolTip(全文)：label 鼠标事件穿透，
            # tooltip 收不到，还会被全局 monkey-patch 装成双 tooltip；清掉改挂按钮侧
            self._label.setToolTip("")
            self.setToolTip(text)
        else:
            self._label = QLabel(text, self)
        # 鼠标事件穿透到父 widget，使整卡点击触发切换
        self._label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        # 省略标签是 Ignored 策略（可压缩），须带 stretch 才能拿到按钮剩余宽度
        layout.addWidget(self._label, 1 if self._max_width is not None else 0)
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

    def _start(self, anim: QVariantAnimation, current: float, target: float) -> None:
        """快速扫过页签时按剩余色差收尾。即便一帧内折返，也要停掉原动画。"""
        duration = round(self.ANIM_MS * max(1 / 3, abs(target - current)))
        if not retarget(anim, current, target, duration=duration, curve=Animations.EASE_HOVER, epsilon=0.001):
            if anim is self._anim_hover:
                self._on_hover_value(target)
            else:
                self._on_active_value(target)

    def _on_hover_value(self, value) -> None:
        self._hover_t = float(value)
        self._apply_label_color()
        self.update()

    def _on_active_value(self, value) -> None:
        self._active_t = float(value)
        self._apply_label_color()
        self.update()

    # ── 交互 ──

    def _set_press(self, value):
        self._press_t = float(value)
        self.update()

    def _release_press(self):
        if not self._press_t:
            return
        if self._press_fade is None:
            self._press_fade = self._make_anim(self._set_press)
        if not retarget(
            self._press_fade,
            self._press_t,
            0.0,
            duration=Animations.PRESS_MS,
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
        ):
            self._set_press(0.0)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            if self._press_fade is not None:
                self._press_fade.stop()
            self._set_press(1.0)
            # QWidget 默认忽略按下并继续冒泡。父级标题栏会把页签排序误判为拖动整窗。
            event.accept()
            self.clicked.emit(self.tab_id)
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._release_press()
        super().mouseReleaseEvent(event)

    def hideEvent(self, event) -> None:
        if self._press_fade is not None:
            self._press_fade.stop()
        self._press_t = 0.0
        # 页签因折叠、切换视图被隐藏时可能没有 Leave，重现时只保留真实选中态。
        self._anim_hover.stop()
        self._anim_active.stop()
        self._hovered = False
        self._hover_t = 0.0
        self._active_t = float(self._active)
        self._apply_label_color()
        super().hideEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit(self.tab_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def enterEvent(self, event) -> None:
        self.set_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._release_press()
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

        颜色/字体 key 都含实际渲染字号，这里显式失效后
        ``_apply_label_color`` 会重设 label 的字体+颜色 QSS。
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
        # _ElidedLabel 的 text() 是省略后的显示文本，比较须用完整文案
        current = getattr(self._label, "_full_text", self._label.text())
        if current == text:
            return
        self._label.setText(text)
        if self._max_width is not None:
            self._label.setToolTip("")  # 同上：tooltip 统一挂按钮侧
            self.setToolTip(text)
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        """页签自然宽度：_ElidedLabel 的 Ignored 策略让布局忽略其 sizeHint
        （允许压缩），这里把完整文本宽度补回，否则按钮会缩成只有图标+关闭钮"""
        hint = super().sizeHint()
        if self._max_width is None:
            return hint
        return QSize(hint.width() + self._label.sizeHint().width(), hint.height())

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

        if self._press_t:
            # 保持图标、文字和点击区域不动，只在胶囊内侧叠加主题高光。
            tint = _qcolor(Colors.TEXT_ACCENT, "#66c6ff")
            tint.setAlpha(round(24 * self._press_t))
            painter.setBrush(tint)
            tint.setAlpha(round(80 * self._press_t))
            painter.setPen(QPen(tint, 1))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), self.RADIUS, self.RADIUS)

    def set_badge(
        self,
        text: str,
        tooltip: str = "",
        *,
        tone: str = "accent",
        dot: bool = False,
        color: str = "",
        bg: str = "",
    ) -> None:
        """设置页签徽标（text 空串且 dot=False 时隐藏）

        徽标固定在文字右侧、关闭钮左侧，随主题色刷新（refresh_style 统一设样式）。
        与 set_widget 互斥：设置文本徽标时清掉已挂的自定义 widget。
        tone / dot / color / bg 语义同 ui_slots.SidebarBadge（dot=True 只画圆点）。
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
        self._badge_tone = tone or "accent"
        self._badge_dot = bool(dot)
        self._badge_color = color or ""
        self._badge_bg = bg or ""
        if self._badge_dot:
            size = 8
            self._badge_label.setFixedSize(size, size)
            self._badge_label.setText("")
            self._badge_label.setToolTip(tooltip or "")
            self._badge_label.setVisible(True)
        elif text:
            self._badge_label.setMinimumSize(0, 0)
            self._badge_label.setMaximumSize(16777215, 16777215)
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
            get_sidebar_badge_style(
                getattr(self, "_badge_tone", "accent"),
                dot=getattr(self, "_badge_dot", False),
                color=getattr(self, "_badge_color", ""),
                bg=getattr(self, "_badge_bg", ""),
                radius=4 if getattr(self, "_badge_dot", False) else 6,
                font_px=scale_font_size(9),
                bold=True,
            )
        )

    def refresh_style(self):
        """按当前主题 token 刷新（Colors.refresh() 由调用方负责）

        不重置动画进度——主题切换时保持当前 hover/active 视觉状态。
        """
        self._apply_label_color()
        self._refresh_icon()
        self._apply_badge_style()
        if self._close_btn is not None:
            self._close_btn.setStyleSheet(
                f"QPushButton {{ color: {Colors.TEXT_MUTED}; background: transparent;"
                " border: none; border-radius: 8px; font-size: 13px; padding: 0; }"
                f"QPushButton:hover {{ color: {Colors.TEXT_PRIMARY};"
                f" background: {Colors.HOVER_BG}; }}"
            )
        self.update()

    def _refresh_icon(self) -> None:
        """刷新页签图标像素（icon_path / icon_provider；主题切换后重取）"""
        if not getattr(self, "_icon_managed", False) or self._icon_label is None:
            return
        try:
            icon = self._icon_provider() if self._icon_provider is not None else QIcon(self._icon_path)
        except Exception:  # noqa: BLE001 - 图标异常不拖垮页签条
            icon = None
        if icon is None or icon.isNull():
            self._icon_label.clear()
            self._icon_label.hide()
            return
        self._icon_label.setPixmap(icon.pixmap(14, 14))
        self._icon_label.show()

    #: 文字色插值量化步长：1/64 色阶肉眼无差，量化后进度不变就不重设 QSS。
    COLOR_STEPS = 64

    def _apply_label_color(self) -> None:
        """按进度插值文字颜色（字体与颜色同写 label QSS）

        ★ 颜色不能走 QPalette：label 由 QSS 管辖（字体声明），父级/全局
        styleSheet repolish（主题刷新链里 ``CustomTitleBar.refresh_style`` /
        ``_tab_container.setStyleSheet`` / setTheme 都会做）会用 QSS 缓存的
        palette 重写 widget palette，把新主题色打回旧值。实测：切主题后 tab
        文字保持旧色，hover 触发下一次写入才变（用户感知为「鼠标划过才刷新」）。
        颜色与字体同走 QSS，repolish 后仍以 QSS 的 color 为准，主题切换即时生效。

        逐帧 setStyleSheet 只作用于无子控件的 QLabel：实测 5 个 label 0.1ms/帧，
        且只改 color 不改变 sizeHint（不动布局）。

        结果按「量化进度 + 字重 + 主题色 + 实际字号/字族」缓存，key 不变则
        跳过重设。字号/字族必须进 key：仅改 ui_font_size delta 时 _font_size
        不变，漏掉会让字体变化永远不触发刷新。
        """
        if not hasattr(self, "_label"):
            return
        from_c = _qcolor(Colors.TEXT_SECONDARY, "rgba(255,255,255,0.65)")
        to_c = _qcolor(Colors.TEXT_PRIMARY, "#ffffff")
        t = min(1.0, max(self._active_t, self._hover_t * 0.5))
        weight = 600 if self._active else 400
        q = int(t * self.COLOR_STEPS + 0.5)
        px = int(scale_font_size(self._font_size))
        family_css = get_font_family_css()
        key = (q, weight, from_c.rgba(), to_c.rgba(), px, family_css)
        if key == self._label_css_key:
            return
        self._label_css_key = key
        t = q / self.COLOR_STEPS
        color = QColor(
            int(round(from_c.red() + (to_c.red() - from_c.red()) * t)),
            int(round(from_c.green() + (to_c.green() - from_c.green()) * t)),
            int(round(from_c.blue() + (to_c.blue() - from_c.blue()) * t)),
        )
        rgb = f"{color.red()}, {color.green()}, {color.blue()}"
        # 工作台的未选中文字常与主色同 RGB，保留主题透明度才能区分层级。
        ink = f"rgb({rgb})"
        if self._max_width is not None:
            alpha = round(from_c.alpha() + (to_c.alpha() - from_c.alpha()) * t)
            ink = f"rgba({rgb}, {alpha})"
        self._label.setStyleSheet(
            f"background: transparent; {family_css} font-size: {px}px;"
            f" color: {ink};"
            f" font-weight: {weight};"
        )


class SidebarPageButton(CustomTabButton):
    """侧栏页签仅在选中时展开名称，完整名称也用于提示与菜单。"""

    def __init__(self, *args, icon_path="", plugin_name="", fallback_icon="tab切换", **kwargs):
        self._icon_path = icon_path
        self._plugin_name = plugin_name
        self._fallback_icon = fallback_icon
        super().__init__(*args, **kwargs)
        self.setFixedHeight(30)
        self.layout().setContentsMargins(6, 0, 6, 0)
        self.layout().setSpacing(6)
        self._icon_label = QLabel(self)
        self._icon_label.setFixedSize(16, 16)
        # 图标在自身 16px 槽内居中：rail 态按钮固定宽时布局若多出余量，
        # QLabel 默认左对齐 pixmap，会整体左偏 1~2px。
        self._icon_label.setAlignment(Qt.AlignCenter)
        self._icon_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.layout().insertWidget(0, self._icon_label)
        self.set_text(self._label.text())
        self.set_active(False)
        self.refresh_style()

    def set_rail_mode(self, compact: bool):
        height, icon = (34, 18) if compact else (30, 16)
        if self.height() != height:
            self.setFixedHeight(height)
            self._icon_label.setFixedSize(icon, icon)
            self._apply_page_icon()

    def _apply_page_icon(self):
        """激活页签：单色主题图标染成 accent，插件自带彩色图标保持本色。"""
        if self._icon_label is None:
            return
        page_icon = getattr(self, "page_icon", None)
        if page_icon is None:
            return
        pm = page_icon.pixmap(self._icon_label.size())
        # 彩色插件图标整块染成 accent 会变成纯色方块（底色与图形混成一片）。
        if self._active and getattr(self, "_tint_icon", False):
            pm = _tint_pixmap(pm, Colors.TEXT_ACCENT)
        self._icon_label.setPixmap(pm)

    def refresh_style(self):
        super().refresh_style()
        if self._icon_label is None:
            return
        icon = QIcon(self._icon_path)
        if icon.isNull() and self._plugin_name:
            from ..dependencies import plugin_catalog
            from ..utils.theme_manager import theme_manager

            plugin = plugin_catalog.get_plugin(self._plugin_name)
            paths = plugin.icon_config if plugin else None
            if paths:
                theme = "light" if theme_manager.is_light_theme() else "dark"
                icon = QIcon(str(paths.get(theme) or ""))
        self._tint_icon = icon.isNull()
        self.page_icon = get_icon(self._fallback_icon) if icon.isNull() else icon
        self._apply_page_icon()

    def set_text(self, text):
        super().set_text(text)
        self.setToolTip(text)
        self.setAccessibleName(text)

    def set_active(self, active):
        super().set_active(active)
        self._label.setVisible(active)
        if self._close_btn is not None:
            self._close_btn.setVisible(active)
        # 侧栏页签非激活态只留图标：胶囊同文字一起隐藏，否则数字孤零零挂在图标旁
        if self._badge_label is not None and (self._badge_text or getattr(self, "_badge_dot", False)):
            self._badge_label.setVisible(active)
        self._apply_page_icon()


class _TabSegment(QWidget):
    """页签容器：分组托盘（折叠 rail / 展开横排）由自绘承担。

    为什么不用 QSS 背景 + margin 内缩：QWidget 的 QSS margin 会被布局消费，
    实测折叠 rail 里托盘左右留白不等（左 4px、右贴边），而且没法做折叠过渡。
    自绘能精确控制 rect 与淡入进度，颜色也直接取 token，不经过 QSS 解析。

    rect 约定：
    - rail（46px 竖条）：左右各内缩 4px → 托盘宽 = rail 宽 - 8，与居中于
      rail 的 30px 页签按钮同轴；上下各 1px 让圆角不贴容器边。
    - bar（展开横排）：左右 2px、上下 3px，包住整排页签与「更多」。
    """

    RADIUS_RAIL = 10
    RADIUS_BAR = 8
    ALPHA_PLATE = 0.05
    ANIM_MS = Animations.HOVER_MS

    def __init__(self, parent=None):
        super().__init__(parent)
        self._plate_mode = "off"  # off | rail | bar
        self._plate_alpha = 0.0
        self._plate_anim: Optional[QVariantAnimation] = None

    def plate_mode(self) -> str:
        return self._plate_mode

    def set_plate(self, mode: str, animate: bool = False) -> None:
        """切换托盘形态；同形态重复调用直接返回（Resize 是高频路径）"""
        if mode == self._plate_mode:
            return
        # 形态切换（bar↔rail）从 0 淡入：布局在阈值处一次翻向，淡入把跳变盖掉
        if animate and self._plate_mode != "off" and mode != "off":
            self._plate_alpha = 0.0
        self._plate_mode = mode
        target = 0.0 if mode == "off" else 1.0
        if self._plate_anim is None:
            self._plate_anim = QVariantAnimation(self)
            self._plate_anim.setDuration(self.ANIM_MS)
            self._plate_anim.setEasingCurve(QEasingCurve(Animations.EASE_HOVER))
            self._plate_anim.valueChanged.connect(self._on_plate_value)
        self._plate_anim.stop()
        if not animate or not Animations.motion_enabled() or abs(self._plate_alpha - target) < 0.001:
            self._plate_alpha = target
            self.update()
            return
        with QSignalBlocker(self._plate_anim):
            self._plate_anim.setStartValue(self._plate_alpha)
            self._plate_anim.setEndValue(target)
        self._plate_anim.start()

    def _on_plate_value(self, value) -> None:
        self._plate_alpha = float(value)
        self.update()

    def paintEvent(self, e) -> None:
        if self._plate_mode == "off" or self._plate_alpha <= 0.005:
            return
        if self._plate_mode == "rail":
            rect = QRectF(self.rect()).adjusted(4, 1, -4, -1)
            radius = self.RADIUS_RAIL
        else:
            rect = QRectF(self.rect()).adjusted(2, 3, -2, -3)
            radius = self.RADIUS_BAR
        if rect.width() <= 0 or rect.height() <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        fill = _qcolor(Colors.TEXT_PRIMARY, "#ffffff")
        subtle = _IS_MAC and self._plate_mode == "rail"
        alpha = 0.035 if subtle else self.ALPHA_PLATE
        fill.setAlphaF(alpha * self._plate_alpha)
        stroke = _qcolor(Colors.DIVIDER_COLOR, "rgba(255,255,255,0.06)")
        stroke.setAlphaF(stroke.alphaF() * self._plate_alpha)
        painter.setBrush(fill)
        painter.setPen(Qt.NoPen if subtle else QPen(stroke, 1))
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        painter.end()

class _PageGridMenu(GridMenu):
    """展开态「页面」弹窗：宽度跟随侧栏，列数与格子宽按可用宽度动态算。

    弹窗宽度 = 侧栏宽 - 左右各 6px，条目横排（图标 + 名称、左对齐）：侧栏
    多宽弹窗多宽，不往内容区里铺开。列数按单格最小宽收敛（最多 3 列），
    格子宽度按列数均分。折叠 rail（52px）时不能跟着缩，保底 MIN_WIDTH。

    折叠 rail 与展开横排共用同一套网格：点开的都是同一份页签清单，
    两态给两种组件会让「更多」变成两个功能。弹窗左对齐窗口、按钮下方展开。
    """

    CELL_MIN_W = 96  # 单格最小宽：图标 18 + 间距 + 4 字标题 + 左右 padding
    CELL_H = 40
    PAD = 8
    GAP = 4
    MAX_COLS = 3
    MIN_WIDTH = 200  # 折叠 rail 时弹窗不能跟着缩到没法用
    SIDE_INSET = 12  # 左右各内缩 6px，弹窗比侧栏窄一圈

    def __init__(
        self, anchor, pages, current_id, on_pick, on_close, current_provider=None, host_width=0, max_height=None
    ):
        super().__init__(anchor)
        self._on_pick = on_pick
        self._on_close = on_close
        #: 关闭一页后重查当前页（宿主会在关闭时切换 active，自己算拿不到）
        self._current_provider = current_provider
        #: 本次打开的弹窗宽度；关闭单页重排时沿用，避免每关一个就缩一次
        self._width = max(self.MIN_WIDTH, int(host_width) - self.SIDE_INSET) if host_width else 240
        self.setStyleSheet(
            "QMenu { background: transparent; border: none; padding: 0; }"
            f"#pageGridPanel {{ background: {Colors.CARD_BG.format(alpha=255)};"
            f" border: 1px solid {Colors.BORDER}; border-radius: 10px; }}"
            f"#pageGridClose {{ background: transparent; border: none; border-radius: 4px;"
            f" color: {Colors.TEXT_SECONDARY}; {font_size_css(14)}; }}"
            f"#pageGridClose:hover {{ background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}"
        )
        # 先让 QMenu 接管空面板，避免 QWidgetAction 改父级时整组按钮重复应用样式。
        panel = QWidget()
        action = QWidgetAction(self)
        action.setDefaultWidget(panel)
        self.addAction(action)
        panel.setObjectName("pageGridPanel")
        panel.setAttribute(Qt.WA_StyledBackground, True)
        self._panel = panel
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(self.PAD, self.PAD, self.PAD, self.PAD)
        entries = [
            GridEntry(page.page_icon, page.accessibleName(), page.tab_id, getattr(page, "_closable", False))
            for page in pages
        ]
        limit = min(420, (max_height if max_height is not None else 640) - 2 * self.PAD)
        columns, _ = self._layout_for(len(entries), self._width)
        area = self._setup_grid(panel, entries, columns=columns, stacked=False, limit=limit, current=current_id)
        layout.addWidget(area)
        self._fit_pages()
        panel.setFixedWidth(self._width)

    @classmethod
    def _layout_for(cls, count: int, width: int):
        """按容器宽与条目数算列数与格子宽（列数取能放下单格最小宽的最大值）"""
        inner = width - cls.PAD * 2
        cols = 1
        for c in range(min(cls.MAX_COLS, max(1, count)), 0, -1):
            if c * cls.CELL_MIN_W + (c - 1) * cls.GAP <= inner:
                cols = c
                break
        cell_w = max(cls.CELL_MIN_W, (inner - (cols - 1) * cls.GAP) // cols)
        return cols, cell_w

    def _pick(self, tab_id):
        self.close()
        self._on_pick(tab_id)

    def _fit_pages(self):
        cols, width = self._layout_for(len(self._entries), self._width)
        rows = (len(self._entries) + cols - 1) // cols
        if rows * (self.CELL_H + self.GAP) - self.GAP > self._limit:
            cols, width = self._layout_for(len(self._entries), self._width - 8)
        self._size_grid(cols, width)

    def _close(self, tab_id):
        """连续关页时保留菜单位置，更新被移除条目后的按钮和当前页。"""
        index = next((i for i, entry in enumerate(self._entries) if entry.key == tab_id), None)
        if index is None:
            return
        self._on_close(tab_id)
        self._entries.pop(index)
        if not self._entries:
            self.close()
            return
        if self._current_provider is not None:
            self._current = self._current_provider()
        # 尚未开始键盘导航时，首个方向键应从宿主切换后的当前页出发。
        if not self._keyboard and self._current_provider is not None:
            self._index = next((i for i, entry in enumerate(self._entries) if entry.key == self._current), -1)
        elif self._index > index:
            self._index -= 1
        self._index = min(self._index, len(self._entries) - 1)
        self._fit_pages()
        self._panel.adjustSize()
        self.resize(self._panel.size())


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
        self._accent_tint = False
        self._radius = self.RADIUS

    def set_accent_tint(self, on: bool) -> None:
        """侧栏页签模式：选中底改用主题 accent 色（与侧栏会话选中态同一语言）。"""
        on = bool(on)
        if on == self._accent_tint:
            return
        self._accent_tint = on
        self.update()

    def set_radius(self, radius: int) -> None:
        radius = int(radius)
        if radius == self._radius:
            return
        self._radius = radius
        self.update()

    def paintEvent(self, e):  # pragma: no cover - 纯绘制
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        c = _qcolor(Colors.TEXT_ACCENT, "#66c6ff") if self._accent_tint else _qcolor(Colors.TEXT_PRIMARY, "#ffffff")
        c.setAlphaF(self.ALPHA_ACTIVE)
        painter.setBrush(c)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self._radius, self._radius)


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

    def reset(self) -> None:
        """条目被移除或宿主隐藏时，终止旧位置的过渡。"""
        self._anim.stop()
        self._indicator.hide()

    def snap_to_active(self, *, immediate: bool = False) -> None:
        """对齐当前页签；容器变宽/变窄时可丢弃旧坐标系的动画。"""
        target = self._active_geometry()
        if target is not None:
            if immediate:
                self._anim.stop()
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

        布局校正只更新终点，不打断在途动画。主动连点则从眼前的位置重新出发。
        """
        if target.width() <= 0:
            # 布局还没跑（首帧 / 刚 add），geometry 无效；一拍后由宿主
            # hover sync 兜底钉位
            return
        duration = self.ANIM_MS
        moving = Animations.motion_enabled() and self._indicator.isVisible()
        if self.running and moving:
            if self._anim.endValue() == target:
                return
            if not animate:
                # 直接改 endValue 会按已有进度重算当前帧，导致胶囊跳位。
                # 保留原截止时间，连续布局校正也不会让动画一直追赶。
                duration = self._anim.duration() - self._anim.currentTime()
                animate = duration > 0
            self._anim.stop()
        if not animate or not moving:
            self._anim.stop()
            self._indicator.setGeometry(target)
            self._indicator.show()
            return
        if QRect(self._indicator.geometry()) == target:
            return
        # 从当前几何续接（连点两个 tab 时从中途位置拐向新目标，不跳变）
        with QSignalBlocker(self._anim):
            self._anim.setDuration(duration)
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


class _TopRowDragFilter(QObject):
    """子控件先处理鼠标；主窗和原生会话标题表面共用顶行剩余区域。"""

    def __init__(self, bar):
        super().__init__(bar)
        self.bar = bar
        self.press_pos = None
        self._ignore_drag = False
        self._dragging = False

    def install_tree(self, root: QWidget) -> None:
        # 正文滚动、流式更新和插卡不需要交给窗口拖动处理。
        if getattr(root, "_exclude_title_drag", False):
            return
        root.installEventFilter(self)
        for child in root.children():
            if isinstance(child, QWidget):
                self.install_tree(child)

    def _in_workbench_tab_button(self, obj) -> bool:
        """工作台页签、全屏对话及其退出箭头自行处理点击，空白处仍可拖动窗口。"""
        if not isinstance(obj, QWidget):
            return False
        win = self.bar.window()
        panel = getattr(win, "workbench_panel", None)
        if panel is None:
            return False
        buttons = getattr(panel, "_tab_buttons", ())
        widget = obj
        while widget is not None:
            if widget is getattr(panel, "_chat_tab", None) or widget is getattr(panel, "_chat_exit_button", None):
                return True
            if isinstance(widget, CustomTabButton) and widget in buttons:
                return True
            widget = widget.parentWidget()
        return False

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.ChildAdded:
            child = event.child()
            if isinstance(child, QWidget):
                self.install_tree(child)
            return False
        if kind == QEvent.MouseButtonPress and isinstance(obj, QLineEdit):
            self._ignore_drag = True
            QTimer.singleShot(0, lambda: setattr(self, "_ignore_drag", False))
            return False
        if self._ignore_drag:
            return False
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            self.press_pos = None
            self._dragging = False
            pos = event.globalPos()
            if (
                isinstance(obj, QWidget)
                and obj.window() is self.bar.window()
                and event.button() == Qt.LeftButton
                and 0 <= self.bar.window().mapFromGlobal(pos).y() < self.bar.height()
            ):
                if self._in_workbench_tab_button(obj):
                    # 工作台页签标签：不接窗口拖动 / 最大化，放给按钮自身的
                    # double_clicked → 切「全屏/退出全屏右侧边栏」。tab 行空白等
                    # 其它区域仍按标题栏处理（双击最大化、按住拖动窗口）。
                    return False
                if kind == QEvent.MouseButtonDblClick:
                    self.bar._toggle_max_state()
                    event.accept()
                    return True
                self.press_pos = pos
                return False
        elif kind == QEvent.MouseMove and self.press_pos is not None:
            if not (event.buttons() & Qt.LeftButton):
                self.press_pos = None
                return False
            pos = event.globalPos()
            if (pos - self.press_pos).manhattanLength() >= QApplication.startDragDistance():
                self.press_pos = None
                self._dragging = True
                self.bar._start_system_move(pos)
            event.accept()
            return True
        elif kind == QEvent.MouseButtonRelease:
            self.press_pos = None
            if self._dragging:
                self._dragging = False
                event.accept()
                return True
        elif kind in (QEvent.Hide, QEvent.UngrabMouse):
            self.press_pos = None
        return False


def _panel_toggle_icon(*, right: bool, expanded: bool) -> QIcon:
    """两侧开关镜像绘制，填充对应侧表示已展开。"""
    if not _IS_MAC:
        return get_icon("右侧边栏" if right else "侧边栏")
    pix = QPixmap(72, 72)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(4, 4)
    if right:
        painter.translate(18, 0)
        painter.scale(-1, 1)
    ink = _qcolor(Colors.TEXT_PRIMARY, "#808080")
    painter.setPen(QPen(ink, 1.4))
    painter.drawRoundedRect(QRectF(1.5, 2, 15, 14), 2.8, 2.8)
    painter.drawLine(6, 2, 6, 16)
    if expanded:
        painter.setClipRect(QRectF(1, 1, 5, 16))
        painter.setBrush(ink)
        painter.drawRoundedRect(QRectF(1.5, 2, 15, 14), 2.8, 2.8)
    painter.end()
    return QIcon(pix)


class CustomTitleBar(TitleBarBase):
    """无边框窗口标题栏，管理页签、主题图标按钮与窗口拖动。"""

    HEIGHT = 38  # Windows / Linux / macOS（三平台统一）
    #: macOS 同为 38：旧版 28 对齐系统 NSWindow 标题栏但过于局促；抬高后
    #: 系统交通灯（AppKit 绘制）由宿主窗口挂 _MacTrafficLightCenterMixin
    #: 重定位到栏内垂直居中。
    MAC_HEIGHT = 38
    MAC_TRAFFIC_LIGHT_PAD = 66  # macOS 系统交通灯左侧留白

    # ── Windows / Linux 侧栏首行品牌行（logo + DriFox 字标 + 折叠钮）──
    #: 行高与页签托盘同行，两行叠起来顶部不出第三条空带
    BRAND_ROW_HEIGHT = 42
    BRAND_LOGO_SIZE = 24
    #: 字标用固定像素：品牌标不随 UI 字号档缩放，避免大字号下把折叠钮挤出行尾
    BRAND_TEXT_SIZE = 18
    #: 字标是 logotype，走衬线；族链按平台普遍可用顺序回退
    BRAND_FONT_FAMILIES = (
        "Georgia",
        "Times New Roman",
        "Cambria",
        "Noto Serif",
        "Source Han Serif SC",
        "serif",
    )
    #: 右上按钮组相对栏底的上浮量。会话标题行要向按钮靠拢，而不是让按钮
    #: 迁就标题行：这里保持 0，按钮贴满标题栏（56×38 命中区）。
    CONTROLS_OPTICAL_LIFT = 0

    tab_clicked = pyqtSignal(str)
    tab_close_clicked = pyqtSignal(str)
    sidebar_toggle_requested = pyqtSignal()
    workbench_toggle_requested = pyqtSignal()  # 右侧工作台浮层开关（按钮在最小化左侧）
    workbench_fullscreen_toggle_requested = pyqtSignal()  # 工作台撑满/退出撑满（撑满按钮在工作台开关左侧）
    sidebar_hover_changed = pyqtSignal(bool)  # 左按钮：True=进入 False=离开
    workbench_hover_changed = pyqtSignal(bool)  # 右按钮：True=进入 False=离开

    #: 标题栏雾化遮罩纵向 alpha 系数（顶 / 中 / 底），以基色 alpha 为 1.0。
    #: 中段落在文字基线附近，决定最终对比度；底缘衰减保留与内容区的过渡，
    #: 避免顶栏像一条切开的实心带。
    SCRIM_ALPHA_STOPS = ((0.0, 1.15), (0.55, 1.0), (1.0, 0.5))

    def __init__(self, parent, minimal: bool = False, *, sidebar_pages: bool = False):
        """自定义标题栏

        Args:
            parent: 宿主窗口
            minimal: 精简模式（插件独立弹窗用）：隐藏侧栏开关 / 工作台开关 /
                     tab 区，仅保留 icon 区与系统按钮（最小化/最大化/关闭）。
                     默认 False 保持主窗口（TabManagerWindow）现有完整布局。
        """
        self._is_mac: bool = sys.platform == "darwin"
        self.sidebar_pages = sidebar_pages
        self._minimal = bool(minimal)
        self._fullwindow_mode = False
        self._fullwindow_visibility_snapshot: list = []
        self._sidebar_toggle_collapsed = False
        self._sidebar_toggle_occluded = False
        super().__init__(parent)
        if sidebar_pages:
            self.top_row_drag = _TopRowDragFilter(self)
            parent.installEventFilter(self.top_row_drag)
        self._tabs: Dict[str, CustomTabButton] = {}
        self._active_id: Optional[str] = None
        # hover 重算合并标志（见 _schedule_tab_hover_sync）
        self._hover_sync_pending = False

        self.setFixedHeight(self.MAC_HEIGHT if self._is_mac else self.HEIGHT)

        # ── 用主题图标按钮替换基类内置的黑色老式按钮 ──
        self._replace_system_buttons()

        # ── 左区：仅侧栏开关（透明无边框，图标主题感知） ──
        # 品牌（DriFox + 版本号）已移除：顶栏走极简，只保留功能控件。
        self._sidebar_btn = QPushButton(self)
        self._sidebar_btn.setIcon(_panel_toggle_icon(right=False, expanded=True))
        mac_toggle = self._is_mac and sidebar_pages
        self._sidebar_btn.setFixedSize(30, 28)
        self._sidebar_btn.setIconSize(QSize(18, 18) if mac_toggle else QSize(17, 17))
        self._sidebar_btn.setCursor(Qt.PointingHandCursor)
        self._sidebar_btn.setToolTip("收起侧边栏")
        self._sidebar_btn.setAccessibleName(self._sidebar_btn.toolTip())
        self._sidebar_btn.clicked.connect(self.sidebar_toggle_requested.emit)
        # macOS 可用 Tab 定位；鼠标点击时保留输入框焦点。
        self._sidebar_btn.setFocusPolicy(Qt.TabFocus if mac_toggle else Qt.NoFocus)
        self._sidebar_btn.setAttribute(Qt.WA_Hover, True)
        self._sidebar_btn.setMouseTracking(True)
        self._sidebar_btn.installEventFilter(self)

        # ── 右区：工作台浮层开关（右侧边栏图标，位于最小化按钮左侧）──
        # mac 上系统交通灯由 NSWindow 提供且系统按钮隐藏，此按钮仍保留（浮层开关独立于系统按钮）
        self._workbench_btn = QPushButton(self)
        # 与 min/max/close 同高：四个按钮都贴栏底，图标中线才落在同一条带
        # （会话标题行图标中线约 26px）。宽度沿用 30px 保持既有左右间距。
        self._workbench_btn.setFixedSize(self._sidebar_btn.size())
        self._workbench_btn.setIconSize(self._sidebar_btn.iconSize())
        self._workbench_btn.setCursor(Qt.PointingHandCursor)
        self.set_workbench_expanded(False)
        self._workbench_btn.clicked.connect(self.workbench_toggle_requested.emit)
        self._workbench_btn.setFocusPolicy(Qt.TabFocus if mac_toggle else Qt.NoFocus)
        self._workbench_btn.setAttribute(Qt.WA_Hover, True)
        self._workbench_btn.setMouseTracking(True)
        self._workbench_btn.installEventFilter(self)

        # ── 右区：工作台「撑满/退出撑满」按钮（位于工作台开关左侧）──
        # 仅工作台展开时出现：一键把工作台撑到占满对话区（左栏宽度不动），
        # 撑满后按钮切成「图标 + 退出全屏」文字态（见 set_workbench_fullscreen）。
        self._wb_full_btn = QPushButton(self)
        self._wb_full_btn.setIcon(get_icon("撑满"))
        self._wb_full_btn.setFixedSize(30, 28)
        self._wb_full_btn.setIconSize(QSize(17, 17))
        self._wb_full_btn.setCursor(Qt.PointingHandCursor)
        self._wb_full_btn.setToolTip("撑满对话区")
        self._wb_full_btn.setAccessibleName("撑满对话区")
        self._wb_full_btn.clicked.connect(self.workbench_fullscreen_toggle_requested.emit)
        self._wb_full_btn.setFocusPolicy(Qt.TabFocus if mac_toggle else Qt.NoFocus)
        self._wb_full_btn.setAttribute(Qt.WA_Hover, True)
        self._wb_full_btn.setMouseTracking(True)
        self._wb_full_btn.hide()
        self._wb_fullscreen = False

        self.setMouseTracking(True)
        self._sidebar_hovered = False
        self._workbench_hovered = False
        # mac 主窗：宿主内容区外框（#tabFrame），雾层左缘随其 resize 同步
        self._scrim_frame = None


        # ── 中央区：tab 容器 ──
        self._tab_container = _TabSegment(self)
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
            self._active_tab_geometry,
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
        if self.sidebar_pages:
            # 系统控件固定在右上角，左侧空白保留原生拖动与双击热区。
            # macOS：品牌并入顶行（交通灯右侧），折叠钮贴侧栏右缘；
            # 折叠后开关留在交通灯右侧，与工作台开关同高。
            layout.setContentsMargins(left_pad if self._is_mac else 0, 0, right_pad, 0)
            if self._is_mac:
                layout.addWidget(self._ensure_titlebar_brand(), 0, Qt.AlignVCenter)
                self.session_slot = None
                layout.addStretch(1)
                layout.addWidget(self._sidebar_btn, 0, Qt.AlignVCenter)
            else:
                layout.addStretch(1)
            self._left_balance.hide()
            self._right_balance.hide()
            self._tab_container.setFixedHeight(self.HEIGHT)
            self._tab_container.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            # 不再加 addStretch()：它插在页签之前，竖排时把整列往下推、横排时
            # 把页签推离左缘。行尾空白用 insertStretch 产生的 spacer 承担（展开
            # 态插在「更多」之前，紧凑态移除）——必须带 stretch=1，纯 QSpacerItem
            # 的 Expanding 策略在 QBoxLayout 里不会分到剩余空间。
            self._tab_tail_spacer = None
            self._page_menu_btn = QPushButton(self._tab_container)
            self._page_menu_btn.setIcon(get_icon("更多"))
            self._page_menu_btn.setFixedSize(24, 24)
            self._page_menu_btn.setIconSize(QSize(scale_icon_size(16), scale_icon_size(16)))
            self._page_menu_btn.setCursor(Qt.PointingHandCursor)
            self._page_menu_btn.setAccessibleName("切换页面")
            self._page_menu_btn.setToolTip("切换页面")
            self._page_menu_btn.clicked.connect(self._show_page_menu)
            self._tab_layout.addWidget(self._page_menu_btn)
            if not self._is_mac:
                # 随左栏挂载（mount_sidebar_pages 把它塞进页签托盘首格）：
                # 构造期先隐藏，避免未入布局时浮在标题栏左上角。
                self._sidebar_btn.hide()
        else:
            layout.addWidget(self._sidebar_btn)
            layout.addWidget(self._left_balance)
            layout.addStretch(1)
            layout.addWidget(self._tab_container, 0, Qt.AlignVCenter)
            layout.addStretch(1)
            layout.addWidget(self._right_balance)
        controls_layout = layout
        if self.sidebar_pages:
            self.window_controls = _WindowControls(self)
            self.window_controls.setFixedHeight(self.HEIGHT)
            controls_layout = QHBoxLayout(self.window_controls)
            controls_layout.setContentsMargins(0, 0, 0, self.CONTROLS_OPTICAL_LIFT)
            controls_layout.setSpacing(0)
            layout.addWidget(self.window_controls, 0, Qt.AlignBottom)
        if not (self._is_mac and self.sidebar_pages):
            controls_layout.addWidget(self._wb_full_btn, 0, Qt.AlignVCenter)
            controls_layout.addWidget(self._workbench_btn, 0, Qt.AlignVCenter)
        elif hasattr(self, "window_controls"):
            self.window_controls.hide()
        if not self._is_mac:
            for button in (self.minBtn, self.maxBtn, self.closeBtn):
                controls_layout.addWidget(button)
        else:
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
        if sidebar_pages:
            self.top_row_drag.install_tree(self)

    def minimumSizeHint(self):  # noqa: N802
        # 宽度 0：允许主窗口缩到任意窄（窄时 tab/按钮被布局裁剪）
        return QSize(0, self.MAC_HEIGHT if self._is_mac else self.HEIGHT)

    def _active_tab_geometry(self):
        btn = self._tabs.get(self._active_id)
        return btn.geometry() if btn is not None and not btn.isHidden() else None

    def _emit_sidebar_hover(self, on: bool) -> None:
        """侧栏开关按钮 hover 状态变化：True=进入 False=离开"""
        on = bool(on)
        if self._sidebar_hovered == on:
            return
        self._sidebar_hovered = on
        self.sidebar_hover_changed.emit(on)

    def set_fullwindow_mode(self, enabled: bool) -> None:
        """整窗设置页期间：隐藏标题栏品牌与侧栏开关，保留窗口按钮、工作台按钮与拖拽热区。

        工作台按钮必须保留：设置页打开时右侧工作台可展开，没有开关按钮就收不回去。
        """
        enabled = bool(enabled)
        if bool(getattr(self, "_fullwindow_mode", False)) == enabled:
            return
        self._fullwindow_mode = enabled
        widgets = []
        for name in (
            "_sidebar_btn",
            "_titlebar_brand",
            "_plugin_icon",
            "_plugin_title",
        ):
            widget = getattr(self, name, None)
            if widget is not None:
                widgets.append(widget)
        if enabled:
            snapshot = []
            for widget in widgets:
                try:
                    snapshot.append((widget, widget.isHidden()))
                    widget.hide()
                except RuntimeError:
                    continue
            self._fullwindow_visibility_snapshot = snapshot
        else:
            snapshot = getattr(self, "_fullwindow_visibility_snapshot", [])
            self._fullwindow_visibility_snapshot = []
            for widget, was_hidden in snapshot:
                try:
                    widget.setVisible(not was_hidden)
                except RuntimeError:
                    pass
        self.update()

    def set_workbench_preview_hint(self, previewing: bool) -> None:
        if previewing:
            action = "固定当前会话的工作台"
            hint = "点击固定工作台，移开鼠标收起预览"
        elif self._workbench_expanded:
            action = hint = "收起当前会话的工作台"
        else:
            action = "展开当前会话的工作台"
            hint = f"{action}（悬停可预览）"
        self._workbench_btn.setAccessibleName(action)
        self._workbench_btn.setToolTip(hint)

    def set_workbench_expanded(self, expanded: bool) -> None:
        if getattr(self, "_workbench_expanded", None) != expanded:
            self._workbench_expanded = expanded
            self._workbench_btn.setIcon(_panel_toggle_icon(right=True, expanded=expanded))
        self.set_workbench_preview_hint(False)
        # 撑满按钮只在工作台展开时有意义；收起态隐藏（撑满态随收起一起复位）
        full_btn = getattr(self, "_wb_full_btn", None)
        if full_btn is not None:
            full_btn.setVisible(bool(expanded) and not self._minimal)
        # 按钮组左界变了（多/少一个撑满钮）：同步工作台 tab 栏右侧避让
        try:
            self.window()._sync_window_controls_geometry()
        except Exception:
            pass

    def set_sidebar_toggle_collapsed(self, collapsed: bool) -> None:
        """同步侧栏开关语义，同时保留插件遮挡时的视觉隐藏状态。"""
        collapsed = bool(collapsed)
        if self._sidebar_toggle_collapsed == collapsed:
            return
        self._sidebar_toggle_collapsed = collapsed
        self._apply_sidebar_toggle_state()
        self._sync_chat_page_hint()

    def set_sidebar_toggle_occluded(self, occluded: bool) -> None:
        """卡片遮住 macOS 侧栏开关时隐藏图标并禁用点击。"""
        occluded = bool(occluded)
        if self._sidebar_toggle_occluded == occluded:
            return
        self._sidebar_toggle_occluded = occluded
        self._apply_sidebar_toggle_state()

    def _apply_sidebar_toggle_state(self) -> None:
        """统一应用侧栏开关图标、提示、样式和遮挡状态。"""
        button = self._sidebar_btn
        occluded = self._sidebar_toggle_occluded
        action = "展开侧边栏" if self._sidebar_toggle_collapsed else "收起侧边栏"
        button.setIcon(
            QIcon() if occluded else _panel_toggle_icon(right=False, expanded=not self._sidebar_toggle_collapsed)
        )
        button.setEnabled(not occluded)
        button.setToolTip("" if occluded else action)
        button.setAccessibleName("" if occluded else action)

        style = get_icon_button_style()
        if self._is_mac and self.sidebar_pages:
            style += f"QPushButton:focus {{ border: 1px solid {Colors.BORDER_ACCENT}; }}"
        if occluded:
            # disabled 按钮不会再响应 hover，但显式清掉底色，保证它完全让出卡片区域。
            style += (
                "QPushButton, QPushButton:hover, QPushButton:pressed, QPushButton:focus "
                "{ background: transparent; border: none; }"
            )
        button.setStyleSheet(style)

    def _style_workbench_full_button(self) -> None:
        full = self._wb_fullscreen
        style = get_icon_button_style(radius=14 if full else 6)
        style += f"QPushButton {{ color: {Colors.TEXT_PRIMARY}; font-size: 12px; }}"
        if full:
            style += (
                f"QPushButton {{ background: {Colors.HOVER_BG}; }}"
                f"QPushButton:hover {{ background: {Colors.HOVER_BG_STRONG}; }}"
                f"QPushButton:pressed {{ background: {Colors.SELECTED_BG}; }}"
            )
        if self._is_mac:
            style += f"QPushButton:focus {{ border: 1px solid {Colors.BORDER_ACCENT}; }}"
        self._wb_full_btn.setStyleSheet(style)

    def sync_workbench_exit_label(self, pane_width: int) -> None:
        """紧凑时只保留退出图标，提示与无障碍名称保持不变。"""
        btn = self._wb_full_btn
        text = "退出全屏" if self._wb_fullscreen and pane_width >= 600 else ""
        if btn.text() == text:
            return
        btn.setText(text)
        # 图标 17 + 间距 6 + 文字 + 左右留白 20
        btn.setFixedWidth(43 + btn.fontMetrics().horizontalAdvance(text) if text else 30)

    def set_workbench_fullscreen(self, full: bool) -> None:
        """切换工作台撑满与退出按钮。"""
        full = bool(full)
        if full == getattr(self, "_wb_fullscreen", False):
            return
        self._wb_fullscreen = full
        btn = getattr(self, "_wb_full_btn", None)
        if btn is None:
            return
        if full:
            btn.setIcon(get_icon("退出撑满"))
            btn.setToolTip("退出全屏，恢复对话区")
            btn.setAccessibleName("退出全屏")
        else:
            btn.setIcon(get_icon("撑满"))
            btn.setToolTip("撑满对话区")
            btn.setAccessibleName("撑满对话区")
            self.sync_workbench_exit_label(0)
        self._style_workbench_full_button()
        # 按钮宽度变了：重算标题栏按钮位置与工作台 tab 栏右侧避让
        try:
            self.window()._sync_window_controls_geometry()
        except Exception:
            pass

    def _emit_workbench_hover(self, on: bool) -> None:
        """工作台开关按钮 hover 状态变化：True=进入 False=离开"""
        on = bool(on)
        if self._workbench_hovered == on:
            return
        self._workbench_hovered = on
        self.workbench_hover_changed.emit(on)

    def _sync_action_hover(self) -> None:
        """按屏幕光标位置补算功能按钮 hover，修复 macOS 丢失 enter/leave。"""
        cursor = QCursor.pos()
        for button, emit in (
            (self._sidebar_btn, self._emit_sidebar_hover),
            (self._workbench_btn, self._emit_workbench_hover),
        ):
            emit(button.isVisible() and button.rect().contains(button.mapFromGlobal(cursor)))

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
            elif t == QEvent.MouseMove:
                self._sync_action_hover()
        elif obj is getattr(self, "_tab_container", None):
            if self.sidebar_pages and t == QEvent.Resize and event.size().width() != event.oldSize().width():
                self._fit_sidebar_pages()
                # 侧栏逐帧变宽时，按钮整组平移或由纵排翻成横排。旧动画是在
                # 上一帧布局里开始的，不能继续从原位置追新的按钮。
                self._indicator_ctl.snap_to_active(immediate=True)
            if t in (QEvent.LayoutRequest, QEvent.Resize, QEvent.Show):
                # 布局重排或托盘重新显示后，用最终几何补一次适配和钉位。
                self._schedule_tab_hover_sync()
        elif obj is getattr(self, "_workbench_btn", None):
            if t == QEvent.HoverEnter:
                self._emit_workbench_hover(True)
            elif t == QEvent.HoverLeave:
                self._emit_workbench_hover(False)
            elif t == QEvent.MouseMove:
                self._sync_action_hover()
        elif obj is self._scrim_frame:
            if t == QEvent.Resize:
                self.update()
        return super().eventFilter(obj, event)

    # ── 布局 ──

    def resizeEvent(self, a0) -> None:
        super().resizeEvent(a0)
        # 分隔条的最后一帧可能先改变页签行，再调整标题栏。不要等下一次 hover 才补品牌。
        if self._is_mac and self.sidebar_pages and a0 is not None and a0.size().width() != a0.oldSize().width():
            self._sync_titlebar_brand()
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
        if self._minimal or self.sidebar_pages:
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
        """替换基类按钮并将点击信号连接到宿主窗口。"""
        old = (self.minBtn, self.maxBtn, self.closeBtn)

        self.minBtn = _WindowButton("窗体-最小化", "最小化", self)
        self.maxBtn = MaximizeButton("窗体-最大化", "最大化", self)
        self.maxBtn.setMaxState(self.window().isMaximized())
        self.closeBtn = _WindowButton("窗体-关闭", "关闭", self)
        # 红底 hover 必须配白色图标：浅色主题的 #333 变体在红底上几乎看不见。
        self.closeBtn.set_hover_icon(QIcon(":/icons/窗体-关闭.svg"))

        for btn in old:
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()

        self.minBtn.clicked.connect(self.window().showMinimized)
        self.maxBtn.clicked.connect(self._toggle_max_state)
        self.closeBtn.clicked.connect(self.window().close)

    def canDrag(self, pos):
        # 会话页的按钮由独立浮窗承载，统一按屏幕坐标判断命中。
        point = self.mapToGlobal(pos)
        return super().canDrag(pos) and not any(
            btn.isVisible() and (btn.isDown() or btn.rect().contains(btn.mapFromGlobal(point)))
            for btn in (self.minBtn, self.maxBtn, self.closeBtn)
        )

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

        if QApplication.platformName() in {"offscreen", "minimal"}:
            return
        if sys.platform != "win32":
            self._fallback_system_move(global_pos)
            return
        if _system_move_active:
            logger.warning("[DRAG] 拦截嵌套 SC_MOVE（模态循环进行中，来自事件重入）")
            return

        _system_move_active = True
        # 模态移动循环期间暂停看门狗上报：SendMessageW 阻塞是 Windows 拖动的
        # 固有形态（循环内系统在泵消息、窗口正常跟随鼠标），心跳 QTimer 在
        # 循环内派发延迟会把拖动误报成 ≥500ms 阻塞（2026-10-30 实证 4 条中
        # 1 条）。finally 恢复，异常路径不漏。
        main_thread_watchdog.suspend_reporting()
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
            main_thread_watchdog.resume_reporting()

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
        plugin_name: str = "",
        fallback_icon: str = "tab切换",
    ) -> None:
        """注册顶部 tab；首个注册的 tab 自动激活

        Args:
            closable: True 时带 × 关闭钮（full 卡片等非常驻 tab）；
                      关闭钮点击发射 ``tab_close_clicked(tab_id)``，不切 tab。
            icon_path: 可选图标资源路径（按钮内左侧 14px 图标）。
        """
        if tab_id in self._tabs:
            return
        button_class = SidebarPageButton if self.sidebar_pages else CustomTabButton
        options = {"plugin_name": plugin_name, "fallback_icon": fallback_icon} if self.sidebar_pages else {}
        btn = button_class(
            tab_id,
            text,
            self._tab_container,
            closable=closable,
            icon_path=icon_path,
            indicator_managed=True,
            **options,
        )
        btn.clicked.connect(self._on_tab_clicked)
        btn.close_clicked.connect(self.tab_close_clicked.emit)
        if on_click is not None:
            btn.clicked.connect(lambda _tid: on_click())
        # 新页签固定插在「更多」之前：行尾 spacer（展开态）若存在，插在它之前
        menu_btn = getattr(self, "_page_menu_btn", None)
        menu_idx = self._tab_layout.indexOf(menu_btn) if menu_btn is not None else -1
        spacer = getattr(self, "_tab_tail_spacer", None)
        spacer_idx = self._tab_layout.indexOf(spacer) if spacer is not None else -1
        if spacer_idx >= 0 and (menu_idx < 0 or spacer_idx < menu_idx):
            insert_at = spacer_idx
        elif menu_idx >= 0:
            insert_at = menu_idx
        else:
            insert_at = self._tab_layout.count()
        self._tab_layout.insertWidget(insert_at, btn)
        self._tabs[tab_id] = btn
        btn.refresh_style()
        if not self.sidebar_pages or self._tab_container.parent() is not self:
            self._tab_container.show()
        if self._active_id is None:
            self.set_active_tab(tab_id, animate=False)  # 首次落位不滑动
        # 新增 tab 会让后面的 tab 右移；若光标正好落在某个新位置上，
        # Qt 不会补发 enter/leave
        self._schedule_tab_hover_sync()

    def set_tab_text(self, tab_id: str, text: str) -> None:
        """更新已挂 tab 的文案（tab 不存在时静默跳过；新增仍走 add_tab）

        场景：插件把运行状态写进卡片 title，已打开 tab 的文字在 add_tab 时
        固化，不跟随注册表变化。
        """
        btn = self._tabs.get(tab_id)
        if btn is None:
            return
        btn.set_text(text)

    def set_tab_badge(self, tab_id: str, badge=None) -> None:
        """更新已挂 tab 的胶囊（badge=None = 移除；tab 不存在时静默跳过）

        badge 为 ``ui_slots.SidebarBadge``：与 set_tab_text 同一类同步入口，
        插件在注册 metadata 声明 ``sidebar_badge`` 后由宿主同步到标题栏 tab
        （不写进 title）。tone / dot / color / bg 全部透传。
        """
        btn = self._tabs.get(tab_id)
        if btn is None:
            return
        if badge is None:
            btn.set_badge("")
            return
        btn.set_badge(
            badge.text,
            badge.tooltip,
            tone=badge.tone,
            dot=badge.dot,
            color=badge.color,
            bg=badge.bg,
        )

    def remove_tab(self, tab_id: str, *, reactivate: bool = True) -> None:
        """移除 tab；reactivate=True 且移除的是激活 tab 时自动激活剩余第一个

        reactivate=False 供「关闭 replace 卡后由补位逻辑接管高亮」的调用点：
        避免先把高亮甩回「对话」，再从那里长滑到补位 tab（中间态 + 二次动画）。
        """
        btn = self._tabs.pop(tab_id, None)
        if btn is None:
            return
        self._tab_layout.removeWidget(btn)
        btn.hide()
        btn.deleteLater()
        if not self._tabs:
            self._tab_container.setVisible(False)
        if self._active_id == tab_id:
            self._active_id = None
            if self.sidebar_pages:
                # 窄栏可能在这帧同时展开，旧选中框的几何不再属于任何按钮。
                self._indicator_ctl.reset()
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
        if self.sidebar_pages:
            self._fit_sidebar_pages()
            self._sync_chat_page_hint()
        target = self._active_tab_geometry()
        if target is not None:
            self._indicator_ctl.move_to(target, animate=animate)

    def mount_sidebar_pages(self, panel):
        if self._is_mac:
            # 品牌已并入标题栏首行：侧栏顶部只留出标题栏高度（TabPanel 布局
            # top margin 预留），页签托盘直接落在首位。
            panel.layout().insertWidget(0, self._tab_container)
            divider_idx = 1
        else:
            brand_row = self._ensure_brand_row(panel)
            panel.layout().insertWidget(0, brand_row)
            panel.layout().insertWidget(1, self._tab_container)
            divider_idx = 2
        # tab 栏与下方插件栏之间的分隔线：与 TabPanel 内部插件区/新建对话分隔线
        # 同款（1px DIVIDER_COLOR、左右内缩 14px、实时跟随主题）。仅 mounted 时存在。
        from .tab_panel import _InsetHLine

        tab_divider = getattr(panel, "_tab_divider", None)
        if tab_divider is None:
            tab_divider = _InsetHLine(panel, top=0, bottom=2, inset=14)
            panel._tab_divider = tab_divider
        panel.layout().insertWidget(divider_idx, tab_divider)
        self._sidebar_btn.show()
        self._tab_container.setVisible(bool(self._tabs))
        if self._is_mac:
            # 宿主 #tabFrame 在 mount 之后才创建，延迟一拍再绑雾层左缘
            QTimer.singleShot(0, self._refresh_scrim_bounds)

    def _ensure_titlebar_brand(self) -> QWidget:
        """macOS：品牌（logo + DriFox 字标）并入标题栏首行，位于交通灯右侧。"""
        box = getattr(self, "_titlebar_brand", None)
        if box is not None:
            return box
        box = QWidget(self)
        box.setObjectName("titlebarBrand")
        box.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay = QHBoxLayout(box)
        # 左边 10px：交通灯组（系统绘制）实际延伸到约 66px，直接贴边会挤在一起。
        lay.setContentsMargins(10, 0, 0, 0)
        lay.setSpacing(7)
        logo_size = 20
        self._brand_logo = QLabel(box)
        self._brand_logo.setFixedSize(logo_size, logo_size)
        self._brand_logo.setScaledContents(True)
        src = logo_size * 3
        self._brand_logo.setPixmap(QIcon(":/icons/drifox.ico").pixmap(src, src))
        self._brand_logo.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._brand_logo, 0, Qt.AlignVCenter)
        self._brand_title = QLabel("DriFox", box)
        self._brand_title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._brand_title, 0, Qt.AlignVCenter)
        self._titlebar_brand = box
        self._brand_text_size = 16
        self._apply_brand_style()
        return box

    def _sync_titlebar_brand(self) -> None:
        brand = getattr(self, "_titlebar_brand", None)
        if brand is None:
            return
        visible = self.width() >= self._titlebar_brand_min_width()
        if visible == brand.isHidden():
            brand.setVisible(visible)
            if (layout := self.layout()) is not None:
                layout.activate()

    def _titlebar_brand_min_width(self) -> int:
        """顶行放得下品牌 + 折叠钮所需的最小标题栏宽度（含左右留白与间隙）。"""
        brand = getattr(self, "_titlebar_brand", None)
        if brand is None:
            return 0
        title = getattr(self, "_brand_title", None)
        if title is not None:
            title.ensurePolished()
        brand_w = brand.sizeHint().width()
        if brand_w <= 0 and title is not None:
            brand_w = 10 + 20 + 7 + title.sizeHint().width()
        return self.MAC_TRAFFIC_LIGHT_PAD + brand_w + 10 + self._sidebar_btn.width() + 8

    def _ensure_brand_row(self, panel) -> QWidget:
        """非 macOS 侧栏首行：品牌 + 折叠钮（macOS 品牌在标题栏）。"""
        row = getattr(self, "_brand_row", None)
        if row is not None:
            return row
        row = QWidget(panel)
        row.setObjectName("sidebarBrandRow")
        row.setFixedHeight(self.BRAND_ROW_HEIGHT)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 0, 6, 0)
        layout.setSpacing(8)
        self._brand_logo = QLabel(row)
        self._brand_logo.setFixedSize(self.BRAND_LOGO_SIZE, self.BRAND_LOGO_SIZE)
        self._brand_logo.setScaledContents(True)
        # 源图取 3 倍再缩小绘制：QLabel 不走 QIcon 的 dpr 取图，直接
        # pixmap(24,24) 在 150%/200% 缩放下会糊。
        src = self.BRAND_LOGO_SIZE * 3
        self._brand_logo.setPixmap(QIcon(":/icons/drifox.ico").pixmap(src, src))
        # 纯装饰，鼠标事件穿透到行/父级
        self._brand_logo.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._brand_logo, 0, Qt.AlignVCenter)
        self._brand_title = QLabel("DriFox", row)
        self._brand_title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._brand_title, 0, Qt.AlignVCenter)
        layout.addStretch(1)
        if not self._is_mac:
            self._sidebar_btn.setParent(row)
            layout.addWidget(self._sidebar_btn, 0, Qt.AlignVCenter)
            # 折叠态居中的右伸缩位：只给按钮 item 加 stretch 争不过左侧
            # Expanding spacer（实测剩余空白仍全被它吃掉，按钮贴右缘），
            # 必须在行尾再放一个对称位，收起时两侧等分空白。
            layout.addStretch(0)
        self._brand_row = row
        self._apply_brand_style()
        return row

    def _apply_brand_style(self) -> None:
        """品牌字标字体/颜色（主题切换后重刷；颜色取 token 不静态化）

        字族必须写进 QSS：全局字体 QSS（ui_font_family）会盖掉 setFont 的族，
        只在 QFont 里设衬线，真机上会被打回宋体。
        """
        title = getattr(self, "_brand_title", None)
        if title is None:
            return
        size = getattr(self, "_brand_text_size", self.BRAND_TEXT_SIZE)
        title.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent;"
            f" font-family: '{self._brand_font_family()}';"
            f" font-size: {size}px; font-weight: bold;"
        )

    def _brand_font_family(self) -> str:
        """衬线族链里第一个已安装的族（缓存到实例，主题切换不重复枚举字体）"""
        cached = getattr(self, "_brand_family", None)
        if cached is not None:
            return cached
        from PyQt5.QtGui import QFontDatabase

        installed = set(QFontDatabase().families())
        family = next((n for n in self.BRAND_FONT_FAMILIES if n in installed), "serif")
        self._brand_family = family
        return family

    def _layout_brand_row(self, compact: bool) -> None:
        """品牌行折叠/展开形态：折叠只留折叠钮并居中，展开 logo + 字标靠左"""
        row = getattr(self, "_brand_row", None)
        if row is None:
            return
        self._brand_logo.setVisible(not compact)
        self._brand_title.setVisible(not compact)
        layout = row.layout()
        # 折叠态靠左右两个对称伸缩位把按钮夹在行中线上。按钮自身的
        # stretch + AlignCenter 无效：左侧 Expanding spacer 仍吃满剩余空白，
        # 按钮被顶到行尾（实测折叠宽 42 时中心比页签轴偏右 6px）。
        # 展开态左侧伸缩位吃空白、右伸缩位归零，按钮保持行尾。
        layout.setStretch(0, 0)
        layout.setStretch(1, 0)
        layout.setStretch(2, 1)
        layout.setStretch(3, 0)
        layout.setStretch(4, 1 if compact else 0)
        margins = (0, 0, 0, 0) if compact else (10, 0, 6, 0)
        layout.setContentsMargins(*margins)
        layout.setSpacing(0 if compact else 8)
        self._sidebar_btn.setFixedWidth(30)
        layout.setAlignment(self._sidebar_btn, Qt.AlignVCenter)
        layout.activate()

    def _set_tab_tail_spacer(self, on: bool) -> None:
        """展开态行尾 spacer：页签靠左、更多右对齐；紧凑态移除（竖排用不上）"""
        layout = self._tab_layout
        spacer = getattr(self, "_tab_tail_spacer", None)
        present = spacer is not None and layout.indexOf(spacer) >= 0
        if on and not present:
            menu_idx = layout.indexOf(self._page_menu_btn)
            idx = menu_idx if menu_idx >= 0 else layout.count()
            layout.insertStretch(idx, 1)
            self._tab_tail_spacer = layout.itemAt(idx)
        elif not on and present:
            layout.removeItem(spacer)
            self._tab_tail_spacer = None

    def _set_page_alignment(self, button, alignment):
        # Qt 即使对齐方式相同也会投递 LayoutRequest，下一拍又会触发页签适配。
        layout = self._tab_layout
        item = layout.itemAt(layout.indexOf(button))
        if item.alignment() != alignment:
            layout.setAlignment(button, alignment)

    def _fit_sidebar_pages(self):
        """先给当前页留空间，其余按注册顺序排列。窄条仍可从菜单进入所有页。"""
        width = self._tab_container.width() - 6
        active = self._tabs.get(self._active_id)
        if active is None:
            return
        # 用固定最小宽而不是按钮当前宽：「更多」在展开态会撑满行尾，
        # 拿它当前宽度做阈值会让侧栏一折叠就判成紧凑态、反复自激。
        compact = width < (90 if self._is_mac else 74)
        if self._is_mac:
            # 标题栏首行品牌：侧栏宽度放不下「品牌 + 折叠钮」时整块隐藏，
            # 只保留交通灯与折叠钮（阈值按实际 sizeHint 算，字号缩放后也成立）。
            self._sync_titlebar_brand()
        # 非 mac：品牌行常驻可见，紧凑态由 _layout_brand_row 收成只留折叠钮；
        # 不能按宽度隐藏整行，折叠钮就在该行里。
        if self._is_mac:
            for page in self._tabs.values():
                page.set_rail_mode(compact)
        active._label.setVisible(not compact)
        if active._close_btn is not None:
            active._close_btn.setVisible(not compact)
        layout = self._tab_layout
        indicator = self._indicator_ctl.indicator
        if compact:
            # 对话和常用页可直接点选；从更多菜单切入的页面也保留在窄栏。
            pages = list(self._tabs.values())
            visible = pages[:3]
            if active not in visible:
                visible[-1] = active
            show_menu = len(pages) > len(visible) or any(btn._closable for btn in pages)
            if layout.direction() != QHBoxLayout.TopToBottom:
                layout.setDirection(QHBoxLayout.TopToBottom)
            # 托盘内上下留白：下 7 比上 5 多 2，让托盘底缘与下方分隔线之间
            # 的间隙略大于组内间隙（左右留白由 _TabSegment 自绘内缩 4px）。
            layout.setContentsMargins(0, 5, 0, 7)
            self._tab_container.set_plate("rail", animate=True)
            indicator.set_accent_tint(True)
            indicator.set_radius(8)
            indicator.ALPHA_ACTIVE = 0.14
            # 容器 minimumSizeHint 由一排固定宽按钮撑出（> rail 宽），必须先
            # 放开最小宽，layout 才能把容器压到 rail 内容宽，否则整排页签
            # 绘制溢出到右侧内容区上。
            if self._tab_container.minimumWidth() != 0:
                self._tab_container.setMinimumWidth(0)
            self._set_tab_tail_spacer(False)
            if not self._is_mac:
                # 品牌行同步收成窄条：只留折叠钮，与页签同宽同轴
                self._layout_brand_row(True)
            for btn in pages:
                btn.setFixedWidth(34 if self._is_mac else 30)
                btn.setVisible(btn in visible)
                # 逐 item 归中：layout 级对齐在 TopToBottom 下会把「更多」推到右缘
                self._set_page_alignment(btn, Qt.AlignHCenter)
            self._page_menu_btn.setFixedSize(QSize(34, 32) if self._is_mac else QSize(24, 24))
            self._page_menu_btn.setVisible(show_menu)
            self._set_page_alignment(self._page_menu_btn, Qt.AlignHCenter)
            # 高度按布局实测：行高由按钮 sizeHint / QSS padding 决定，旧公式
            # 用 active.height()+menu_width 估算，与实际布局差一截，会在页签组
            # 底部留出一条空隙（折叠 rail 里尤其明显）。
            self._tab_container.setFixedHeight(layout.sizeHint().height())
            layout.activate()
            return

        if layout.direction() != QHBoxLayout.LeftToRight:
            layout.setDirection(QHBoxLayout.LeftToRight)
            layout.setContentsMargins(3, 3, 3, 3)
            layout.setAlignment(Qt.Alignment())
        self._tab_container.set_plate("off", animate=True)
        indicator.set_accent_tint(True)
        indicator.set_radius(8)
        indicator.ALPHA_ACTIVE = 0.12
        self._tab_container.setFixedHeight(self.HEIGHT)
        # 页签靠左、更多靠右：spacer 插在「更多」之前吃满中间空白
        self._set_tab_tail_spacer(True)
        self._page_menu_btn.setFixedSize(24, 24)
        self._page_menu_btn.setVisible(not self._is_mac or len(self._tabs) > 1 or active._closable)
        self._set_page_alignment(self._page_menu_btn, Qt.Alignment())
        if not self._is_mac:
            self._layout_brand_row(False)
        available = max(0, width - (0 if self._page_menu_btn.isHidden() else 24))
        active_width = min(active.sizeHint().width(), available)
        room = available - active_width
        for btn in self._tabs.values():
            self._set_page_alignment(btn, Qt.Alignment())
            if btn is active:
                btn.setFixedWidth(active_width)
                btn.show()
            else:
                button_width = btn.sizeHint().width()
                btn.setFixedWidth(button_width)
                btn.setVisible(room >= button_width)
                room -= button_width

        layout.activate()

    def _show_page_menu(self):
        """页面弹窗：折叠/展开同一套网格，左对齐窗口、从「更多」按钮下方展开。

        折叠态也走网格（以前是行列表菜单）：46px 竖条里点开的是同一份页签
        清单，两种形态给的视觉不该是两套组件；下方放不下时翻到按钮上方，
        避免贴着屏幕底部被系统挤走。
        """
        anchor = self._page_menu_btn
        pages = list(self._tabs.values())
        panel = self._tab_container.parentWidget()
        if panel is not None and panel.layout() is not None and panel.layout().indexOf(self._tab_container) >= 0:
            host = panel
            host_width = host.width()
        else:
            host = self
            host_width = 0
        # 宽度跟侧栏：弹窗宽 = 侧栏宽（内含 6px 内缩），列数与格子宽按宽动态算
        # 左缘对齐窗口左缘、从按钮下缘向下展开（与插件扩展弹窗同一套定位：
        # 触发点与弹窗同一条竖轴，鼠标点完只往下移）
        x = host.mapToGlobal(QPoint(0, 0)).x()
        anchor_top = anchor.mapToGlobal(QPoint(0, 0)).y()
        anchor_bottom = anchor.mapToGlobal(anchor.rect().bottomLeft()).y()
        # 可用范围 = 屏幕可用区 ∩ 窗口矩形：下方不够翻到按钮上方，
        # 两侧都不够时贴边夹紧，保证弹窗不越过窗口边线
        screen = QApplication.screenAt(QPoint(x, anchor_bottom)) or QApplication.primaryScreen()
        win = self.window()
        bounds = screen.availableGeometry().intersected(QRect(win.mapToGlobal(QPoint(0, 0)), win.size()))
        margin, gap = 6, 4
        below_h = bounds.bottom() - margin - (anchor_bottom + gap)
        above_h = (anchor_top - gap) - (bounds.top() + margin)
        menu = _PageGridMenu(
            anchor,
            pages,
            self._active_id,
            on_pick=lambda tab_id: self._tabs[tab_id].clicked.emit(tab_id) if tab_id in self._tabs else None,
            on_close=lambda tab_id: self.tab_close_clicked.emit(tab_id),
            current_provider=lambda: self._active_id,
            host_width=host_width,
            max_height=max(above_h, below_h),
        )
        menu_h = menu.sizeHint().height()
        menu_w = menu.sizeHint().width()
        y = anchor_top - gap - menu_h if above_h > below_h else anchor_bottom + gap
        pos = QPoint(x, y)
        pos.setX(max(bounds.left() + margin, min(pos.x(), bounds.right() - menu_w - margin + 1)))
        pos.setY(max(bounds.top() + margin, min(pos.y(), bounds.bottom() - menu_h - margin + 1)))
        menu.exec_(pos)
        menu.deleteLater()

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
        if self.sidebar_pages:
            self._fit_sidebar_pages()
        self.sync_tab_hover()
        # 布局平移（resize / 增删 tab / 居中平衡）后把胶囊钉到当前 active tab
        if self._active_id in self._tabs and not self._tabs[self._active_id].isHidden():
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
        from ..utils.theme_manager import theme_manager

        light = theme_manager.is_light_theme()
        c = QColor(250, 251, 252) if light else QColor(14, 16, 20)
        c.setAlphaF(0.60 if light else 0.58)
        return c

    def _scrim_needed(self) -> bool:
        """标题栏是否真需要雾化底抬对比度。

        雾化底的职责是让叠在壁纸上的标题栏文字/页签在逆色壁纸下仍可读。
        非 mac 主窗（sidebar_pages）里页签已整个移进左侧栏，标题栏只占右上角
        窗口按钮那一窄条，里面没有任何文字；再铺一层深渐变只会在按钮区留下
        一块比周围内容区更暗的色带（深色主题实测按钮区 (24,30,30) vs 同级
        左外侧 (55,68,58)，坐标对照见 tmp 探针）。mac 主窗与旧式布局的标题栏
        里仍有文字，保持绘制。
        """
        if getattr(self, "_fullwindow_mode", False):
            return False  # 整窗设置页：标题栏透明，不铺雾化底
        if self._minimal:
            return False  # 插件独立弹窗无壁纸，避免整条发灰
        if self.sidebar_pages and not self._is_mac:
            return False
        return True

    def paintEvent(self, e) -> None:
        """在子控件之下铺一层纵向渐变雾化底。

        标题栏自身透明、直接叠在窗口壁纸上；前景色只跟主题明暗走，壁纸局部
        亮暗与主题相反时（浅色主题 + 深色天空）对比度会跌到 1:1 附近。父 widget
        先于子控件绘制，这层雾天然垫在 tab 文字/图标之下，不改变壁纸层逻辑。

        是否需要雾层由 ``_scrim_needed`` 判定：只剩窗口按钮的窄条不画。
        """
        super().paintEvent(e)
        if not self._scrim_needed():
            return
        rect = self._scrim_rect()
        if rect.isEmpty():
            return
        base = self._scrim_base_color()
        grad = QLinearGradient(0, 0, 0, self.height())
        for pos, factor in self.SCRIM_ALPHA_STOPS:
            c = QColor(base)
            c.setAlphaF(min(1.0, base.alphaF() * factor))
            grad.setColorAt(pos, c)
        painter = QPainter(self)
        painter.fillRect(rect, grad)
        painter.end()

    def _scrim_rect(self) -> QRect:
        """雾化层的覆盖范围（标题栏本地坐标）。

        mac 主窗的标题栏铺满整宽，但左段（交通灯、折叠钮）没有任何需要底衬
        的文字；整宽铺雾会在侧栏顶部压出一条比卡片更暗的色带（深色主题实测
        侧栏顶 (33,31,29) vs 其下 (60,48,38)）。雾层改从内容区左缘起画；
        侧栏收起时内容区左缘退到折叠钮左侧，还须让过按钮，
        否则钮周围留一块暗底。
        """
        rect = self.rect()
        if not (self._is_mac and self.sidebar_pages):
            return rect
        self._bind_scrim_frame()
        frame = self._scrim_frame
        if frame is None:
            return QRect()
        try:
            left = self.mapFromGlobal(
                QPoint(frame.mapToGlobal(QPoint(frame.width(), 0)).x(), 0)
            ).x()
            btn = self._sidebar_btn
            if btn is not None and not btn.isHidden():
                # 侧栏收起时会话标题行也从折叠钮右侧起排（TitleBarModule
                # _sync_top_pad），雾层对齐同一左缘（+8 同其安全距）
                left = max(
                    left,
                    self.mapFromGlobal(
                        QPoint(btn.mapToGlobal(QPoint(btn.width(), 0)).x(), 0)
                    ).x()
                    + 8,
                )
        except RuntimeError:
            return QRect()
        return rect.adjusted(max(0, min(left, rect.width())), 0, 0, 0)

    def _bind_scrim_frame(self) -> None:
        """绑定宿主 #tabFrame 的 resize：侧栏开合会改其右缘，雾层须跟着重绘。"""
        if not (self._is_mac and self.sidebar_pages):
            return
        frame = getattr(self.window(), "_tab_frame", None)
        if frame is None or frame is self._scrim_frame:
            return
        if self._scrim_frame is not None:
            try:
                self._scrim_frame.removeEventFilter(self)
            except RuntimeError:
                pass
        frame.installEventFilter(self)
        self._scrim_frame = frame

    def _refresh_scrim_bounds(self) -> None:
        self._bind_scrim_frame()
        self.update()

    def refresh_style(self) -> None:
        """主题切换后刷新样式（Colors.refresh() 由调用方先执行）"""
        for b in self._tabs.values():
            b.refresh_style()
        self._indicator_ctl.indicator.update()  # 胶囊色实时取 token，主题切换后触发重绘即可
        # 托盘是自绘层：主题换了只需重绘（颜色在 paintEvent 里实时取 token）
        self._tab_container.setStyleSheet("")
        self._tab_container.update()
        icon_button_style = get_icon_button_style()
        self._apply_sidebar_toggle_state()
        self._workbench_btn.setIcon(_panel_toggle_icon(right=True, expanded=self._workbench_expanded))
        focus = f"QPushButton:focus {{ border: 1px solid {Colors.BORDER_ACCENT}; }}" if self._is_mac else ""
        self._workbench_btn.setStyleSheet(icon_button_style + focus)
        self._style_workbench_full_button()
        self._apply_brand_style()
        if self.sidebar_pages:
            self._page_menu_btn.setStyleSheet(icon_button_style)
        # 36×38 的命中区域内绘制 30×28 的圆角底，与侧栏开关对齐。
        window_button_style = icon_button_style + "QPushButton { margin: 5px 3px; }"
        for button in (self.minBtn, self.maxBtn):
            button.setStyleSheet(window_button_style)
        # 关闭按钮保留 Windows 习惯：hover 系统红 + pressed 浅红（与主题无关）。
        # 追加后再声明 hover/pressed 覆盖 icon_button_style 的通用灰底。
        self.closeBtn.setStyleSheet(
            window_button_style
            + """
        QPushButton:hover { background: #E81123; }
        QPushButton:pressed { background: #F1707A; }
        """
        )
        # 精简模式标题样式随主题刷新
        if self._minimal:
            self._apply_plugin_title_style()
        # 品牌（DriFox + 版本号）已按极简要求移除，顶栏只留功能控件。
        # 雾化底色实时取 token / 主题明暗，切换主题后主动重绘一次
        self.update()

    # ── 内部 ──

    def _sync_chat_page_hint(self) -> None:
        if not self.sidebar_pages:
            return
        from .tab_manager_window import CHAT_TAB_ID

        button = self._tabs.get(CHAT_TAB_ID)
        if button is None:
            return
        action = "展开会话列表" if self._sidebar_toggle_collapsed and self._active_id == CHAT_TAB_ID else ""
        if action != button.accessibleDescription():
            button.setAccessibleDescription(action)
            name = button.accessibleName()
            button.setToolTip(f"{name}（{action}）" if action else name)

    def _on_tab_clicked(self, tab_id: str) -> None:
        # 折叠后再次点当前的「编码」图标，直接回到会话列表。切换页面和
        # 程序同步选中态不展开。
        if self.sidebar_pages and self._sidebar_toggle_collapsed and tab_id == self._active_id:
            from .tab_manager_window import CHAT_TAB_ID

            if tab_id == CHAT_TAB_ID:
                self.sidebar_toggle_requested.emit()
        self.set_active_tab(tab_id)
        self.tab_clicked.emit(tab_id)
