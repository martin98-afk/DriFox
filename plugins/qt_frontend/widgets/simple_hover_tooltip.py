# -*- coding: utf-8 -*-
"""
轻量级 hover tooltip — 自绘主题色气泡，定位在目标正上方。

完全绕过 Qt 原生 QToolTip 的样式表/调色板体系，
颜色由 DriFox 主题 YAML 直接控制，亮/暗主题下表现一致。

系统集成：
  - 模块加载时自动 monkey-patch QWidget.setToolTip，任意 widget.setToolTip("xxx")
    调用都会自动安装自绘 hover tooltip，无需额外步骤。
  - 直接调用 QToolTip.showText() 的代码不受影响（如图表插件），仍显示原生 tooltip。
  - 如需要为尚无 toolTip 的 widget 安装，可显式调用 install_hover_tooltip()。

用法：
    from plugins.qt_frontend.widgets.simple_hover_tooltip import install_hover_tooltip

    btn = TransparentToolButton(...)
    install_hover_tooltip(btn, "发送消息")

    # 主题切换时：
    from plugins.qt_frontend.widgets.simple_hover_tooltip import refresh_all_tooltips
    refresh_all_tooltips()
"""

from typing import Optional

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation
from PyQt5.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QImage,
    QImageReader,
    QPainter,
    QPixmap,
)
from PyQt5.QtWidgets import QApplication, QWidget

from ..utils.design_tokens import Animations, ControlMetrics
from ..utils.motion import retarget

# ── 泄漏修复（6a）：_filters 缓存改弱值字典 ──
# filter 实例由 widget.installEventFilter 以 parent 链持有（widget 销毁即释放），
# 模块级 dict 强引用会让 filter 在 widget 销毁后仍残留 → 窗口对象树无法回收。
# WeakValueDictionary：值（filter）被回收时条目自动消失，id 复用自然重新安装。
import weakref


# ── 自动拦截所有 QWidget.setToolTip，统一接入自绘 tooltip ──
# 只要某处调用了 setToolTip("xxx")，自动为该 widget 安装 _HoverTooltipFilter。
# 使自定义 tooltip 覆盖所有系统内部 widget，无需逐个改调用处。

_original_setToolTip = QWidget.setToolTip
_patching_setToolTip: bool = False
_SKIP_TOOLTIP_TYPES = None


def _get_skip_tooltip_types():
    """懒加载跳过类型，避免模块加载时 QWidget 子类还未准备就绪。

    只跳过滚动区（QAbstractScrollArea 已覆盖 QTextEdit）：滚动时内容变化而
    光标可能仍在控件 rect 内，自绘 tooltip 会残留旧提示。普通输入框的提示是
    静态说明，统一走自绘规范，否则会落回原生 QToolTip（无圆角/内边距，
    与按钮、标签的提示样式不一致）。
    """
    global _SKIP_TOOLTIP_TYPES
    if _SKIP_TOOLTIP_TYPES is None:
        from PyQt5.QtWidgets import QAbstractScrollArea

        _SKIP_TOOLTIP_TYPES = (QAbstractScrollArea,)
    return _SKIP_TOOLTIP_TYPES


def _patched_setToolTip(self, text):
    """Monkey-patch: setToolTip 时自动安装自定义 hover tooltip。"""
    global _patching_setToolTip
    _original_setToolTip(self, text)
    if _patching_setToolTip:
        return
    if text and id(self) not in _filters:
        if isinstance(self, _get_skip_tooltip_types()):
            return
        _patching_setToolTip = True
        try:
            install_hover_tooltip(self)
        finally:
            _patching_setToolTip = False


setattr(QWidget, "setToolTip", _patched_setToolTip)


# ── helpers ─────────────────────────────────────────────


def _hex_to_qcolor(value: str, fallback: str = "#212126") -> QColor:
    """将颜色字符串 (#rrggbb / #aarrggbb / rgba() / rgb()) 解析为 QColor。"""
    import re

    s = str(value or "").strip()
    try:
        if s.startswith("#"):
            return QColor(s)
        # rgba(255, 255, 255, 252) / rgb(22, 30, 45)
        m = re.match(r"rgba?\s*\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)", s)
        if m:
            r, g, b = int(float(m.group(1))), int(float(m.group(2))), int(float(m.group(3)))
            a_raw = m.group(4)
            if a_raw is not None:
                av = float(a_raw)
                a = int(round(av * 255)) if av <= 1 else int(round(av))
            else:
                a = 255
            return QColor(
                max(0, min(255, r)),
                max(0, min(255, g)),
                max(0, min(255, b)),
                max(0, min(255, a)),
            )
        return QColor(s)
    except Exception:
        return QColor(fallback)


def _get_tooltip_theme() -> dict:
    """从当前主题读取 tooltip 颜色。"""
    try:
        from ..utils.design_tokens import current_theme

        theme = current_theme()
    except Exception:
        theme = {}
    return {
        "bg": theme.get("card_bg_solid", "rgba(30, 30, 32, 250)"),
        "tc": theme.get("text_primary", "#ffffff"),
        "border": theme.get("border", "#3d3d3d"),
    }


def _max_tip_text_width() -> int:
    """tooltip 单行文本最大宽度：取当前主窗口宽度，拿不到则兜底屏幕宽 1/3。"""
    w = QApplication.activeWindow()
    if w is not None and w.width() >= 200:
        return w.width() - 24  # 留少量余量，避免 tooltip 贴满窗口宽
    screen = QApplication.primaryScreen()
    if screen is not None:
        return max(240, screen.availableGeometry().width() // 3)
    return 360


def _get_tooltip_font() -> QFont:
    """获取 tooltip 字体（跟随用户设置）。"""
    try:
        from ..utils.design_tokens import _get_global_font, scale_font_size

        family = _get_global_font()
        size = scale_font_size(11)
    except Exception:
        family = "Microsoft YaHei"
        size = 13
    f = QFont(family, size)
    return f


# ── 全局注册表（用于主题切换时刷新） ───────────────────

_tooltip_instances: list = []  # weak refs would be better, but simple list for now
# 🛡️ 泄漏修复（B7）：防御上限——超过则先 prune 死实例再淘汰最旧实例。
# 用弱引用不可行：tooltip 是顶层 widget（无 parent），_tooltip_instances 是
# 唯一强引用持有者；弱引用会导致 tooltip 创建后立即被 GC → 崩溃/不可见。
# 因此保持强引用 List + 自注销（destroyed 信号）+ 防御上限双保险。
_MAX_TOOLTIP_INSTANCES = 256


def _prune_dead_tooltips():
    """清理注册表中已销毁（sip.isdeleted）的 tooltip 实例。"""
    alive = []
    for tt in _tooltip_instances:
        try:
            if tt is None or sip.isdeleted(tt):
                continue
            alive.append(tt)
        except RuntimeError:
            continue
    _tooltip_instances[:] = alive


def refresh_all_tooltips():
    """主题/字体切换时刷新所有已注册 tooltip 的样式。"""
    _prune_dead_tooltips()
    for tt in _tooltip_instances:
        try:
            if tt.isVisible():
                tt._refresh_theme()
            else:
                tt._theme_dirty = True
        except Exception:
            pass


# ── Tooltip 控件 ────────────────────────────────────────


class SimpleHoverTooltip(QWidget):
    """轻量级悬浮 tooltip 气泡。

    - 自绘圆角实底 + 边框
    - 主题色由 current_theme() 驱动
    - 显示在目标 widget 正上方（水平居中）
    """

    _gap: int = 4  # 与目标控件的间距
    _TEXT_GAP: int = 4  # 图像预览模式下图与文本的间距

    def __init__(self, parent=None, transient=False):
        super().__init__(
            parent,
            Qt.WindowFlags(Qt.WindowType.ToolTip)
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._text: str = ""
        self._width_limit = None
        self._pixmap: Optional[QPixmap] = None  # 非空：图像预览模式（图上文本下）
        self._bg: QColor = QColor(33, 33, 38, 250)
        self._tc: QColor = QColor("#ffffff")
        self._border: QColor = QColor("#3d3d3d")
        self._font: QFont = _get_tooltip_font()
        self._padding_h: int = 8
        self._padding_v: int = 4
        self._border_radius = ControlMetrics.RADIUS
        self._theme_dirty = False
        self._opacity = 1.0
        self._fade: Optional[QVariantAnimation] = None
        self._wrap_w: Optional[int] = None  # 非空表示文本已超限折行，值为折行宽度

        # 🛡️ 残留修复（R3）：自动收起守卫下沉到窗口自身。此前守卫只存在于
        # _HoverTooltipFilter（guard 轮询），直接实例化本类的用法（插件生态
        # 模仿 conversation_node_preview 的 mouseMove+show 模式、
        # show_immediate_tooltip）零兜底：应用失焦（Windows 不合成 mouse
        # leave，切回也不触发 Enter/Leave 翻转）、模态弹窗阻塞
        # （WindowBlocked 不发 Leave）等场景下气泡永久残留屏幕。
        # 所有显示路径共用此处的 120ms 看护，过滤器无需再创建轮询计时器。
        self._anchor_ref: Optional["weakref.ref"] = None
        self._selfguard = QTimer(self)
        self._selfguard.setSingleShot(False)
        self._selfguard.setInterval(120)
        self._selfguard.timeout.connect(self._self_guard_check)

        self._refresh_theme()
        if not transient:
            # 🛡️ 泄漏修复（B7）：注册前先清理死实例，防止注册表只增不减；
            # 超过防御上限时淘汰最旧实例（deleteLater），保证注册表有界。
            _prune_dead_tooltips()
            if len(_tooltip_instances) >= _MAX_TOOLTIP_INSTANCES:
                try:
                    oldest = _tooltip_instances.pop(0)
                    if oldest is not None:
                        oldest.deleteLater()
                except RuntimeError, IndexError:
                    pass
            _tooltip_instances.append(self)
            # 自注销：destroyed 信号在 deleteLater + sendPostedEvents 后
            # 可靠触发，实例销毁时自动从全局注册表移除。
            self.destroyed.connect(lambda *_: self._unregister_from_global())

    def _unregister_from_global(self):
        """从全局注册表移除自身（destroyed 信号回调）。"""
        try:
            _tooltip_instances.remove(self)
        except ValueError:
            pass

    def _refresh_theme(self):
        """从当前主题刷新颜色。"""
        t = _get_tooltip_theme()
        self._bg = _hex_to_qcolor(t["bg"])
        self._tc = _hex_to_qcolor(t["tc"])
        self._border = _hex_to_qcolor(t["border"])
        font = _get_tooltip_font()
        changed = font != self._font
        self._font = font
        self._theme_dirty = False
        if changed and (self._text or self._pixmap is not None):
            self._recalc_size()
        self.update()

    def set_text(self, text: str):
        """设置显示文本并重算尺寸（清除可能残留的图像预览）。"""
        if self._theme_dirty:
            self._refresh_theme()
        if self._pixmap is None and self._text == text and self._width_limit == _max_tip_text_width():
            return
        self._pixmap = None
        self._text = text
        self._recalc_size()
        self.update()

    def set_pixmap(self, pixmap: Optional[QPixmap], text: str):
        """设置图像预览 + 文本并重算尺寸（pixmap 无效时回退纯文本）。"""
        if self._theme_dirty:
            self._refresh_theme()
        if pixmap is not None and not pixmap.isNull():
            self._pixmap = pixmap
        else:
            self._pixmap = None
        self._text = text
        self._recalc_size()
        self.update()

    def _recalc_size(self):
        """根据文本（支持多行 \\n）/ 图像预览 + padding 计算 widget 尺寸。"""
        fm = QFontMetrics(self._font)
        lines = self._text.split("\n") if self._text else [""]
        max_w = max((fm.horizontalAdvance(line) for line in lines), default=0)
        self._width_limit = limit = _max_tip_text_width()
        self._wrap_w = limit if max_w > limit else None
        if self._wrap_w:
            # 长文件路径也能在没有空格的位置换行，绘制和测量使用相同规则。
            text_h = fm.boundingRect(QRect(0, 0, limit, 0), Qt.TextFlag.TextWrapAnywhere, self._text).height()
        else:
            text_h = fm.height() + fm.lineSpacing() * (len(lines) - 1)
        w, h = min(max_w, limit), text_h
        if self._pixmap is not None:
            pm = self._pixmap
            w = max(w, round(pm.width() / pm.devicePixelRatioF()))
            h += round(pm.height() / pm.devicePixelRatioF()) + self._TEXT_GAP
        self.setFixedSize(max(w + self._padding_h * 2, 20), max(h + self._padding_v * 2, 20))

    def show_above(self, target: QWidget):
        """将 tooltip 定位到 target 正上方并显示。"""
        if not self._text:
            return
        if self._theme_dirty:
            self._refresh_theme()
        # 定位：水平居中于 target，垂直在 target 上方
        target_global = target.mapToGlobal(QPoint(0, 0))
        cx = target_global.x() + target.width() // 2
        tx = cx - self.width() // 2
        ty = target_global.y() - self.height() - self._gap

        # 屏幕边界约束
        screen = QApplication.screenAt(target_global) or target.screen() or QApplication.primaryScreen()
        if screen:
            sg = screen.geometry()
            if tx < sg.left():
                tx = sg.left() + 2
            if tx + self.width() > sg.right():
                tx = sg.right() - self.width() - 2
            if ty < sg.top():
                ty = target_global.y() + target.height() + self._gap  # 放下面

        # 预创建原生窗口句柄，再 move，避免 hide→show 时闪一帧
        self.winId()
        self.move(tx, ty)
        self._anchor_ref = weakref.ref(target)
        self.show()

    def hide_tip(self):
        """隐藏 tooltip。"""
        try:
            self.hide()
        except RuntimeError:
            pass

    def showEvent(self, a0):
        """兜底启动自看护（覆盖不经 show_above 的 move+show 用法）。"""
        if self._theme_dirty:
            self._refresh_theme()
        super().showEvent(a0)
        # 只在窗口首次可见时轻淡入，文字实时更新不重播。隐藏时立即撤掉提示。
        if Animations.motion_enabled():
            if self._fade is None:
                self._fade = QVariantAnimation(self)
                self._fade.valueChanged.connect(self._set_opacity)
            self._opacity = 0.65
            if not retarget(
                self._fade,
                self._opacity,
                1.0,
                duration=Animations.HOVER_MS,
                curve=Animations.EASE_HOVER,
                epsilon=1 / 255,
            ):
                self._opacity = 1.0
        if not self._selfguard.isActive():
            self._selfguard.start()

    def _set_opacity(self, value):
        self._opacity = value
        self.update()

    def hideEvent(self, a0):
        if self._fade is not None:
            self._fade.stop()
        self._opacity = 1.0
        self._selfguard.stop()
        super().hideEvent(a0)

    def _self_guard_check(self):
        """自看护：失焦/锚点失效/光标离开锚点时强制收起，杜绝永久残留。

        无锚点用法（跟随鼠标的 move+show 模式）只做失焦收起，光标追踪
        由调用方 mouseMoveEvent/leaveEvent 自理。
        """
        if not self.isVisible():
            self._selfguard.stop()
            return
        # 应用失焦（alt-tab 等）→ 收起（与 filter 守卫同语义）
        if QApplication.activeWindow() is None:
            self.hide_tip()
            return
        anchor = self._anchor_ref() if self._anchor_ref is not None else None
        if anchor is None:
            if self._anchor_ref is not None:
                self.hide_tip()
            return
        try:
            if not anchor.isVisible() or not anchor.rect().contains(anchor.mapFromGlobal(QCursor.pos())):
                self.hide_tip()
        except RuntimeError:
            # C++ 半析构竞态窗口：锚点已亡 → 收起
            self.hide_tip()

    # ── 自绘 ─────────────────────────────────────────

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setOpacity(self._opacity)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(self._border)
        painter.setBrush(self._bg)
        painter.drawRoundedRect(rect, self._border_radius, self._border_radius)

        pm = self._pixmap
        text_top = self._padding_v
        if pm is not None:
            dpr = pm.devicePixelRatioF()
            painter.drawPixmap(round((self.width() - pm.width() / dpr) / 2), text_top, pm)
            text_top += round(pm.height() / dpr) + self._TEXT_GAP
        if self._text:
            painter.setPen(self._tc)
            painter.setFont(self._font)
            fm = QFontMetrics(self._font)
            if self._wrap_w is not None:
                # 折行分支：与 _recalc_size 同宽度同规则，交由 Qt 折行
                text_rect = QRect(self._padding_h, text_top, self._wrap_w, self.height() - text_top - self._padding_v)
                painter.drawText(
                    text_rect,
                    Qt.AlignmentFlag.AlignLeft
                    | (Qt.AlignmentFlag.AlignTop if self._pixmap else Qt.AlignmentFlag.AlignVCenter)
                    | Qt.TextFlag.TextWrapAnywhere,
                    self._text,
                )
                return
            lines = self._text.split("\n")
            line_h = fm.lineSpacing()
            y = text_top + fm.ascent()
            for line in lines:
                painter.drawText(self._padding_h, y, line)
                y += line_h


# ── Hover 事件过滤器 ────────────────────────────────────


# 所有带提示的控件都会收到布局、绘制等高频事件。只对提示相关事件解引用目标。
_TIP_ENTER = (QEvent.Type.Enter, QEvent.Type.HoverEnter)
_TIP_LEAVE = (QEvent.Type.Leave, QEvent.Type.HoverLeave)
_TIP_HIDE = (*_TIP_LEAVE, QEvent.Type.Hide, QEvent.Type.HideToParent)
_TIP_PRESS = (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
_TIP_EVENTS = frozenset((QEvent.Type.ToolTip, QEvent.Type.ToolTipChange, *_TIP_ENTER, *_TIP_HIDE, *_TIP_PRESS))


class _HoverTooltipFilter(QObject):
    """安装在目标 widget 上的事件过滤器：hover 延迟后显示 tooltip。"""

    def __init__(self, parent: QWidget, text: str, delay_ms: int = 400):
        super().__init__(parent)
        # #33 根因修复：parent 改弱引用，断开 filter↔父 引用环（filter 是 parent 子对象，
        # 强持有 parent 会阻止父随标签关闭被回收 → per-tab 泄漏）。所有使用点需 deref + 判空。
        self._parent = weakref.ref(parent)
        self._text = text
        # 图像预览加载回调：返回 QPixmap 或 None（None/异常 → 回退纯文本 tooltip）。
        # 每次显示时调用，不缓存 —— 文件可能被外部修改，重读保证所见即所得。
        self._image_loader = None
        self._tooltip: Optional[SimpleHoverTooltip] = None
        # [PERF] 定时器懒创建：新建标签页时 batch_install_hover_tooltips 会给
        # 全窗口 200+ 控件各装一个本 filter，构造期两个 QTimer + 三个 connect
        # 实测 ~0.3ms/个（整批 10~60ms）——绝大多数控件一辈子只被 hover 几次，
        # 首帧白付这笔钱。改为首次 Enter / 首次显示时按需创建。
        self._delay_ms = delay_ms
        self._timer: Optional[QTimer] = None
        parent.installEventFilter(self)
        # 目标销毁时自动清理 tooltip
        # ⚠️ 实测（PyQt5）：self.destroyed 自连接 bound method 在 parent 析构
        # 链上不回调（PyQt 短路半析构对象的自身 bound method 连接），原 #29
        # 修复从未真正生效 → per-tab ~95 filter + 2 QTimer wrapper 残留。
        # 改挂 parent.destroyed：跨对象连接实测可靠触发，且 destroyed 在
        # children 销毁前 emit，此刻 filter 仍存活，清理安全。
        parent.destroyed.connect(self._cleanup)

    def _ensure_timer(self) -> QTimer:
        """懒创建 hover 计时器（首个 Enter 才建，见 __init__ 注释）"""
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.setSingleShot(True)
            self._timer.setInterval(self._delay_ms)
            self._timer.timeout.connect(self._on_timeout)
        return self._timer

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.stop()

    def _get_tooltip(self) -> SimpleHoverTooltip:
        if self._tooltip is None or sip.isdeleted(self._tooltip):
            self._tooltip = SimpleHoverTooltip()
        return self._tooltip

    def set_image_loader(self, loader):
        """设置图像预览加载回调（返回 QPixmap；None/异常自动回退纯文本）。"""
        self._image_loader = loader

    def refresh_visible_image(self):
        """后台预览到达时只刷新仍在显示的气泡，不重新触发悬停。"""
        tip = self._tooltip
        if tip is not None and not sip.isdeleted(tip) and tip.isVisible():
            self._on_timeout()

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if event is None or (t := event.type()) not in _TIP_EVENTS:
            return False
        # _cleanup 后 _parent 已置 None（非 weakref）；对象销毁竞态窗口内
        # 事件过滤器仍可能被再调一次 → 安全解引用，拿不到目标直接放行。
        ref = self._parent
        p = ref() if callable(ref) else None
        if p is None or obj is not p:
            return False
        if t == QEvent.Type.ToolTip:
            return True  # 拦截原生
        elif t == QEvent.Type.ToolTipChange:
            self._text = p.toolTip() or ""
            if not self._text:
                self._stop_timer()
                self._hide()
            elif self._tooltip is not None and not sip.isdeleted(self._tooltip) and self._tooltip.isVisible():
                self._on_timeout()
        elif t in _TIP_ENTER:
            tip = p.toolTip() or ""
            if tip:
                self._text = tip
                self._ensure_timer().start()
        elif t in _TIP_HIDE:
            # 🛡️ B2 修复：目标随父容器隐藏时 Qt 发 HideToParent（27）而非 Hide（18）。
            # 团队 header 按钮（关闭团队 close_btn 等）在团队关闭时随 header 容器
            # 隐藏，旧分支只捕 Hide/Leave/HoverLeave → tooltip 不隐藏 → 屏幕残留
            # "飘着的 tooltip"。补上 HideToParent 使容器隐藏即收掉 tooltip。
            #
            # 🛡️ 子控件穿越修复：鼠标从 widget 移入其子控件（如「新建对话」行的
            # 文案/三点按钮）时，widget 会收到 Leave —— 光标其实仍在 widget
            # 几何内。此处若直接隐藏，tooltip 就"显示一下又立马消失"。
            # Leave/HoverLeave 先校验光标是否仍在目标几何内：在 → 不隐藏，
            # 交由气泡自身的定时器兜底（光标真正离开 rect 才收）。
            # Hide/HideToParent（容器被隐藏）无条件收起。
            if t in _TIP_LEAVE:
                if p.isVisible():
                    local = p.mapFromGlobal(QCursor.pos())
                    if p.rect().contains(local):
                        return False
            self._stop_timer()
            self._hide()
        elif t in _TIP_PRESS:
            # 点击立即收起提示，与原生 QToolTip 保持一致。
            # 此前漏捕：点击关闭团队按钮时 tooltip 仍显示，随后团队组
            # deleteLater 销毁（close_btn 的 destroyed→_cleanup 隐藏 tooltip）
            # 与用户点击之间存在延迟窗口，若窗口 close 阻塞/事件繁忙/清理
            # 竞态 → tooltip 残留在屏幕上不消失。按下即隐藏彻底消除该窗口期。
            # 注意：此处不 return True（不拦截鼠标事件），按钮点击正常响应。
            self._stop_timer()
            self._hide()
        return False

    def _on_timeout(self):
        # 🛡️ 问题B 修复：显示气泡前校验鼠标是否仍在目标控件内——
        # 按钮 visible 切换时序（团队框 hover 显示按钮）或隐藏态几何错位
        # （DPI 缩放）下，timer 可能已启动但鼠标已不在控件上（或控件已
        # 隐藏），直接显示会出现"飘着的 tooltip"。校验失败则停表放弃。
        p = self._parent() if self._parent is not None else None
        if p is None or sip.isdeleted(p) or not p.isVisible():
            self._stop_timer()
            return
        local = p.mapFromGlobal(QCursor.pos())
        if not p.rect().contains(local):
            self._stop_timer()
            return
        self._text = p.toolTip()
        if not self._text:
            self._hide()
            return
        tt = self._get_tooltip()
        pm = None
        if self._image_loader is not None:
            try:
                pm = self._image_loader()
            except Exception:
                pm = None
        if pm is not None and not pm.isNull():
            tt.set_pixmap(pm, self._text)
        else:
            tt.set_text(self._text)
        tt.show_above(p)

    def _hide(self):
        if self._tooltip:
            try:
                self._tooltip.hide_tip()
            except RuntimeError:
                pass

    def _cleanup(self):
        # 幂等防重入：触发路径唯一（parent.destroyed），重入安全保底
        if getattr(self, "_cleaned", False):
            return
        self._cleaned = True
        p = self._parent() if self._parent is not None else None
        if p is not None:
            _filters.pop(id(p), None)
        # 销毁时断开延时显示回调。气泡自己的看护计时器由 hideEvent 停止。
        if self._timer is not None:
            try:
                self._timer.stop()
                self._timer.timeout.disconnect(self._on_timeout)
            except RuntimeError, TypeError, AttributeError:
                pass
        try:
            self._hide()
        except RuntimeError, AttributeError:
            pass
        # 🛡️ 泄漏根因修复（B7）：目标 widget 销毁时 tooltip 同步销毁。
        # 此前只 _hide() 不 deleteLater() → tooltip 永不销毁 → 全局注册表
        # _tooltip_instances 只增不减（QWidget 引用驻留）。
        if self._tooltip is not None:
            try:
                self._tooltip.deleteLater()
            except RuntimeError:
                pass
        # 方案 B 兜底：cleanup 触发即断环，避免 _parent 弱引用 / _tooltip 残留
        self._parent = None
        self._tooltip = None
        self._image_loader = None

    def refresh_theme(self):
        if self._tooltip is not None and not sip.isdeleted(self._tooltip):
            self._tooltip._refresh_theme()


# 缓存：同一 widget 不要重复安装
# 弱值字典（泄漏修复 6a）：值即 _HoverTooltipFilter 实例，由 widget 的
# installEventFilter 以 parent 链持有；widget 销毁后 filter 被释放、条目
# 自动消失，避免模块级强引用造成窗口对象树残留。
_filters: "weakref.WeakValueDictionary[int, _HoverTooltipFilter]" = weakref.WeakValueDictionary()


def get_hover_filter(widget: QWidget) -> Optional["_HoverTooltipFilter"]:
    """获取 widget 上已安装的 hover filter（供调用方后补图像预览等定制）。"""
    return _filters.get(id(widget))


#: 图像预览缩略图最大边长（px）。胶囊 tooltip 不宜过大，220 足够辨认内容。
_PREVIEW_MAX_SIDE = 220


def load_preview_image(path: str, max_side: int = _PREVIEW_MAX_SIDE) -> Optional[QImage]:
    """只读缩小后的 QImage，允许在工作线程调用。

    - QImageReader 先只读尺寸，超过 max_side 时先设目标尺寸再解码，避免大图全量解码占内存
    - autoTransform 处理 JPEG EXIF 旋转（手机拍摄的竖图不歪）
    - gif 取首帧静态图（tooltip 内不做动画）
    """
    try:
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        sz = reader.size()
        if sz.isValid() and max(sz.width(), sz.height()) > max_side:
            scale = max_side / max(sz.width(), sz.height())
            reader.setScaledSize(QSize(max(1, round(sz.width() * scale)), max(1, round(sz.height() * scale))))
        img = reader.read()
        if img is None or img.isNull():
            return None
        if max(img.width(), img.height()) > max_side:
            img = img.scaled(
                max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        return img
    except Exception:
        return None


def load_preview_pixmap(path: str, max_side: int = _PREVIEW_MAX_SIDE) -> Optional[QPixmap]:
    """主线程同步读取预览，兼容已有调用方。"""
    image = load_preview_image(path, max_side)
    return QPixmap.fromImage(image) if image is not None else None


def set_initial_hover_text(widget: QWidget, text: str):
    """供自行在 enterEvent 安装提示的控件预写原生文本，辅助技术可立即读取。"""
    _original_setToolTip(widget, text)


def install_hover_tooltip(widget: QWidget, text: str = "", delay_ms: int = 400):
    """为目标 widget 安装 hover tooltip。

    Args:
        widget: 目标控件
        text: tooltip 文本。留空则读取 widget.toolTip()
        delay_ms: 悬停延迟（毫秒），默认 400
    """
    # 有专属信息卡的控件保留无障碍文本，自动挂载与整窗补装都跳过。
    if id(widget) in _filters or widget.__dict__.get("_uses_hover_card"):
        return
    # 先登记显式时长。否则 setToolTip 会递归进入自动安装路径，丢失调用方传入的时长。
    f = _HoverTooltipFilter(widget, text or widget.toolTip() or "", delay_ms)
    _filters[id(widget)] = f
    if text:
        widget.setToolTip(text)
    return f


def batch_install_hover_tooltips(container: QWidget, delay_ms: int = 400, *, only_with_text: bool = False):
    """为容器内所有子控件安装 hover tooltip（含尚无 toolTip 的，后续动态赋值也会生效）。

    会递归遍历所有子控件，跳过已知不需要 tooltip 的控件类型。

    Args:
        container: 父容器
        delay_ms: 悬停延迟
        only_with_text: 只补装接管 setToolTip 前已有文字的控件。后续赋值会自动安装。
    """
    if sip.isdeleted(container):
        return
    skipped_types = _get_skip_tooltip_types()
    for child in container.findChildren(QWidget):
        if id(child) in _filters or isinstance(child, skipped_types):
            continue
        if only_with_text and not child.toolTip():
            continue
        install_hover_tooltip(child, delay_ms=delay_ms)


def show_immediate_tooltip(
    widget: QWidget,
    text: str,
    pos: Optional[QPoint] = None,
    duration_ms: int = 2500,
) -> SimpleHoverTooltip:
    """在 widget 附近立即显示自绘 tooltip（无悬停延迟），自动消失后清理。

    Args:
        widget: 关联的目标控件
        text: 显示文本
        pos: 屏幕坐标位置（None 则自动定位到 widget 正上方）
        duration_ms: 显示时长 ms，到期自动隐藏并清理（0=不自动隐藏）

    Returns:
        创建的 SimpleHoverTooltip 实例（外部可提前 hide/destroy）
    """
    tip = SimpleHoverTooltip(transient=True)
    tip.set_text(text)
    tip.winId()

    if pos is not None:
        # 定位到鼠标附近：水平居中于 pos，显示在其上方
        tx = pos.x() - tip.width() // 2
        ty = pos.y() - tip.height() - 8
        screen = QApplication.primaryScreen()
        if screen:
            sg = screen.geometry()
            tx = max(sg.left() + 2, min(tx, sg.right() - tip.width() - 2))
            if ty < sg.top():
                ty = pos.y() + 20
        tip.move(tx, ty)
    else:
        tip.show_above(widget)

    tip.show()

    if duration_ms > 0:

        def _cleanup():
            tip.hide()
            tip.deleteLater()

        QTimer.singleShot(duration_ms, _cleanup)

    return tip
