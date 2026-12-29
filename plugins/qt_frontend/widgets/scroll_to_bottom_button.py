# -*- coding: utf-8 -*-
"""「回到底部」浮动图标按钮

滚动守卫（MainWidget._should_follow_bottom）变强之后，用户上滚阅读历史时不会被
流式输出强行拽回，但也就失去了「新内容到了」的感知。这个按钮就是补偿：
视口离开底部超过阈值时浮出，点击恢复底部跟随并滚到底。

设计取舍：
- **浮动浮层**，不占静态布局空间（与 QUESTION 卡片 / 输入区按钮的视觉语言一致）。
- 圆形图标按钮，**不带文字**：图标本体已经表达「向下到底」，加文字反而让浮层变宽、
  遮挡消息。语义靠 tooltip 兜底。
- **图标资源走项目统一机制**：`icons/scroll_to_bottom.svg`（深色主题，白色填充）+
  `icons/light/scroll_to_bottom.svg`（浅色主题，`#333333`），由
  `generate_icon_qrc.py` 自动生成浅色变体，qrc 编译进 `plugins/foundation/utils/icons_*.py`。
  加载顺序见 `_load_theme_icon()`：qrc → 源码树文件 → 内联 SVG 按主题着色（兜底）。
- 以滚动区的实际阅读范围为锚点，避开底部输入框及补全、状态卡片。
- 事件过滤父级与锚点的 Resize/Move/Show 来重定位，不引入额外定时器。
"""

from typing import Optional

import weakref
from pathlib import Path

from PyQt5.QtCore import QByteArray, QEvent, QFile, QPropertyAnimation, QRectF, QSize, Qt, QTimer
from PyQt5.QtGui import QIcon, QPainter, QPen, QPixmap
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import QGraphicsOpacityEffect, QPushButton

from ..utils.design_tokens import Animations, Colors, qcolor_from_token
from ..utils.motion import retarget
from ..utils.theme_manager import theme_manager
from .composer_buttons import HoverMotion

# qrc 编译产物：**导入即注册资源**。主程序链路只 import 了深色 icons_rc，
# 浅色 icons_light_rc 从未被引入（见 markdown_block_viewer.py 的同款补齐），
# 不在这里补一次，`:/icons_light/...` 会全部解析失败。
try:
    from ..utils import icons_light_rc as _icons_light_rc  # noqa: F401
    from ..utils import icons_rc as _icons_rc  # noqa: F401
except Exception:  # noqa: BLE001
    pass

# 圆形按钮直径（px）
_BUTTON_SIZE = 32
_MARGIN_RIGHT = 20  # 距 chat_scroll_area 右边缘
_MARGIN_BOTTOM = 14  # 距 chat_scroll_area 下边缘
_ICON_SIZE = 18

# 浮出/隐藏淡入淡出时长：走全局动效 token（进入 ENTER_MS / 离场 EXIT_MS）
_FADE_IN_MS = Animations.ENTER_MS
_FADE_OUT_MS = Animations.EXIT_MS

# 图标资源名（qrc 前缀 / 源码树相对路径共用同一个文件名）
_ICON_DARK_REL = "icons/scroll_to_bottom.svg"
_ICON_LIGHT_REL = "icons/light/scroll_to_bottom.svg"
_ICON_DARK_QRC = ":/icons/scroll_to_bottom.svg"
_ICON_LIGHT_QRC = ":/icons_light/scroll_to_bottom.svg"


def _load_theme_icon(is_light: bool) -> QIcon:
    """按主题取「回到底部」图标。

    三级回退，越靠前越"正统"：
    1. **qrc**（`:/icons/...` 深色 / `:/icons_light/...` 浅色）—— 项目统一机制，
       打包后唯一可用路径；浅色变体由 `generate_icon_qrc.py` 自动生成。
    2. **源码树文件** —— qrc 尚未重新编译时的开发态兜底。
    3. **内联 SVG 按主题着色** —— 图标文件整体缺失时仍不至于空白。

    Args:
        is_light: 当前是否浅色主题
    """
    qrc_path = _ICON_LIGHT_QRC if is_light else _ICON_DARK_QRC
    file_rel = _ICON_LIGHT_REL if is_light else _ICON_DARK_REL
    candidates = []
    # 1) qrc：只有资源确实注册进去了才加入候选，否则 QIcon 会拿到空图标
    if QFile.exists(qrc_path):
        candidates.append(qrc_path)
    # 2) 源码树
    try:
        root = Path(__file__).resolve().parents[3]
        candidates.append(str(root / file_rel))
    except Exception:  # noqa: BLE001
        pass
    for path in candidates:
        try:
            icon = QIcon(path)
            if not icon.isNull():
                return icon
        except Exception:  # noqa: BLE001
            continue
    # 3) 内联 SVG 兜底
    return _build_icon(Colors.TEXT_PRIMARY)


def _build_icon(color: str, size: int = _ICON_SIZE) -> QIcon:
    """按给定颜色把内联 SVG 渲染成 QIcon（资源缺失时的兜底路径）

    QSvgRenderer 不支持 CSS 的 currentColor，只能把颜色烧进 fill。
    """
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'width="{size}" height="{size}">'
        f'<path d="M12 3v12m-5-5 5 5 5-5M5 21h14" fill="none" stroke="{color}" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        renderer.render(painter)
    finally:
        painter.end()
    return QIcon(pixmap)


# EV_THEME_CHANGED 在全局配色更新后发出。
# ⚠️ UIEventBus.subscribe 持有回调的**强引用**，直接传 self._apply_style 会让
# 按钮永远不被回收（父窗口销毁后仍滞留）。因此这里用模块级 WeakSet 登记实例，
# 只订阅一次模块级函数。
_BUTTONS: "weakref.WeakSet" = weakref.WeakSet()
_theme_subscribed = False


def _on_theme_changed_event(payload):
    """EV_THEME_CHANGED 回调：把刷新分发给所有存活的按钮"""
    for btn in list(_BUTTONS):
        try:
            btn.refresh_theme()
        except Exception:  # noqa: BLE001
            pass


def _ensure_theme_subscription():
    """订阅主题切换事件（幂等，只在第一个按钮创建时真正执行一次）"""
    global _theme_subscribed
    if _theme_subscribed:
        return
    try:
        from ..dependencies import base_events, event_bus

        event_bus().subscribe(base_events.EV_THEME_CHANGED, _on_theme_changed_event)
        _theme_subscribed = True
    except Exception:  # noqa: BLE001
        pass


class ScrollToBottomButton(QPushButton):
    """浮在对话区右下角的「回到底部」圆形图标按钮

    Args:
        parent: 宿主窗口（OpenAIChatToolWindow），按钮作为其子 widget 浮在上层
        anchor: 定位锚点，即 chat_scroll_area
        on_click: 点击回调（由宿主提供：恢复跟随 + 滚到底）
    """

    def __init__(self, parent=None, anchor=None, on_click=None):
        super().__init__(parent)
        self._hover = HoverMotion(self)
        self._anchor = anchor
        self._on_click_cb = on_click
        self._visible_pref = False  # 宿主要求的显示状态（实际显示还要看有无可滚内容）
        self._style_sig = None  # 已应用样式的主题签名（用于跳过重复刷新）
        self._fade_anim: Optional[QPropertyAnimation] = None
        self._fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._fade_target = 0.0
        self._position = 0

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setObjectName("scrollToBottomButton")
        self.setToolTip("回到底部")
        self.setAccessibleName("回到底部")
        self.setFixedSize(_BUTTON_SIZE, _BUTTON_SIZE)
        self.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        if on_click is not None:
            self.clicked.connect(on_click)

        self.refresh_theme = self._apply_style
        try:
            _BUTTONS.add(self)
            _ensure_theme_subscription()
        except Exception:  # noqa: BLE001
            pass

        self._apply_style()
        self.hide()

        # 父级 / 锚点尺寸变化时重定位（不引入额外定时器）
        if parent is not None:
            parent.installEventFilter(self)
        if anchor is not None:
            anchor.installEventFilter(self)

    # ── 样式 ──────────────────────────────────────────────────
    def _apply_style(self, force: bool = False):
        """按当前主题重刷按钮样式与图标（签名未变则跳过，避免重复渲染 SVG）

        Args:
            force: 忽略签名强制重刷（一般不用；签名已覆盖主题 id + 全部用到的颜色）
        """
        light = theme_manager.is_light_theme()
        # 签名 = 主题 id + 本方法实际读取的全部颜色 token —— 任一变化都必然重刷
        sig = (
            theme_manager.get_current_theme_id(),
            light,
            Colors.CARD_BG,
            Colors.BORDER,
            Colors.TEXT_PRIMARY,
        )
        if not force and sig == self._style_sig:
            return
        self._style_sig = sig

        # 鼠标经过时仍保留实底，否则背后的文字会透过按钮干扰箭头。
        self.setStyleSheet(
            f"QPushButton#scrollToBottomButton {{ background-color: {Colors.CARD_BG.format(alpha=255)}; "
            f"border: 1px solid {Colors.BORDER}; border-radius: {_BUTTON_SIZE // 2}px; padding: 0px; }}"
        )
        # 图标走 icons/ + icons/light/ 两套资源，按主题选（内部还有两级回退）
        self.setIcon(_load_theme_icon(light))

    def paintEvent(self, a0):
        super().paintEvent(a0)
        progress = self._hover.progress
        # 全高会话在悬停时展示阅读进度，静置时保留简洁的向下箭头。
        floating = getattr(self.parentWidget(), "_chat_viewport", None) is not None
        if (floating or not self._position) and progress <= 0 and not self.isDown():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        tint = qcolor_from_token(Colors.TEXT_ACCENT)
        if progress or self.isDown():
            tint.setAlpha(round(24 * progress) + (18 if self.isDown() else 0))
            painter.setBrush(tint)
            tint.setAlpha(round(108 * progress) + (36 if self.isDown() else 0))
            painter.setPen(QPen(tint, 1))
            painter.drawEllipse(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))
        if self._position:
            # 从正上方顺时针标出视口下沿，圆弧只跟随滚动，不追赶鼠标。
            tint.setAlpha(round(168 + 72 * progress))
            painter.setPen(QPen(tint, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            arc = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
            painter.drawArc(arc, 90 * 16, -round(360 * 16 * self._position / 100))
        painter.end()

    # ── 定位 ──────────────────────────────────────────────────
    def eventFilter(self, a0, a1):
        if (
            not self.isHidden()
            and a1 is not None
            and a1.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show)
        ):
            self._reposition()
        return False  # 不消费事件，宿主自身的 eventFilter 照常工作

    def _reposition(self):
        """把自己摆到锚点右下角"""
        anchor = self._anchor
        if anchor is None:
            return
        try:
            geo = anchor.geometry()
            view = getattr(self.parentWidget(), "_chat_viewport", None)
            x = geo.right() - self.width() - (11 if view else _MARGIN_RIGHT)
            y = geo.bottom() - getattr(view, "bottom", 0) - self.height() - (9 if view else _MARGIN_BOTTOM)
            self.move(max(0, x), max(0, y))
            self.raise_()
        except RuntimeError:
            pass

    # ── 显隐 ──────────────────────────────────────────────────
    def showEvent(self, a0):
        """浮出前按当前主题校准样式（第二道保险）

        按钮大部分时间是隐藏的（只在离底时浮出），主题切换事件虽然也会刷，
        但这里再补一道：签名未变时 `_apply_style` 直接 return，几乎零成本。
        """
        self._apply_style()
        super().showEvent(a0)

    def watch_scrollbar(self, refresh):
        """手动滚动立即反馈。仅高度变化时，给贴底补偿留一帧再读最终位置。"""
        if self._anchor is None:
            return
        bar = self._anchor.verticalScrollBar()
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(24)
        self._settle.timeout.connect(refresh)
        bar.valueChanged.connect(self._settle.stop)
        bar.valueChanged.connect(refresh)
        bar.rangeChanged.connect(self._queue_range_refresh)

    def _queue_range_refresh(self):
        # 连续上报不能反复重置期限，否则真正离底时按钮可能一直不出现。
        if not self._settle.isActive():
            self._settle.start()

    def set_visible_pref(self, visible: bool):
        """宿主调用：请求显示/隐藏

        实际可见性还要叠加「锚点确实有可滚内容」这一条件 —— 内容不足一屏时
        按钮没有意义，浮在那里反而碍事。
        """
        self._visible_pref = bool(visible)
        self._sync_visibility()

    def _sync_visibility(self):
        should_show = self._visible_pref and self._sync_position()
        target = 1.0 if should_show else 0.0
        if self._fade_target == target:
            return
        if should_show:
            self._reposition()
            self.show()
            self._fade_to(1.0, _FADE_IN_MS)
        else:
            self._fade_to(0.0, _FADE_OUT_MS)

    def _fade_to(self, target: float, duration: int):
        """淡入/淡出到目标透明度（复用动画对象；中途反向时从当前值续接）"""
        previous = self._fade_target
        self._fade_target = target
        if self._fade_anim is not None:
            self._fade_anim.stop()
        if not Animations.motion_enabled():
            if self._fade_effect is not None:
                self._fade_effect.setOpacity(target)
            self.setVisible(target > 0.0)
            return
        if self._fade_effect is None:
            self._fade_effect = QGraphicsOpacityEffect(self)
            self._fade_effect.setOpacity(previous)
            self.setGraphicsEffect(self._fade_effect)
        if self._fade_anim is None:
            self._fade_anim = QPropertyAnimation(self._fade_effect, b"opacity", self)
        start = self._fade_effect.opacity()
        if not retarget(
            self._fade_anim,
            start,
            target,
            duration=round(duration * abs(target - start)),
            curve=Animations.EASE_ENTER if target else Animations.EASE_EXIT,
            epsilon=1 / 255,
            on_finished=self._on_fade_done,
        ):
            self._fade_effect.setOpacity(target)
            self._on_fade_done()

    def _on_fade_done(self):
        # 淡出完成才真正隐藏；若动画期间宿主又请求显示（_fade_target 反向），跳过
        if self._fade_target <= 0.0:
            self.hide()

    def _sync_position(self) -> bool:
        """只在离底时采样，按百分比合并同一像素附近的绘制。"""
        if self._anchor is None:
            return False
        try:
            bar = self._anchor.verticalScrollBar()
            if bar is None:
                return False
            span = bar.maximum() - bar.minimum()
            if span <= 0:
                return False
            page = max(0, bar.pageStep())
            position = round(100 * (bar.value() - bar.minimum() + page) / (span + page))
        except RuntimeError:
            return False
        if self._position != position:
            self._position = position
            self.update()
        return True
