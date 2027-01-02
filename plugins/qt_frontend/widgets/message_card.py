# -*- coding: utf-8 -*-
"""
MessageCard - 消息卡片组件

负责渲染和显示对话消息，支持：
- Markdown 内容渲染
- 代码高亮（使用 Pygments）
- 工具调用结果显示
- 流式内容追加
- 用户/助手消息区分

消息结构：
- role: "user" | "assistant" | "system" | "tool"
- content: str | List[Dict]  # 支持多内容块
- tool_calls: List[Dict]     # 工具调用
- tool_call_id: str         # 工具结果关联 ID
"""

import base64
import math
import os
import re
import sys
import time
import weakref
from datetime import datetime
from functools import cached_property
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple

import orjson as json
import sip
from loguru import logger
from PyQt5.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    QVariantAnimation,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import (
    QColor,
    QFont,
    QImage,
    QPainter,
    QPixmap,
    QWheelEvent,
)
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..dependencies import engine_messages, session_preview, tool_arg_lines
from ..messages import content_to_markdown
from ..qt.cards import CardSeparator, SimpleCardWidget
from ..utils.appearance import get_font_family_css, get_icon
from ..utils.design_tokens import (
    Animations,
    Colors,
    _get_global_font,
    fade_in_widget,
    font_size_css,
    readable_text_on,
    scale_font_size,
    set_style_sheet_if_changed,
)
from ..utils.scroll_tuning import is_scroll_active, scroll_wheel_to
from ._bounded_caches import remember_tool_markdown
from .custom_title_bar import CustomTabButton, TabHoverSyncHost, TabIndicatorController
from .flow_layout import FlowLayout
from .height_commit_batch import SELF_WRITE_GUARD_S as _SELF_WRITE_GUARD_S
from .height_commit_batch import write_viewer_height
from .inline_disclosure import DisclosureMotion, InlinePanelSection
from .message_footer import FooterActions, UserFooterActions, UserFooterSlot, footer_font_size
from .modules.identity_header import _qcolor
from .modules.message_bubble import MessageBubble, ensure_bubble_contrast
from .render_helpers import _format_natural_preview, render_tool_block
from .simple_hover_tooltip import install_hover_tooltip, show_immediate_tooltip
from .waiting_dots import DOTS_WIDTH, PERIOD_MS, paint_waiting_dots

# 渲染管线与查看器已拆分至独立模块；此处 re-export 保持既有 import 路径兼容。
from .card_render_core import (
    AUTO_SCROLL_THRESHOLD,
    _stream_follow_js,
    DOCK_COLLAPSE_TRACK_WINDOW_S,
    FINISH_HEIGHT_ANIM_ENABLED,
    FINISH_HEIGHT_ANIM_MAX_USES,
    FINISH_HEIGHT_ANIM_MIN_DELTA,
    FINISH_HEIGHT_ANIM_MS,
    FINISH_HEIGHT_ANIM_WINDOW_S,
    FINISH_HEIGHT_TRACK_FACTOR,
    _FILE_EDIT_TOOLS_FALLBACK_TEXT,
    _MAX_CHART_PAYLOAD_B64,
    _placeholder_qss,
    _QWIDGETSIZE_MAX,
    _refresh_code_font_size,
    _RESIZE_GHOST_QSS,
    STREAM_HEIGHT_ANIM_ENABLED,
    STREAM_HEIGHT_ANIM_MIN_DELTA,
    STREAM_HEIGHT_SNAP_GAP_PX,
    STREAM_HEIGHT_DEBOUNCE_MS,
    STREAM_HEIGHT_TICK_MS,
    STREAM_HEIGHT_TRACK_BOOST,
    STREAM_HEIGHT_TRACK_EPSILON,
    STREAM_HEIGHT_TRACK_FACTOR,
    STREAM_HEIGHT_TRACK_FAR_PX,
    STREAM_HEIGHT_TRACK_MAX_FACTOR,
    _count_think_tool_prefix,
    _CHART_FENCE_OPEN_RE,
    _FENCE_MARKER_RE,
    _edit_tools,
    _extract_closed_segments,
    _extract_fenced_code,
    _extract_formulas,
    _format_elapsed,
    _format_tool_progress_badge,
    _get_formatter_cached,
    _get_lexer_cached,
    _get_plugin_fence_renderer,
    _get_think_icon_html,
    _get_think_preview,
    _think_display_text,
    _has_unclosed_chart_fence,
    _has_unclosed_registered_tag,
    _has_unclosed_think,
    _has_unclosed_think_or_tool,
    _inject_context_links,
    _inject_tag_cards,
    _inject_think_cards,
    _inject_tool_blocks,
    _is_render_fence_lang,
    _iter_think_segments,
    _last_para_break_outside_fence,
    _PARTIAL_FENCE_TAIL_RE,
    _PARTIAL_TAG_TAIL_RE,
    _plugin_fence_placeholder,
    _protect_inline_svg_blocks,
    _render_inline_tail,
    _render_markdown_to_html_cached_impl,
    _render_plugin_fence,
    _render_stable_segment,
    _render_think_block,
    _render_think_block_lightweight,
    _render_tool_block_content,
    _render_tool_streaming_block,
    _registered_tag_names_safe,
    _restore_fenced_code,
    _sanitize_incomplete_markdown,
    _tail_before_unclosed_block,
    _text_has_protocol_tag,
    _unwrap_code_blocks_with_context_links,
    _update_icon_prefix,
    _wrap_code_blocks_with_copy_button_web,
    get_markdown_instance,
    get_random_greeting,
    prewarm_lexer,
    set_pygments_style,
)
from .servo_view import chat_servo_owner
from .card_viewers import (
    CodeWebViewer,
    PlainTextViewer,
    _HEIGHT_CACHE_MAX,
    _PHYSICAL_TEXTURE_LIMIT,
    _download_and_preview,
    _fence_assets_for_skeleton,
    _logical_height_cap,
    _logical_height_cap_for_area,
    _show_image_preview,
    _theme_rerender_queue,
    extract_image_data_uris,
    plan_image_attachment_sources,
)

format_relative_time = session_preview.format_relative_time


# [T-010] 高度提交合并开关：1 = 流式/落高期走 HeightCommitBatch 帧级合并
# （同帧多次上报收敛为每帧最多一次 setFixedHeight）；**默认 0（关闭）**，
# 因为端到端收益未证实：单卡流式上报间隔通常 > 1 帧，合并不减少次数，
# 反而多一帧延迟。开启后可显式验证「同帧多卡上报」场景的收益。
def _height_commit_batch_enabled() -> bool:
    try:
        return str(os.environ.get("DRIFOX_HEIGHT_COMMIT_BATCH", "0")).strip() == "1"
    except Exception:  # noqa: BLE001
        return False


# 工具完成块 HTML 解析正则（append_tool_result 每次工具完成都会跑，预编译避免重复 compile）
_TOOL_BLOCK_INNER_RE = re.compile(r"^<div[^>]*>(.*)</div>$", re.DOTALL)
_TOOL_BLOCK_OUTER_STYLE_RE = re.compile(r'<div[^>]*\sstyle="([^"]*)"')
_TOOL_BLOCK_KEY_RE = re.compile(r'data-block-key="([^"]*)"')
_TOOL_BLOCK_BUTTON_RE = re.compile(r"<button[^>]*>(.*?)</button>", re.DOTALL)
_TOOL_COLLAPSIBLE_BODY_RE = re.compile(r'<div[^>]*class="cm-collapsible__body"[^>]*>(.*)</div>$', re.DOTALL)
_TOOL_COLLAPSIBLE_BODY_STYLE_RE = re.compile(r'<div[^>]*class="cm-collapsible__body"[^>]*style="([^"]*)"')

# 异常塌缩守卫（非流式高度通道 / resize preview 退出 / 流式收拢落地）：
# DOM 重建与工具块迁移会产生瞬时 scrollHeight 塌缩读数（常为起步 40px）。
# 目标高度 <= MAX_TARGET 且比当前矮 >= MIN_DELTA 时判为中间态，
# 首次丢弃并挂 CONFIRM_MS 复核；期间真实高度恢复会撤销，到期才落地。
_COLLAPSE_GUARD_MAX_TARGET_PX = 120
_COLLAPSE_GUARD_MIN_DELTA_PX = 200
_COLLAPSE_GUARD_CONFIRM_MS = 300
# 复核到期后的主动复测窗口：先让 viewer 重新上报真实 scrollHeight，
# 再等一小段确认；避免中间态未结束时一次性落地。
_COLLAPSE_GUARD_RECHECK_MS = 150
# 相对判据：当前高度足够大时，目标不到 1/4 也视为异常塌缩（中间态读数
# 不总是 40px，折叠/重建中间帧常在 130~180）。
_COLLAPSE_GUARD_RELATIVE_CURRENT_PX = 600
# 同值重复续期的绝对上限（3 × CONFIRM）：DOM 事务跨帧抖动可能持续数秒，
# 不设上限时真实收缩会被无限续期、永远不落地。
_COLLAPSE_GUARD_MAX_CONTINUE_S = 0.9
_COLLAPSE_GUARD_SAME_EPS_PX = 8


def _is_abnormal_collapse(target: int, current: int) -> bool:
    """目标高度是否为 DOM 中间态读数（不是真实内容收缩）。

    绝对判据覆盖「缩成一条」，相对判据覆盖中间态落在 130~180 的缝隙。
    真实大折叠（工具区收起）通常仍会保留正文高度，不会命中 1/4 判据。
    """
    if target <= _COLLAPSE_GUARD_MAX_TARGET_PX and current - target >= _COLLAPSE_GUARD_MIN_DELTA_PX:
        return True
    return current >= _COLLAPSE_GUARD_RELATIVE_CURRENT_PX and target * 4 < current


def user_bubble_target_width(container_width: int) -> int:
    """用户气泡卡片的落定目标宽度（**全链唯一口径**）。

    气泡本体由 PlainTextViewer 按内容自适应收缩（``set_width_cap`` 只是上限），
    卡片撑到 ``target`` 只是给气泡留出右侧对齐的透明区。因此这里算的是
    「气泡最多能有多宽」，不是视觉宽度本身。

    🐛 口径分裂修复（2026-10-12）：margin 曾在三处各算一份——拖拽路径用
    ``0.25``，而落定两条路径（全量宽度同步 / 滚动同步）残留 ``0.06``。松手
    瞬间卡片从 75% 跳回 94% → PlainTextViewer 按新宽重折行 → 高度变 →
    ``setFixedHeight`` → 宿主锚定补偿，一整套二次收敛，即用户报告的
    「松手后跳一下才稳定」。现收敛到本函数，调用点不得再自行算 margin。
    """
    # 4px = sync_width 的 4px 量化粒度最小可行宽；不再保 320，
    # 对话区被拖窄时气泡跟随视口收缩而不是溢出可视区。
    return max(4, int(container_width) - max(24, int(container_width * 0.25)))


def _stream_boundary_tail(block: dict, limit: int = 128) -> str:
    """只读取块末尾判定渲染边界，长回复的旧片段不参与逐次拼接。"""
    remaining = limit
    tail = []
    for part in reversed(block.get("_pend") or ()):
        suffix = part[-remaining:]
        tail.append(suffix)
        remaining -= len(suffix)
        if remaining == 0:
            break
    if remaining:
        tail.append(str(block.get("text") or "")[-remaining:])
    return "".join(reversed(tail))


class LiteIconButton(QToolButton):
    """聊天卡片高频创建的图标按钮，仅设置透明背景和悬停、按压反馈。"""

    _QSS = (
        "QToolButton{background:transparent;border:none;border-radius:5px;margin:0;padding:0;}"
        "QToolButton:hover{background:rgba(127,127,127,0.07);}"
        "QToolButton:pressed{background:rgba(127,127,127,0.11);}"
        "QToolButton:disabled{background:transparent;}"
    )

    def __init__(self, icon=None, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(16, 16))
        self.setStyleSheet(self._QSS)
        if icon is not None:
            try:
                if not icon.isNull():
                    self.setIcon(icon)
            except Exception:
                pass


_EMPTY_WELCOME_TEXT = "输入消息开始对话，按 @ 引用项目文件"
_EMPTY_WELCOME_HTML = f'<div id="welcome-sessions-root"><div class="welcome-empty">{_EMPTY_WELCOME_TEXT}</div></div>'


class _EmptyWelcomeViewer(QWidget):
    """原生首页。插件页签仍使用独立的网页渲染通道。"""

    def __init__(self, card):
        super().__init__(card)
        self._card = card
        self.setObjectName("welcomeEmptyRoot")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        outer = QVBoxLayout(self)
        # 问候语下的留白仅属于原生首页，插件页不共用这段间距。
        outer.setContentsMargins(24, 12, 24, 30)
        outer.setSpacing(0)
        outer.addStretch(5)

        from .welcome_fox import WelcomeFox

        self._icon = WelcomeFox(self)
        outer.addWidget(self._icon, 0, Qt.AlignHCenter)
        outer.addSpacing(8)

        self._title = QLabel(self)
        self._title.setObjectName("welcomeEmptyTitle")
        self._title.setAlignment(Qt.AlignCenter)
        self._title.setWordWrap(True)
        self._title.setTextFormat(Qt.PlainText)
        outer.addWidget(self._title)
        self.apply_style(card)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_content()

    def _fit_content(self):
        area = self.rect().marginsRemoved(self.layout().contentsMargins())
        width = max(1, area.width())
        title_height = self._title.heightForWidth(width)
        size = min(128, width, max(0, area.height() - title_height - 8))
        self._icon.setFixedSize(size, size)
        self._icon.setVisible(size >= 48)
        # 头像从初始化的小尺寸恢复可见时，首绘前就要完成居中，不能等下一轮 LayoutRequest。
        self.layout().activate()

    def text(self) -> str:
        """保留纯文本操作提示，视觉提示由输入框提供。"""
        return f"{self._card._welcome_greeting}\n{_EMPTY_WELCOME_TEXT}"

    def apply_style(self, card):
        Colors.refresh()
        self.setStyleSheet(f"""
            QWidget#welcomeEmptyRoot {{ background: transparent; {get_font_family_css()} }}
            QLabel#welcomeEmptyTitle {{
                color: {Colors.TEXT_PRIMARY};
                font-size: {scale_font_size(24)}px;
                font-weight: 600;
            }}
        """)
        self._icon.sync_motion()
        self._title.setText(card._welcome_greeting)
        self._fit_content()


class _SentAttachmentStrip(QWidget):
    """聊天布局右对齐时，按整行申请宽度，再按实际分配的宽度预留高度。"""

    _GAP = 6
    _MARGIN = 2
    _MIN_COLUMN_WIDTH = 120

    def __init__(self, parent):
        from .flow_layout import FlowLayout

        super().__init__(parent)
        self._flow = FlowLayout(self, spacing=self._GAP, alignment=Qt.AlignRight, margins=self._MARGIN)

    def sizeHint(self):
        # 默认 FlowLayout 首次只报一个附件宽，短正文会让整张卡片一直缩在这个宽度。
        count = self._flow.count()
        # 取控件自然宽度，避免把上次窄栏的宽度限制带到下次放大。
        width = sum(self._flow.itemAt(i).widget().sizeHint().width() for i in range(count))
        width += self._GAP * max(0, count - 1) + 2 * self._MARGIN
        return QSize(width, self.heightForWidth(self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._reflow()

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.LayoutRequest:
            # 切换字号或异步补入解码失败的图片文件名时，宽度可能没变。
            self._reflow()
        return result

    def _reflow(self):
        if not self._flow.count():
            return  # 异步解码期间保留图片栏预设高度。
        available = max(1, self.width() - 2 * self._MARGIN)
        half = (available - self._GAP) // 2
        # 窄栏在仍能读清序号和标题时保留两列。
        limit = half if half >= self._MIN_COLUMN_WIDTH and self._flow.count() > 1 else available
        for i in range(self._flow.count()):
            self._flow.itemAt(i).widget().set_width_limit(limit)
        # 外层按整个聊天区估高，可能比实际消息卡片多排一列，导致尾行被裁。
        height = self.heightForWidth(self.width())
        if height != self.minimumHeight():
            self.setFixedHeight(height)


class _WaitingIndicator(QWidget):
    """等待首字指示器：三点呼吸动画 + 「等待响应 · Ns」。

    纯 Qt 自绘，不走 WebEngine：等待期页面骨架尚未就绪，DOM 更新反而慢。
    高度固定 40px，与 viewer 最小高度对齐，首个 chunk 到达后由卡片撤下。
    """

    _HEIGHT = 40
    _DOT_LEAD = 12
    _TEXT_GAP = 13

    def __init__(self, parent=None):
        super().__init__(parent)
        self._elapsed = 0.0
        self._phase: float | None = None
        self._text_color = QColor("#888888")
        self._dot_color = QColor("#888888")
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._advance)
        self.setFixedHeight(self._HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_colors(self, text_color: str, dot_color: str) -> None:
        self._text_color = _qcolor(text_color, QColor("#888888"))
        self._dot_color = _qcolor(dot_color, QColor("#888888"))
        self.update()

    def set_elapsed(self, elapsed: float) -> None:
        self._elapsed = elapsed
        self._sync_motion()
        self.update()

    def _sync_motion(self) -> None:
        # 借用每秒更新的耗时，在滚出视口或关闭动效后停止短周期唤醒。
        active = self.isVisible() and Animations.motion_enabled() and not self.visibleRegion().isEmpty()
        if active and not self._timer.isActive():
            self._timer.start()
        elif not active:
            self._timer.stop()
            self._phase = None

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_motion()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _advance(self):
        if self.visibleRegion().isEmpty() or not Animations.motion_enabled():
            self._sync_motion()
        else:
            self._phase = time.monotonic() * 1000 / PERIOD_MS % 1
        self.update(self._DOT_LEAD - 1, self.height() // 2 - 6, DOTS_WIDTH + 2, 12)

    def paintEvent(self, event):
        painter = QPainter(self)
        cy = self.height() / 2.0
        paint_waiting_dots(painter, self._dot_color, self._DOT_LEAD, cy, self._phase)
        text_x = self._DOT_LEAD + DOTS_WIDTH + self._TEXT_GAP
        if event.rect().right() < text_x:
            painter.end()
            return
        font = QFont(_get_global_font())
        font.setPixelSize(scale_font_size(13))
        painter.setFont(font)
        fm = painter.fontMetrics()
        baseline = cy + (fm.ascent() - fm.descent()) / 2.0
        painter.setPen(self._text_color)
        painter.drawText(QPointF(text_x, baseline), "等待响应")
        timer_color = QColor(self._text_color)
        timer_color.setAlphaF(max(0.0, min(1.0, timer_color.alphaF() * 0.75)))
        painter.setPen(timer_color)
        painter.drawText(
            QPointF(text_x + fm.horizontalAdvance("等待响应") + 6, baseline),
            f"· {_format_elapsed(self._elapsed)}",
        )


class _FooterStatLabel(QLabel):
    preview = pyqtSignal()
    clicked = pyqtSignal()
    _full = ""
    _clickable = False

    _decoration = None
    _extra = 0

    def set_value(self, text, info, decoration):
        metadata = info.metadata
        self._entry = weakref.ref(info)
        extra = metadata.get("extra_width", 0)
        if self._extra != extra:
            self._extra = extra
            self.updateGeometry()
        if self._decoration != decoration:
            self._decoration = decoration
            self.update()
        clickable = callable(metadata.get("on_click"))
        if self._clickable != clickable:
            self._clickable = clickable
            self.setCursor(Qt.PointingHandCursor if clickable else Qt.ArrowCursor)
        self.enable_preview(callable(metadata.get("tooltip_factory")))
        focus = Qt.StrongFocus if self._uses_hover_card or clickable else Qt.NoFocus
        if self.focusPolicy() != focus:
            self.setFocusPolicy(focus)
            self.setObjectName("footerStatAction" if focus else "")
        full = text if metadata.get("elide") else ""
        if self._full != full:
            self._full = full
            self.setAccessibleName(text if full else "")
            self.updateGeometry()
        if full:
            text = self.fontMetrics().elidedText(full, Qt.ElideMiddle, max(18, self.width() - self._extra))
        if self.text() != text:
            self.setText(text)

    def minimumSizeHint(self):
        if self._full:
            return QSize(18 + self._extra, super().minimumSizeHint().height())
        return self.sizeHint()

    def sizeHint(self):
        hint = super().sizeHint()
        width = self.fontMetrics().horizontalAdvance(self._full) + 2 if self._full else hint.width()
        return QSize(width + self._extra, hint.height() + (5 if self._extra else 0))

    def paintEvent(self, event):
        entry = getattr(self, "_entry", None)
        info = entry() if entry else None
        paint = info.metadata.get("paint") if info else None
        if callable(paint):
            from ..utils.theme_manager import theme_manager

            painter = QPainter(self)
            try:
                paint(painter, self, self._decoration, not theme_manager.is_light_theme())
                return
            except Exception:
                logger.exception("[MessageCard] 页脚绘制失败")
            finally:
                painter.end()
        super().paintEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._full:
            self.setText(self.fontMetrics().elidedText(self._full, Qt.ElideMiddle, max(18, event.size().width() - self._extra)))

    def mousePressEvent(self, event):
        if self._clickable and event.button() == Qt.LeftButton:
            self.clicked.emit()
        else:
            super().mousePressEvent(event)

    _tip = None
    _delay = None
    _uses_hover_card = False

    def enable_preview(self, enabled):
        if enabled == self._uses_hover_card:
            return
        self._uses_hover_card = enabled
        if not enabled:
            self.dismiss()

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()
        if self._uses_hover_card and self._tip is None:
            if self._delay is None:
                self._delay = QTimer(self)
                self._delay.setSingleShot(True)
                self._delay.timeout.connect(self.preview)
            self._delay.start(260)

    def leaveEvent(self, event):
        self.dismiss()
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self.dismiss()
        super().hideEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if self._uses_hover_card and event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason):
            self.preview.emit()

    def focusOutEvent(self, event):
        self.dismiss()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self._tip is not None:
            self.dismiss()
        elif self._clickable and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
        elif self._uses_hover_card and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.preview.emit()
        else:
            super().keyPressEvent(event)

    def dismiss(self):
        if self._delay is not None:
            self._delay.stop()
        tip, self._tip = self._tip, None
        if tip is not None:
            self.window().removeEventFilter(self)
            tip.removeEventFilter(self)
            tip.hide()
            tip.deleteLater()
            self.update()

    def show_preview(self, tip):
        self.dismiss()
        self._tip = tip
        self.update()
        tip.setParent(self, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput)
        tip.setAttribute(Qt.WA_TransparentForMouseEvents)
        tip.setAttribute(Qt.WA_TranslucentBackground)
        tip.setAttribute(Qt.WA_ShowWithoutActivating)
        tip.installEventFilter(self)
        self.window().installEventFilter(self)
        tip.adjustSize()
        self._place_tip()
        tip.show()

    def eventFilter(self, obj, event):
        if obj is self._tip:
            if event.type() == QEvent.Resize:
                self._place_tip()
            elif event.type() == QEvent.Close:
                self.dismiss()
        elif event.type() in (QEvent.Move, QEvent.Resize, QEvent.WindowDeactivate):
            self.dismiss()
        return False

    def _place_tip(self):
        tip = self._tip
        pos = self.mapToGlobal(QPoint(0, 0))
        screen = QApplication.screenAt(pos) or self.screen()
        bounds = screen.availableGeometry().adjusted(6, 6, -6, -6)
        x = pos.x() + (self.width() - tip.width()) // 2
        y = pos.y() - tip.height() - 6
        if y < bounds.top():
            y = pos.y() + self.height() + 6
        tip.move(max(bounds.left(), min(x, bounds.right() - tip.width())),
                 max(bounds.top(), min(y, bounds.bottom() - tip.height())))


class _WelcomeTabHost(TabHoverSyncHost):
    """欢迎页签按实际宽度自测高度，布局变化不依赖窗口 resize。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._height_sync_timer = QTimer(self)
        self._height_sync_timer.setSingleShot(True)
        self._height_sync_timer.timeout.connect(self.sync_row_height)

    def event(self, event):
        result = super().event(event)
        # 字号、页签内容和延迟 polish 都可能只产生 LayoutRequest，
        # 而没有 Resize。等 Qt 处理完布局后合并计算一次；隐藏时不做工作。
        if event.type() in (QEvent.LayoutRequest, QEvent.Resize, QEvent.Show):
            timer = getattr(self, "_height_sync_timer", None)
            if timer is not None and not timer.isActive() and self.isVisible():
                timer.start(0)
        return result

    def sync_row_height(self):
        bar = self.layout()
        if bar is None or self.width() <= 0 or self.isHidden():
            return
        height = bar.heightForWidth(self.width())
        if height > 0 and (self.minimumHeight() != height or self.maximumHeight() != height):
            self.setFixedHeight(height)


class MessageCard(SimpleCardWidget):
    IMAGE_STRIP_MIN_HEIGHT = 86
    # 文件热重载保留旧卡片实例，兼容构造时还没有此字段的消息。
    _user_quote = None
    # 历史卡片不分配流式缓冲，切回进行中会话时可在首个 chunk 到达前读取。
    _stream_text_parts = _stream_text_acc = _stream_last_text_t = _stream_first_text_t = None
    _stream_gen_s = _last_live_stat_refresh = 0.0
    _stream_text_cursor = 0

    heightChanged = pyqtSignal(int)
    groupToggleRequested = pyqtSignal()
    deleteRequested = pyqtSignal()
    undoRequested = pyqtSignal()
    actionRequested = pyqtSignal(str, str)
    contextActionRequested = pyqtSignal(str, str)
    optionSelected = pyqtSignal(dict)
    interventionRequested = pyqtSignal(dict)
    openFileRequested = pyqtSignal(str, str)  # (path, tool_call_id) — 工具卡路径点击 → 宿主打开
    branchRequested = pyqtSignal(int, int)  # round_index, message_index — 用户点击页脚「分支」按钮时触发
    retryRequested = pyqtSignal()  # 报错卡片「重试」→ 宿主发送继续任务
    saveFileRequested = pyqtSignal(str, str)  # code, lang
    lazyRenderCompleted = pyqtSignal()  # 懒渲染完成信号，用于通知滚动保持
    modelLabelClicked = pyqtSignal(str, str, str)  # model_name, config_id, provider_name — 用户点击页脚模型标签时触发
    welcomeLayoutChanged = pyqtSignal()  # 包含程序切页，区别于用户点击时的持久化信号
    welcomeModeChanged = pyqtSignal(str)  # 欢迎卡片模式切换（sessions / projects / 插件注册 tab）
    saveChartPngRequested = pyqtSignal(str, str)  # (name_b64, png_b64) — 图表 PNG 导出（内部处理保存，不透传）

    # 流式实时吞吐采样：单段「出字间隔」计入上限（秒）。间隔超过它视为工具执行
    # / 请求等待，不计入生成秒 —— 工具循环里卡片不重建（start_elapsed_tracking
    # 不重置），若用「首字至今」当分母，10s 工具会把实时 tps 稀释到 1/10。
    _LIVE_GAP_CAP_S = 2.0

    # N8 footer provider 软超时护栏参数：EMA 记每 provider 最近耗时，
    # 连续 3 拍超过 50ms 则拉黑该 stat_id（provider 必须主线程跑，
    # 无法真超时，改跳过策略；清零点见 stat_key 变化与 cleanup）
    _FOOTER_SLOW_COST_MS = 50.0
    _FOOTER_SLOW_STREAK_LIMIT = 3
    _FOOTER_SLOW_EMA_ALPHA = 0.5

    def __init__(
        self,
        role: str,
        timestamp: str = None,
        parent=None,
        error: bool = False,
        reasoning_content: str = "",
        model_name: str = None,
        provider_name: str = None,
        config_id: Optional[str] = None,
        identity: Optional[Any] = None,
        source_message: Optional[dict] = None,
        animate_entry: bool = True,
        chat_host=None,
        show_footer: bool = True,
    ):
        super().__init__(parent)
        # Qt 父控件负责布局与销毁；滚轮转发和消息身份需要聊天窗口的上下文。
        self._parent = parent if chat_host is None else chat_host
        self.role = role
        # 子智能体等复用场景不需要助手页脚（模型标签 / 分支 / 复制 / 插件按钮）
        self._show_footer = show_footer
        from ..contracts.message_layout import ORIGINAL, selected_mode
        self._output_mode = selected_mode() if role == 'assistant' else ORIGINAL
        self.model_name = model_name
        self.provider_name = provider_name
        self._provider_config_id = config_id  # UUID key in _valid_configs, for precise provider lookup
        # 消息发送者身份（MessageIdentity 实例；None = 由 _ensure_identity 按 role 解析）
        self._identity = identity
        self._identity_header = None  # IdentityHeader（懒建；开关关闭时保持 None）
        # 消息源数据（可选）：历史加载 / TeamMail 等场景由调用方注入，用于解析
        # 消息级身份（如从邮件内容取发送者名）。必须早于 _setup_ui 赋值——
        # 身份行在 __init__ 内构建，晚赋值会拿到未注入的源。
        self._turn_id: str | None = None
        self._source_message = source_message
        # 用户轮次与排版分开。成员任务仍可复制、撤回和定位，正文复用可热更新的自定义块视图。
        if role == "user" and source_message and source_message.get("_hook_event") == "TeamMail":
            if meta := engine_messages.extract_team_quote_meta(source_message):
                self._user_quote = {"type": "custom", "custom_type": "team_mail", "data": {**meta, "standalone": True}}
        self.timestamp = timestamp or datetime.now().strftime("%m-%d %H:%M")
        # 历史数据 timestamp 格式为 %Y-%m-%d %H:%M:%S，转为 %m-%d %H:%M
        if self.timestamp and len(self.timestamp) >= 19:
            try:
                dt = datetime.strptime(self.timestamp[:19], "%Y-%m-%d %H:%M:%S")
                self.timestamp = dt.strftime("%m-%d %H:%M")
            except ValueError:
                self.timestamp = self.timestamp[:14]
        self.error = error
        self._interactive_options: List[dict] = []
        self._content_data: Any = [] if role == "assistant" else ""
        # 将 reasoning_content 转为 _content_data 的 reasoning block
        if role == "assistant" and reasoning_content:
            self._content_data.append({"type": "reasoning", "content": reasoning_content})
        self._streaming = False
        # 本轮对话是否已完成流式输出。用于区分"本轮已结束的消息"与
        # "从磁盘加载的历史会话"——两者 _streaming 都是 False，但产品诉求
        # 是前者工具区保持展开，后者折叠（避免长会话加载时信息过载）。
        # 缺失此标志时，本轮消息在虚拟滚动回收重建后会被误判为历史而突然折叠。
        self._streaming_finished = False
        self._retrying = False  # 重试模式标志
        # 插件注册的消息卡内嵌面板（panel_id -> widget；槽位见
        # UIPluginRegistry.register_card_inline_panel，挂载顺序按注册 order）
        self._inline_panels: Dict[str, QWidget] = {}
        self._inline_panel_host = None
        self._reply_panels = None
        self._inline_panel_height_cache: Dict[str, int] = {}
        self._retry_wait_time = 0.0  # 等待时间
        self._round_index: Optional[int] = None  # 用于卡片差异功能
        self._message_index: Optional[int] = None  # 用于卡片差异和撤销功能：消息在 session.messages 中的索引
        # 底部元信息栏（助手卡片）
        self._footer_bar: Optional[QWidget] = None
        # 等待首字指示器（纯 Qt 层）：首个 chunk 前显示，见 _show_waiting_indicator
        self._waiting_indicator: Optional[_WaitingIndicator] = None
        self._waiting_active = False
        # 按插件注册优先级排列。空项只保留位置，首次有文字时创建控件。
        self._footer_left_items: List[Tuple[Optional[QLabel], Optional[QLabel]]] = []
        # 插件注册的页脚信息项（footer_stat 槽位）：{stat_id: QLabel}
        self._footer_stat_labels: Dict[str, QLabel | None] = {}
        # 只用弱引用识别同 ID 的新注册，历史卡片不应延长旧插件及其闭包的寿命。
        self._footer_stats_info: Dict[str, weakref.ReferenceType] = {}
        # N8 footer provider 健康跟踪：EMA 最近耗时 / 连续慢拍计数 / 拉黑集合
        # （连续 3 拍 EMA>50ms 拉黑，更换该项注册或 cleanup 时清零）
        self._footer_provider_cost_ema: Dict[str, float] = {}
        self._footer_provider_slow_streak: Dict[str, int] = {}
        self._footer_provider_blocked: set = set()
        # 历史卡片不启动流式节拍，计时器和动画在首次使用时随卡创建。
        self._elapsed_start_time: Optional[float] = None
        self._is_height_animating = False
        self._target_viewer_height = 40
        self._last_applied_viewer_height = 40
        # 高度语义标记：True = viewer 高度靠 JS 异步上报（CodeWebViewer），
        # 渲染完成与高度落定是两个时刻；False = 纯 Qt 渲染器（MarkdownBlockViewer，
        # height() 与内容同步）。由 ensure_rendered 按实际创建出的渲染器写入。
        # 回收器量取等高占位前用它判断「此刻的高度可不可信」，不靠 isinstance 推断。
        self._viewer_async_height = True
        # 结束态高度缓动窗口（monotonic 截止时刻；0 = 无窗口）+ 剩余可用次数。
        # 由 MessageCard.finish_streaming 打开，_update_height 用尽预算即失效。
        self._finish_height_anim_until = 0.0
        self._finish_height_anim_left = 0
        self._finish_height_anim_active = False
        # 坞态折叠过渡窗口（monotonic 截止时刻；0 = 无窗口）：窗口内高度追踪用
        # 流式口径 factor 快跟随，让卡片底边跟上正在收起的工具区，消除底部空白
        # （FINISH 慢 factor 的 τ≈255ms 追 264px 要 ~1s，肉眼可见）。
        self._dock_collapse_until = 0.0
        # [T29] 流式高度追踪进行中标记。追踪期间 Chromium 侧 ResizeObserver 会
        # 不断送来"当前中间高度"，若照单全收会把追踪打断成锯齿（stop → 防抖 →
        # 重启）。故追踪期间一律吞掉上报，落定时由 tick 主动校正。
        self._stream_height_anim_active = False
        # [T30] 每拍逼近比例：流式 0.45；结束态 FINISH 窗口换成更缓的 0.28
        # （丝绸尾音，与页面内 CSS 过渡/FLIP 的 200~220ms 同量级收尾）。
        self._height_track_factor = STREAM_HEIGHT_TRACK_FACTOR
        # 结束态打点起点（0 = 无待结算的结束拍）
        self._finish_t0 = 0.0
        # 最近一次 viewer 高度增量（新值 - 旧值），供外层列表滚动锚定补偿读取
        self._last_height_delta = 0
        # 自写高度回环抑制窗口截止时刻（monotonic，0 = 无窗口）：见 _SELF_WRITE_GUARD_S
        self._viewer_write_guard_until = 0.0
        self._debounced_target_height = 40
        self._theme = self._build_theme(role, error)
        self._base_bg = self._theme["bg"]
        self._base_border = self._theme["border"]
        # 性能优化：缓存上次宽度值，避免不必要的更新
        self._last_synced_width = 0
        # [L3] 宽度 → 内容高度缓存：resize 命中历史宽度时同步套用已知高度，
        # 省掉一次 JS 异步往返（窗口拖拽时宽度来回往返，命中率很高）。
        # 它只是**预测**：命中后仍会发起一次异步上报校正，不会锁死错误高度。
        self._height_cache: Dict[int, int] = {}
        self._resize_preview_mode = False
        self._resize_preview_height = 0
        # T42 占位守恒标记：批次重建时 _apply_placeholder_height 会临时把卡片
        # 钉死在占位高度（min=max=H）；viewer 真实高度到达时解除（见
        # _unpin_layout_height）。False = 高度由内容自适应。
        self._layout_height_pinned = False
        self._options_were_visible_before_resize = False
        # [PERF] preview 期间 viewer height 目标值累积。_apply_viewer_height 在
        # preview 模式只写此字段，不真正 setFixedHeight（避免 Chromium 级联
        # relayout）。set_resize_preview_mode(False) 退出时一次性应用。
        self._pending_viewer_height: Optional[int] = None
        # ── 空白守卫（blank-guard）──
        # 背景：简洁模式流式中「偶尔」工具/折叠框下方出现大段空白 = viewer 高度
        # （Qt 落地值）大于 JS 侧实际内容高。根因：_apply_debounced_height 收拢
        # 方向 <40px 直接丢弃（防抖动设计），多工具依次完成时每次"运行框→折叠行"
        # 缩 ~24px 全被吞 → 累积虚高，正文静默期（纯工具执行阶段）暴露为空白。
        # 修复：小收缩改延迟落地（_shrink_timer 500ms 稳定窗）。
        # _blank_guard_* 为二道防线（gap 探针取证），默认不启用单独开关。
        self._shrink_timer: Optional[QTimer] = None
        self._pending_shrink_height: Optional[int] = None
        # 异常塌缩复核（非流式高度通道）：待确认的目标高度 + 复核定时器
        self._collapsed_report_height: Optional[int] = None
        self._collapse_confirm_timer: Optional[QTimer] = None
        self._blank_guard_timer: Optional[QTimer] = None
        self._blank_guard_rounds = 0
        # WebEngine 上下文恢复标志
        self._webengine_needs_restore = False
        # 懒渲染标志：未进入可视区域前不创建QWebEngine
        self._lazy_rendered = False
        # 标记：内容刚加载到viewer，首次heightChanged后滚动并清除
        self._content_just_loaded = False
        self._finished_streaming_ids: set = set()  # 防止 streaming 状态回退
        self._tool_snapshot_lines: dict[str, tuple[int, int]] = {}
        # 欢迎卡片模式数据（set_welcome_content 时填充；切换 mode 不重建 QWebEngineView）
        self._welcome_home = False
        self._welcome_mode: str = ""
        self._welcome_greeting: str = ""
        # 欢迎 tab 条：宿主容器 + 按钮列表 + 滑动指示器控制器（见 _build_welcome_mode_tabs）
        self._welcome_tab_host: Optional[QWidget] = None
        self._welcome_tab_buttons: list = []
        self._welcome_tab_ids: list = []
        # 与 _welcome_tab_ids 对齐的按钮文案快照（_welcome_card_tabs_stale 判陈旧用：
        # 热重载改 label、key 不变也必须重建 tab 栏）
        self._welcome_tab_labels: list = []
        # 插件暂时未注册时保留本卡片原来的选择；用户手动切换可取消恢复。
        self._welcome_deferred_mode = ""
        # 后台空会话只记录注册表变更，切回可见时才执行插件渲染。
        self._welcome_registry_dirty = False
        self._welcome_context_dirty = False
        self._welcome_project_context = None
        self._welcome_registry_refresh_queued = False
        self._welcome_indicator_ctl: Optional[TabIndicatorController] = None
        self._welcome_tabs_bar_layout: Optional["FlowLayout"] = None
        self._pending_welcome_md: Optional[str] = None  # viewer 懒渲染前的等待内容
        # 异步刷新事件回调引用（destroyed 退订时按 is 匹配）
        self._welcome_refresh_cb: Optional[Callable[[Dict[str, Any]], None]] = None
        # 窗口上下文提供者（多窗口隔离）：欢迎卡片渲染插件 tab 时调用，注入
        # 当前窗口的 project_root / project_name / window_id，避免插件回读全局
        # 状态导致多标签页内容串项目（create_welcome_card 传入 window._build_ui_context）
        self._welcome_ctx_provider: Optional[Callable[[], Dict[str, Any]]] = None
        # 工具参数首次到达跟踪：每个 tool_call_id 第一次 update_tool_streaming 时
        # 触发"标记当前思考块为完成"，避免 reasoning→tool_call 切换时思考块残留"思考中"
        self._tool_args_first_seen_ids: set = set()
        # 🆕 Bug B（顺序错乱修复）：工具结果插入锚点 + 启动序号。
        # 同一卡片内"思考/工具/正文"必须按实际流式到达顺序交错，
        # 而不是思考恒顶部、工具恒底部。锚点 = 工具调用发生时 _content_data 的长度，
        # append_tool_result 时 insert(锚点) 而非 append，工具结果插回调用发生的位置。
        self._tool_insert_anchors: Dict[str, int] = {}  # tool_call_id → 工具调用时流末尾位置
        # 🆕 Bug B 方案 F（数据层稳定锚点）：_tool_insert_anchors 的 int 索引在
        # 其他工具结果插入 / 思考块追加后**失效**（列表偏移），导致 finish 完整重渲染
        # 时 _content_data 顺序错乱（"思考在前、工具在后"）。改为记录**块引用**：
        # 引用在列表增删中保持稳定，index(ref)+1 恒等于"工具调用时刻的逻辑末尾"。
        self._tool_anchor_refs: Dict[str, Any] = {}  # tool_call_id → 调用时 _content_data[-1] 块引用
        self._tool_call_order: Dict[str, int] = {}  # tool_call_id → 递增启动序号（同锚点工具按调用序）
        # 🆕 Bug B：当前活动思考块。append_reasoning 只追加到它（避免合并进已完成的
        # 旧思考块导致多轮思考堆积）；工具调用/新块开始时置 None / 覆盖。
        self._active_thinking_block: Optional[dict] = None
        # [E6] 流式协议状态机增量检测状态（append_text 首批懒建；流重置/finish/cleanup 置 None）
        self._proto_state: Optional[dict] = None
        self._pending_content: str | list | None = None
        # 用户气泡只承载正文。助手气泡还会追加内嵌面板，正文需要独立容器。
        self._viewer_container = MessageBubble("right", self) if role == "user" and not self._user_quote else QWidget(self)
        self._viewer_layout = QVBoxLayout(self._viewer_container)
        self._viewer_layout.setContentsMargins(0, 0, 0, 0)
        self._setup_ui()
        if role in ("assistant", "user") and not self._user_quote:
            from ..dependencies import base_settings

            base_settings().ui_message_identity.valueChanged.connect(self._sync_identity_visibility)
        if animate_entry:
            fade_in_widget(self, Animations.ENTER_MS)
        # 订阅欢迎卡片插件 tab 异步刷新事件（通用机制，与具体 mode_key 解耦）；
        # fetcher / 数据源完成时插件通过 UIEventBus 通知，订阅者对当前 mode 重渲染。
        # 仅 welcome 角色启用订阅，其他角色不必白订阅。
        if role == "welcome":
            self._subscribe_welcome_tab_refresh()

    def _build_theme(self, role: str, error: bool = False) -> Dict[str, str]:
        Colors.refresh()

        # 获取当前窗口透明度（OpacitySlider 控制），用于调整卡片背景色 alpha
        try:
            win = self.window()
            if win is not None:
                _win_opacity = win.windowOpacity()
            else:
                _win_opacity = 1.0
        except Exception:
            _win_opacity = 1.0

        themes = {
            "assistant": {
                "avatar": "AI",
                "title": "Drifox",
                "subtitle": "Assistant",
                "bg": "transparent",
                "border": "none",
                "accent": Colors.ASSISTANT_CARD_ACCENT,
                "text": Colors.ASSISTANT_CARD_TEXT,
                "muted": Colors.ASSISTANT_CARD_MUTED,
            },
            "welcome": {
                "avatar": "DX",
                "title": "Drifox",
                "subtitle": "AI Copilot",
                "bg": Colors.ASSISTANT_CARD_BG,
                "border": "none",
                "accent": Colors.ASSISTANT_CARD_ACCENT,
                "text": Colors.ASSISTANT_CARD_TEXT,
                "muted": Colors.ASSISTANT_CARD_MUTED,
            },
            "user": {
                "avatar": "User",
                "title": "User",
                "subtitle": "Prompt",
                "bg": Colors.USER_CARD_BG,
                "border": "none",
                "accent": Colors.USER_CARD_ACCENT,
                "text": Colors.USER_CARD_TEXT,
                "muted": Colors.USER_CARD_MUTED,
            },
        }
        theme = dict(themes.get(role, themes["assistant"]))

        # 按窗口透明度调整背景色 alpha
        if _win_opacity < 1.0 and theme["bg"].startswith("rgba("):
            import re

            m = re.match(r"rgba\((\d+),\s*(\d+),\s*(\d+),\s*(\d+)\)", theme["bg"])
            if m:
                r, g, b, a = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
                new_a = max(0, min(255, int(a * _win_opacity)))
                theme["bg"] = f"rgba({r}, {g}, {b}, {new_a})"

        # 开放式回复随聊天区底色显示，只有用户气泡需要拉开对比度。
        if role == "user":
            theme["bg"] = ensure_bubble_contrast(theme["bg"], Colors.CONTENT_BG, role)

        if error:
            # 检测深浅色模式，选择合适的错误配色
            try:
                from ..utils.theme_manager import theme_manager

                _is_light = theme_manager.is_light_theme()
            except Exception:
                _is_light = False
            if _is_light:
                theme["bg"] = "#FFF5F5"  # 浅粉底
                theme["border"] = "#FCA5A5"  # 浅红边框
                theme["accent"] = "#DC2626"  # 深红强调
            else:
                theme["bg"] = "#2A1F1F"  # 暗红褐底
                theme["border"] = "#A94444"  # 暗红边框
                theme["accent"] = "#FF7B7B"  # 亮红强调
        return theme

    def refresh_theme(self):
        """刷新主题颜色，响应全局主题切换"""
        from ..utils.theme_style import ensure_theme_fresh, mark_theme_dirty

        # [T16] 渲染缓存已按主题版本分桶（lru key 含 ThemeRefreshCoordinator
        # 版本号），主题切换无需清空——旧版本条目永不命中，深浅来回切换
        # 直接命中各自版本桶，无需逐卡 clear。
        # 同步全局性能缓存（图标前缀和字号），确保下次渲染使用新主题
        # [PERF L1] 字号缓存已惰性化：刷新失效（下渲染取新档位）
        _update_icon_prefix()
        _refresh_code_font_size()
        # 刷新主题颜色
        self._theme = self._build_theme(self.role, self.error)
        self._base_bg = self._theme["bg"]
        self._base_border = self._theme["border"]
        if self._waiting_indicator is not None:
            self._waiting_indicator.set_colors(self._theme["muted"], self._theme["accent"])
        for chip in getattr(self, "_file_chips", ()):
            chip.refresh_theme()
        self._apply_card_style()
        if self._footer_bar is not None:
            self._apply_footer_style()
            self._assistant_action_btns.refresh_style()
            self._footer_divider.setFixedHeight(footer_font_size() - 2)
            self._footer_bar.setMinimumHeight(self._assistant_action_btns.sizeHint().height() + 6)
        if self._error_card is not None:
            self._error_card.refresh_theme()
        if self._retry_status_widget is not None:
            self._refresh_retry_status_style()
        # 更新头像
        if hasattr(self, "_av_label"):
            set_style_sheet_if_changed(self._av_label, self._build_avatar_style())
        # 更新标题
        if hasattr(self, "_name_label"):
            font_css = get_font_family_css()
            set_style_sheet_if_changed(
                self._name_label,
                f"{font_css} font-size:{scale_font_size(14)}px;color:{self._theme['text']};font-weight:700;"
            )
        # 更新副标题
        if hasattr(self, "_subtitle_label"):
            font_css = get_font_family_css()
            set_style_sheet_if_changed(
                self._subtitle_label,
                f"{font_css} font-size:{scale_font_size(11)}px;color:{self._theme['muted']};font-weight:500;letter-spacing:0.02em;"
            )
        # 更新时间戳
        if hasattr(self, "_ts_label"):
            if self.role == "user":
                # 简洁气泡：无胶囊背景的弱化小字
                set_style_sheet_if_changed(
                    self._ts_label,
                    f"{get_font_family_css()} font-size: {scale_font_size(11)}px; color: {self._theme['muted']};"
                )
            else:
                set_style_sheet_if_changed(
                    self._ts_label,
                    f"""
                    QLabel {{
                        {get_font_family_css()} font-size: {scale_font_size(11)}px;
                        color: {self._theme["muted"]};
                        background: {Colors.CONTENT_BG};
                        border: 1px solid {Colors.BORDER};
                        border-radius: 9px;
                        padding: 2px 8px;
                    }}
                    """
                )
        # 刷新身份行名称颜色（跟随新主题）
        if getattr(self, "_identity_header", None) is not None:
            try:
                self._identity_header.apply_text_color(Colors.TEXT_PRIMARY, self._theme["muted"])
            except RuntimeError:
                self._identity_header = None
        if isinstance(self.viewer, _EmptyWelcomeViewer):
            self.viewer.apply_style(self)
        # 刷新 viewer 主题（注入 CSS 变量 + 失效实例渲染缓存）
        # ⚠️ 顺序必须在 _refresh_viewer_font() 之前：主题变化时先让
        # refresh_theme 清掉 _cached_streaming_html 等实例缓存并注入新 CSS
        # 变量，随后 _refresh_viewer_font 触发的重渲染才会使用新主题 HTML。
        if hasattr(self, "viewer") and self.viewer and hasattr(self.viewer, "refresh_theme"):
            self.viewer.refresh_theme()
        # 刷新富文本视图字体并触发重渲染（缓存已在 refresh_theme 中失效）
        # [T6] 分帧错峰：图表卡全量重渲（单卡 40~120ms 主线程）不再逐卡 immediate
        # 同拍执行，改置脏 + 入分帧队列（每帧最多 2 张，可见优先）；
        # 流式卡不入队：上方 refresh_theme 已置 _needs_full_render=True，
        # 下一次流式节拍自然全量带新主题，不丢主题态不丢正文，也不打断
        # 流式自适应节流（_schedule_render 的边界合并窗口）。
        # [2026-10-30] 无图卡不再入队：Pygments 已 class 化 + 图标走 CSS mask，
        # 正文 HTML 与主题无关，换 CSS 就已换色，重渲纯属浪费（单卡 40~120ms）。
        if hasattr(self, "viewer") and self.viewer and hasattr(self.viewer, "_refresh_viewer_font"):
            if getattr(self.viewer, "_streaming", False) or not self.viewer.__dict__.get("_has_charts", False):
                self.viewer._theme_render_pending = False
            else:
                self.viewer._theme_render_pending = True
                _theme_rerender_queue.enqueue(self.viewer)
        if self.role == "welcome" and self._welcome_mode not in ("", "sessions"):
            # 插件 HTML 可在渲染时按 is_dark 生成内联色；沿用当前页签与 viewer。
            self.set_welcome_mode(self._welcome_mode, sync_tab=False)
        # 欢迎 tab 条：文字/hover/选中底色都由 CustomTabButton 实时取 Colors token，
        # refresh_style 重算 QSS 即可；胶囊（_TabIndicator）配色每次 paint 实时读，
        # 补一次 update 触发重绘。
        for _btn in self._welcome_tab_buttons:
            try:
                _btn.refresh_style()
            except RuntimeError:
                continue
        if self._welcome_indicator_ctl is not None:
            try:
                self._welcome_indicator_ctl.indicator.update()
            except RuntimeError:
                self._welcome_indicator_ctl = None
        if self._reply_panels is not None:
            self._reply_panels.refresh_style()
        # 自定义面板可不实现 refresh_style。可见面板按主题版本刷新，隐藏面板显示时补刷。
        for panel_id, panel in list(self._inline_panels.items()):
            try:
                if panel.isVisible():
                    ensure_theme_fresh(panel)
                else:
                    mark_theme_dirty(panel)
            except RuntimeError:
                self._inline_panels.pop(panel_id, None)

    # ── 卡片背景色覆盖──
    # 背景色完全由 _apply_card_style() 通过 CSS 控制，无需动态解析

    def _normalBackgroundColor(self):
        """返回透明色，让 CSS background-color 透出"""
        from PyQt5.QtGui import QColor

        return QColor(0, 0, 0, 0)

    def _hoverBackgroundColor(self):
        """返回透明色，让 CSS background-color 透出"""
        return QColor(0, 0, 0, 0)

    def _pressedBackgroundColor(self):
        """返回透明色，让 CSS background-color 透出"""
        return QColor(0, 0, 0, 0)

    def set_model_name(self, model_name: str, provider_name: str = None, config_id: str = None):
        """设置模型名称显示（用于助手卡片）

        Args:
            model_name: 模型名称
            provider_name: 服务商显示名（可选）
            config_id: 服务商配置 UUID（可选，用于精确导航到对应配置）
        """
        if self.role != "assistant":
            return
        if not model_name:
            return
        self.model_name = model_name
        if provider_name is not None:
            self.provider_name = provider_name
        if config_id is not None:
            self._provider_config_id = config_id
        if hasattr(self, "_ts_label"):
            self._ts_label.setText(model_name)
            self._ts_label.setVisible(True)
            self._ts_label.setStyleSheet(
                f"""
                QLabel {{
                    {get_font_family_css()} font-size: {scale_font_size(11)}px;
                    color: {self._theme["muted"]};
                    background: {Colors.CONTENT_BG};
                    border: 1px solid {Colors.BORDER};
                    border-radius: 9px;
                    padding: 2px 8px;
                }}
                """
            )
        self._refresh_footer_stats(streaming=getattr(self, "_footer_stat_streaming", False))

    def _ensure_footer_value(self, index: int) -> _FooterStatLabel:
        """插件数据可能乱序到达，首次出现时按注册顺序插入。"""
        _, label = self._footer_left_items[index]
        if label is None:
            label = _FooterStatLabel(self._footer_bar)
            label.setTextFormat(Qt.PlainText)
            pos = sum(w is not None for pair in self._footer_left_items[:index] for w in pair)
            self._footer_meta.insertWidget(pos, label)
            self._footer_left_items[index] = (None, label)
        return label

    def _apply_footer_style(self):
        set_style_sheet_if_changed(
            self._footer_bar,
            "QWidget#messageFooter { background: transparent; }"
            f"QLabel {{ {get_font_family_css()} font-size: {footer_font_size()}px; font-weight: normal; "
            f"color: {Colors.TEXT_SECONDARY}; background: transparent; border: none; padding: 0; }}"
            f"QLabel#footerStatAction:hover, QLabel#footerStatAction:focus {{ color: {Colors.TEXT_ACCENT}; }}"
            f"QFrame#footerDivider {{ background: {Colors.BORDER}; border: none; }}",
        )

    def _build_footer_bar(self, main: QVBoxLayout):
        """左侧操作与生成提示共用位置，右侧按需追加模型、耗时、插件统计。"""
        bar = QWidget(self)
        self._footer_bar = bar
        bar.setObjectName("messageFooter")
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        policy.setRetainSizeWhenHidden(True)
        bar.setSizePolicy(policy)
        self._apply_footer_style()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(16, 0, 14, 6)
        layout.setSpacing(0)
        actions = self._assistant_action_btns = FooterActions(bar)
        layout.addWidget(actions, 0, Qt.AlignVCenter)
        copy_btn = actions.add_button(get_icon("复制"), "复制")
        copy_btn.clicked.connect(lambda: self._copy_footer_text(copy_btn))
        branch_btn = actions.add_button(get_icon("分支"), "从此条分支新对话")
        branch_btn.clicked.connect(lambda: self._emit_branch_requested())

        layout.addSpacing(3)
        self._footer_divider = QFrame(bar)
        self._footer_divider.setObjectName("footerDivider")
        self._footer_divider.setFixedSize(1, footer_font_size() - 2)
        layout.addWidget(self._footer_divider, 0, Qt.AlignVCenter)
        layout.addSpacing(10)
        meta = QHBoxLayout()
        meta.setSpacing(6)
        layout.addLayout(meta)
        layout.addStretch(1)

        self._footer_meta = meta
        self._footer_left_items = []

        self._add_footer_actions(actions, self._footer_actions_for_role())
        bar.setMinimumHeight(actions.sizeHint().height() + 6)
        self._refresh_footer_stats()
        main.addWidget(bar)

    def _set_footer_streaming(self, active, *, animate=True):
        if self._footer_bar is not None and not sip.isdeleted(self._assistant_action_btns):
            self._assistant_action_btns.set_streaming(active, animate=animate)

    def _copy_footer_text(self, button):
        """页脚复制按钮：复制全文，图标短暂切换为勾号后自动恢复（不弹 InfoBar）。"""
        from PyQt5.QtWidgets import QApplication

        try:
            clipboard = QApplication.clipboard()
            if clipboard is None:
                return
            text = self.get_plain_text()
            if not text or text.isspace():
                show_immediate_tooltip(button, "这条回复没有可复制的文字")
                return
            clipboard.setText(text)
        except Exception as e:
            logger.warning(f"[MessageCard] 页脚复制失败: {e}")
            return
        self._flash_copy_icon(button)

    def _flash_copy_icon(self, button):
        """复制成功反馈：图标短暂切换为勾号，1.5s 后自动恢复。"""
        if button is None:
            return
        try:
            button.setIcon(get_icon("check"))
            timer = getattr(button, "_copy_reset_timer", None)
            if timer is None:
                timer = QTimer(button)
                timer.setSingleShot(True)
                timer.timeout.connect(lambda: self._restore_copy_icon(button))
                button._copy_reset_timer = timer
            timer.start(1500)
        except RuntimeError:
            pass

    @staticmethod
    def _restore_copy_icon(button):
        try:
            button.setIcon(get_icon("复制"))
        except RuntimeError:
            pass

    def set_meta_info(self, elapsed: float | None = None, token_usage: dict | None = None):
        """设置助手卡片的元信息（耗时；token 总量与速度展示已移除，由插件经 footer_stat 注入）

        Args:
            elapsed: 响应耗时（秒），如 3.2。传入后停止实时计时。
            token_usage: 如 {"input": 1234, "output": 567, "total": 1801}，透传给 provider 自行取舍
        """
        if self.role != "assistant" or self._content_data is None or sip.isdeleted(self):
            return
        if token_usage:
            self._footer_usage = {**getattr(self, "_footer_usage", {}), **dict(token_usage)}
            if elapsed is None and self._elapsed_start_time is not None and not self._waiting_active:
                self._refresh_footer_stats(streaming=True)
        if elapsed is not None:
            self._footer_elapsed = elapsed
            self._set_footer_streaming(False)
            self._stop_existing_timer("_elapsed_timer")
            self._elapsed_start_time = None
            # 轮次结束，清掉流式采样缓冲
            self._stream_text_clear(active=self._streaming)
            # 插件信息项按落定态刷新（token_usage 透传给 provider 自行取舍）
            self._refresh_footer_stats(streaming=False, elapsed=elapsed, token_usage=token_usage)
            # 仅异步投影类插件需要补刷。即时统计不为每张历史卡片创建定时器。
            if any(
                not info.metadata.get("immediate")
                for ref in self._footer_stats_info.values()
                if (info := ref()) is not None
            ):
                # 会话回填可能多次更新同一张卡，只为最新结果保留一轮补刷。
                timer = self.__dict__.get("_settled_stats_timer")
                if timer is None:
                    timer = self._settled_stats_timer = QTimer(self)
                    timer.setSingleShot(True)
                    timer.timeout.connect(self._refresh_settled_stats)
                timer.start(1000)
            else:
                self._cancel_settled_refresh()
        elif token_usage and self._elapsed_start_time is None:
            # 被新提问/插话切出的过程批次没有整轮 msg['elapsed']，只有 usage；
            # 若卡仍停在刚建卡时的空上下文页脚，只写内存缓存画面不会更新。
            # 区分圆环上下文更新（只有 total/live_limit）与批次用量统计：后者以落定态刷新。
            settled_keys = ("input", "output", "estimated_output", "output_bytes", "generation_ms", "turn_cost")
            if any(key in self._footer_usage for key in settled_keys):
                self._footer_elapsed = None
                self._set_footer_streaming(False)
                self._refresh_footer_stats(streaming=False, token_usage=token_usage)
                self._cancel_settled_refresh()

    def _cancel_settled_refresh(self):
        timer = self.__dict__.pop("_settled_stats_timer", None)
        if timer is not None and not sip.isdeleted(timer):
            timer.stop()
            timer.deleteLater()

    def _refresh_settled_stats(self):
        timer = self.__dict__.get("_settled_stats_timer")
        if timer is None:
            return
        if timer.interval() == 1000:
            timer.start(2000)
        else:
            self._cancel_settled_refresh()
        if self._elapsed_start_time is None:
            self._refresh_footer_stats()

    def _on_footer_model_clicked(self):
        """用户点击页脚模型标签时，发出 modelLabelClicked(model_name, config_id, provider_name)"""
        if self.model_name:
            self.modelLabelClicked.emit(
                self.model_name,
                getattr(self, "_provider_config_id", "") or "",
                str(self.provider_name or ""),
            )

    def _refresh_footer_separators(self):
        """仅在相邻元信息之间展示分隔符。"""
        seen_visible = False
        for index, (marker, label) in enumerate(self._footer_left_items):
            if label is None:
                continue
            try:
                visible = not label.isHidden()
                if visible and seen_visible and marker is None:
                    marker = QLabel("·", self._footer_bar)
                    self._footer_meta.insertWidget(self._footer_meta.indexOf(label), marker)
                    self._footer_left_items[index] = (marker, label)
                if marker is not None:
                    marker.setVisible(visible and seen_visible)
                seen_visible |= visible
            except RuntimeError:
                # 延迟回调可能遇到已由 Qt 销毁的 label。
                continue

        if self._footer_bar is not None and not sip.isdeleted(self._footer_divider):
            self._footer_divider.setVisible(seen_visible)

    def _resolve_footer_host(self):
        """沿父链查找宿主窗口（带 _window_id 的祖先），插件回调 context 用"""
        p = self.parent()
        while p is not None:
            if getattr(p, "_window_id", None):
                return p
            p = p.parent()
        return None

    def _footer_stat_context(
        self,
        streaming: bool = False,
        elapsed: float | None = None,
        token_usage: dict | None = None,
    ) -> Dict[str, Any]:
        """组装 footer_stat / footer_action 回调 context（口径见 FooterStatInfo）"""
        host = self._resolve_footer_host()
        if streaming and elapsed is None and self._elapsed_start_time is not None:
            elapsed = max(0.0, time.time() - self._elapsed_start_time)
        card_ref = weakref.ref(self)
        turn_id = getattr(self, "_turn_id", "")

        def refresh_stats():
            # 异步读数回到 UI 线程时，旧卡片可能已被回收或进入下一轮。
            card = card_ref()
            if card is None or sip.isdeleted(card) or card._elapsed_start_time is None:
                return
            if getattr(card, "_turn_id", "") == turn_id:
                card._update_elapsed_display()

        ctx: Dict[str, Any] = {
            "select_model": self._on_footer_model_clicked,
            "refresh_stats": refresh_stats,
            "waiting": self._waiting_active,
            "window_id": getattr(host, "_window_id", ""),
            "session_id": getattr(host, "_displayed_session_id", ""),
            "turn_id": getattr(self, "_turn_id", ""),
            "completed_tools": len(getattr(self, "_finished_streaming_ids", ())),
            "main_widget": host,
            "card": self,
            "role": self.role,
            "model_name": self.model_name,
            "round_index": self._round_index,
            "message_index": self._message_index,
            "elapsed": elapsed if elapsed is not None else getattr(self, "_footer_elapsed", None),
            "token_usage": {**getattr(self, "_footer_usage", {}), **(token_usage or {})} or None,
            "streaming": streaming,
        }
        if streaming:
            # 流式实时采样：只给「本流累计原文」+「首字至今秒数」，token 估算与
            # 吞吐量口径交给 provider（插件侧走 tiktoken/cl100k，中文约 1.2
            # token/字）。主程序不再用 chars÷4 粗估（中文低估约 4~5 倍）。
            #
            # [PERF] 固化拼接（写入侧只 append 片段，见 update_content）：
            # 只有这里（200ms 一拍）才把新增片段 join 进累计串，避免每批 O(n)。
            acc = self._stream_text_snapshot()
            ctx["live_text"] = acc
            # [T4-5] 增量片段：仅「上次采样以来新增」的部分。provider 用它做
            # 增量编码，避免每拍对整段（可达数万字）重新 tiktoken —— 耗时随流式
            # 长度线性增长。live_text 保留原语义，未消费 delta 的 provider 无感。
            cursor = self._stream_text_cursor
            ctx["live_text_delta"] = acc[cursor:] if cursor <= len(acc) else acc
            self._stream_text_cursor = len(acc)
            # 生成秒 = 累计出字时间（已排除工具执行 / 长等待段）
            ctx["live_gen_s"] = max(0.0, float(self._stream_gen_s or 0.0))
        if streaming or getattr(self, "_footer_stat_streaming", False):
            # 工具的参数预览和实际启动是两个事件。只统计已启动且未回传的调用。
            if running := self.__dict__.get("_footer_running_tools"):
                started, title = min(running.values(), key=lambda item: item[0])
                ctx["running_tools"] = len(running)
                ctx["running_tool_title"] = title
                ctx["running_tool_s"] = max(0.0, time.monotonic() - started)
            elif (last := self.__dict__.get("_last_stream_activity")) is not None:
                ctx["output_idle_s"] = max(0.0, time.monotonic() - last)
        return ctx

    def _stream_text_snapshot(self) -> str:
        """将待采样片段并入本流累计原文，释放已消费的片段引用。

        [PERF] 写入侧（update_content，流式每批）只 append 到 _stream_text_parts；
        本方法在读取时（_footer_stat_context 每 200ms 一拍）才固化。
        旧实现每批做 `acc = acc + txt`，因读取方持有引用使 CPython 的原地
        realloc 失效 → O(n²)，实测 390KB 回复 516ms 全落在流式主线程。

        多个读取方共享同一快照；没有新片段时直接返回上次结果。
        """
        parts = self._stream_text_parts
        if parts:
            self._stream_text_acc = (self._stream_text_acc or "") + "".join(parts)
            parts.clear()
        return self._stream_text_acc or ""

    # ── [E6] 流式协议状态机 + 块级 pending 固化 ─────────────────
    # append_text/append_reasoning 流式写入只 O(1) append 到块内 "_pend" 片段列表，
    # 不再逐 chunk 拼 block["text"]/block["content"]（旧实现每 chunk O(全文) 拷贝，
    # 390KB 回复累计 ~160MB 内存流量）。协议未闭合检测同步改增量状态机：
    # 每批只扫「新段 + 劈开 carry」，不再对块全文跑 4 个 O(n) 检测函数。
    # 读权威方（渲染 / 导出 / 落定 / block-key）进入前经 _solidify_text_blocks
    # 固化，任何时点读取等价于逐 chunk 直拼（单测对拍覆盖）。

    _PROTO_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9-]{0,11}>")
    _PROTO_TAG_PARTIAL_RE = _PARTIAL_TAG_TAIL_RE  # 劈开标记前缀形态（与全文宽松拦同源）
    _PROTO_MARK_BASE = ("<think>", "</think>", "<tool>", "</tool>")
    _PROTO_CARRY_MAX = 32  # 尾部劈开标记候选上限（最长完整标记 "</think>"=8 + 注册 tag 余量）
    _FENCE_CARRY_MAX = 256  # 不完整行封顶：fence 开/闭标记只看 strip 后行首 21 字符内

    def _proto_state_reset(self) -> None:
        """复位流式协议状态机（append_text 首批懒建 / 流重置 / finish / cleanup 调用）"""
        self._proto_state = {
            "think_open": False,
            "tag_open": {},
            "tool_open": 0,
            "fence_inside": False,
            "fence_chart": False,
            "fence_marker": "",
            "fence_carry": "",
            "last_line": "",
            "carry": "",
        }

    @staticmethod
    def _proto_carry_of(tail: str, tag_names: frozenset) -> str:
        """取尾部可能是「被 chunk 劈开的标记前缀」的最长后缀（上限 32）。

        tail 取自 finditer 末命中之后的子串，不含任何完整标记 → 命中的后缀
        必是真前缀，下批拼接重扫不会重复计数。fence 由独立通道兜（fence_carry）。
        判据两类：完整标记前缀（think/tool/注册 tag 两款）；partial tag 形态
        （</?字母…，对齐全量版 _PARTIAL_TAG_TAIL_RE——注册表为空时半截
        未注册 tag 同样要拦，宽松拦不依赖注册表）。
        """
        # 所有候选都以 < 开头，且标记内不含第二个 <。
        start = tail.rfind("<", max(0, len(tail) - MessageCard._PROTO_CARRY_MAX))
        if start < 0:
            return ""
        seg = tail[start:]
        if MessageCard._PROTO_TAG_PARTIAL_RE.fullmatch(seg) or any(
            m.startswith(seg) for m in MessageCard._PROTO_MARK_BASE
        ):
            return seg
        if any(f"<{name}>".startswith(seg) or f"</{name}>".startswith(seg) for name in tag_names):
            return seg
        return ""

    @staticmethod
    def _fence_candidates(st: dict, text: str):
        """只保留最后一个完整行的尾窗和未完成行的开头，长历史无需切出全部正文行。"""
        end = text.rfind("\n")
        if end < 0:
            st["fence_carry"] = text[: MessageCard._FENCE_CARRY_MAX]
            return
        st["fence_carry"] = text[end + 1 : end + 1 + MessageCard._FENCE_CARRY_MAX]
        start = text.rfind("\n", max(0, end - 32), end) + 1
        st["last_line"] = text[max(start, end - 32) : end]
        if "`" not in text and "~" not in text:
            return
        if end <= MessageCard._FENCE_CARRY_MAX:
            if "```" not in text and "~~~" not in text:
                return
            # 短增量直接切行，省去双游标查找。
            for line in text[:end].split("\n"):
                stripped = line.strip()
                if stripped.startswith(("```", "~~~")):
                    yield stripped, line[: line.index(stripped[0])]
            return
        # 分别向前查找两种标记。每行只看首个候选，避免把长回复拆成大量临时字符串。
        backtick = text.find("```", 0, end)
        tilde = text.find("~~~", 0, end)
        while backtick >= 0 or tilde >= 0:
            pos = backtick if tilde < 0 or 0 <= backtick < tilde else tilde
            line_end = text.find("\n", pos)
            line_start = text.rfind("\n", 0, pos) + 1
            indent = text[line_start:pos]
            if not indent or indent.isspace():
                yield text[pos:line_end].rstrip(), indent
            if 0 <= backtick < line_end:
                backtick = text.find("```", line_end + 1, end)
            if 0 <= tilde < line_end:
                tilde = text.find("~~~", line_end + 1, end)

    def _proto_scan_chunk(self, st: dict, chunk: str) -> Tuple[bool, bool, bool, bool]:
        """增量扫描新段，推进协议状态机，返回 (think, tag, tool, fence_chart) 未闭合四元组。

        语义与全文版 _has_unclosed_think / _has_unclosed_registered_tag /
        <tool> 计数 / _has_unclosed_chart_fence 逐项等价：
        - tag/fence 的尾部宽松拦（_PARTIAL_*_TAIL_RE）由 carry/fence_carry 尾窗
          复刻（carry 是 so_far 尾部子串，$ 锚定正则 search 尾窗严格等价）；
        - chunk 边界劈开的不完整 fence 尾行由 fence_carry 延后一拍判定。
        """
        seg = st["carry"] + chunk
        st["carry"] = ""
        if "<" in seg:
            tag_names = frozenset(_registered_tag_names_safe())
            last_end = 0
            for m in MessageCard._PROTO_TAG_RE.finditer(seg):
                last_end = m.end()
                token = m.group()
                closing = token.startswith("</")
                name = token[2:-1] if closing else token[1:-1]
                if name == "think":
                    st["think_open"] = not closing
                elif name == "tool":
                    st["tool_open"] += -1 if closing else 1
                elif name in tag_names:
                    st["tag_open"][name] = not closing
            st["carry"] = self._proto_carry_of(seg[max(last_end, len(seg) - self._PROTO_CARRY_MAX) :], tag_names)
        # fence 逐行推进：完整行立即判定，不完整行存 fence_carry（封顶 256）
        # 同一批内开闭的围栏不会影响最终状态。只为留到下一批的开栏查询插件。
        pending_lang = None
        for stripped, indent in self._fence_candidates(st, st["fence_carry"] + chunk):
            if not st["fence_inside"]:
                st["fence_indent"] = indent
                mo = _CHART_FENCE_OPEN_RE.match(stripped)
                if mo:
                    st["fence_inside"] = True
                    st["fence_marker"] = mo.group(1)
                    pending_lang = mo.group(2)
                    # 复用跨包拼好的开栏行，同一包内已经闭合的代码也能提前准备。
                    if len(stripped) <= 32:
                        # 图表的语言匹配不含 #，高亮要保留 C# 的完整别名。
                        st.setdefault("code_language", stripped[len(mo.group(1)) :].strip().removeprefix("."))
                elif marker := _FENCE_MARKER_RE.match(stripped):
                    st["fence_inside"] = True
                    st["fence_marker"] = marker.group()
                    st["fence_chart"] = False
            elif stripped == st["fence_marker"] and (not indent or indent == st.get("fence_indent")):
                st["fence_inside"] = False
                st["fence_chart"] = False
                pending_lang = None
        if pending_lang is not None:
            st["fence_chart"] = _is_render_fence_lang(pending_lang)
        # 与全文扫描一致，完整闭合行不保留占位。未结束的行只读当前尾窗。
        tag_partial = bool(_PARTIAL_TAG_TAIL_RE.search(st["carry"]))
        tail = st["fence_carry"] or st["last_line"]
        partial = _PARTIAL_FENCE_TAIL_RE.search(tail[-32:])
        fence_partial = bool(
            partial and (partial.group().strip() not in ("```", "~~~") or st["fence_inside"] or st["fence_carry"])
        )
        return (
            st["think_open"],
            any(st["tag_open"].values()) or tag_partial,
            st["tool_open"] > 0,
            (st["fence_inside"] and st["fence_chart"]) or fence_partial,
        )

    def _solidify_text_blocks(self, *, changed_block: dict | None = None) -> None:
        """把流式 pending 片段固化进块的 text/content 字段（幂等、可重入）。

        [E6] 遍历 _content_data 中带 "_pend" 的块，把片段 join 进正式字段并弹出
        键。所有读权威方（_build_incremental_md / get_plain_text / 非流式落定 /
        block-key 计算 / finish 数据层清账）进入前必须经本方法，保证读取口径与
        逐 chunk 直拼逐字节一致；"_pend" 只存在于 UI 卡片层，固化后不进持久化。
        """
        # 懒挂载时每次追加后就固化，只有刚写入的块会有新片段。渲染、导出、落定仍完整清账。
        data = self._content_data
        if not isinstance(data, list):
            return
        blocks = (changed_block,) if changed_block is not None else data
        for block in blocks:
            if not isinstance(block, dict):
                continue
            pend = block.pop("_pend", None)
            if not pend:
                continue
            if block.get("type") == "text":
                block["text"] = str(block.get("text", "") or "") + "".join(pend)
            elif block.get("type") == "reasoning":
                block["content"] = str(block.get("content", "") or "") + "".join(pend)

    def reload_footer_stats(self, entries):
        """插件提交换代后，已落定的历史卡片也同步挂载和卸载。"""
        if self._content_data is None or self._footer_bar is None or sip.isdeleted(self._footer_bar):
            return
        ids = [entry.stat_id for entry in entries]
        if self.__dict__.get("_settled_stats_timer") is not None and all(e.metadata.get("immediate") for e in entries):
            self._cancel_settled_refresh()
        if ids != list(self._footer_stat_labels):
            for pair in self._footer_left_items:
                for widget in pair:
                    if widget is not None and not sip.isdeleted(widget):
                        self._footer_meta.removeWidget(widget)
                        widget.hide()
                        widget.deleteLater()
            self._footer_stat_labels = dict.fromkeys(ids)
            self._footer_left_items = [(None, None)] * len(ids)
            self._footer_stats_info.clear()
        self._refresh_footer_stats(streaming=self._elapsed_start_time is not None)

    def _refresh_footer_stats(
        self, streaming: bool = False, elapsed: float | None = None, token_usage: dict | None = None
    ):
        """回调全部 footer_stat provider 并刷新对应 label（主线程节拍调用）"""
        if self.role != "assistant" or self._footer_bar is None or self._content_data is None or sip.isdeleted(self):
            return
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry.get_instance()
            if not self._footer_stat_labels:
                # 插件可能晚于卡片装载，热更新期间构造的空页脚也要在下一拍恢复。
                entries = registry.watch_footer(self)
                self._footer_stat_labels = dict.fromkeys(entry.stat_id for entry in entries)
                self._footer_left_items = [(None, None)] * len(entries)
        except Exception:
            logger.exception("[MessageCard] 获取页脚统计插件失败")
            return
        if not self._footer_stat_labels:
            self._refresh_footer_separators()
            return
        self._footer_stat_streaming = streaming
        ctx = self._footer_stat_context(streaming=streaming, elapsed=elapsed, token_usage=token_usage)
        for index, (stat_id, label) in enumerate(self._footer_stat_labels.items()):
            try:
                info = registry.get_footer_stat(stat_id)
                previous = self._footer_stats_info.get(stat_id)
                if info is not None and (previous is None or previous() is not info):
                    # 同 ID 热换代会保留 label，但旧预览和悬停计时属于旧 provider。
                    if isinstance(label, _FooterStatLabel):
                        label.dismiss()
                    self._footer_stats_info[stat_id] = weakref.ref(info)
                    self._footer_provider_cost_ema.pop(stat_id, None)
                    self._footer_provider_slow_streak.pop(stat_id, None)
                    self._footer_provider_blocked.discard(stat_id)
                if stat_id in self._footer_provider_blocked:
                    # N8 已拉黑：本会话不再调用该 provider，label 维持空隐藏
                    continue
                text = ""
                if info is not None:
                    val = None
                    try:
                        # N8 软超时护栏：provider 必须主线程跑、无法真超时，
                        # 改跳过策略——EMA 平滑最近耗时，连续 3 拍 EMA>50ms
                        # 则拉黑本会话不再调用（label 置空 + tooltip 说明）。
                        t0 = time.perf_counter()
                        val = info.provider(ctx)
                        cost_ms = (time.perf_counter() - t0) * 1000.0
                        prev_ema = self._footer_provider_cost_ema.get(stat_id)
                        ema = (
                            cost_ms
                            if prev_ema is None
                            else self._FOOTER_SLOW_EMA_ALPHA * cost_ms
                            + (1.0 - self._FOOTER_SLOW_EMA_ALPHA) * prev_ema
                        )
                        self._footer_provider_cost_ema[stat_id] = ema
                        if ema > self._FOOTER_SLOW_COST_MS:
                            streak = self._footer_provider_slow_streak.get(stat_id, 0) + 1
                            self._footer_provider_slow_streak[stat_id] = streak
                            if streak >= self._FOOTER_SLOW_STREAK_LIMIT:
                                self._footer_provider_blocked.add(stat_id)
                                if label is not None:
                                    label.setText("")
                                    label.setToolTip("该信息项已停用（响应过慢）")
                                    label.hide()
                                continue
                        else:
                            self._footer_provider_slow_streak[stat_id] = 0
                    except Exception as e:
                        logger.warning(f"[MessageCard] footer_stat {stat_id} provider 失败: {e}")
                    if val is not None and not callable(getattr(val, "get", None)):
                        logger.warning(f"[MessageCard] footer_stat {stat_id} 应返回字典或 None")
                        val = None
                    if val and (text := str(val.get("text") or "")):
                        if label is None:
                            label = self._ensure_footer_value(index)
                            self._footer_stat_labels[stat_id] = label
                            label.preview.connect(lambda key=stat_id: self._preview_footer_stat(key))
                            label.clicked.connect(lambda key=stat_id: self._activate_footer_stat(key))
                        label.set_value(text, info, val.get("decoration"))
                        color = val.get("color")
                        tip = val.get("tooltip")
                        if getattr(label, "_stat_color", None) != color:
                            label._stat_color = color
                            label.setStyleSheet(f"color: {color};" if color else "")
                        if label.toolTip() != (tip or ""):
                            label.setToolTip(str(tip or ""))
                            if tip:
                                install_hover_tooltip(label)
                if label is None:
                    continue
                if not text:
                    # provider 返回 None / 插件已注销 → 隐藏（分隔点联动收敛）
                    if label.text():
                        label.setText("")
                        label.setVisible(False)
                    continue
                label.setVisible(True)
            except RuntimeError:
                # 🛡️ label 可能已被 C++ 侧销毁（deleteLater 排队中），跳过该成员
                continue
        self._refresh_footer_separators()

    def _activate_footer_stat(self, stat_id):
        from ..ui_plugin_registry import UIPluginRegistry

        info = UIPluginRegistry.get_instance().get_footer_stat(stat_id)
        ref = self._footer_stats_info.get(stat_id)
        if info and ref and ref() is info and callable(callback := info.metadata.get("on_click")):
            try:
                callback(self._footer_stat_context())
            except Exception:
                logger.exception(f"[MessageCard] footer_stat {stat_id} 点击失败")

    def _preview_footer_stat(self, stat_id):
        from ..ui_plugin_registry import UIPluginRegistry

        info = UIPluginRegistry.get_instance().get_footer_stat(stat_id)
        ref = self._footer_stats_info.get(stat_id)
        if not info or not ref or ref() is not info:
            return
        from ..utils.theme_manager import theme_manager

        label = self._footer_stat_labels.get(stat_id)
        callback = info.metadata.get("tooltip_factory")
        if label is not None and label.isVisible() and label._tip is None and callable(callback):
            try:
                # 悬停不能消费其他 provider 下一拍的 live_text_delta。
                ctx = self._footer_stat_context()
                if getattr(self, "_footer_stat_streaming", False):
                    ctx.update(streaming=True, live_text=self._stream_text_snapshot(), live_gen_s=self._stream_gen_s)
                    if self._elapsed_start_time is not None:
                        ctx["elapsed"] = max(0.0, time.time() - self._elapsed_start_time)
                ctx["is_dark"] = not theme_manager.is_light_theme()
                tip = callback(ctx)
                if isinstance(tip, QWidget):
                    label.show_preview(tip)
            except Exception:
                logger.exception(f"[MessageCard] footer_stat {stat_id} 预览失败")

    def _footer_actions_for_role(self):
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            return [
                info
                for info in UIPluginRegistry.get_instance().get_footer_actions()
                if getattr(info, "role", "assistant") in (self.role, "both")
            ]
        except Exception:
            return []

    def _add_footer_actions(self, buttons, entries):
        if not entries:
            return
        from PyQt5.QtGui import QIcon

        try:
            from ..utils.theme_manager import theme_manager

            light = theme_manager.is_light_theme()
        except Exception:
            light = False
        for info in entries:
            if info is None:
                continue  # 用户按钮懒创建前插件可能已卸载。
            try:
                path = info.icon_light_path if light and info.icon_light_path else info.icon_path
                button = buttons.add_button(QIcon(str(path)) if path else QIcon(), info.tooltip or "")
                key = (info.plugin_name, info.action_id)
                button.clicked.connect(lambda _c=False, key=key: self._on_footer_plugin_action(key))
            except Exception as e:
                logger.warning(f"[MessageCard] 页脚插件按钮 {getattr(info, 'action_id', '?')} 构建失败: {e}")

    def _current_footer_action(self, key):
        """历史按钮仅保存所属插件与动作名，卸载或角色变更后不再派发旧动作。"""
        from ..ui_plugin_registry import UIPluginRegistry

        plugin, action_id = key
        info = UIPluginRegistry.get_instance().get_footer_action(action_id)
        if info is not None and info.plugin_name == plugin and info.role in (self.role, "both"):
            return info
        return None

    def _on_footer_plugin_action(self, key):
        """页脚插件按钮点击 → 派发 on_click(context)"""
        info = self._current_footer_action(key)
        cb = getattr(info, "on_click", None)
        if cb is None:
            return
        try:
            cb(self._footer_stat_context())
        except Exception as e:
            logger.warning(f"[MessageCard] footer_action {getattr(info, 'action_id', '?')} 回调失败: {e}")

    def _stream_text_clear(self, *, active=True):
        """重置累计原文及其采样时钟，避免新流继承旧的吞吐量。"""
        self._stream_text_parts = [] if active else None
        state = self.__dict__
        state.pop("_stream_text_acc", None)
        state.pop("_stream_text_cursor", None)
        state.pop("_stream_gen_s", None)
        state.pop("_stream_last_text_t", None)
        state.pop("_stream_first_text_t", None)
        state.pop("_last_live_stat_refresh", None)
        state.pop("_footer_running_tools", None)
        state.pop("_last_stream_activity", None)

    def start_elapsed_tracking(self):
        """开始实时计时（流式输出时调用）"""
        if self.role != "assistant" or self._footer_bar is None or self._content_data is None or sip.isdeleted(self):
            return
        self._cancel_settled_refresh()
        self._footer_elapsed = None
        self._footer_usage = {}
        self._elapsed_start_time = time.time()
        self._stream_text_clear()
        self._show_waiting_indicator()
        self._refresh_footer_stats(streaming=True)
        self._elapsed_timer.start(1000)

    def resume_elapsed_tracking(self, started_at: Optional[float] = None) -> None:
        """切回运行中会话：恢复页脚耗时计时与插件 stat 刷新节拍。

        与 start_elapsed_tracking 的差别：不重置已有计时（驻留卡 / 已起拍的卡
        保留原起点），只为缺计时的重建卡补起点并拉起 1s 节拍；不重建等待首字
        指示器（重建卡已有正文）。``started_at`` 是该轮响应开始时刻（wall
        clock），缺省以当前时刻起算。
        """
        if self.role != "assistant" or self._footer_bar is None or self._content_data is None or sip.isdeleted(self):
            return
        try:
            self._cancel_settled_refresh()
            self._set_footer_streaming(True)
            if self._elapsed_start_time is None:
                self._elapsed_start_time = float(started_at) if started_at else time.time()
            if not self._elapsed_timer.isActive():
                self._elapsed_timer.start(1000)
            elapsed = max(0.0, time.time() - self._elapsed_start_time)
            # 立刻刷一拍：tps 等 footer_stat 切回当拍就恢复，不等 1s 节拍
            self._refresh_footer_stats(streaming=True, elapsed=elapsed)
        except RuntimeError:
            # 延迟回调可能遇到已销毁 label；保持与 set_meta_info 同口径的防御
            pass

    def _update_elapsed_display(self):
        """实时更新耗时显示 + 插件页脚信息项（流式跟随刷新）"""
        if self._elapsed_start_time is None:
            self._stop_existing_timer("_elapsed_timer")
            return
        # [V1] 可见性门控：隐藏 tab 跳过 label setText（空转），
        # elapsed 基于 _elapsed_start_time 绝对时间戳计算，恢复后数值依然准确。
        if not self.isVisible():
            return
        elapsed = time.time() - self._elapsed_start_time
        if self._waiting_active and self._waiting_indicator is not None:
            self._waiting_indicator.set_elapsed(elapsed)
        # 复用可见卡片的秒级节拍，只更新运行行，避免重新解析整条消息。
        running = self.__dict__.get("_footer_running_tools")
        if running:
            now = time.monotonic()
            durations = {cid: int(now - start) for cid, (start, _) in running.items() if now - start >= 2}
            if durations:
                self._show_tool_elapsed(durations)
        # 插件信息项流式跟随（live 估算数据在 context 里，口径由 provider 定）
        self._refresh_footer_stats(streaming=True, elapsed=elapsed)

    def _show_tool_elapsed(self, durations: dict[str, int]) -> None:
        viewer = self.viewer
        if isinstance(viewer, QObject) and sip.isdeleted(viewer):
            return
        if update := getattr(viewer, "update_tool_elapsed", None):
            update(durations)

    def _show_waiting_indicator(self):
        """首个 chunk 前显示等待指示器（纯 Qt 层），隐藏空正文容器避免空气泡。"""
        if self.role != "assistant":
            return
        if self._waiting_indicator is None:
            self._waiting_indicator = _WaitingIndicator(self._assistant_bubble)
            self._assistant_bubble.layout().addWidget(self._waiting_indicator)
        ind = self._waiting_indicator
        ind.set_colors(self._theme["muted"], self._theme["accent"])
        ind.set_elapsed(0.0)
        ind.show()
        self._viewer_container.hide()
        self._waiting_active = True
        if self._footer_bar is not None:
            self._footer_bar.hide()
            self._set_footer_streaming(True)

    def _dismiss_waiting_indicator(self):
        """首个 chunk 到达 / 流式结束：撤下等待指示器，恢复正文容器与页脚计时。"""
        if not getattr(self, "_waiting_active", False):
            return
        self._waiting_active = False
        if self._footer_bar is not None:
            self._footer_bar.show()
        ind = self._waiting_indicator
        if ind is not None:
            try:
                ind.hide()
            except RuntimeError:
                pass
        try:
            self._viewer_container.show()
        except RuntimeError:
            pass
        self._refresh_footer_stats(streaming=self._elapsed_start_time is not None)

    def _build_avatar_style(self):
        font_css = get_font_family_css()
        if self.role in ("welcome", "assistant"):
            return ""
        # 头像直径 30px：首字母字号取 16px（直径的 ~53%），
        # 与项目卡片 _SquareAvatar(14/24≈58%) 比例接近，避免字符过小看不清。
        # 字色按头像底色自适应：真黑主题 USER_CARD_ACCENT 为纯白，
        # 硬编码 #FFFFFF 会让首字母在纯黑主题下完全消失。
        return f"""
            QLabel {{
                {font_css} font-size: {scale_font_size(16)}px;
                color: {readable_text_on(self._theme["accent"])};
                font-weight: 700;
                background: {self._theme["accent"]};
                border: 1px solid rgba(255,255,255,0.12);
                border-radius: 15px;
                padding: 0px;
            }}
        """

    # ========== 欢迎卡片 mode 切换（自绘胶囊 tabs）==========
    # 首页沿用 sessions 配置键，兼容已有设置。其余 tab 由插件通过
    # ``UIPluginRegistry.register_welcome_tab`` 动态注入（如 更新），
    # 卸载/禁用对应插件后该 tab 自动消失，无需主程序介入。
    # 标签文字统一剥离前导 emoji（见 _strip_label_emoji），与顶栏 / 工作台页签
    # 共用「纯文字胶囊」视觉语言；插件 label 字面量无需改动。
    _WELCOME_MODE_ITEMS = [
        ("sessions", "首页"),
    ]

    #: 卡片内 tab 文字基准字号：比顶栏（13）略小，与卡片内分区标题（12）同档
    _WELCOME_TAB_FONT = 12

    @staticmethod
    def _strip_label_emoji(label: str) -> str:
        """剥离标签前导 emoji / 符号及分隔空白

        插件 label 常见形如 ``"🤖 助手"`` / ``"📜 更新"``。彩色 emoji 与卡片内
        线性图标体系混排显脏，这里统一在渲染层清洗：插件契约与字面量不动，
        主程序单方面决定呈现方式，后续新增 tab 自动受益。
        """
        s = (label or "").strip()
        stripped = re.sub(r"^[^\w\u4e00-\u9fff]+", "", s, flags=re.UNICODE).strip()
        return stripped or s

    def _welcome_tab_specs(self) -> list:
        """当前欢迎 tab 规格：[(mode_key, 显示文本), ...]

        内置项在前，插件注册项按注册序追加（与旧 SegmentedWidget 顺序一致）。
        """
        specs = [(key, self._strip_label_emoji(label)) for key, label in self._WELCOME_MODE_ITEMS]
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            tabs = UIPluginRegistry.get_instance().get_welcome_tabs()
            specs.extend((key, self._strip_label_emoji(info.label)) for key, info in tabs.items())
        except Exception:
            return specs

        # 去掉前缀图标后可能只剩两个同名的「用量」。仅在重名时查询插件显示名。
        from collections import Counter

        counts = Counter(label for _, label in specs)
        if all(n == 1 for n in counts.values()):
            return specs

        from ..dependencies import plugin_catalog, plugin_display

        manager = plugin_catalog
        used = {label for key, label in specs if key not in tabs or counts[label] == 1}
        for index, (key, label) in enumerate(specs):
            if key not in tabs or counts[label] == 1:
                continue
            plugin = manager.get_plugin(tabs[key].plugin_name) if manager.is_initialized() else None
            name = plugin_display.plugin_display_name(plugin.manifest) if plugin else ""
            if not name or name in used:
                name = f"{label} · {key}"
            specs[index] = (key, name)
            used.add(name)
        return specs

    def _build_welcome_mode_tabs(self, parent_layout):
        """构建欢迎 tab 条（welcome 角色专属）：卡片底部独立一行

        与顶栏 / 工作台页签共用同一套组件（``CustomTabButton`` +
        ``TabIndicatorController`` 滑动胶囊）：未选中透明底、hover 前景色 6%、
        选中前景色 14% 底 + 文字提亮加粗。FlowLayout 负责自动折行，其
        minimumWidth 只取最宽单个子项，不会把卡片撑宽。
        """
        host = _WelcomeTabHost(self)
        self._welcome_tab_host = host
        host.setStyleSheet("background: transparent;")
        # 高度策略：FlowLayout 的 heightForWidth 已是真实折行高度，但 Qt5 在
        # 「子布局带 heightForWidth」的子 widget 上会用 **minimumWidth** 估高
        # （本项目 P010 记录过 PyQt5 不派发 Python 侧 sizeHint override）——
        # 6 个 tab 会被当成 3 行 = 90px，实际 1 行只需 30px，多出的就是卡片
        # 底部空白。这里不依赖 Qt 估高：布局跑完后按实测宽度主动设高
        # （见 _sync_welcome_tab_host_height）。
        _sp = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        host.setSizePolicy(_sp)
        bar = FlowLayout(host, spacing=6, alignment=Qt.AlignHCenter, margins=(4, 4, 4, 0), balance_rows=True)
        self._welcome_tabs_bar_layout = bar
        parent_layout.addWidget(host)

        # 滑动指示器：构造必须早于任何按钮加入，天然垫在按钮之下
        self._welcome_indicator_ctl = TabIndicatorController(
            host,
            self,
            self._welcome_tab_active_geometry,
        )
        self._rebuild_welcome_tab_buttons(current_mode=self._welcome_mode or None)

    def _sync_welcome_tab_host_height(self) -> None:
        """按 FlowLayout 在**当前实测宽度**下的折行结果给宿主设高

        窗口 resize 导致 tab 重新折行时必须重调，否则高度停在旧行数
        （多一行会被裁、少一行留空白）。
        """
        host = self._welcome_tab_host
        bar = self._welcome_tabs_bar_layout
        if host is None or bar is None:
            return
        width = host.width()
        if width <= 0:
            return
        try:
            if isinstance(host, _WelcomeTabHost):
                host.sync_row_height()
            else:  # 兼容热重载保留的旧宿主实例
                h = bar.heightForWidth(width)
                if h > 0 and host.height() != h:
                    host.setFixedHeight(h)
        except RuntimeError:
            self._welcome_tab_host = None
            self._welcome_tabs_bar_layout = None

    def _welcome_tab_active_geometry(self):
        """当前激活 tab 按钮的几何（无激活项 / 控件已销毁返回 None）"""
        try:
            idx = self._welcome_tab_ids.index(self._welcome_mode)
        except ValueError:
            return None
        if not (0 <= idx < len(self._welcome_tab_buttons)):
            return None
        try:
            return self._welcome_tab_buttons[idx].geometry()
        except RuntimeError:
            return None

    def _rebuild_welcome_tab_buttons(self, current_mode: Optional[str] = None) -> None:
        """按当前注册表重建 tab 按钮（重建后同步高亮 + 胶囊钉位）"""
        bar = self._welcome_tabs_bar_layout
        if self._welcome_tab_host is None or bar is None:
            return
        while bar.count():
            item = bar.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                # 先断父子再预约删除：仅 deleteLater 在事件循环繁忙期会留残影
                # （对齐工作台页签重建的同款教训）
                w.setParent(None)
                w.hide()
                w.deleteLater()
        self._welcome_tab_buttons = []
        self._welcome_tab_ids = []
        self._welcome_tab_labels = []

        for mode_key, label in self._welcome_tab_specs():
            btn = CustomTabButton(
                mode_key,
                label,
                self._welcome_tab_host,
                indicator_managed=True,
                font_size=self._WELCOME_TAB_FONT,
            )
            btn.clicked.connect(self._on_welcome_mode_tab_clicked)
            bar.addWidget(btn)
            # 已显示的宿主里，Qt 会延迟显示新加的按钮。FlowLayout 会跳过
            # 隐藏项，立即算高就只剩 4px 边距；先显示按钮再同步宿主高度。
            btn.show()
            self._welcome_tab_buttons.append(btn)
            self._welcome_tab_ids.append(mode_key)
            self._welcome_tab_labels.append(label)

        target = current_mode if current_mode in self._welcome_tab_ids else None
        if target is None and self._welcome_tab_ids:
            # 仅在尚未确定 mode（首次构建）时回落首项；已有 mode 但对应 tab 消失
            # （插件卸载）时不改写，交给上层失效重建决定去向
            if not self._welcome_mode:
                self._welcome_mode = self._welcome_tab_ids[0]
            target = self._welcome_mode if self._welcome_mode in self._welcome_tab_ids else None
        for i, btn in enumerate(self._welcome_tab_buttons):
            btn.set_active(self._welcome_tab_ids[i] == target)
        # 只有内置首页时没有切换目标，插件增加页签后恢复整行。
        self._welcome_tab_host.setVisible(len(self._welcome_tab_ids) > 1)
        self._apply_welcome_tabs_font()
        self._sync_welcome_tab_host_height()
        self._schedule_welcome_indicator_snap()

    def _schedule_welcome_indicator_snap(self) -> None:
        """延迟一拍把指示器钉到激活 tab（本帧布局尚未收敛，读到的几何是旧值）

        ⚠️ 用绑定 card 生命周期的 QTimer 而非裸 ``QTimer.singleShot(0, ...)``：
        延迟窗口内卡片被销毁（会话切换 / 标签页关闭）时 singleShot 仍会回调，
        对已释放控件取几何 → ACCESS_VIOLATION（同 _defer_emit 的 P050 根因）。
        """
        ctl = self._welcome_indicator_ctl
        if ctl is None:
            return
        timer = QTimer(self)
        timer.setSingleShot(True)

        def _run() -> None:
            try:
                self._snap_welcome_indicator()
            finally:
                timer.deleteLater()

        timer.timeout.connect(_run)
        timer.start(0)

    def _snap_welcome_indicator(self) -> None:
        ctl = self._welcome_indicator_ctl
        if ctl is None:
            return
        try:
            ctl.snap_to_active()
        except RuntimeError:
            self._welcome_indicator_ctl = None

    def _apply_welcome_tabs_font(self):
        """欢迎 tabs 适配系统字号

        CustomTabButton 的文字样式由 ``_apply_label_color`` 写死 font-size，
        走 ``apply_font_size_to_widget`` 的 setFont 覆盖不到；这里显式按当前
        delta 重设（首次构建 + _apply_runtime_ui_settings 字体块都会调用）。
        """
        if isinstance(getattr(self, "viewer", None), _EmptyWelcomeViewer):
            self.viewer.apply_style(self)
        fs = scale_font_size(self._WELCOME_TAB_FONT)
        for btn in self._welcome_tab_buttons:
            try:
                btn.set_font_size(fs)
            except RuntimeError:
                continue

    def _sync_welcome_tab_active(self, mode: str, animate: bool = False) -> None:
        """把 tab 高亮 + 滑动胶囊对齐到 mode（控件已销毁时静默跳过）

        ``animate=True`` 仅用于用户点击（胶囊滑过去）；其余路径用 False
        （布局平移 / 静态刷新场景下瞬移，避免动画被自己的副作用打断）。
        """
        if mode not in self._welcome_tab_ids:
            return
        for i, btn in enumerate(self._welcome_tab_buttons):
            try:
                btn.set_active(self._welcome_tab_ids[i] == mode)
            except RuntimeError:
                continue
        ctl = self._welcome_indicator_ctl
        if ctl is None:
            return
        try:
            geom = self._welcome_tab_active_geometry()
            if geom is not None:
                ctl.move_to(geom, animate=animate)
        except RuntimeError:
            self._welcome_indicator_ctl = None

    def _on_welcome_mode_tab_clicked(self, mode: str):
        """tab 点击：滑动胶囊 + 切 mode + 重渲染 body（不重建 QWebEngineView）"""
        deferred = self._welcome_deferred_mode
        self._welcome_deferred_mode = ""
        if mode == self._welcome_mode:
            # 选择当前系统 fallback 也是用户明确的偏好，勿在插件回来时抢回去。
            if deferred:
                self.welcomeModeChanged.emit(mode)
            return
        # 先落 mode：``_sync_welcome_tab_active`` 经 ``_welcome_tab_active_geometry``
        # 按 self._welcome_mode 定位目标按钮，顺序反了会读到旧项几何 → 胶囊不动。
        self._welcome_mode = mode
        self._sync_welcome_tab_active(mode, animate=True)
        # sync_tab=False：重渲染不能把刚起的滑动动画瞬移掉
        self.set_welcome_mode(mode, sync_tab=False)
        self.welcomeModeChanged.emit(mode)

    def _get_welcome_window_context(self) -> dict:
        """获取当前窗口的 UI 上下文（注入插件 render_func 用）

        多窗口隔离：每张欢迎卡片持有自己窗口的 context provider（创建时由
        create_welcome_card 传入 window._build_ui_context），渲染插件 tab 时
        读到的 project_root / project_name 属于**本窗口**，不会因标签页切换
        或全局配置变更而串成其他窗口的项目。
        """
        if self._welcome_ctx_provider is not None:
            try:
                ctx = self._welcome_ctx_provider()
                if isinstance(ctx, dict):
                    return ctx
            except Exception:
                pass
        return {}

    def set_welcome_mode(self, mode: str, *, sync_tab: bool = True):
        """切换欢迎卡片模式（同步 active tab + 重渲染 body）

        所有 mode 统一走 ``_render_welcome_body`` 分发（内置 sessions /
        插件注册 tab），插件 fetcher 完成后通过 UIEventBus 通知本卡片
        再次调 ``set_welcome_mode`` 强制重渲染当前 mode（见 _subscribe_welcome_refresh）。

        Args:
            sync_tab: False 时不动 tab 高亮（点击路径已自行同步，且需要保留
                滑动动画，不能在这里用 animate=False 把它盖掉）。
        """
        self._welcome_mode = mode
        # 静态刷新路径（插件数据到达 / 外部改 mode）不经点击处理，高亮与胶囊
        # 必须在这里收敛，否则 tab 会停在旧项上。
        if sync_tab:
            self._sync_welcome_tab_active(mode, animate=False)
        context = self._get_welcome_window_context()
        body_html = _render_welcome_body(mode, [], [], context)
        self._render_welcome_with_body(body_html)
        self._welcome_project_context = self._welcome_project_signature(context)
        self._welcome_context_dirty = False

    @staticmethod
    def _welcome_project_signature(context) -> tuple:
        return (str(context.get("project_name") or ""), str(context.get("project_root") or ""),
                bool(context.get("is_temp_scope")))

    def _defer_welcome_registry_refresh(self, host) -> bool:
        """隐藏欢迎页保持原卡片直到可见，避免插件加载期间同步重渲后台窗口。"""
        if self.role != "welcome" or self._parent is not host:
            return False
        if (self.isVisible() and getattr(host, "_displayed_session_id", None) is None
                and not getattr(host, "_welcome_project_switch_pending", False)):
            return False
        self._welcome_registry_dirty = True
        return True

    def _schedule_deferred_welcome_registry_refresh(self) -> None:
        if not (self._welcome_registry_dirty or self._welcome_context_dirty) or self._welcome_registry_refresh_queued:
            return
        self._welcome_registry_refresh_queued = True
        timer = QTimer(self)
        timer.setSingleShot(True)

        def refresh():
            try:
                self._welcome_registry_refresh_queued = False
                if not (self._welcome_registry_dirty or self._welcome_context_dirty):
                    return
                if not self.isVisible() or getattr(self, "_pending_delete", False):
                    return
                host = self._parent
                wid = getattr(host, "_window_id", None)
                if getattr(host, "_welcome_card_cache", {}).get(wid) is not self:
                    return
                # 插件注册表和项目上下文都变动时，由同一次 body 渲染消费两者。
                if not host._prepare_cached_welcome_card(self):
                    # 仅在本卡仍是窗口的当前缓存时走旧版的重建兜底。
                    host._invalidate_welcome_card()
                    if getattr(host, "_displayed_session_id", None) is None:
                        host._schedule_initial_welcome()
            except Exception:
                logger.exception("[MessageCard] deferred welcome registry refresh failed")
            finally:
                timer.deleteLater()

        timer.timeout.connect(refresh)
        timer.start(0)

    def _welcome_own_window_id(self) -> str:
        """本卡片所属窗口 ID（用于过滤 window_id 定向的欢迎 tab 刷新事件）

        先走零成本的父链属性，最后才回退 ctx provider（_build_ui_context 会构造
        theme colors / services / capabilities 投影，不能每次事件都付这个成本）。
        """
        wid = str(getattr(getattr(self, "_parent", None), "_window_id", "") or "")
        if wid:
            return wid
        try:
            wid = str(getattr(self.window(), "_window_id", "") or "")
        except Exception:
            wid = ""
        if wid:
            return wid
        ctx = self._get_welcome_window_context()
        if isinstance(ctx, dict):
            return str(ctx.get("window_id") or "")
        return ""

    # ── 欢迎 tab 异步刷新事件订阅（通用机制，零业务字面量）──────────────
    def _subscribe_welcome_tab_refresh(self) -> None:
        """订阅 ``EV_WELCOME_TAB_REFRESHED``：插件 fetcher / 数据源完成时通知卡片重渲。

        仅匹配当前 ``self._welcome_mode`` 的 mode_key（payload 由插件声明），
        不匹配则忽略；payload 带 ``window_id`` 时只响应本窗口（缺省 = 全窗口，
        见 ``ui_event_bus.EV_WELCOME_TAB_REFRESHED`` 契约；无法判定自身 window_id
        时按全窗口响应，fail-open）。widget 销毁时自动退订，防止悬挂 callback。
        """
        from ..dependencies import base_events, event_bus

        def _on_refresh(payload):
            if sip.isdeleted(self) or self._content_data is None:
                return
            mode_key = payload.get("mode_key")
            if not mode_key or mode_key != self._welcome_mode:
                return
            # window_id 定向：只刷目标窗口的卡片，其他窗口的欢迎卡片不跟着重渲。
            target_wid = str(payload.get("window_id") or "")
            if target_wid:
                own_wid = self._welcome_own_window_id()
                if own_wid and own_wid != target_wid:
                    return
            # 窗口级欢迎页可能已停在后台；数据源刷新也延迟到下一次显示。
            host = self._parent
            wid = getattr(host, "_window_id", None)
            if getattr(host, "_welcome_card_cache", {}).get(wid) is self and self._defer_welcome_registry_refresh(host):
                return
            # 插件 tab 数据刷新走增量：只换 #welcome-plugin-root，问候语与
            # tab 栏不动（整页 set_content 会重建整张卡片 → 可见闪动/高度抖动）。
            if self._refresh_welcome_plugin_incremental(self._welcome_mode):
                return
            # 绕过 _on_welcome_mode_tab_clicked 的等值短路，强制重渲染当前 mode
            self.set_welcome_mode(self._welcome_mode)

        self._welcome_refresh_cb = _on_refresh
        bus = event_bus()
        event = base_events.EV_WELCOME_TAB_REFRESHED
        bus.subscribe(event, _on_refresh)
        self._unsubscribe_welcome = lambda: bus.unsubscribe(event, _on_refresh)
        self.destroyed.connect(self._unsubscribe_welcome)

    def _is_builtin_empty_welcome(self, content) -> bool:
        if self._welcome_mode != "sessions" or not self._welcome_greeting:
            return False
        if content != f"### 👋 {self._welcome_greeting}\n\n{_EMPTY_WELCOME_HTML}\n":
            return False
        from ..ui_plugin_registry import UIPluginRegistry

        return "sessions" not in UIPluginRegistry.get_instance().get_welcome_tabs()

    def _render_welcome_with_body(self, body_html: str):
        """统一的 body 渲染入口：拼接 greeting + 写入 viewer（markdown 路径）

        切换插件后返回首页时沿用原问候语。
        """
        welcome_md = body_html
        self._welcome_home = self._welcome_mode == "sessions" and body_html == _EMPTY_WELCOME_HTML
        self.welcomeLayoutChanged.emit()
        if self._welcome_home:
            welcome_md = f"### 👋 {self._welcome_greeting}\n\n{body_html}\n"
        if self.viewer is not None and self._lazy_rendered:
            self.set_content(welcome_md)
        else:
            self._pending_content = None
            self._pending_welcome_md = welcome_md

    def set_welcome_content(
        self,
        recent_sessions: list,
        top_by_count: list,
        mode: str = "sessions",
        context_provider: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        """一次性设置欢迎卡片数据 + 初始 mode（被 create_welcome_card 调用）

        Args:
            recent_sessions: 旧调用兼容参数，首页不展示历史
            top_by_count: 旧调用兼容参数，首页不展示历史
            mode: 初始欢迎模式（sessions / 插件注册 tab）
            context_provider: 窗口上下文提供者（无参回调 → dict）。多窗口隔离：
                渲染插件 tab 时注入当前窗口的 project_root / project_name /
                window_id，避免插件回读全局状态导致跨标签页内容串项目。
        """
        self._welcome_ctx_provider = context_provider
        self._welcome_mode = mode
        # 初始 mode 由 resolve_initial_welcome_mode 解析（可能是插件 tab），
        # 与已建好的按钮集合对齐高亮；mode 不在集合内时安装点已回落首项
        self._sync_welcome_tab_active(mode, animate=False)
        self._schedule_welcome_indicator_snap()
        context = self._get_welcome_window_context()
        body_html = _render_welcome_body(mode, [], [], context)
        self._welcome_greeting = get_random_greeting()
        self._render_welcome_with_body(body_html)
        self._welcome_project_context = self._welcome_project_signature(context)
        self._welcome_context_dirty = False

    def _refresh_welcome_plugin_incremental(self, mode: str) -> bool:
        """插件 tab 数据刷新：只替换 #welcome-plugin-root 的 innerHTML。

        整页 set_content 会重建问候语 / tab 栏 / WebEngine 内容，切换助手或
        开关这类「同 tab 内数据变化」会看到一次明显闪动与高度抖动。这里只
        原地替换插件内容，让视口按新内容的自然高度居中。

        Returns:
            True = 已提交增量替换；False = viewer 未就绪 / 不可见 / 非插件 tab，
            调用方回退整页渲染。
        """
        try:
            viewer = getattr(self, "viewer", None)
        except RuntimeError:
            return False
        if viewer is None or not getattr(self, "_lazy_rendered", False):
            return False
        if isinstance(viewer, _EmptyWelcomeViewer):
            return False
        if not viewer.isVisible():
            return False
        context = self._get_welcome_window_context()
        plugin_html = _render_plugin_tab_html(mode, context)
        if plugin_html is None:
            return False
        try:
            page = viewer.page()
            if page is None or not getattr(viewer, "_is_js_ready", False):
                return False
            payload = json.dumps(plugin_html).decode("utf-8")
            # 一次替换不需要跨帧锁高，否则短面板会沿用旧面板的高度和滚动范围。
            page.runJavaScript(
                "var _r=document.getElementById('welcome-plugin-root');"
                "if(_r){"
                "const active=document.activeElement;"
                "const focusId=_r.contains(active) && active.dataset.welcomeFocus;"
                f"_r.innerHTML={payload};"
                "if(focusId){const el=document.getElementById(focusId);"
                "if(el && _r.contains(el))el.focus({preventScroll:true});}"
                "}"
            )
            self._welcome_project_context = self._welcome_project_signature(context)
            self._welcome_context_dirty = False
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_refresh_welcome_plugin_incremental] failed: {e}")
            return False

    def _resolve_identity(self):
        from ..dependencies import identities

        host = self._parent
        manager = getattr(host, "session_manager", None)
        session = manager.get_current_session() if manager is not None else None
        return identities.resolve_for_message(
            self._source_message,
            "user" if self.role == "user" else "assistant",
            session_id=getattr(session, "session_id", "") or "",
            team_agent=getattr(host, "_team_agent_name", "") or "",
            window_id=getattr(host, "_window_id", "") or "",
        )

    def _ensure_identity(self):
        """消息自带快照优先，首次解析失败时回落默认身份。"""
        if self._identity is None:
            try:
                self._identity = self._resolve_identity()
            except Exception:
                from ..dependencies import identities

                self._identity = identities.MessageIdentity(name="Drifox" if self.role != "user" else "")
        return self._identity

    def refresh_identity(self) -> None:
        """首包到达时重新解析身份，反映占位卡创建之后才执行的助手切换钩子。"""
        try:
            identity = self._resolve_identity()
            changed = identity != self._identity
            self._identity = identity
            if changed and self._identity_header is not None:
                self._identity_header.set_identity(identity)
        except Exception:
            pass  # 插件换代失败时保留原身份。

    def _identity_enabled(self) -> bool:
        """身份行显示开关（设置项，默认关；取配置失败时视为关闭）"""
        try:
            from ..dependencies import base_settings

            return bool(base_settings().ui_message_identity.value)
        except Exception:
            return False

    def _sync_identity_visibility(self, enabled: bool) -> None:
        """已有消息随设置切换身份行，保留正文和正在流式输出的视图。"""
        header = self._identity_header
        if enabled and header is None:
            right = self.role == "user"
            header = self._build_identity_header(self, align_right=right)
            if header is not None:
                if right:
                    self.layout().insertWidget(0, header, 0, Qt.AlignRight)
                else:
                    self.layout().insertWidget(0, header)
        if header is not None:
            header.setVisible(enabled)
            if enabled and self.role == "user":
                self._sync_identity_header_width()
            self.updateGeometry()

    def _build_identity_header(self, parent, align_right: bool):
        """构建身份行控件（两行：名称 + 时间）；开关关闭或不适用时返回 None。"""
        if not self._identity_enabled():
            return None
        try:
            from .modules.identity_header import IdentityHeader

            header = IdentityHeader(
                self._ensure_identity(),
                align_right=align_right,
                parent=parent,
                timestamp=self.timestamp or "",
                time_color=self._theme["muted"],
            )
            self._identity_header = header
            return header
        except Exception:
            return None

    def _build_card_header(self, main: QVBoxLayout):
        """头部：头像 + 名称/副标题 + 时间戳/模型名 + 顶部操作按钮 + 分隔线

        仅 welcome 卡片使用；assistant 全减模式无头部（见 _setup_ui）；
        user 卡片为简洁气泡（见 _setup_user_bubble）。
        """
        if self.role == "assistant":
            # 身份行：头像 + 显示名（助手在左）。开关关闭时保持原有「全减模式」。
            header = self._build_identity_header(parent=self, align_right=False)
            if header is not None:
                main.addWidget(header)
            return
        if self.role == "welcome":
            # 欢迎卡片：无头部（不画头像行 / 标题 / 分隔线），首屏直接从问候语开始。
            return
        top = QHBoxLayout()
        top.setContentsMargins(4, 0, 4, 0)
        top.setSpacing(6)

        av = QLabel(self)
        self._av_label = av
        if self.role in ("welcome", "assistant"):
            # 品牌图标头像
            av_icon = get_icon("drifox")
            pixmap = av_icon.pixmap(28, 28)
            av.setPixmap(pixmap)
            av.setFixedSize(30, 30)
            av.setAlignment(Qt.AlignCenter)
        else:
            av_icon = get_icon("用户")
            pixmap = av_icon.pixmap(28, 28)
            av.setPixmap(pixmap)
            av.setFixedSize(30, 30)
            av.setAlignment(Qt.AlignCenter)

        font_css = get_font_family_css()
        top.addWidget(av)
        # assistant / user 路径：title_wrap + 模型名/时间戳 + 顶部操作按钮
        title_wrap = QWidget(self)
        title_layout = QVBoxLayout(title_wrap)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(1)

        nm_l = QLabel(self._theme["title"], self)
        self._name_label = nm_l
        nm_l.setStyleSheet(
            f"{font_css} font-size:{scale_font_size(14)}px;color:{self._theme['text']};font-weight:700;"
        )
        sub_l = QLabel(self._theme["subtitle"], self)
        self._subtitle_label = sub_l
        sub_l.setStyleSheet(
            f"{font_css} font-size:{scale_font_size(11)}px;color:{self._theme['muted']};font-weight:500;letter-spacing:0.02em;"
        )
        title_layout.addWidget(nm_l)
        title_layout.addWidget(sub_l)
        top.addWidget(title_wrap)
        # 助手卡片显示模型名称
        label_text = self.model_name if (self.role == "assistant" and self.model_name) else self.timestamp
        ts = QLabel(label_text, self)
        self._ts_label = ts
        ts.setVisible(bool(label_text))
        ts.setStyleSheet(
            f"""
                QLabel {{
                    {get_font_family_css()} font-size: {scale_font_size(11)}px;
                    color: {self._theme["muted"]};
                    background: {Colors.CONTENT_BG};
                    border: 1px solid {Colors.BORDER};
                    border-radius: 9px;
                    padding: 2px 8px;
                }}
                """
        )
        top.addWidget(ts)
        top.addStretch()

        # 顶部操作按钮
        btns = QWidget(self)
        bl = QHBoxLayout(btns)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        if self.role == "assistant":
            specs = [
                (
                    get_icon("复制"),
                    "复制",
                    lambda: self.actionRequested.emit(self.get_plain_text(), "copy"),
                ),
            ]
        else:
            specs = []
        for ic, tp, cb in specs:
            b = LiteIconButton(ic, self)
            b.setToolTip(tp)
            b.clicked.connect(cb)
            b.setFixedSize(32, 32)
            install_hover_tooltip(b, delay_ms=200)
            bl.addWidget(b)
        if specs:
            top.addWidget(btns)
        main.addLayout(top)
        main.addWidget(CardSeparator(self))

    def _setup_user_bubble(self, main: QVBoxLayout):
        """用户消息简洁气泡：纯文本 + 底部 hover 操作行（主流大模型式）

        - 无头像 / "User·Prompt" 标题 / 分隔线
        - 复制/撤销/删除按钮 hover 浮现（见 enterEvent/leaveEvent），时间戳常显弱化
        - 宽度自适应见 PlainTextViewer._update_height（idealWidth 收缩，不占满整行）
        """
        # 修 #2：用户气泡 PlainTextViewer 改为懒加载——首次 set_content / showEvent 时才
        # 创建，避免每张卡片 __init__ 即构造 QTextEdit+QTextDocument+QTimer+QWidget 子树
        # （参考 assistant/welcome 卡片的懒渲染模式，复用 _lazy_rendered 守卫）。
        self.viewer = None
        self._viewer_pending_text = None

        # 身份行（气泡**外**上方，右对齐）：头像 + 名称 + 时间
        _header = self._build_identity_header(parent=self, align_right=True)
        self._identity_owner = self
        if _header is not None:
            main.addWidget(_header, 0, Qt.AlignRight)

        # 气泡容器：背景色/圆角只在这一层（身份行与底部操作行在容器外，
        # 不随气泡底色渲染）。视图与图片条在内。
        #
        # ⚠️ 垂直策略必须是 Maximum：默认 Preferred 会被父级布局拉伸，
        # 而 PlainTextViewer 的 sizeHint 与实测尺寸
        # 不一致时，多出的空间全落在气泡上 → 气泡与下方按钮栏脱节、
        # 图片条看起来"漏出"气泡（2026-09-16 用户反馈的三连问题）。
        # Maximum = 取 sizeHint 上限，不额外膨胀。
        # 自绘气泡（右上角靠近头像，圆角较小）：背景由 paintEvent 画，不走样式表，
        # 避免样式表 QWidget 选择器污染后代控件（viewer/正文视图）
        self._user_bubble = self._viewer_container
        self._user_bubble.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Maximum)
        self._viewer_layout.setSpacing(0)
        # 右对齐：卡片宽度由「气泡」与「footer」中的较大者决定。窄气泡时卡片会
        # 比气泡宽（多出的部分透明），footer 的时间戳与按钮才有地方放，而不必
        # 反过来把气泡撑宽。
        main.addWidget(self._user_bubble, 0, Qt.AlignRight)

        self._lazy_rendered = True

    def _setup_user_actions(self, main: QVBoxLayout):
        self._attachment_text = None
        self._attachment_segments = None
        self._file_chips = []
        self._pending_previews = []
        self._preview_image_sources = []
        self._image_strip = None
        self._thumbnail_jobs = set()

        # 底部操作行（纯按钮）：时间戳已移到身份行第二行（见 IdentityHeader）
        # 外层 wrap 固定高度：按钮显隐切换时 footer 占位不变，卡片不跳动
        footer_wrap = UserFooterSlot(self)
        footer_wrap.setStyleSheet("background: transparent;")
        footer_wrap.setFixedHeight(28)  # 26px 按钮 + 垂直余量，紧凑
        # 插件注册按钮（footer_action role=user/both）：位于内置按钮之前（左侧），
        # 同排同风格，hover 随容器整体浮现；点击复用 _on_footer_plugin_action。
        self._user_footer_actions = [(a.plugin_name, a.action_id) for a in self._footer_actions_for_role()]
        count = 3 + len(self._user_footer_actions)
        footer_wrap.setMinimumWidth(12 + count * 26 + (count - 1) * 2)
        self._footer_wrap = footer_wrap
        self._user_action_btns = None
        main.addWidget(footer_wrap)

    def show_interjection_state(self):
        """复用现有页脚。快速接收不闪动，慢调用才显示等待状态。"""
        if getattr(self, "_interject_pending", False):
            QTimer.singleShot(350, self._show_waiting_interjection)
        elif label := getattr(self, "_interjection_label", None):
            label.setText("已接收")
            QTimer.singleShot(1000, label.deleteLater)
            self._interjection_label = None

    def _show_waiting_interjection(self):
        if sip.isdeleted(self) or not getattr(self, "_interject_pending", False):
            return
        if not hasattr(self, "_footer_wrap") or getattr(self, "_interjection_label", None):
            return
        self._ensure_user_actions()
        label = self._interjection_label = QLabel("等待接收…", self._footer_wrap)
        label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._footer_wrap.layout().insertWidget(0, label)

    def _ensure_user_actions(self):
        if self._user_action_btns is not None:
            return
        footer = QHBoxLayout(self._footer_wrap)
        footer.setContentsMargins(6, 0, 6, 0)
        footer.addStretch()
        btns = UserFooterActions(self._footer_wrap)
        self._user_action_btns = btns
        if self._user_footer_actions:
            self._add_footer_actions(btns, [self._current_footer_action(key) for key in self._user_footer_actions])
        for ic, tp, cb in [
            (get_icon("复制"), "复制", None),
            (get_icon("撤销"), "撤销到这里", self.undoRequested.emit),
            (get_icon("删除"), "删除", self.deleteRequested.emit),
        ]:
            b = btns.add_button(ic, tp)
            if cb is None:
                b.clicked.connect(lambda _c=False, _b=b: self._copy_user_message(_b))
            else:
                b.clicked.connect(cb)

        btns.setFixedSize(btns.layout().sizeHint())
        footer.addWidget(btns)
        self._user_footer_actions = ()

    def set_input_attachments(self, raw_text, paths, image_paths, content):
        """只在用户卡片创建时调用；模型、撤销和全文复制仍使用展开后的原文。"""
        from collections import Counter

        from ..dependencies import constants
        from ..utils.input_context import context_file
        from .bottom_input_area import _mention_basename, session_spans

        paths = [str(p) for p in paths if p]
        names = Counter(_mention_basename(p) for p in paths)
        self._attachment_names = {}
        for path in paths:
            name = _mention_basename(path) or path
            parent = os.path.basename(os.path.dirname(path))
            self._attachment_names[path] = f"{parent}/{name}" if names[name] > 1 and parent else name

        # 占位符 [[basename]] → 行内文件链接（同名附件按出现顺序逐个匹配）
        by_name = {}
        for path in paths:
            by_name.setdefault(_mention_basename(path), []).append(path)
        used = Counter()
        segments = []
        def append_text(text):
            if not paths:
                if text:
                    segments.append([text, None])
                return
            for index, part in enumerate(re.split(r"\[\[([^\]]+)\]\]", text)):
                if index % 2 == 0:
                    if part:
                        segments.append([part, None])
                    continue
                candidates = by_name.get(part) or []
                if used[part] < len(candidates):
                    segments.append([part, candidates[used[part]]])
                    used[part] += 1

        pos = 0
        for start, end, link in session_spans(raw_text, getattr(self, "_session_refs", None)):
            append_text(raw_text[pos:start])
            segments.append([raw_text[start:end], link])
            pos = end
        append_text(raw_text[pos:])
        # 对齐旧行为：整体 strip（裁掉首尾空白段）
        while segments and segments[0][1] is None:
            text = segments[0][0].lstrip()
            if text:
                segments[0][0] = text
                break
            segments.pop(0)
        while segments and segments[-1][1] is None:
            text = segments[-1][0].rstrip()
            if text:
                segments[-1][0] = text
                break
            segments.pop()
        self._attachment_segments = [(text, path) for text, path in segments]
        self._attachment_text = "".join(text for text, _ in self._attachment_segments)
        self._user_bubble.setHidden(not self._attachment_text)
        # 非视觉模型也可预览本地图片，不能因此改变模型收到的图片块。
        from .attachment_media import is_video

        previews = [p for p in image_paths or [] if not is_video(p)] or [
            p for p in paths if os.path.splitext(p)[1].lower() in constants.IMAGE_EXTENSIONS
        ]
        self._pending_previews = list(previews)
        if previews:
            self.set_image_attachments(previews, fallback_content=content)
        if self._image_strip is None:
            self._pending_previews.clear()
        # 已在正文显示的文件不再占一行。重名时保留下方带父目录的标签供核对。
        inline = {path for _, path in self._attachment_segments if path}
        for path in paths:
            if path in inline and names[_mention_basename(path)] == 1 and not context_file(path):
                continue
            if path not in self._pending_previews:
                self._add_file_chip(path)
        self.set_content(content)

    def _add_file_chip(self, path):
        from .bottom_input_area import AttachmentChip

        if not self._file_chips:
            self._file_strip = _SentAttachmentStrip(self)
            main = self.layout()
            # 限制 FlowLayout 的纵向扩展，避免短会话的剩余空间被附件栏占满。
            # 保留按宽度计算高度的能力，窗口变窄时附件仍可换行。
            main.insertWidget(main.indexOf(self._footer_wrap), self._file_strip, 0, Qt.AlignTop)
        chip = AttachmentChip(path, self._file_strip, readonly_name=self._attachment_names[path])
        self._file_strip.layout().addWidget(chip)
        self._file_chips.append(chip)

    def set_image_attachments(self, paths, fallback_content=None):
        """设置图片附件预览（用户气泡下方、底部按钮行上方缩略图条）

        Args:
            paths: 附件图片本地路径列表。发送时来自输入区附件；恢复会话时
                   来自 session 消息的 ``_image_attachments`` 标记。
            fallback_content: 恢复会话时的原始消息 content（multimodal list），
                   传给 plan_image_attachment_sources 做路径失效兑底。
        """
        if not isinstance(paths, list):
            paths = []
        plan = plan_image_attachment_sources(paths, fallback_content)
        self._preview_image_sources = list(plan)
        if not plan:
            return
        from .attachment_thumbnails import AttachmentThumbnails

        if self._image_strip is None:
            self._image_strip = _SentAttachmentStrip(self)
            self._image_strip_lay = self._image_strip._flow
            self._image_strip_lay.setContentsMargins(2, 4, 2, 2)
            main = self.layout()
            assert isinstance(main, QVBoxLayout)
            main.insertWidget(main.indexOf(self._footer_wrap), self._image_strip, 0, Qt.AlignmentFlag.AlignTop)
        self._image_strip.setMinimumHeight(self.IMAGE_STRIP_MIN_HEIGHT)  # 预留图片与布局边距，解码完成时不推移消息
        self._image_strip.show()
        job = AttachmentThumbnails(paths, fallback_content, self._image_strip.devicePixelRatioF() or 1.0)
        self._thumbnail_jobs.add(job)
        self.destroyed.connect(job.cancel)
        job.loaded.connect(self._append_thumbnail, Qt.QueuedConnection)
        job.finished.connect(self._finish_thumbnails, Qt.QueuedConnection)
        job.start()

    def _finish_thumbnails(self, job):
        self._thumbnail_jobs.discard(job)
        if not self._thumbnail_jobs:
            # 解码失败或路径失效且无历史副本，至少保留文件名。
            for path in self._pending_previews:
                if path in self._attachment_names:
                    self._add_file_chip(path)
            self._pending_previews.clear()
        if not self._thumbnail_jobs and not self._image_strip_lay.count():
            self._image_strip.hide()

    def _append_thumbnail(self, image, source, data_uri, path):
        if self.sender() not in self._thumbnail_jobs:
            return
        if path in self._pending_previews:
            self._pending_previews.remove(path)
        from .attachment_thumbnails import SentThumbnail

        label = path if self._attachment_text is not None else os.path.basename(path)
        thumb = SentThumbnail(self._image_strip, image, source, data_uri, label)
        thumb.opened.connect(self._show_image_dialog)
        self._image_strip_lay.addWidget(thumb)

    def _show_image_dialog(self, source, data_uri, *, url=None):
        """同一卡片只解码一张原图。快速换图时保留最后一次点击，跨卡片也只弹一次。"""
        from .image_gallery import PreviewRead

        owner = self.window()
        if owner is None:
            return
        token = object()
        owner.__dict__["_message_preview_token"] = token
        self._preview_target = (token, source, data_uri, url)
        if self.__dict__.get("_preview_read") is None:
            self._preview_read = PreviewRead(source, data_uri)
            self._preview_read.start(self._preview_ready)

    @pyqtSlot(QImage)
    def _preview_ready(self, image):
        job = self.__dict__.pop("_preview_read", None)
        target = self.__dict__.pop("_preview_target", None)
        if not job or not target or not self.isVisible():
            return
        token, source, data_uri, url = target
        owner = self.window()
        if getattr(owner, "_message_preview_token", None) is not token:
            return
        if (job.path, job.data_uri) != (source, data_uri):
            self._show_image_dialog(source, data_uri, url=url)
            return
        if image.isNull():
            if url and not data_uri:
                self._open_url_external(url)
            else:
                from ..qt.info_bar import InfoBar

                InfoBar.warning(title="无法预览图片", content=job.error or "图片解码失败", parent=owner)
            return
        _show_image_preview(QPixmap.fromImage(image), parent=owner, gallery_source=url or source or data_uri)

    def _ensure_user_viewer(self) -> None:
        """懒创建用户气泡 PlainTextViewer（修 #2）。

        首次 set_content / showEvent / append_text 时调用；创建后连接 contentHeightChanged
        并应用暂存的待显示文本。幂等。避免 __init__ 即建 QTextEdit 子树造成的内存占用。
        """
        if self.viewer is not None:
            return
        # 沿用 sync_width 的量化结果。独立卡片尚无视口宽度时仍按原始内容测量。
        width = self._last_synced_width
        self.viewer = PlainTextViewer(self._viewer_container, initial_cap=width - 24 if width else None)
        self.viewer.contentHeightChanged.connect(self._update_height)
        self._viewer_layout.addWidget(self.viewer)
        if width and self.viewer.text_edit is not None:
            # 先应用聊天字体，否则首次测量用的是系统默认字体，显示后气泡还会变宽或跳高。
            self.viewer.text_edit.ensurePolished()
        if pending := getattr(self, "_viewer_pending_text", None):
            self.viewer.set_text(pending)
            self._viewer_pending_text = None

    def _setup_ui(self):
        main = QVBoxLayout(self)
        # 上下 2（2026-09-23 收敛消息间距：原 4 配合卡片间 spacing 8 视觉空隙过大）
        main.setContentsMargins(4, 2, 4, 2)
        main.setSpacing(4)  # 两侧身份行与气泡保持相同间距

        if self.role != "user":
            self._build_card_header(main)
        elif not self._user_quote:
            self._setup_user_bubble(main)

        # ── 内容区（welcome/assistant 走懒渲染，user 已在气泡方法内创建）──
        if self.role == "welcome":
            # 欢迎卡片使用懒渲染：占位符，不立即创建 QWebEngine
            # 避免首帧 Chromium 进程创建阻塞主线程（优化前首帧卡顿 200-500ms 的根因）
            placeholder = QLabel("加载中...", self)
            placeholder.setStyleSheet(_placeholder_qss())
            placeholder.setAlignment(Qt.AlignCenter)
            self._viewer_layout.addWidget(placeholder)
            main.setContentsMargins(8, 0, 8, 0)
            main.setSpacing(10)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            main.addWidget(self._viewer_container, 1)
            self._lazy_rendered = False
            self.viewer = None  # 懒加载，延后创建
        elif self.role != "user" or self._user_quote:
            # 懒渲染：占位符，不立即创建QWebEngine，进入可视区域再创建
            placeholder = QLabel("加载中...", self)
            placeholder.setStyleSheet(_placeholder_qss())
            placeholder.setAlignment(Qt.AlignCenter)
            self._viewer_layout.addWidget(placeholder)
            if self.role == "assistant":
                # 助手正文容器承载工具区与内嵌面板。
                # 只包 _viewer_container（正文/工具区都在 WebEngine 内），
                # 身份行与 footer 留在气泡外。
                self._assistant_bubble = MessageBubble("left", self)
                self._assistant_bubble.setContentsMargins(8, 6, 8, 2)
                _b_lay = QVBoxLayout(self._assistant_bubble)
                _b_lay.setContentsMargins(0, 0, 0, 0)
                _b_lay.setSpacing(3)
                self._viewer_container.setParent(self._assistant_bubble)
                _b_lay.addWidget(self._viewer_container)
                main.addWidget(self._assistant_bubble)
            else:
                main.addWidget(self._viewer_container)
            self._lazy_rendered = False
            self.viewer = None  # 懒加载，延后创建

        # 记录正文末项，按实际使用顺序创建的附加控件始终排在页脚前。
        if self.role == "user":
            if self._user_quote:
                self._viewer_container.setContentsMargins(8, 0, 8, 0)
                main.setSpacing(0)
            self._setup_user_actions(main)
        self._details_anchor = main.itemAt(main.count() - 1).widget()
        self._retry_status_widget = None
        self._error_card = None

        if self.role == "welcome":
            self._build_welcome_mode_tabs(main)

        # 回复下方的模型、耗时和操作栏
        if self.role == "assistant" and self._show_footer:
            main.setSpacing(1)
            self._build_footer_bar(main)
        self._apply_card_style()

    @cached_property
    def _elapsed_timer(self) -> QTimer:
        timer = QTimer(self)
        timer.timeout.connect(self._update_elapsed_display)
        return timer

    @cached_property
    def _anim_timer(self) -> QTimer:
        timer = QTimer(self)
        timer.setInterval(200)
        timer.timeout.connect(self._update_retry_status_bar)
        return timer

    @cached_property
    def _retry_clock(self) -> QElapsedTimer:
        return QElapsedTimer()

    @cached_property
    def _height_anim(self) -> QVariantAnimation:
        # 页面自行过渡高度，保留显式使用 Qt 插值的入口。
        anim = QVariantAnimation(self)
        anim.setDuration(0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(self._apply_viewer_height)
        anim.stateChanged.connect(self._on_height_anim_state_changed)
        return anim

    @cached_property
    def _stream_height_tick(self) -> QTimer:
        timer = QTimer(self)
        timer.setInterval(STREAM_HEIGHT_TICK_MS)
        timer.timeout.connect(self._stream_height_tick_step)
        return timer

    @cached_property
    def _stream_height_timer(self) -> QTimer:
        # 上报合并保持单帧防抖，与高度追踪的刷新频率分开。
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(STREAM_HEIGHT_DEBOUNCE_MS)
        timer.timeout.connect(self._apply_debounced_height)
        return timer

    @cached_property
    def _streaming_live_timer(self) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._flush_streaming_live)
        return timer

    def _stop_existing_timer(self, name: str) -> None:
        # 隐藏、复用和历史收尾时不能为了停表而实例化它。
        timer = self.__dict__.get(name)
        if timer is not None:
            timer.stop()

    @cached_property
    def resize_placeholder(self) -> QFrame:
        if self.role == "user":
            raise AttributeError("用户气泡没有拖动占位控件")
        frame = QFrame(self)
        frame.hide()
        frame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        frame.setStyleSheet(_RESIZE_GHOST_QSS)
        main = self.layout()
        main.insertWidget(main.indexOf(self._details_anchor) + 1, frame)
        return frame

    @cached_property
    def options_widget(self) -> QWidget:
        widget = QWidget(self)
        widget.hide()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        anchor = self.__dict__.get("resize_placeholder", self._details_anchor)
        main = self.layout()
        main.insertWidget(main.indexOf(anchor) + 1, widget)
        return widget

    @property
    def options_layout(self) -> QVBoxLayout:
        return self.options_widget.layout()

    def _ensure_retry_status_bar(self):
        if self._retry_status_widget is not None:
            return
        self._retry_status_widget = QFrame(self)
        self._retry_status_widget.setObjectName("retryStatus")
        self._retry_status_widget.setAttribute(Qt.WA_StyledBackground, True)
        self._retry_status_widget.hide()
        retry_layout = QHBoxLayout(self._retry_status_widget)
        retry_layout.setContentsMargins(12, 8, 12, 8)
        retry_layout.setSpacing(8)
        self._retry_spinner = QLabel("⟳", self._retry_status_widget)
        self._retry_spinner.setObjectName("retryStatusIcon")
        retry_layout.addWidget(self._retry_spinner)
        self._retry_type_label = QLabel(self._retry_status_widget)
        self._retry_type_label.setObjectName("retryStatusTitle")
        retry_layout.addWidget(self._retry_type_label)
        self._retry_attempt_label = QLabel(self._retry_status_widget)
        retry_layout.addWidget(self._retry_attempt_label)
        retry_layout.addStretch()
        self._retry_wait_label = QLabel(self._retry_status_widget)
        retry_layout.addWidget(self._retry_wait_label)
        self._refresh_retry_status_style()
        main = self.layout()
        anchor = self.__dict__.get("options_widget") or self.__dict__.get("resize_placeholder") or self._details_anchor
        main.insertWidget(main.indexOf(anchor) + 1, self._retry_status_widget)

    def _refresh_retry_status_style(self):
        from .error_card import error_notice_colors

        colors = error_notice_colors()
        self._retry_status_widget.setStyleSheet(
            f"""
            QFrame#retryStatus {{
                background-color: {colors.bg};
                border: 1px solid {colors.border};
                border-radius: 8px;
            }}
            QFrame#retryStatus QLabel {{
                background: transparent;
                border: none;
                color: {colors.summary};
                font-size: {scale_font_size(12)}px;
                {get_font_family_css()}
            }}
            QFrame#retryStatus QLabel#retryStatusIcon {{
                color: {colors.accent}; font-size: {scale_font_size(14)}px;
            }}
            QFrame#retryStatus QLabel#retryStatusTitle {{ color: {colors.title}; font-weight: 600; }}
            """
        )

    def start_streaming_anim(self):
        if self._streaming:
            return
        self._cancel_settled_refresh()
        self._streaming = True
        if (viewer := self.__dict__.get("viewer")) is not None and viewer.__dict__.get("_sparse_canvas"):
            if control := viewer.__dict__.get("_canvas_visibility"):
                control.resume()
                watch = control._scroll
                if (
                    viewer.__dict__.get("_scene_rows") and viewer.__dict__.get("_paired_surface")
                    # 同画布已有已验收原图时，流式期间暂借其分区。交互、换尺寸、
                    # 换代和流式结束都会归还，外部宿主仍由启动者显式选择。
                    and os.getenv(
                        "DRIFOX_STREAM_LOAN",
                        "1" if sys.platform == "darwin" and viewer.__dict__.get("_compact_lines")
                        and not os.getenv("DRIFOX_SERVO_HOST") else "0",
                    ) == "1"
                    and watch is not None and not sip.isdeleted(watch)
                ):
                    from weakref import ref

                    self._stream_loans = [
                        ref(member) for member in list(watch.resident)
                        if not sip.isdeleted(member) and member.lend_surface(viewer)
                    ]
        self._set_footer_streaming(True)
        if self._resize_preview_mode:
            self.set_resize_preview_mode(False)
        if self.role == "assistant" and self._stream_text_parts is None:
            self._stream_text_clear()
        # 新一轮开始：清除上一轮的"已完成流式"标记，使本轮重新按流式语义
        # 走展开路径（同 _is_history 的修正，见下方）。
        self._streaming_finished = False
        # 🐛 修复"工具结果冒出又消失"：新轮流式开始时恢复 viewer 流式模式，
        # 避免 finish_streaming 后 viewer._streaming=False 导致工具结果到达时
        # append_tool_result 跳过 callback 更新，被后续 _perform_update 覆盖。
        if self.viewer and hasattr(self.viewer, "_streaming") and not self.viewer._streaming:
            self.viewer._streaming = True
        # 修正 viewer 初始化时的 _is_history 标记（可能因 viewer 创建早于
        # start_streaming_anim 而为 True，导致 _on_js_ready 误折叠工具区）
        if self.viewer and hasattr(self.viewer, "_is_history") and self.viewer._is_history:
            self.viewer._is_history = False
        # 新轮流式开始：恢复简洁模式坞态（工具区限高内滚，实时跟随最新活动）
        if self.viewer and hasattr(self.viewer, "_sync_streaming_dock"):
            self.viewer._sync_streaming_dock(True)

    def _apply_card_style(self, border: str = None, bg: str = None):
        # [PERF] 幂等短路：setStyleSheet 会触发 Qt 样式重新 polish + 子控件 relayout，
        # 而流式结束时 stop_streaming_anim() 会再调一次 —— 与最终全量渲染撞在
        # 同一拍，是结束态卡顿的一分子。参数未变时直接跳过。
        _style_key = (self.role, self.error, border, bg, self._base_bg, self._base_border, Colors.BORDER)
        if getattr(self, "_applied_card_style_key", None) == _style_key:
            return
        self._applied_card_style_key = _style_key
        # user 简洁气泡：底色/圆角由 MessageBubble 自绘（错误态仍显示红色边框）
        # 背景只画在气泡容器上：身份行与底部操作行在容器外，不受气泡底色影响
        if self.role == "user" and not self.error:
            self.setStyleSheet(
                """
                CardWidget {
                    background-color: transparent;
                    border: none;
                }
                """
            )
            bubble = getattr(self, "_user_bubble", None)
            if bubble is not None:
                bubble.set_bubble_color(bg or self._base_bg)
                bubble.set_border_color(Colors.BORDER)
            return
        if self.role == "assistant" or (self.role == "welcome" and not self.error):
            # 助手正文始终开放式，网络错误由正文下方的独立卡片展示。
            self.setStyleSheet(
                """
                CardWidget {
                    background-color: transparent;
                    border: none;
                }
                """
            )
            bubble = getattr(self, "_assistant_bubble", None)
            if bubble is not None:
                bubble.set_bubble_color("transparent")
                bubble.set_border_color("transparent" if border in (None, "none") else border)
            return
        self.setStyleSheet(
            f"""
            CardWidget {{
                background-color: {bg or self._base_bg};
                border: 1px solid {border or self._base_border};
                border-radius: 10px;
            }}
            """
        )
        # 错误/重试态：气泡底色同步为主题色（红系），避免旧底色与红框冲突
        for attr in ("_user_bubble", "_assistant_bubble"):
            b = getattr(self, attr, None)
            if b is not None:
                b.set_bubble_color(bg or self._base_bg)
                b.set_border_color(Colors.BORDER)

    def _return_stream_loans(self):
        for handle in self.__dict__.pop("_stream_loans", ()):
            control = handle()
            if control is not None and not sip.isdeleted(control):
                control.return_surface(self.viewer)

    def stop_streaming_anim(self):
        self._streaming = False
        self._return_stream_loans()
        self._set_footer_streaming(False)
        # 标记本轮已走过流式（含用户中断/出错中断）：viewer 创建或虚拟滚动
        # 回收重建时据此保持工具区展开，不再被判为"历史"而折叠。
        self._streaming_finished = True
        self._retrying = False
        self.error = False  # 重试成功后清除错误状态
        try:
            self._stop_existing_timer("_anim_timer")
        except RuntimeError:
            return
        self._apply_card_style()
        if self._error_card is not None:
            self._error_card.hide()
        if self._retry_status_widget is not None:
            self._retry_status_widget.hide()
        # [PERF] 去掉 repaint()：同步强制重绘会把整卡 paint 塞进当前这一拍，
        # 而结束态这一拍还要承载最终全量渲染与高度变化；异步 update() 足够，
        # 由 Qt 在下一个合成周期统一绘制。
        self.update()

    def start_retry_anim(self, error_type: str, attempt: int, max_retries: int, wait_time: float):
        """显示重试进度，并在可见期间更新时间提示。"""
        self._retrying = True
        # 首包前就重试的会话也要初始化正文和页脚采样。
        self.start_streaming_anim()
        self.update_retry_status(error_type, attempt, max_retries, wait_time)
        self._retry_status_widget.setVisible(True)
        if self.isVisible():
            self._anim_timer.start()

    def update_retry_status(self, error_type: str, attempt: int, max_retries: int, wait_time: float):
        """每次重试重新计时。切回后台会话时 wait_time 可能已为负数。"""
        self._ensure_retry_status_bar()
        self._retry_wait_time = wait_time
        self._retry_clock.start()
        labels = {
            "ConnectionError": "连接失败",
            "Timeout": "请求超时",
            "ProtocolError": "连接中断",
            "RateLimit": "请求限流",
            "ServerOverload": "服务繁忙",
            "InternalServerError": "服务端错误",
        }
        self._retry_type_label.setText(labels.get(error_type, error_type))
        self._retry_attempt_label.setText(f"第 {attempt}/{max_retries} 次重试")
        self._update_retry_status_bar()
        self.update()

    def stop_retry_anim(self):
        """停止重试状态提示。"""
        self._stop_existing_timer("_anim_timer")
        self._retrying = False
        self.error = False
        if self._error_card is not None:
            self._error_card.hide()
        if self._retry_status_widget is not None:
            self._retry_status_widget.hide()
        self._apply_card_style()
        if not self._streaming:
            return
        self.update()

    def _update_retry_status_bar(self):
        """更新重试状态栏的文本内容"""
        elapsed = self._retry_clock.elapsed()
        idx = (elapsed // 200) % 4 if Animations.motion_enabled() else 0
        self._retry_spinner.setText("◜◝◞◟"[idx])
        remaining = self._retry_wait_time - elapsed / 1000
        if remaining > 0:
            text = f"等待 {math.ceil(remaining)}s"
        else:
            text = f"重试中 · 已用 {int(-remaining)}s"
        self._retry_wait_label.setText(text)

    def _on_preview_image(self, image_url: str):
        """本地图片和内嵌原图共用附件的后台解码，远程地址走原有下载路径。"""
        if image_url and image_url.startswith("data:image"):
            self._show_image_dialog(None, image_url, url=image_url)
            return
        if image_url and (image_url.startswith("file://") or os.path.isabs(image_url)):
            from PyQt5.QtCore import QDir

            path = QDir.toNativeSeparators(QUrl(image_url).toLocalFile()) if image_url.startswith("file://") else image_url
            self._show_image_dialog(path, None, url=image_url)
            return
        if image_url and image_url.startswith(("http://", "https://")):
            _download_and_preview(image_url, self.window())
            return
        self._open_url_external(image_url)

    def _open_url_external(self, url_str: str) -> None:
        """回退路径：交给系统默认程序打开（与改动前行为一致）。"""
        if not url_str:
            return
        try:
            from PyQt5.QtCore import QUrl
            from ..links import open_link

            open_link(QUrl(url_str))
        except Exception:
            pass

    def _on_chart_expand(self, chart_type: str, payload_b64: str):
        """图表放大查看 → 打开覆盖右侧对话区域的 chart_viewer 全局卡

        内部直接处理（不走 main_widget 回调），assistant/welcome/历史卡统一生效；
        ui_helpers 顶部反向 import MessageCard，必须延迟导入避免循环依赖。
        """
        try:
            from .ui_helpers import show_chart_viewer

            show_chart_viewer(self, chart_type, payload_b64)
        except Exception as e:
            logger.error(f"[MessageCard] 图表放大失败: {e}")

    def _on_save_chart_png(self, name_b64: str, png_b64: str):
        """图表 PNG 导出保存（消息卡小图导出与放大视图共用通道）"""
        try:
            name = base64.b64decode(name_b64).decode("utf-8") if name_b64 else "图表"
        except Exception:
            name = "图表"
        from .ui_helpers import save_png_from_b64

        path = save_png_from_b64(self, png_b64, name or "图表")
        if path:
            logger.info(f"[MessageCard] 图表 PNG 已导出: {path}")

    def _on_save_widget_file(self, wtype: str, content_b64: str):
        """Widget 源码保存（svg 存矢量源码补 xmlns；html 存净化产物 .html）"""
        try:
            if wtype == "html":
                from .ui_helpers import save_html_source

                path = save_html_source(self, content_b64)
                if path:
                    logger.info(f"[MessageCard] HTML 源文件已导出: {path}")
            else:
                from .ui_helpers import save_svg_source

                path = save_svg_source(self, content_b64)
                if path:
                    logger.info(f"[MessageCard] SVG 源文件已导出: {path}")
        except Exception as e:
            logger.error(f"[MessageCard] Widget 保存失败: {e}")

    def _on_webengine_context_lost(self):
        """WebEngine 上下文丢失时显示恢复提示"""
        # 设置卡片为错误状态样式（根据深浅模式选择边框色）
        try:
            from ..utils.theme_manager import theme_manager

            _is_light = theme_manager.is_light_theme()
        except Exception:
            _is_light = False
        _border = "#FCA5A5" if _is_light else "#A94444"
        self._apply_card_style(border=_border)
        # 标记需要恢复
        self._webengine_needs_restore = True

    def _on_webengine_context_restored(self):
        """WebEngine 上下文恢复后恢复正常样式"""
        self._apply_card_style()
        self._webengine_needs_restore = False
        # 重新同步宽度
        self.sync_width(force=True)

    def _on_webengine_need_recreate(self):
        """需要完全重建 WebEngine 视图（GPU上下文丢失无法恢复时）"""
        if not self._lazy_rendered or self.viewer is None:
            return

        # 保存当前内容
        markdown_text = None
        if hasattr(self.viewer, "_markdown_text"):
            markdown_text = self.viewer._markdown_text

        # 重建瞬间的几何快照：卡片总高 + viewer 之外的固定开销。
        # 新 viewer 初始约 40px，不 pin 的话卡片高度立刻塌陷（长回复数千 px），
        # 滚动区 value 被钳制 → 视口跳动，直到 JS 上报真实高度（数百 ms）。
        old_h = self.height()
        content_overhead = max(0, old_h - self.viewer.height())

        # 先断信号再销毁：旧 viewer 的延迟信号（contentHeightChanged /
        # needRecreate 等）若仍连着卡片，重建后会打到新 viewer 或已删控件。
        self._disconnect_viewer_signals()

        # 故意不入池：旧 viewer 已 _context_lost 或崩溃 >2 次，_is_usable 必然
        # 拒绝；复用会污染池的可复用口径，直接销毁。
        old_page = self.viewer.__dict__.get("_page")
        cover = old_page.__dict__.pop("_history_cover", None) if old_page is not None else None
        self._viewer_layout.removeWidget(self.viewer)
        self.viewer.deleteLater()

        # 重新创建viewer（先摘 layout 再 delete：deleteLater 不立即移除 item，
        # 一帧内 layout 残留两个 item 会让高度短暂抖动 / 旧 view 闪一帧）
        for i in reversed(range(self._viewer_layout.count())):
            item = self._viewer_layout.itemAt(i)
            if item and item.widget():
                w = item.widget()
                self._viewer_layout.removeWidget(w)
                w.deleteLater()

        # 灰度：Qt 渲染器无 context lost，不应进入此方法；防御性回退到 WebEngine
        self.viewer = CodeWebViewer(self, light=self.role == "welcome")
        self.viewer._lazy_markdown_cb = self._build_incremental_md
        # 统一走成对维护的 connect（与 _disconnect_viewer_signals 同一份清单，
        # 避免两处信号列表漂移）
        self._connect_viewer_signals()
        # 🐛 重建后的语义同步（与 ensure_rendered 同口径）：新建 viewer 默认
        # _streaming=True / _is_history=False，不补这两项会让历史卡重建成
        # 「流式形态」（字数统计、工具区坞态限高、思考不折叠），而渲染看门狗的
        # 三级自愈正是走这条重建路径。restore 集合同样必须补，否则已完成的
        # 工具运行框会被重渲染成"运行中"。
        if self.role == "assistant":
            self.viewer._is_history = not (self._streaming or self._streaming_finished)
            if not self._streaming:
                self.viewer._streaming = False
            # setattr 而非赋值：_restore_finished_ids 的直接赋值语句是
            # tests/widgets/test_history_collapse_pool_reuse.py 的池化路径锚点
            setattr(self.viewer, "_restore_finished_ids", self._finished_streaming_ids)

        self._viewer_layout.addWidget(self.viewer)
        if cover is not None:
            cover.attach_viewer(self.viewer)
        # 钉住重建前高度；首个真实高度上报时由 _commit_viewer_height 里的
        # _unpin_layout_height 解除（与 T42 占位重建同一机制）。
        if self.role != "welcome":
            self.pin_layout_height(old_h, content_overhead)

        # 恢复内容
        if markdown_text:
            self.viewer._markdown_text = markdown_text
            self.viewer._schedule_render(immediate=True)

        # 恢复正常样式
        self._apply_card_style()
        self._webengine_needs_restore = False

        # 同步宽度
        self.sync_width(force=True)

    def paintEvent(self, event):
        # 欢迎页面直接使用聊天区背景，普通消息的气泡由子容器绘制。
        if self.error or self.role not in ("user", "assistant", "welcome"):
            super().paintEvent(event)

    def set_error_state(self, is_error: bool, error_message: str = ""):
        """设置错误状态

        Args:
            is_error: 是否为错误状态
            error_message: 错误信息（错误状态时显示在独立错误卡片）
        """
        self.error = is_error
        if is_error:
            self._set_footer_streaming(False, animate=False)
            self._dismiss_waiting_indicator()
            self._retrying = False
            self._stop_existing_timer("_anim_timer")
            if self._retry_status_widget is not None:
                self._retry_status_widget.hide()
            self._show_error_card(error_message)
            # 检测深浅色模式，选择合适背景
            try:
                from ..utils.theme_manager import theme_manager

                _is_light = theme_manager.is_light_theme()
            except Exception:
                _is_light = False
            bd = "#ff4d4d"
            bg = "#FFF5F5" if _is_light else "#2a1f1f"
        else:
            if self._error_card is not None:
                self._error_card.hide()
            if self._retry_status_widget is not None:
                self._retry_status_widget.hide()
            bd, bg = self._base_border, self._base_bg
        if self.role == "assistant":
            self._apply_card_style()
        else:
            self._apply_card_style(border=bd, bg=bg)

    def _ensure_error_card(self):
        """懒创建独立错误卡片（正文之后、页脚之前，与重试状态栏同位）。"""
        if self._error_card is not None:
            return
        from .error_card import ErrorCard

        self._error_card = ErrorCard(self)
        self._error_card.setVisible(False)
        self._error_card.retryRequested.connect(self.retryRequested.emit)
        self._error_card.copyRequested.connect(lambda text: self.actionRequested.emit(text, "copy"))
        main = self.layout()
        anchor = self.__dict__.get("options_widget") or self.__dict__.get("resize_placeholder") or self._details_anchor
        main.insertWidget(main.indexOf(anchor) + 1, self._error_card)

    def _show_error_card(self, error_message: str):
        """显示独立错误卡片（替代旧的状态栏错误文本）。"""
        self._ensure_error_card()
        self._error_card.set_error(error_message)
        self._error_card.setVisible(True)


    def is_user_reading_inside(self) -> bool:
        """用户是否正在卡片内部（WebEngine 侧）滚动阅读。

        body / #content-placeholder / #tool-content 任一容器被
        用户上滚即为 True。WebEngine 内滚动不会移动 Qt 滚动条，宿主的
        ``_user_intentionally_away_from_bottom`` 对卡内阅读完全失明；外层滚底
        判定必须显式查询此状态让位，否则流式中每个高度变化都会把卡片拉回
        「底部对齐」固定姿态（正文阅读位置反复被推走的根因）。
        """
        return bool(getattr(self.viewer, "_user_reading_inside", False))

    def _emit_branch_requested(self):
        """发射页脚「分支」按钮点击信号（以本条消息为界开新会话）

        Signal:
            branchRequested(int round_index, int message_index)
        """
        round_idx = self._round_index if self._round_index is not None else -1
        msg_idx = self._message_index if self._message_index is not None else -1
        self.branchRequested.emit(round_idx, msg_idx)

    def _remember_height_for_width(self, height: int) -> None:
        """[L3] 记录「最近一次同步宽度 → 内容高度」，供后续 resize 预测命中。

        只在**非流式、非占位**状态记录：流式中间态和占位高度都不是稳定高度，
        写进缓存会让后续预测把卡片撑错（虽然有异步校正兜底，但会多抖一帧）。
        """
        width = self._last_synced_width
        if width <= 0:
            return
        cache = self._height_cache
        cache[width] = height
        if len(cache) > _HEIGHT_CACHE_MAX:
            # dict 保持插入序：丢弃最早写入的键
            for key in list(cache)[: len(cache) - _HEIGHT_CACHE_MAX]:
                cache.pop(key, None)

    def _apply_group_height(self, h):
        """用户开合工具区或分组后，直接采用页面已落位的高度。"""
        self._reset_collapse_guard()
        self._stop_existing_timer("_stream_height_timer")
        self._cancel_pending_shrink()
        if self._stream_height_anim_active:
            self._stop_stream_height_track()
        self._stop_existing_timer("_height_anim")
        self._target_viewer_height = min(h, self.viewer.body_max_height_cap())
        # 限高查看页可能迟报开合前的 scrollHeight。整卡改按排版高度上报，
        # 允许图片、图表等在折叠后立即撑开正文。
        self._group_height_authoritative_target = self._target_viewer_height
        # 只保护折叠动画结束后的短窗口。图片、字体和插件内容可能在稍后
        # 完成布局，长期拦截会让卡片永久保持旧高度。
        self._group_height_authoritative_until = time.monotonic() + 1.5
        # 开合改变所有宽度下的排版。废弃旧预测，动画中间帧不写入缓存.
        self._height_cache.clear()
        self.setProperty("noContainerAnimation", True)
        self._apply_viewer_height(self._target_viewer_height)
        self._release_no_container_animation()

    def _update_height(self, h):
        # [DOCK-BLANK 修] 原钳 max(40, h) 与折叠态矮内容冲突：思考折叠收起 +
        # 正文未开时 JS scrollHeight≈11，13 的上报被顶成 40 → 折叠框下恒定
        # 29px 空白（2026-11-02 [dock-blank] 打点定位：viewer=40 scrollHeight=11）。
        # 流式塌缩噪声已由 B1 挂起窗拦（_schedule_pending_shrink），非流式由
        # ±2px 死区拦，此处的 40 下限只剩制造空白这一个作用。
        target_height = max(0, int(h))
        # [T44] 坞态不再给正文限高（原 order 沉底 + 600px 内滚已移除），坞态
        # 生效前后卡片高度都等于自然高度，只剩工具区 264px 限高这一点扰动，
        # 无需额外 clamp。
        #
        # [MEM-2] 上报值是**文档内容**高度，可远超 widget 的高度上限（物理面积
        # 上限，见 CodeWebViewer.MAX_SURFACE_MPX）：目标值必须先按同一上限钳一次，
        # 否则追踪 tick 的目标永远够不到（h > cap 恒成立）→ tick 永不收敛、流式
        # 全程空转 16ms 节拍，且「追踪中」分支会吞掉之后所有上报。钳后目标 = 上限，
        # tick 收敛即停拍。超限部分由 body 的卡内滚动承接（_apply_viewer_height
        # 同刻把文档滚动容器上限降到同值）。
        try:
            target_height = min(target_height, self.viewer.body_max_height_cap())
        except Exception:
            pass
        current_height = self.viewer.height() or self.viewer.minimumHeight() or 40
        authoritative_target = self.__dict__.get("_group_height_authoritative_target")
        authority_until = float(self.__dict__.get("_group_height_authoritative_until", 0.0) or 0.0)
        if (
            not self._streaming
            and authoritative_target is not None
            and not getattr(self.viewer, "_full_card_height", False)
            and (
                "_group_height_authoritative_until" not in self.__dict__
                or time.monotonic() < authority_until
            )
            and target_height > max(authoritative_target + 32, authoritative_target * 4)
        ):
            return
        # 同拍内正文恢复到控件现高，撤销尚未落地的旧测量，再进入等值过滤。
        queued = self.__dict__.get("_queued_height_batch")
        if queued is not None and abs(target_height - current_height) <= 2 and not self._layout_height_pinned:
            queued.discard(self)
        # 异常塌缩判定必须早于下方「宽度→高度缓存」写入：被丢弃的中间态高度
        # （40px）不得进缓存，否则 resize 预测会按它把卡片复原成一条。
        abnormal_collapse = _is_abnormal_collapse(target_height, self._collapse_reference_height(current_height))
        if not abnormal_collapse and self._collapsed_report_height is not None:
            self._reset_collapse_guard()
        # 右栏收起后，新宽度的换行已由网页重新测量。沿用流式收缩的 500ms
        # 等待窗或结束动画会让视口仍停在正文末尾之外。异常塌缩仍走原复核。
        if (
            target_height < current_height - 2
            and not abnormal_collapse
            and self.viewer.__dict__.get("_reflow_frame") is not None
            and self.viewer.__dict__.get("_last_reported_target") == target_height
        ):
            self._snap_viewer_height(target_height)
            return
        # 🆕 [自写回环抑制] 本次 setFixedHeight 引起的 Chromium 视口变化，会在
        # 20~60ms 内以「与已应用值几乎相同」的高度经 ResizeObserver 回传。流式期
        # 这条回传会重启 16ms 防抖 timer、再排一次追踪，形成「写 → 回传 → 重排 →
        # 写」空转（外层每拍都收到一次无意义的高度变化，是抖动的残余来源）。
        # 只吞「自写窗口内 + 与已应用值差 ≤ 追踪落定阈值」的回传；真实增长
        # （差值超阈值）照常进入下方追踪/防抖。
        if (
            self._streaming
            and not self._stream_height_timer.isActive()
            and not self._stream_height_anim_active
            and self.__dict__.get("_pending_shrink_height") is None
            and time.monotonic() < self.__dict__.get("_viewer_write_guard_until", 0.0)
            and abs(target_height - int(getattr(self, "_last_applied_viewer_height", 0) or 0))
            <= STREAM_HEIGHT_TRACK_EPSILON
        ):
            return
        # 简洁模式与普通流式共用下方的 retarget/合并提交；增长回报不直接改视口。
        # 及时撤销旧收缩，避免合并提交前旧定时器先写回矮高度。
        if self._streaming and target_height > current_height + 2 and not self.wants_outer_max_prelift():
            self._cancel_pending_shrink()
            # 大台阶不能等插值：当前视口会裁掉整行正文。复用统一的 snap 阈值，
            # 仅小步增长留给下方的合并追踪，避免对每个高度回报同步 resize。
            if target_height - current_height >= STREAM_HEIGHT_SNAP_GAP_PX:
                self._stop_existing_timer("_stream_height_timer")
                if self._stream_height_anim_active:
                    self._stop_stream_height_track()
                self._target_viewer_height = target_height
                self._apply_viewer_height(target_height)
                return
        # 注：_target_viewer_height 不再在入口无条件覆盖。追踪活跃时由下方
        # 方向守卫分支决定是否改写；其余路径在各自应用点显式赋值。
        # [L3] 宽度→高度缓存只在「等值回传」时写入（见下方 ±2px 死区分支）：
        # 中间态读数一定与当前高度不同，不能作为 resize 预测的稳定高度。

        # [T29] 流式高度补间进行中：一律吞掉上报。
        # 补间的每一帧 setFixedHeight 都会让 Chromium 视口变化 → ResizeObserver
        # → reportHeight → 回到本函数，送来的正是"补间途中的中间高度"。若不隔离，
        # 中间值与动画终值的差轻易超过 24px（一次跳 200px 的补间，途中的任意
        # 采样都能差上百），会被下面的新目标判定误认成「内容又变了」→ stop +
        # 重启补间 → 永远走不到终点、退化成锯齿。隔离后补间独占这条通道，
        # 收尾由 _on_height_anim_state_changed 主动校正一次。
        if self._stream_height_anim_active:
            # [B1 回缩守卫] 追踪中上报分方向处理（仅流式中）：
            #   上调/等值（真实增长或意愿未变）→ 实时 retarget + 取消挂起收缩；
            #   下调 → 一律进 500ms 稳定窗挂起，不实时改向。
            # 为什么下调不能实时改 target：save/restore、reorganizeContent
            # 等 DOM 事务存在跨帧 scrollHeight 塌缩窗口（P052 自证），塌缩
            # 读数穿透 rAF 合并 + 80ms 防抖后到达此处；若直接改小 target，
            # tick 朝小值滑几拍、恢复值到达再拉回 = 肉眼可见的「生长中回缩」
            # （2026-10-09 用户报告的流式卡片诡异抖动）。
            # ⚠️ 守卫不得覆盖 FINISH 结束态追踪（_streaming 已 False）：彼时
            # 上报是坞态折叠动画的真实收敛值，必须实时跟随；若也挂起，
            # _apply_pending_shrink 会因 _streaming=False 丢弃收拢，tick 收敛
            # 在旧 target → 流式结束后卡片底部大片空白（真机截图回归）。
            prev_target = int(getattr(self, "_target_viewer_height", 0) or 0)
            if not self._streaming:
                # FINISH 结束态追踪：真实折叠值要实时跟随，但 DOM 中间态
                # 不能改 target（否则 tick 滑到 40 → 卡片缩成一条再拉回）。
                # 无法只凭单次读数区分两者 → 挂同一套复核，到期后落地。
                if abnormal_collapse:
                    self._arm_collapse_confirm(target_height)
                    return
                self._target_viewer_height = target_height
                return
            if target_height >= prev_target:
                self._target_viewer_height = target_height
                # 等值也是「内容意愿未变」的确认：挂起的塌缩读数实为噪声，
                # 不取消会在 500ms 后错误落地 → 抖动残留（同日真机复测）。
                self._cancel_pending_shrink()
            else:
                self._schedule_pending_shrink(target_height)
            return

        # 🆕 结束态高度动画进行中：reportHeight 回环（setFixedHeight → 视口变化 →
        # ResizeObserver → reportHeight）会不断送来"当前中间高度"，若照单全收会
        # 把补间打断成锯齿。判定为同一收敛值（差异 <24px）时忽略。
        if self._is_height_animating:
            try:
                _end = int(self._height_anim.endValue())
            except Exception:
                _end = target_height
            if abs(target_height - _end) < 24:
                return
            # 明显不同的新目标（内容又变了）：停机，交回常规路径
            self._height_anim.stop()

        # 🆕 流式中防抖：累积高度变化，定时器到期才应用 viewer 高度。
        # 流式期间每个 text chunk 都会触发 height report（~60fps），
        # 若每次立即 resize viewer 会导致卡片高度持续跳动、主滚动区不稳定。
        # 防抖后只有最后一次高度在 80ms 窗口到期后被应用，大幅减少 resize 频率。
        if self._streaming:
            if "_height_anim" in self.__dict__ and self._height_anim.state() == QVariantAnimation.Running:
                self._height_anim.stop()
            self._debounced_target_height = target_height
            if not self._stream_height_timer.isActive():
                self._stream_height_timer.start()
            return

        # 非流式异常塌缩守卫：首次丢弃并挂复核窗；期间真实高度恢复会撤销标记，
        # 否则复核到期按真实变短落地。同值重复上报只续期、不立即落地：DOM
        # 中间态常跨多帧且读数相近，「两拍相同」不是真实变短的可靠证据。
        # [B1 噪声死区] 非流式 ±2px 以内的上报（字体度量/亚像素取整/
        # ResizeObserver 重测抖动）直接忽略。原逻辑对 <10px 双向立即 snap，
        # 「应用 → 重测 → 反向噪声」会形成持续振荡 = 静态卡片底边忽高忽低
        # （2026-10-09 用户报告「卡片高度跳变」）。真实 ≤2px 变化（如图片
        # 加载完 +1px）被忽略也无感知。
        if abs(target_height - current_height) <= 2 and not self.__dict__.get("_layout_height_pinned"):
            # 等值回传 = 内容高度已稳定（中间态一定与当前高度不同）：这是
            # 宽度→高度缓存唯一可信的写入时机，所有高度通道自动共用此判据。
            if not self._streaming and not self._resize_preview_mode:
                self._remember_height_for_width(target_height)
            return

        if abnormal_collapse:
            self._arm_collapse_confirm(target_height)
            return

        # 非流式小变化（<10px）→ 立即跳转避免闪烁
        if abs(target_height - current_height) < 10:
            if "_height_anim" in self.__dict__ and self._height_anim.state() == QVariantAnimation.Running:
                self._height_anim.stop()
            self._apply_viewer_height(target_height)
            return

        # 🆕 结束态高度过渡：坞态归位 + 最终重排会让卡片高度一次跳几百 px，
        # snap 会让外层滚动区瞬移（页面内已由 FLIP 补间，唯独 Qt 侧没有）。
        # 仅在"流式结束后第一次收敛"的窗口内启用，且变化足够大才值得动画。
        if (
            not self.__dict__.get("_layout_height_pinned")
            and self._in_finish_height_window()
            and abs(target_height - current_height) >= FINISH_HEIGHT_ANIM_MIN_DELTA
        ):
            self._start_finish_height_anim(current_height, target_height)
            return

        # 非流式大高度变化（折叠/展开）：一次性设 viewer 最终高度，
        # 但跳过容器的 200ms maximumHeight 动画，避免 AlignBottom 布局中
        # 卡片位置因容器动画与 viewer 高度变化不同步而"闪现"。
        # card_container 检查 NO_ANIMATION_PROP → 直接 snap 到目标高度。
        self.setProperty("noContainerAnimation", True)
        self._apply_viewer_height(target_height)
        # 延迟清除标志，等容器 snap 完成。
        # 🐛 捕获 self 的裸 lambda 会在卡片被虚拟滚动回收销毁后仍执行 →
        # 「wrapped C/C++ object of type MessageCard has been deleted」刷屏。
        # 故改用绑定卡片生命周期的一次性 QTimer（见 _release_no_container_animation）。
        self._release_no_container_animation(50)

    def _release_no_container_animation(self, delay_ms: int = 50) -> None:
        """延迟复位 ``noContainerAnimation``，定时器绑定卡片生命周期。

        ⚠️ 不能用 ``QTimer.singleShot(ms, self, fn)``：三参形式（context +
        functor）是 Qt6 / PySide6 的重载，PyQt5 只有 ``singleShot(ms, slot)``
        与 ``singleShot(ms, Qt.TimerType, slot)``，传 self 会走 TimerType 重载并抛
        ``TypeError: argument 2 has unexpected type 'MessageCard'``
        （2026-10-17 实机在每个卡片的高度更新链路上刷屏）。后果不止是报错：
        标志位永远停在 True，该容器之后所有高度变化都退化为无动画 snap。

        改用 parent=self 的一次性 QTimer：卡片销毁时定时器一并析构，pending 的
        timeout 不再派发，从根上避免「延迟窗口内 self 已释放」
        （同 ``_schedule_stat_refresh`` / ``card_render_core._defer_emit``）。

        卡片级复用同一个定时器：非流式大高度变化可能短时连续上报多次，每次新建
        QTimer 会堆积对象；重复 start 只推迟到期，而复位动作幂等，合并语义等价。
        """
        timer = getattr(self, "_no_anim_release_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._reset_no_container_animation)
            self._no_anim_release_timer = timer
        timer.start(delay_ms)

    def _reset_no_container_animation(self) -> None:
        """清除容器无动画标志（闸门到期回调）。"""
        self.setProperty("noContainerAnimation", False)

    # ── 结束态高度过渡（可关：FINISH_HEIGHT_ANIM_ENABLED）──

    def _in_finish_height_window(self) -> bool:
        """是否处于"流式结束后的高度收敛窗口"内。

        只在 ``MessageCard.finish_streaming`` 打开的一个短窗口内为真，
        保证动画只服务结束态这一次收敛，不污染折叠/展开/主题刷新等日常路径。
        """
        global FINISH_HEIGHT_ANIM_ENABLED
        if not FINISH_HEIGHT_ANIM_ENABLED:
            return False
        # 系统「减少动态效果」：不走缓动，退回调用方的 snap（内容照样到位）
        if not Animations.motion_enabled():
            return False
        if getattr(self, "_finish_height_anim_until", 0.0) <= 0.0:
            return False
        if time.monotonic() > self._finish_height_anim_until:
            self._finish_height_anim_until = 0.0
            self._finish_height_anim_left = 0
            return False
        # 次数预算：结束态通常有两次收敛（坞态归位+重排、随后自动折叠），
        # 用完即回到 snap，避免把后续日常高度变化也动画化。
        return int(getattr(self, "_finish_height_anim_left", 0)) > 0

    def _start_finish_height_anim(self, start_h: int, end_h: int) -> None:
        """结束态高度收敛：走追踪 tick（[T30] 替代一次性 QVariantAnimation）。

        为什么换掉 ``_height_anim``：
        1. 它没有上报隔离——归位/折叠的 200ms CSS 过渡期间 ResizeObserver 会
           送来中间高度，与动画终值的差轻易超过 ``_update_height`` 守卫的
           24px 阈值 → stop + 重启，补间被打断成锯齿（"剧烈抖动"的 Qt 侧成分）。
        2. QVariantAnimation 不支持运行中改终值，新目标只能 stop+start，同样
           丢进度。追踪 tick 天然 retarget + 隔离，与流式同一套机制。
        追踪比例换更缓的 ``FINISH_HEIGHT_TRACK_FACTOR``（现值 0.12，约 300ms 收敛），
        与页面内 CSS 过渡（200ms）/ FLIP（220ms）同量级收尾，丝绸不抢拍。
        """
        # 消费一次预算；预算用尽则关闭窗口
        self._finish_height_anim_left = max(0, int(getattr(self, "_finish_height_anim_left", 0)) - 1)
        if self._finish_height_anim_left <= 0:
            self._finish_height_anim_until = 0.0
        try:
            self._finish_height_anim_active = True
            self._height_track_factor = FINISH_HEIGHT_TRACK_FACTOR
            self._target_viewer_height = int(end_h)
            self._begin_stream_height_track(int(end_h))
        except Exception:
            # 追踪不可用（对象已销毁等）：退回原有 snap 行为
            self._finish_height_anim_active = False
            self.setProperty("noContainerAnimation", True)
            self._apply_viewer_height(end_h)
            # 🐛 绑定卡片生命周期的一次性 QTimer：卡片被虚拟滚动回收销毁后
            # 定时器一并析构，不会回调到已释放的控件（PyQt5 无 context 版 singleShot）
            self._release_no_container_animation(50)

    def _on_height_anim_state_changed(self, state):
        self._is_height_animating = state == QVariantAnimation.Running
        # 动画结束时触发一次高度变化信号，让父容器更新
        if state == QVariantAnimation.Stopped:
            # 重发的是**已应用过**的高度，没有新的高度增量。必须清零，否则
            # 外层列表会拿上一次的残值再补偿一次 → 视口被重复拖拽。
            self._last_height_delta = 0
            # 🆕 结束态高度缓动收尾：缓动过程中只做增量补偿（不触发整段滚底），
            # 收尾时补一次 _content_just_loaded，让 main_widget 把视口真正钉到底
            # （否则结束态会停在"补偿后的位置"而不是底部）。
            if self._finish_height_anim_active:
                self._finish_height_anim_active = False
                self._content_just_loaded = True
            self.heightChanged.emit(self._last_applied_viewer_height)
            layout = self.layout()
            if layout:
                layout.invalidate()

    def _begin_stream_height_track(self, target_h: int) -> None:
        """启动/续跑流式高度追踪：viewer 朝 ``target_h`` 按拍逼近。

        流式期间高度上报是「延迟后一次性落地」的台阶：文字按帧连续出现，卡片
        高度却每 ~160ms 蹦一格 —— 这就是用户感知的顿挫。追踪 tick 用固定节拍
        把台阶摊成连续生长；目标值可随时被新上报刷新（_target_viewer_height），
        无需重启任何动画，天然 retarget。
        """
        self._stream_height_anim_active = True
        if not self._stream_height_tick.isActive():
            self._stream_height_tick.start()

    def _stream_height_tick_step(self):
        """追踪 tick：朝目标值按比例逼近，收敛（±2px）即落定停拍。

        ⚠️ 不得以 ``_streaming`` 作为停止条件：结束态（FINISH 窗口）也走本
        追踪，而彼时 ``_streaming`` 已是 False——若在此自杀，tick 首拍即停、
        一次 setFixedHeight 都不会执行，viewer 高度冻结在流式末值（坞态正文
        限高的小值），归位后内容全高大于它 → 卡片底部被裁（文字显示不全）。
        停止只由「收敛落定 / 对象失效」驱动，收敛保证不空转。
        """
        target = int(getattr(self, "_target_viewer_height", 0) or 0)
        if target <= 0:
            self._stop_stream_height_track()
            return
        try:
            current_height = self.viewer.height() or self.viewer.minimumHeight() or 40
            diff = target - current_height
            if is_scroll_active():
                # 滚动补偿期避免与 QWebEngine 高度调整争抢主线程；目标值保留，
                # 滚动活跃窗口结束后由下一拍继续收敛。
                return
            if abs(diff) <= STREAM_HEIGHT_TRACK_EPSILON:
                # 落定：精确对齐 + 解除上报隔离 + 通知宿主布局
                self._apply_viewer_height(target)
                self._stop_stream_height_track()
                return
            # 自适应 factor：小差值维持基线（流式 0.84 / 结束态 0.12），大差值
            # 提速跟上大台阶；基于当前基线增量而非硬编码，保住结束态比流式更缓的
            # "丝绸尾音"设计。
            factor = self._height_track_factor
            if time.monotonic() < getattr(self, "_dock_collapse_until", 0.0):
                # [T30 续] 坞态折叠过渡窗口：内容在 200ms 内缩短工具区高度（可达
                # 264px），慢 factor（τ≈255ms）会让卡片底边远远落后 → 底部空白肉眼
                # 可见。窗口内换流式口径紧跟，与页面内折叠曲线同拍收尾。
                factor = STREAM_HEIGHT_TRACK_FACTOR
            if abs(diff) > STREAM_HEIGHT_TRACK_FAR_PX:
                # [R4-A] cap 改用常量 STREAM_HEIGHT_TRACK_MAX_FACTOR（0.90）：原先硬编码
                # 0.85 与基线 0.84 只差 0.01，自适应提速等于失效。
                factor = min(STREAM_HEIGHT_TRACK_MAX_FACTOR, factor + STREAM_HEIGHT_TRACK_BOOST)
            # 结束态的小比例补间取整后可能永远停在目标前 3～5px，计时器无法退出。
            step = int(current_height + diff * factor) - current_height
            if step == 0:
                step = 1 if diff > 0 else -1
            self._apply_viewer_height(current_height + step)
        except (RuntimeError, AttributeError):
            # viewer 已被虚拟滚动池化摘走（detach 置 None）/ 对象析构：
            # 停拍防泄漏。内容重挂后会自行上报高度，走常规路径校正。
            self._stop_stream_height_track()

    def _stop_stream_height_track(self):
        """停追踪拍 + 解除上报隔离 + 通知宿主。"""
        self._stream_height_anim_active = False
        self._height_track_factor = STREAM_HEIGHT_TRACK_FACTOR
        if self._stream_height_tick.isActive():
            self._stream_height_tick.stop()
        # 重发的是**已应用过**的高度，没有新的高度增量。必须清零，否则
        # 外层列表会拿上一次的残值再补偿一次 → 视口被重复拖拽。
        self._last_height_delta = 0
        # 结束态（FINISH 窗口）追踪收尾：补一次 _content_just_loaded，让
        # main_widget 把视口真正钉到底（追踪过程中只做增量补偿，不触发整段滚底；
        # 结束态会停在「补偿后的位置」而不是底部）。
        if self._finish_height_anim_active:
            self._finish_height_anim_active = False
            self._content_just_loaded = True
        self.heightChanged.emit(self._last_applied_viewer_height)
        layout = self.layout()
        if layout:
            layout.invalidate()

    def _apply_debounced_height(self):
        """应用防抖后的流式高度（_stream_height_timer 到期回调）"""
        h = self._debounced_target_height
        # 流式已结束则跳过（由 finish_streaming 后的非流式 _update_height 接管）
        if not self._streaming:
            return
        current_height = self.viewer.height() or self.viewer.minimumHeight() or 40
        if h >= current_height:
            # 增长方向：小阈值立即应用，保证流式输出滚底跟随。
            # 🐛 新内容填平了此前的收拢需求 → 取消挂起的延迟收缩。
            self._cancel_pending_shrink()
            gap = h - current_height
            if gap > 2:
                # 🆕 [同步优先] 落后超过一行余隙 → 直接对齐，不再插值追踪。
                # 追踪是「用 50ms/84% 的插值把一个台阶摊成几拍」，代价是卡片
                # 高度持续落后内容：大量正文流式输出时落后量稳定在 20~40px，
                # 正文底部顶在 viewer 视口边缘（被裁）→ 随后突然蹦出，体感就是
                # 「WebView 内部元素与外部气泡高度不同步」。跨过余隙的那一拍
                # 立即 snap，把落后窗口从 ~150ms 压到一个 tick（≤50ms）；小步
                # 增长仍走追踪，保留连续生长的观感。
                if gap >= STREAM_HEIGHT_SNAP_GAP_PX:
                    # 先停追踪（否则下一拍 tick 会用旧目标覆盖回去）。该调用会
                    # 重发一次「已应用高度」（delta 已清零）；简洁流式卡外层不
                    # 预抬上界，只多一次幂等贴底投递。
                    if self._stream_height_anim_active:
                        self._stop_stream_height_track()
                    self._target_viewer_height = h
                    self._apply_viewer_height(h)
                # [T29] 增量足够大 → 启动追踪，消除「憋一下再整块蹦高」的
                # 台阶感；量级不足（流式尾巴的小抖动）直接 snap，避免 tick 常转。
                elif (
                    STREAM_HEIGHT_ANIM_ENABLED
                    and Animations.motion_enabled()
                    and gap >= STREAM_HEIGHT_ANIM_MIN_DELTA
                ):
                    self._target_viewer_height = h
                    self._begin_stream_height_track(h)
                else:
                    self._apply_viewer_height(h)
        else:
            # [B1 回缩守卫] 收拢方向统一 500ms 稳定窗：≥40px 的大收拢不再
            # 立即应用。原设计假设大收拢必为真实 DOM 变化，但工具框批量折叠、
            # 坞态归位等事务的瞬时塌缩读数同样可 >40px（save/restore 跨帧窗口
            # 穿透 rAF + 80ms 防抖），立即应用 = 先缩后涨的「生长中回缩」。
            # 挂起窗口内被增长取消、静止落地（_apply_pending_shrink 落地仍走
            # 追踪滑下去，无台阶感）。代价：真实大收拢最晚延迟 500ms 落地，
            # 用户注意力在正文增长时无感。新挂起覆盖旧挂起值（取最新收拢意愿）。
            self._schedule_pending_shrink(h)

    def _arm_collapse_confirm(self, target: int) -> None:
        """挂一次异常塌缩复核（同值续期，超绝对上限强制结算）。"""
        now = time.monotonic()
        prev = self._collapsed_report_height
        if prev is None or abs(int(prev) - int(target)) > _COLLAPSE_GUARD_SAME_EPS_PX:
            self._collapsed_report_height = int(target)
            self.__dict__["_collapse_first_at"] = now
            self.__dict__.pop("_collapse_rechecked", None)
            # 记录来源是否流式：流式来源的复核到期后允许落地（真实工具区
            # 收缩）；非流式来源若期间重新进入流式则作废（旧读数已被新内容取代）。
            self.__dict__["_collapse_streaming_origin"] = bool(self._streaming)
        first = self.__dict__.get("_collapse_first_at", now)
        if now - first >= _COLLAPSE_GUARD_MAX_CONTINUE_S:
            # 持续中间态超过绝对上限：已经等够久，跳过复测直接结算
            self._collapsed_report_height = int(target)
            self.__dict__["_collapse_rechecked"] = True
            self._land_collapsed_report()
            return
        confirm = self.__dict__.get("_collapse_confirm_timer")
        if confirm is None:
            confirm = QTimer(self)
            confirm.setSingleShot(True)
            confirm.timeout.connect(self._land_collapsed_report)
            self._collapse_confirm_timer = confirm
        # 复测本身也会上报相同值；保留短确认窗，避免重新等待完整稳定窗。
        if not self.__dict__.get("_collapse_rechecked"):
            confirm.start(_COLLAPSE_GUARD_CONFIRM_MS)

    def _reset_collapse_guard(self) -> None:
        """内容整体替换/销毁：作废待确认的塌缩读数与复核定时器。"""
        self._collapsed_report_height = None
        for key in ("_collapse_first_at", "_collapse_rechecked", "_collapse_streaming_origin"):
            self.__dict__.pop(key, None)
        try:
            confirm = self.__dict__.get("_collapse_confirm_timer")
            if confirm is not None and confirm.isActive():
                confirm.stop()
        except RuntimeError:
            pass  # 析构窗口：timer 随父对象销毁，无需再停

    def _collapse_reference_height(self, viewer_height: int) -> int:
        # 重建的网页从 40px 起步，此时列表仍按回收前的卡高排版。
        overhead = self.__dict__.get("_pinned_overhead")
        if self.__dict__.get("_layout_height_pinned") and overhead is not None:
            return max(0, self._pinned_height - overhead)
        return viewer_height

    def _land_collapsed_report(self):
        """异常塌缩复核到期：两阶段确认后才按真实变短落地。"""
        target = self._collapsed_report_height
        self._collapsed_report_height = None
        if target is None:
            return
        # 非流式来源的复核遇到卡片重新进入流式：旧读数已被新内容取代。
        # 流式来源（工具区真实收缩）在流式中到期仍允许落地。
        if self._streaming and not self.__dict__.get("_collapse_streaming_origin"):
            return
        try:
            if self.viewer is None or sip.isdeleted(self):
                return
            current = int(self.viewer.height() or 0)
        except (RuntimeError, TypeError):
            return
        if not _is_abnormal_collapse(target, self._collapse_reference_height(current)):
            return
        # 第一阶段：主动让 viewer 重测真实 scrollHeight，再等短窗。
        # 低配机中间态可能跨数百 ms，一次到期就落地会把假塌缩写成终值。
        if not self.__dict__.pop("_collapse_rechecked", False):
            self.__dict__["_collapse_rechecked"] = True
            self._collapsed_report_height = target
            try:
                if hasattr(self.viewer, "update_height"):
                    self.viewer.update_height()
            except RuntimeError:
                pass
            confirm = self.__dict__.get("_collapse_confirm_timer")
            if confirm is None:
                confirm = QTimer(self)
                confirm.setSingleShot(True)
                confirm.timeout.connect(self._land_collapsed_report)
                self._collapse_confirm_timer = confirm
            confirm.start(_COLLAPSE_GUARD_RECHECK_MS)
            return
        # 第二阶段：复测后仍为塌缩值 → 落地
        self._snap_viewer_height(target)

    def _snap_viewer_height(self, target: int) -> None:
        # 与常规大变化路径同口径：先停掉会写回旧高度的动画/追踪/挂起，
        # 再跳过容器动画落地（避免下一帧被 FINISH 缓动弹回）。
        if "_height_anim" in self.__dict__ and self._height_anim.state() == QVariantAnimation.Running:
            self._height_anim.stop()
        self._stop_existing_timer("_stream_height_timer")
        self._cancel_pending_shrink()
        if self._stream_height_anim_active:
            self._stop_stream_height_track()
        self.setProperty("noContainerAnimation", True)
        self._apply_viewer_height(target)
        self._release_no_container_animation(50)

    def _schedule_pending_shrink(self, target: int):
        """挂起一次小步收拢：500ms 稳定窗后落地，窗口内被增长/finish 取消。"""
        compact = not self.wants_outer_max_prelift()
        same_target = self._pending_shrink_height == int(target)
        self._pending_shrink_height = int(target)
        if self._shrink_timer is None:
            self._shrink_timer = QTimer(self)
            self._shrink_timer.setSingleShot(True)
            self._shrink_timer.timeout.connect(self._apply_pending_shrink)
        # 相同测量说明正文持续稳定。反复续期会让静止的卡片一直保留旧高度。
        if same_target and self._shrink_timer.isActive():
            return
        self._shrink_timer.start(64 if compact else 500)

    def _cancel_pending_shrink(self):
        """取消挂起的延迟收缩（增长方向到来 / finish 收敛接管）。"""
        self._pending_shrink_height = None
        if self._shrink_timer is not None:
            self._shrink_timer.stop()

    def _apply_pending_shrink(self):
        """延迟收缩落地：仅当流式中且当前落地值仍大于挂起目标。

        ⚠️ `not self._streaming` 早退**不能去掉**：finish_streaming 会主动
        `_cancel_pending_shrink()` 作废挂起项，改由非流式 `_update_height`
        全量收敛接管。两条路径都写 viewer 高度会互相打架（追踪 tick 与
        结束态缓动同时进行 → 高度锯齿）。挂起项在 finish 时已清空，
        正常不会走到这里；本早退是二道保险。
        """
        target = self._pending_shrink_height
        self._pending_shrink_height = None
        if target is None or not self._streaming:
            return
        current_height = self.viewer.height() or self.viewer.minimumHeight() or 40
        # 🐛 异常塌缩守卫（低配机「对话中的卡片突然缩成一条又长回来」）：
        # 真实工具区收缩与 DOM 中间态不可区分。直接丢弃会让真实收缩
        # 留白到 finish；直接落地会闪灭。挂两阶段复核：到期先触发真实
        # 重测，仍未恢复才落地。
        if _is_abnormal_collapse(target, current_height):
            self._arm_collapse_confirm(target)
            return
        # 目标仍小于当前值才收拢；期间已被增长覆盖（>= 目标）则放弃
        if current_height > target:
            # [T29] 延迟收缩落地同样走追踪：工具密集时多个收缩会在同一拍落地，
            # snap 是「掉下去」。量级小时不值得动画（这里是 <40px 的小步收拢，
            # 阈值用 FINISH 的 60 太大，直接判是否 >= 12px）。
            if (self.wants_outer_max_prelift() and STREAM_HEIGHT_ANIM_ENABLED
                    and Animations.motion_enabled() and current_height - target >= 12):
                self._target_viewer_height = target
                self._begin_stream_height_track(target)
            else:
                self._apply_viewer_height(target)

    def _on_qt_viewer_height(self, h: int) -> None:
        """原生 Qt viewer 高度自治（layout 自适应，不 setFixedHeight），
        仅转发高度变化给父容器（滚底跟随依赖 heightChanged 链路）。"""
        # 纯 Qt viewer 的高度同步落定；若占位钉死发生在 viewer 创建前，
        # 首次同步上报必须解除它，否则后续布局会永久被占位高度锁住。
        self._unpin_layout_height()
        self._last_height_delta = 0
        self.updateGeometry()
        self.heightChanged.emit(max(40, int(h)))

    def _resolve_height_batch(self):
        """沿 Qt 父链上溯，找到本卡所属聊天页的高度批量提交器。

        不用 ``self._parent``（其语义随调用点变化），直接走 Qt 父链更稳：
        ``MessageCard → chat_container → scroll_area(viewport) → … → MainWidget``。
        """
        widget = self.parentWidget()
        for _ in range(6):
            if widget is None:
                return None
            batch = getattr(widget, "_height_batch", None)
            if batch is not None:
                return batch
            widget = widget.parentWidget()
        return None

    def is_layout_height_settled(self) -> bool:
        """卡片布局高度是否已落定（可安全用于量取等高占位）。

        回收器（`main_widget._recycle_out_of_view_batches`）在卸载批次前用它取
        真实高度做等高占位。判 False 的批次会被整批保留，等下一次回收周期。

        三条高度语义各自的落定条件：

        * **user 气泡**（PlainTextViewer）：同步定型，`set_text` 当拍即落定。
          判据 = viewer 已建。
        * **纯 Qt 渲染器**（MarkdownBlockViewer）：布局自适应，`height()` 与内容
          同步（不经 JS），无异步落高窗口。判据 = viewer 已建且高度非零。
        * **CodeWebViewer**：高度由 JS 异步上报（数百 ms），`_lazy_rendered`
          置位时高度仍是起步 40 —— 这正是「滚轮乱跳」的失真来源。落定判据：
          - 不在 resize preview（此时高度只记 `_pending_viewer_height`）
          - 正在显示的整卡已按当前宽度完成测量
          - 无未应用的 pending 高度
          - 不在流式高度追踪中（每拍都在改）
          - 已离开起步值 40，或正文/手动折叠已确认短内容高度
          - viewer 当前高度与已应用高度一致（±2px 噪声死区）

        分流用 `_viewer_async_height` 显式标记（在 ensure_rendered 里按实际
        创建出的渲染器写入），不靠 `isinstance(viewer, CodeWebViewer)` 推断：
        探针/测试替身与将来的新渲染器都会让类型判断静默走错分支，而显式状态
        总能一眼看出该走哪条语义。
        """
        if self.role == "user" and not self._user_quote:
            return self.viewer is not None
        try:
            viewer = self.viewer
            if viewer is None:
                return False
            if not getattr(self, "_viewer_async_height", True):
                # 纯 Qt 渲染器：height() 与内容同步；但首帧分片渲染期间高度还在
                # 长，回收器此时取到的是偏小的中间高度（占位偏矮 → 滚轮跳动），
                # 必须等分片落定再判。
                pending = getattr(viewer, "paged_render_pending", None)
                if pending is not None and pending():
                    return False
                return int(viewer.height()) > 40 or int(self.height()) > 40
            if getattr(self, "_resize_preview_mode", False):
                return False
            if self.__dict__.get("_queued_height_batch") is not None or getattr(self, "_pending_viewer_height", None) is not None:
                return False
            # 解除 resize 防抖后，旧高度与控件高度可能仍然相等。此时不能据此
            # 撤掉首屏保护或冻结旧排版。暂停的离屏卡片在恢复时才会重新测量。
            measured = viewer.__dict__.get("_last_reported_width")
            if measured is not None and not viewer.__dict__.get("_frames_paused") and measured != viewer.width():
                return False
            tick = self.__dict__.get("_stream_height_tick")
            if tick is not None and tick.isActive():
                return False
            applied = int(getattr(self, "_last_applied_viewer_height", 40) or 40)
            if applied <= 40 and viewer.__dict__.get("_confirmed_toggle_height") != applied:
                # 一行正文可能刚好落在起步值 ±2px 的免重排范围。必须有本轮
                # 正文与高度回报，不能仅凭 40px 骨架就回收仍在加载的卡片。
                target = viewer.__dict__.get("_last_reported_target")
                page = viewer.__dict__.get("_page")
                if (
                    self._streaming
                    or self._layout_height_pinned
                    or target is None
                    or abs(target - applied) > 2
                    or getattr(page, "_dom_text_len", -1) <= 0
                ):
                    return False
            return abs(int(viewer.height()) - applied) <= 2
        except RuntimeError:
            return False

    def pin_layout_height(self, height: int, content_overhead: int | None = None) -> None:
        """T42 占位守恒：把卡片钉死在起步高度（min=max），重建瞬间容器总高不变。

        只作起步高度，不锁死：viewer 首个真实高度上报到达时由
        ``_unpin_layout_height`` 解除。方法形式（而非调用方直接 setFixedHeight）
        是为了让「钉死」带上标记，解除路径才有据可依。

        Args:
            height: 起步高度（= 卸载时该批次留下的等高占位高度 H）。
            content_overhead: 卸载时量出的「viewer 之外的卡片固定开销」K
                （= 当时的 ``card.height() - card.viewer.height()``，含页脚/内边距/
                身份行）。有它才能在解除拍算出**卡片真实**的高度增量；没它只能
                退回「viewer 增量」口径，在重建路径上会严重高估（见
                ``_apply_viewer_height`` 的说明）。
        """
        # 🐛 纯 Qt 渲染器高度同步落定，不需要占位钉死。重建路径通常在
        # ensure_rendered 之后才调用本方法，此时卡片已经有真实 sizeHint；若
        # 调用顺序相反，则由 _on_qt_viewer_height 在首次同步上报时解除。
        if (self.role == "user" and not self._user_quote) or (
            self.viewer is not None and not getattr(self, "_viewer_async_height", True)
        ):
            if self.role == "user":
                v = self.viewer
                if v is not None:
                    try:
                        self._apply_viewer_height(int(v.height()))
                    except RuntimeError:
                        pass
            return
        try:
            self.setFixedHeight(max(1, int(height)))
            self._layout_height_pinned = True
            self._pinned_height = int(height)
            self._pinned_overhead = content_overhead
            if isinstance(self.viewer, CodeWebViewer):
                self.viewer.remeasure_pinned_layout()
        except (RuntimeError, AttributeError):
            pass

    def _unpin_layout_height(self) -> None:
        """解除 T42 起步高度钉死，恢复高度由内容自适应。

        为什么必须解除：钉死后 viewer 高度上报只改 viewer 自身的固定高度，
        卡片的 min=max=H 不再跟随内容；H 与内容实际高度的差会被卡片布局压给
        仅有的两个可伸缩项（气泡容器 + 页脚栏）——页脚模型胶囊带边框，拉伸后
        成竖长条（真机畸变截图）；H 偏小时则裁掉内容底部。viewer 真实高度到达
        的此刻解除，内容自然高度 ≈ H，解除与 viewer 落高在同一次布局内收敛，
        无可见跳动（T42 防重建骤降的目的在此前窗口期已经达成）。
        """
        if not getattr(self, "_layout_height_pinned", False):
            return
        self._layout_height_pinned = False
        try:
            self.setMinimumHeight(0)
            self.setMaximumHeight(_QWIDGETSIZE_MAX)
        except RuntimeError:
            pass

    def wants_outer_max_prelift(self) -> bool:
        """外层滚动区是否应为本卡的高度增量**预抬** maximum。

        简洁模式（`ui_compact_tool_area`）流式期返回 False：

        * 该模式下工具/思考区在卡片顶部按步合并、正文连续生长，高度上报是
          内容驱动的连续流（20Hz 级）；
        * 外层原逻辑每拍 `sb.setMaximum(maximum + delta)` 手工预抬上界，而 Qt
          布局要到下一拍才落地 —— 预抬值与真实值之间那几 px 的缝，正是滚动条
          thumb / 折叠栏可见抖动的来源（`_schedule_bottom_snap` 的 landed 口径
          只能修「贴底落点」，修不了「上界本身每拍被人工改写」这一层）；
        * 交给 Qt 自己维护上界后，跟底仍由 queued 贴底（读 `_landed_bottom_value`）
          保证，不丢跟随。

        非流式 / 非简洁模式返回 True：高度变化是离散事件（折叠、展开、终渲染），
        预抬能让滚动条 range 立刻跟上，避免脏读旧上界。
        """
        if not getattr(self, "_streaming", False):
            return True
        try:
            viewer = self.viewer
        except RuntimeError:
            return True
        if viewer is None:
            return True
        try:
            compact = bool(getattr(viewer, "_tool_compact_mode", False))
        except (RuntimeError, AttributeError):
            # sip-deleted wrapper：按旧行为预抬，避免异常路径丢掉外层补偿
            return True
        return not compact

    def _commit_viewer_height(self, height: int) -> None:
        """高度应用的统一出口。

        批量提交器激活时（resize 恢复期 / 落高置底窗）交由它统一 flush ——
        由它做「一次布局 + 一次贴底」，与高度到达顺序无关；否则按原行为直接
        应用。流式卡片也走批路径（[风暴主修 1b] 落高期合并流式卡的逐拍
        setFixedHeight；批内贴底由 flush 的 follow_bottom_fn 统一保证，用户
        滚离时 follow=False 不强制拉回，粘底语义不变）。
        """
        batch = getattr(self, "_height_batch", None)
        if batch is None:
            batch = self._resolve_height_batch()
        if batch is not None and not batch.active:
            # [T-010] 流式/落高期真正走合并批：首次上报即开批，随后的高频上报
            # 由 flush 合并为「每帧最多一次 setFixedHeight」；150ms 无新上报时
            # 空闲计时器自动 end，回到直写路径（非流式离散事件不受影响）。
            # 开关 DRIFOX_HEIGHT_COMMIT_BATCH=0 恢复旧行为（逐拍直写）。
            # 历史卡从占位高度恢复时，子控件先缩短，滚动区可能下一帧才更新上界。
            # 复用已有的批量提交器，同一帧更新布局并恢复阅读锚点。普通流式卡仍走原开关。
            restoring_history = self.__dict__.get("_layout_height_pinned") and not self.__dict__.get("_streaming")
            # 自动收起没有点击信号，确认的分组高度也要与父布局、滚动位置一起提交。
            grouped = self.viewer.__dict__.get("_confirmed_toggle_height") == height
            reflowing = self.viewer.__dict__.get("_reflow_frame") is not None
            if restoring_history or grouped or reflowing or _height_commit_batch_enabled():
                batch.begin()
        if batch is not None and batch.active:
            batch.submit(self, height)
            return
        # 批量路径由 flush 在写入真实高度时解除占位，两次布局之间保持卡高。
        write_viewer_height(self, height)

    def _apply_viewer_height(self, value):
        # [DOCK-BLANK 修] 同 _update_height 入口钳：出口不再顶 40 下限
        height = max(0, int(value))
        # [MEM] 面积上限：上报高度先按「物理面积封顶」钳一次（成本 ∝ 宽×高×dpr²，
        # 见 CodeWebViewer.MAX_SURFACE_MPX）。必须在下面所有记账/广播之前完成 ——
        # 否则 widget 被钳短、heightChanged 仍报原值，外层聊天列表会按未钳高度做
        # 滚动锚定补偿 → 回滚/流式时视口漂移。
        try:
            height = self.viewer.clamp_surface_height(height)
        except Exception:
            pass
        # [MEM-2] 钳短的同时必须把「文档滚动容器上限」降到同一个值：否则内容高介于
        # 两者之间时 body 无溢出（不可滚），被 widget 裁掉的尾部既看不见也滚不到
        # （2026-10-11「文本内容超出可视区域造成文本遮挡」）。幂等：仅在
        # 宽度/dpr 变化导致上限变化时才真正下发一次 JS。
        try:
            self.viewer.sync_body_max_height()
        except Exception:
            pass
        if (
            height == self._last_applied_viewer_height
            and self.viewer.height() == height
            and not getattr(self, "_layout_height_pinned", False)
        ):
            if queued := self.__dict__.get("_queued_height_batch"):
                queued.discard(self)
            return
        # 🐛 记录本次高度增量：外层聊天列表（main_widget）据此做滚动锚定补偿
        # （Qt 滚动区无 scroll anchoring，卡片高度变化时视口内容会被推走）。
        #
        # ⚠️ T42 占位重建路径必须换口径：卡片被 pin 在占位高度 H，而新建 viewer 仍
        # 停在最小高度 40（固定高度的卡片不会把 viewer 拉伸）。此时
        # `height - viewer.height()` 是「viewer 从 40 涨到 HF」的量（成百上千 px），
        # 而**卡片实际**只变了 `(HF + K) - H`（K = 页脚/内边距/身份行等固定开销，
        # 实测 144）—— 差一个数量级，外层按它 `value += delta` 会把视口凭空拽走数百 px
        # （「滚动时动态加载卡片后滚轮到处乱飞」）。K 由卸载侧量出并随占位传递。
        _pinned_oh = getattr(self, "_pinned_overhead", None)
        if getattr(self, "_layout_height_pinned", False) and _pinned_oh is not None:
            self._last_height_delta = (height + int(_pinned_oh)) - int(getattr(self, "_pinned_height", 0) or 0)
        else:
            self._last_height_delta = height - self.viewer.height()
        # [PERF] resize preview 期间 viewer 已 hide + setUpdatesEnabled(False)，
        # 此时 setFixedHeight 仍会触发 Qt 布局链 → QWebEngineView Chromium
        # 视口大小变化 → 整页 relayout → ResizeObserver → reportHeight →
        # _stream_height_timer 80ms 防抖 → 又一轮 setFixedHeight 的循环。
        # 是流式 + resize 卡顿的根因之一。仅记录目标高度，preview 退出时
        # set_resize_preview_mode(False) 一次性应用 + 上报，避免级联重排。
        if self._resize_preview_mode:
            self._pending_viewer_height = height
            return
        self._commit_viewer_height(height)
        # viewer 高度变化后 body 视口可能改变，仅在用户已处于底部时重新滚动到底部
        # 🐛 修复：当 MAX_HEIGHT 限制导致 body 首次出现溢出时，scrollTop=0，
        # wasAtBottom 永远为 false，auto-scroll 不触发。跟踪用户主动滚动行为，
        # 未滚动时强制 auto-scroll 到底部。
        # [F2] 高度追踪 tick 中间拍跳过 auto-scroll IPC：逐拍 setFixedHeight 的
        # 回环里再逐拍 runJavaScript 是纯浪费（JS 侧 _dfxAppendStreamText 文本
        # 追加时已同步卡内滚底）；落定拍（value≈target）不跳过，收敛姿态由它保底。
        tick = self.__dict__.get("_stream_height_tick")
        _tick_intermediate = (
            self._streaming
            and tick is not None
            and tick.isActive()
            and abs(getattr(self, "_target_viewer_height", 0) - value) > STREAM_HEIGHT_TRACK_EPSILON
        )
        if (
            self._streaming
            and not _tick_intermediate
            and not self.is_user_reading_inside()
            and self.viewer is not None
            and hasattr(self.viewer, "page")
            and (page := self.viewer.page())
        ):
            try:
                # 🐛 修复：同步 auto-scroll 取代 setTimeout(0)，避免渲染间隙置顶闪烁
                # 🐛 修复：auto-scroll 成功后复位 _userScrolledWithin，
                # 防止用户一次滚轮操作后永久丧失粘性滚底能力。
                # 🐛 修复 race condition：打 auto-scroll 时间戳，防止异步派发的
                # scroll 事件在 _suppressScrollEvent=false 后被误判为用户主动滚动，
                # 导致后续流式输出卡顶部。
                # 高度回调也可能来自工具区，bodyOnly 保留正文容器的阅读位置。
                page.runJavaScript(_stream_follow_js("_autoScrollStreamingBody(true)"))
            except RuntimeError:
                pass

    def sync_width(self, force: bool = False, target_width: int | None = None):
        """同步卡片宽度

        Args:
            force: 是否强制更新，即使宽度没变化
            target_width: 显式指定目标宽度（用于 resize 期间绕过循环依赖）。
                          传入时直接使用此宽度，不再从 parent 推算。
        """
        if self.role == "welcome":
            return  # 欢迎页宽度由视口布局分配。
        if target_width is None:
            parent = self.parentWidget()
            if not parent:
                return
            parent_width = parent.width()
            if self.role == "user" and not self._user_quote:
                # 与 main_widget 共用唯一口径（见 user_bubble_target_width 注释）
                target_width = user_bubble_target_width(parent_width)
            else:
                target_width = max(4, parent_width - 20)

        # [UX] 宽度量化到 4px 网格：连续拖拽时目标宽度几乎每帧变化，
        # 量化后 Chromium 重排次数约减半（视觉差异不可见），并让
        # _height_cache 的键更稳定、往返拖拽命中率更高。
        target_width = max(0, int(target_width) & ~3)
        # 性能优化：只有宽度真正变化时才更新（user/非 user 统一守卫）
        if not force and target_width == self._last_synced_width:
            return
        if target_width != self._last_synced_width:
            # 宽度变化会触发新的完整排版，重新允许采用 DOM 的自然高度测量。
            self.__dict__.pop("_group_height_authoritative_target", None)
            self.__dict__.pop("_group_height_authoritative_until", None)
        self._last_synced_width = target_width

        if self.role == "user" and not self._user_quote:
            # 先算出最终下限，避免每次滚动和拖动都先缩到 60 再撑回页脚宽度。
            if self.maximumWidth() != target_width:
                self.setMaximumWidth(target_width)
            # 🛡️ 卡片宽度下限抬到 footer 需求宽（时间戳 + hover 按钮）：
            # 否则窄气泡（如「你好」）的卡片会比 footer 窄，Qt 压缩布局时
            # 按钮会盖到时间戳上（2026-09-16 用户截图反馈）。
            # 气泡自身仍按内容收缩（_user_bubble 右对齐 + Maximum 策略），
            # 卡片多出的部分是透明留白，不影响气泡视觉宽度。
            footer = getattr(self, "_footer_wrap", None)
            need = max(60, footer.minimumWidth(), footer.minimumSizeHint().width()) if footer is not None else 60
            if self.minimumWidth() != need:
                self.setMinimumWidth(need)
            # 上限同步给 viewer（卡内边距 4*2 + viewer 布局边距 8*2），
            # cap 未变化时 set_width_cap 内部为 no-op。
            # 🐛 不受 _resize_preview_mode 拦截：preview 守卫是为 CodeWebViewer
            # （WebEngine 重排昂贵）设计的，PlainTextViewer 轻量无需保护；
            # 若在 resize 期间拦截，而退出 preview 时 user 卡片直接 return
            # 不补同步，气泡宽度/高度将永远停留在 resize 前的旧值，
            # 窗口缩小后固定尺寸的气泡超出可视区（文字跑到显示范围之外）。
            if self.viewer is not None:
                self.viewer.set_width_cap(target_width - 24)
            self._sync_identity_header_width()
            return

        # 非 user（assistant/welcome）：固定宽度（min=max）
        if self.minimumWidth() != target_width or self.maximumWidth() != target_width:
            self.blockSignals(True)
            self.setMinimumWidth(target_width)
            self.setMaximumWidth(target_width)
            self.blockSignals(False)

        # 宽度同步后触发 viewer 高度重算（CodeWebViewer 内容重排）
        if not self._resize_preview_mode and self.viewer is not None and hasattr(self.viewer, "update_height"):
            self.viewer.update_height()

    def set_resize_preview_mode(self, enabled: bool):
        """在窗口 resize 期间切换到轻量占位模式，减少复杂子控件重绘。

        只有使用 CodeWebViewer 的卡片需要占位优化，
        PlainTextViewer（user 卡片）weight 很轻，不需要。
        欢迎页同为 CodeWebViewer，但高度由布局拉伸而非内容上报，
        只做显隐、不套占位块与高度记账（见下方 welcome 分支）。
        """
        if enabled == self._resize_preview_mode:
            return

        # 当前回复在拖拽期间仍会换行和追加内容，固定高占位会遮住真实正文。
        if enabled and self.role == "assistant" and self._streaming:
            return

        # user 卡片使用 PlainTextViewer，weight 很轻，不需要 placeholder
        if self.role == "user":
            return

        # 欢迎页：viewer 高度由卡片布局拉伸（SizePolicy.Ignored，不接内容高度
        # 信号），不适用「占位块定高 + 高度记账」。resize 期间只隐藏 WebEngine：
        # viewer 退出布局后 chat_layout 的 stretch 仍把卡片撑到视口高度，
        # 窗口变矮时同样跟随（实测卡片/容器高度随布局收缩）。
        if self.role == "welcome":
            if not enabled:
                # 先复位标志再 show：无论 viewer 是否还在，退出路径都不能留状态
                self._resize_preview_mode = False
                self._pending_viewer_height = None
                viewer = self.viewer
                if viewer is not None:
                    viewer.show()
                    viewer.setUpdatesEnabled(True)
                    viewer.update()
                return
            if self.viewer is None:
                return
            self._resize_preview_mode = True
            self.viewer.setUpdatesEnabled(False)
            self.viewer.hide()
            return

        # 懒渲染还没创建viewer，跳过
        # 🐛 D1：赋值必须在所有守卫之后。旧实现先置标志再判 viewer，未懒渲染的卡片
        # 会在 resize 周期里被标成「已占位」，而它什么都没隐藏。随后 ensure_rendered
        # 创建 viewer，_apply_viewer_height 命中该标志把真实高度写进
        # _pending_viewer_height 就 return → 卡片永久停在 40px 空白。恢复链队列是
        # _begin_restore_chain 时刻的快照，不会再回头看这张卡，只能等下一次 resize。
        if self.viewer is None:
            return

        self._resize_preview_mode = enabled

        if enabled:
            viewer_height = max(self.viewer.height(), self.viewer.minimumHeight(), 40)
            options = self.__dict__.get("options_widget")
            self._options_were_visible_before_resize = options is not None and options.isVisible()
            options_height = options.sizeHint().height() if self._options_were_visible_before_resize else 0
            self._resize_preview_height = max(40, viewer_height + options_height)
            self.resize_placeholder.setFixedHeight(self._resize_preview_height)
            self.resize_placeholder.show()
            self.viewer.setUpdatesEnabled(False)
            self.viewer.hide()
            if self._options_were_visible_before_resize:
                self.options_widget.setUpdatesEnabled(False)
                self.options_widget.hide()
            return

        # ── 退出占位：先落高度、后显示 ──
        # 旧顺序是 show → update_height → reportHeight 校正：首帧按占位前的
        # 旧高度出图，随后异步校正把内容再顶一次（观感是「内容先出现、再跳一下」）。
        # 现在把已知目标高度（宽度→高度缓存 / preview 期间累积）在 viewer 仍
        # 隐藏时直接应用，show 的首帧就是新布局；异步上报保留做微调。
        if not self._streaming and self.role != "user":
            cached = self._height_cache.get(self._last_synced_width)
            if cached is not None:
                self._pending_viewer_height = cached

        options_were_visible = self._options_were_visible_before_resize
        pending_h = getattr(self, "_pending_viewer_height", None)
        self._pending_viewer_height = None
        prev_viewer_h = self.viewer.height()

        # 🐛 异常塌缩守卫：preview 期间的高度上报可能来自 DOM 重建中间态
        # （40px/极小值/不到当前 1/4）。直接落地会把卡片缩成一条，随后
        # 异步上报再拉回。优先回填同时段缓存里的稳定高度；无缓存则保持
        # preview 前高度出图，交给随后的 update_height 真实上报校正。
        if (
            pending_h is not None
            and pending_h != getattr(self.viewer, "_confirmed_toggle_height", None)
            and _is_abnormal_collapse(pending_h, prev_viewer_h)
        ):
            cached = self._height_cache.get(self._last_synced_width)
            pending_h = cached if cached is not None else None

        self.viewer.setUpdatesEnabled(False)
        # 淡入必须在 show 之前置位：show 后首帧已绘制，再下发 CSS 会闪一下
        # 不透明内容再淡入。此处页面仍隐藏，JS 置 opacity=0 无可见代价。
        if self.isVisible() and hasattr(self.viewer, "restore_content_fade"):
            self.viewer.restore_content_fade()
        try:
            if pending_h is not None and self.role != "user":
                # 直落高度：绕开 HeightCommitBatch（其 flush 在本帧末尾，show 的
                # 首帧仍会停在旧高度）与 preview 守卫（标志已复位）。面积上限由
                # CodeWebViewer.setFixedHeight 内部钳。
                # 🐛 从占位高度恢复到真实内容高度**存在真实增量**，不能清零：
                # 外层据 _last_height_delta 做滚动锚定补偿，写 0 会让整个恢复期
                # 零补偿 → 视口被 N 张卡逐张推走（「一 resize 画面就很乱」）。
                try:
                    pending_h = self.viewer.clamp_surface_height(pending_h)
                except Exception:
                    pending_h = max(0, int(pending_h))
                self._unpin_layout_height()
                self._last_height_delta = pending_h - prev_viewer_h
                self.viewer.setFixedHeight(pending_h)
                self._last_applied_viewer_height = pending_h
                self.heightChanged.emit(pending_h)
            self.viewer.show()
            if options_were_visible:
                self.options_widget.show()
            self.resize_placeholder.hide()
            self.resize_placeholder.setFixedHeight(0)
            self._resize_preview_height = 0
            self._options_were_visible_before_resize = False
        finally:
            self.viewer.setUpdatesEnabled(True)
            self.viewer.update()
            if options_were_visible:
                self.options_widget.setUpdatesEnabled(True)

        if hasattr(self.viewer, "update_height"):
            self.viewer.update_height()

        # update_height() 已经通过 resize 锁安排了补报。这里不要绕过锁
        # 再发一次同步 IPC，否则旧宽度的中间布局会抢先写回卡片高度.

    def _sync_identity_header_width(self) -> None:
        """身份行右缘与气泡对齐（宽度取内容需求与气泡宽的较大值）。

        身份行内容宽（头像 + 名称/时间列）常大于窄气泡宽（实测短消息气泡
        100px vs 身份行需 ~135px）。强行压到气泡宽会把时间文本截断成
        「09-16 23…」（2026-09-16 用户反馈的排布问题）。故取
        ``max(内容需求, 气泡宽)``：右缘与气泡严格对齐，宽出部分向左延伸
        （右对齐天然如此），视觉上仍贴着气泡。
        """
        header = getattr(self, "_identity_header", None)
        if header is None:
            return
        try:
            # 身份行使用 QWidget 的布局建议宽度，测量时无需解除再恢复固定宽度。
            need = header.sizeHint().width()
            bubble = getattr(self, "_user_bubble", None)
            target = need
            if bubble is not None and bubble.width() > 0:
                target = max(need, bubble.width())
            elif self.width() > 0:
                target = max(need, self.width() - 8)
            if header.minimumWidth() != target or header.maximumWidth() != target:
                header.setFixedWidth(target)
        except RuntimeError:
            pass

    def enterEvent(self, event):
        # 用户气泡悬停显示操作，助手操作由生成状态控制。
        if self.role == "user":
            self._ensure_user_actions()
            self._user_action_btns.set_revealed(True)
        super().enterEvent(event)

    def hideEvent(self, event):
        self.__dict__.pop("_preview_target", None)
        self._stop_existing_timer("_anim_timer")
        if getattr(self, "role", None) == "user" and getattr(self, "_user_action_btns", None) is not None:
            self._user_action_btns.hide()
        super().hideEvent(event)

    def leaveEvent(self, event):
        if self.role == "user" and getattr(self, "_user_action_btns", None) is not None:
            self._user_action_btns.set_revealed(False)
        super().leaveEvent(event)

    def wheelEvent(self, event: QWheelEvent):
        # MessageCard 的 wheelEvent 仅在子 widget（viewer）未消费事件时被调用。
        # 此时说明内部没有可滚动内容，或内部已达边界 → 转发外层聊天滚动区。
        # 必须走 scroll_wheel_to（而不是 scroll_area.wheelEvent）：后者绕过
        # viewport 上的接管器，触控板像素直通与整格放大全部失效。
        try:
            scroll_area = self._parent.chat_scroll_area
            if scroll_area and scroll_wheel_to(scroll_area, event):
                event.accept()
                return
        except Exception:
            pass
        super().wheelEvent(event)

    def update_content(self, txt):
        self._dismiss_waiting_indicator()
        if self.role == "assistant" and not self._streaming:
            self.start_streaming_anim()
        if isinstance(txt, list):
            self.set_content(txt)
            return
        # 流式吞吐采样：累计输出原文，并**逐段累加出字时间**（不是首字至今）
        if self.role == "assistant" and isinstance(txt, str) and txt:
            now = time.time()
            # [PERF] 只 append 片段（O(1)）；固化拼接推迟到 _footer_stat_context
            # 读取时（200ms 一拍），彻底避开每批 O(n) 全量拷贝。
            # ⚠️ 不得动 _stream_text_acc：它存「已固化」累计串，parts 存「待固化」
            # 增量；_stream_text_snapshot 把 parts 合并进 acc，置 None 即丢历史
            # （实测会造成 live_text 只剩最后一段、token 统计失真）。
            self._stream_text_parts.append(txt)
            self._phase_text_chars = self.__dict__.get("_phase_text_chars", 0) + len(txt)
            prev = self._stream_last_text_t
            if prev is None:
                # 首个非空 chunk：仅记时刻（供 TTFT 语义），生成秒从 0 起算
                self._stream_first_text_t = now
            elif 0 < now - prev <= self._LIVE_GAP_CAP_S:
                self._stream_gen_s += now - prev
            self._stream_last_text_t = now
            self._last_stream_activity = time.monotonic()
            # 按 chunk 节流刷新插件 stat（200ms）：1s tick 的采样窗口会整段漏掉
            # 快模型的短流式，导致流式期间始终无实时值、落定才闪现
            if now - self._last_live_stat_refresh >= 0.2:
                self._last_live_stat_refresh = now
                self._refresh_footer_stats(streaming=True)
        self.append_text(txt)

    def showEvent(self, event):
        """可见性恢复：窗口切回可见时补渲此前因不可见而推迟的欢迎卡片 QWebEngineView。

        批量建标签页时，非 current 标签页的欢迎卡片在 200ms 懒渲染队列触发
        ensure_rendered 时窗口不可见，被 _do_ensure_rendered 的可见性守卫推迟
        （设 _render_deferred=True 并 return，避免弹出幽灵窗口）。切回该标签页
        时本事件触发，此时父 HWND 已就绪，可安全创建 QWebEngineView。

        另：主题切换期间本卡若不可见，内嵌插件面板只被置脏，这里补刷。
        """
        super().showEvent(event)
        if self._retrying:
            self._update_retry_status_bar()
            self._anim_timer.start()
        # 修 #2：用户气泡 viewer 懒加载——若已暂存待显示文本且 viewer 尚未创建，补建
        if self.role == "user" and self.viewer is None and getattr(self, "_viewer_pending_text", None):
            self._ensure_user_viewer()
        if self.role == "welcome":
            self._schedule_deferred_welcome_registry_refresh()
        # 首页只有原生头像和问候语。首个可见帧直接布局，插件正文仍走网页懒队列。
        native_home = (
            self.role == "welcome"
            and not self._lazy_rendered
            and self._pending_content is None
            and self._is_builtin_empty_welcome(self._pending_welcome_md)
        )
        if native_home or (getattr(self, "_render_deferred", False) and not getattr(self, "_lazy_rendered", False)):
            self.ensure_rendered()
        # 内嵌插件面板补刷（主题切换时不可见 → 只置脏）
        if self._inline_panels:
            try:
                from ..utils.theme_style import ensure_theme_fresh
            except Exception:
                ensure_theme_fresh = None
            if ensure_theme_fresh is not None:
                for _panel in list(self._inline_panels.values()):
                    try:
                        ensure_theme_fresh(_panel)
                    except RuntimeError:
                        continue

    def _is_effectively_visible(self) -> bool:
        """只为当前显示的页创建正文，覆盖层或内层标签隐藏时延后加载。"""
        top = self.window()
        if top is None or not top.isVisible():
            return False
        # 沿父链查找 QStackedWidget（duck-typing，避免强依赖导入），逐层检查全部层级
        p = self.parentWidget()
        while p is not None:
            cur = getattr(p, "currentWidget", None)
            if cur is not None and callable(cur):
                current = cur()
                if current is None or not current.isAncestorOf(self):
                    return False
                # 本层通过，继续向上检查外层 QStackedWidget（覆盖层级）
            p = p.parentWidget()
        return True

    def _connect_viewer_signals(self):
        """连接 viewer → 卡片的全部信号。

        与 :meth:`_disconnect_viewer_signals` **成对维护**，两处写在一起是为了
        支持 WebView 池化：viewer 换卡片时必须先断开旧连接再连到新卡片。

        ⚠️ 转发一律 signal-to-signal 直连（``.connect(self.actionRequested)``），
        禁止 ``.connect(self.actionRequested.emit)``：bound ``.emit`` 对 PyQt
        是普通 Python callable，不绑定 receiver（卡片）生命周期——卡片被虚拟
        滚动回收销毁后连接残留，viewer 复用时信号触发即调用已析构对象
        → ``Qt5Core!QObject::signalsBlocked`` AV READ 0x0（2026-09-18 代码框
        按钮闪退根因）；且 ``disconnect(bound.emit)`` 永远抛 TypeError
        （每次访问 ``.emit`` 都是新对象，匹配不上），导致
        :meth:`_disconnect_viewer_signals` 静默失效。直连由 Qt 记录 receiver
        QObject，销毁自动断连，``disconnect(信号对象)`` 也可正常断开。
        """
        v = self.viewer
        if v is None:
            return
        if isinstance(v, CodeWebViewer):
            v.set_full_card_height(self.role == "assistant")
        v.codeActionRequested.connect(self.actionRequested)
        v.contextActionRequested.connect(self.contextActionRequested)
        if self.role == "welcome":
            # 复用池中的 viewer 可能仍锁在 40px。欢迎页由布局定高，滚动留给正文。
            v.setMinimumHeight(1)
            v.setMaximumHeight(_QWIDGETSIZE_MAX)
            v.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        else:
            v.contentHeightChanged.connect(self._update_height)
            v.groupHeightChanged.connect(self._apply_group_height)
        v.groupToggleRequested.connect(self.groupToggleRequested)
        v.openFileRequested.connect(self.openFileRequested)
        v.saveFileRequested.connect(self.saveFileRequested)
        v.chartExpandRequested.connect(self._on_chart_expand)
        v.saveChartPngRequested.connect(self._on_save_chart_png)
        v.saveWidgetFileRequested.connect(self._on_save_widget_file)
        # 图片预览（T9-2）：池化路径漏连，非 user 卡片预览失灵存量 bug
        v.previewImageRequested.connect(self._on_preview_image)
        # WebEngine 上下文丢失处理
        v.contextLost.connect(self._on_webengine_context_lost)
        v.contextRestored.connect(self._on_webengine_context_restored)
        v.needRecreate.connect(self._on_webengine_need_recreate)

    def _disconnect_viewer_signals(self):
        """断开 viewer → 卡片的全部信号（池化复用 / 摘除 viewer 前调用）。"""
        v = self.viewer
        if v is None:
            return
        pairs = (
            (v.codeActionRequested, self.actionRequested),
            (v.contextActionRequested, self.contextActionRequested),
            (v.contentHeightChanged, self._update_height),
            (v.groupHeightChanged, self._apply_group_height),
            (v.groupToggleRequested, self.groupToggleRequested),
            (v.openFileRequested, self.openFileRequested),
            (v.saveFileRequested, self.saveFileRequested),
            (v.chartExpandRequested, self._on_chart_expand),
            (v.saveChartPngRequested, self._on_save_chart_png),
            (v.saveWidgetFileRequested, self._on_save_widget_file),
            (v.previewImageRequested, self._on_preview_image),
            (v.contextLost, self._on_webengine_context_lost),
            (v.contextRestored, self._on_webengine_context_restored),
            (v.needRecreate, self._on_webengine_need_recreate),
        )
        for signal, slot in pairs:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def apply_search_highlight(
        self,
        query: str,
        *,
        scroll: bool = False,
        occurrence_index: int = 0,
        tool_call_id: str | int | None = None,
        tool_text: str = "",
        on_position=None,
    ) -> int:
        """在当前卡片正文中高亮搜索词。网页正文通过 DOM，用户气泡使用选区。"""
        query = str(query or "").strip()
        token = self._search_token = object()
        if scroll and self.role == "user" and self.viewer is None:
            self._ensure_user_viewer()
        viewer = getattr(self, "viewer", None)
        if viewer is None:
            return 0
        if self.role == "user" and hasattr(viewer, "text_edit"):
            from .message_search import highlight_user_text

            return highlight_user_text(viewer.text_edit, query, occurrence_index if scroll else -1)
        if not hasattr(viewer, "page"):
            return 0
        from .message_search import search_highlight_script

        script = search_highlight_script(
            query, occurrence_index if scroll else -1, tool_call_id, tool_text, owner=viewer
        )

        def current():
            return (
                self._search_token is token
                and self.viewer is viewer
                and not (isinstance(viewer, QObject) and sip.isdeleted(viewer))
            )

        def run(remaining=20):
            if not current():
                return

            def retry():
                if remaining and query and current():
                    QTimer.singleShot(100, lambda: run(remaining - 1))

            def positioned(top):
                if not current() or not scroll:
                    return
                if not isinstance(top, (int, float)):
                    retry()
                elif on_position:
                    on_position(round(top * getattr(viewer, "zoomFactor", lambda: 1)()))

            if not getattr(viewer, "_is_js_ready", True):
                retry()
            elif (page := viewer.page()) is not None:
                page.runJavaScript(script, positioned if scroll else None)

        run()
        return 0

    def recyclable_for_pool(self) -> bool:
        """T-021：当前是否可被回收进池（隐藏/切 tab 触发的批量回收用）。

        守卫与 `detach_viewer` 同源，另加「隔离视图 / 上下文丢失 / 编辑中 / 未读」
        四类保留态。`_editing` 与 `_unread_count` 在代码中原本不存在，此处按
        缺省 False/0 处理（新增字段时保持同名即可生效）。
        """
        if self.role == "user" and not self._user_quote:
            return False
        if getattr(self, "_streaming", False):
            return False
        viewer = getattr(self, "viewer", None)
        if not isinstance(viewer, CodeWebViewer):
            return False
        if viewer.__dict__.get("_isolated", False):
            return False
        if getattr(viewer, "_context_lost", False):
            return False
        if getattr(self, "_editing", False):
            return False
        if getattr(self, "_unread_count", 0):
            return False
        return True

    def detach_viewer(self) -> bool:
        """把 ``CodeWebViewer`` 摘下并归还复用池（卡片随后被卸载/销毁）。

        与「直接销毁」的区别：renderer 进程与已初始化的 WebContents 保留下来，
        下次有卡片需要 viewer 时直接复用实例，省掉一次 Chromium 初始化。

        Returns:
            是否成功归还到池。``False`` 表示未池化，调用方照旧销毁整张卡片。
        """
        viewer = self.viewer
        if viewer is None:
            return False
        # user 卡片走 PlainTextViewer；原生 Qt 视图不参与池化
        if not isinstance(viewer, CodeWebViewer):
            return False
        # 流式输出中的卡片不可摘：摘掉会中断正在进行的渲染与高度回传
        if self._streaming:
            return False

        from .webview_pool import WebViewPool

        light = bool(getattr(viewer, "_light_skeleton", False))
        # 同一网页会复用给另一条消息，不能沿用旧工具结果的搜索位置。
        viewer.__dict__.pop("_search_tool_window", None)
        try:
            self._disconnect_viewer_signals()
            self._viewer_layout.removeWidget(viewer)
            # 🐛 焦点摘除先于 hide()：焦点在 viewer 子树内（用户点击过正文，
            # delegate 持有焦点）时，hide() 会触发 Qt 焦点链自动转移 + 滚动区
            # scrollContentsBy 自动滚动（视口瞬跳，见 ui_helpers 同名注释）。
            # 延迟导入：ui_helpers 顶层 import MessageCard，模块级反向依赖成环。
            from .ui_helpers import _detach_focus_from_widgets

            _detach_focus_from_widgets([viewer])
            # 隐藏后由池直接接管。省去临时顶层窗口，入池失败则由下方排队销毁。
            viewer.hide()
        except RuntimeError:
            return False
        if queued := self.__dict__.get("_queued_height_batch"):
            queued.discard(self)
        self.viewer = None
        # 回到「未渲染」态。消息数据仍留在 _message_batch / _content_data，
        # 批次重建时由上层重新灌入，这里不需要暂存。
        self._lazy_rendered = False
        if not viewer.__dict__.get("_separate_stream") and WebViewPool.get_instance().release(
            viewer, light=light, chat_owner=chat_servo_owner(self)
        ):
            return True
        # 入池失败：照旧销毁，绝不让 viewer 实例泄漏
        try:
            viewer.deleteLater()
        except RuntimeError:
            pass
        return False

    def show_history_cover(self):
        if self.viewer is not None or self.role != "assistant":
            return
        from .history_span import HistoryCardCover

        placeholder = self._viewer_layout.itemAt(0)
        if placeholder and placeholder.widget():
            placeholder.widget().hide()
        self._history_cover = HistoryCardCover(self)

    def ensure_rendered(self, delay_ms: int = 0):
        """如果还没渲染，懒加载创建QWebViewer并渲染内容

        Args:
            delay_ms: 延迟加载毫秒数。默认0立即加载，>0则延迟加载并发送信号
        """
        if self._lazy_rendered or (self.role == "user" and not self._user_quote):
            return

        def _do_ensure_rendered():
            # 排队期间可能已由 showEvent 挂载，或因切换会话被清理、销毁。
            if sip.isdeleted(self) or self._lazy_rendered or self._content_data is None:
                return
            # 🛡️ 防幽灵窗口：与 _schedule_render 对称，不可见时不创建 QWebEngineView。
            # QWebEngineView 在 Windows 上创建原生 HWND 子窗口（见 _hide_for_dialog 注释）。
            # 当 widget 所在窗口不可见（Tab 管理器中非 current 标签页）时，父链无有效
            # native window 句柄，Chromium 会弹出独立原生窗口（幽灵窗口）。
            # 快速批量建标签页时，只有最后一个标签页可见，前 N-1 个在 200ms 懒渲染队列
            # 触发 ensure_rendered 时已不可见 → 弹出幽灵窗口。
            # 修复：非当前可见标签页时标记 _render_deferred 并 return，等 showEvent（窗口切回可见）补渲。
            if not self._is_effectively_visible():
                self._render_deferred = True
                return
            # 本拍移除占位；延迟销毁期间，它的高度不能再计入正文布局。
            for i in reversed(range(self._viewer_layout.count())):
                item = self._viewer_layout.takeAt(i)
                if item and (placeholder := item.widget()):
                    placeholder.hide()
                    placeholder.deleteLater()

            # welcome 卡片使用轻量骨架（无 echarts CDN）
            is_welcome = self.role == "welcome"
            if is_welcome and self._pending_content is None and self._is_builtin_empty_welcome(self._pending_welcome_md):
                self.viewer = _EmptyWelcomeViewer(self)
                self._viewer_layout.addWidget(self.viewer)
                # showEvent 中加入的子控件已错过本轮子树显示，不能等下一轮布局再露出。
                self.viewer.show()
                self._content_data = self._pending_welcome_md
                self._pending_welcome_md = None
                self._viewer_async_height = False
                self._lazy_rendered = True
                self._render_deferred = False
                self.lazyRenderCompleted.emit()
                return
            # 插件自定义消息视图：由插件提供的原生控件接管正文渲染。
            view_factory = self._output_mode.view_factory if self.role == "assistant" else None
            if not is_welcome and view_factory is not None:
                from .plugin_message_view import PluginMessageViewer

                self.viewer = PluginMessageViewer(self, view_factory)
                # 高度语义标记：原生控件同步落定，不经过 JS 异步上报
                # （见 is_layout_height_settled 的分流依据）
                self._viewer_async_height = False
                self.viewer.contentHeightChanged.connect(self._on_qt_viewer_height)
                # 直连（非 .emit 转发）：Qt 绑定 receiver 生命周期，viewer 销毁自动断连
                self.viewer.saveFileRequested.connect(self.saveFileRequested)
                # 仅"从磁盘加载的历史会话"折叠；本轮对话（流式进行中或已完成）
                # 保持展开 —— 后者若按 _streaming=False 判为历史，会在虚拟滚动
                # 回收重建后突然折叠，与首次渲染的展开态不一致。
                self.viewer._is_history = not (self._streaming or self._streaming_finished)
                # 🐛 流式态同步必须覆盖「已结束的本轮对话」：_is_history=False 只代表
                # 保持展开，不代表还在流式。Qt 渲染器同规则保持一致。
                if self._streaming:
                    self.viewer._streaming = True
                    self.viewer._sync_streaming_dock(True)
                else:
                    self.viewer._streaming = False
                self._viewer_layout.addWidget(self.viewer)
                self._lazy_rendered = True
                self._render_deferred = False
                if self._pending_content is not None:
                    self.set_content(self._pending_content)
                    self._pending_content = None
                elif self._pending_welcome_md is not None:
                    self.set_content(self._pending_welcome_md)
                    self._pending_welcome_md = None
                elif view_factory is not None:
                    self.viewer._perform_update()
                # 原生正文已可布局，此时归还占位高度，避免下一帧把余高分给相邻卡片。
                self.viewer.show()
                cover = self.__dict__.pop("_history_cover", None)
                if cover is not None:
                    cover.dismiss()
                self._unpin_layout_height()
                self.layout().activate()
                self.lazyRenderCompleted.emit()
                return
            # [池化] 优先复用池中实例：省掉一次 Chromium renderer/上下文初始化
            # （既有注释记录的量级是 100–500ms 主线程占用 + 视觉闪烁）。
            # 取不到（池空 / 池已停用）时回退到新建，行为与改造前一致。
            from .webview_pool import WebViewPool

            owner = chat_servo_owner(self)
            # 有可立即接管的同会话网页时优先复用，只有原本就需要建页时才分离。
            # 显式分离实验仍强制独立新建。独立表面不归还历史池。
            pooled = None
            if not self.__dict__.get("_separate_stream") or os.getenv("DRIFOX_SEPARATE_STREAM") != "1":
                from .history_scene import raster_history

                pooled = WebViewPool.get_instance().acquire(
                    light=is_welcome, chat_owner=owner, allow_raster=raster_history(self)
                )
            if pooled is not None:
                try:
                    pooled._output_mode = self._output_mode
                    # 直接挂到最终布局宿主，避免 WebEngine 先在卡片上显示，再隐藏换父。
                    pooled.setParent(self._viewer_layout.parentWidget())
                    pooled.setUpdatesEnabled(True)
                    # 🛡️ 与 detach_viewer 的 hide() 成对：显式隐藏过的 widget 不会
                    # 随父控件 show() 自动恢复可见，复用时必须显式 show()，
                    # 否则卡片区域是一片空白（viewer 存在但不可见）。
                    # 高度兜底复位：丢弃上一张卡片钉死的高度（长消息可达数千 px），
                    # 避免骨架就绪前的窗口期显示成"巨高空白卡片"。
                    cover = self.__dict__.get("_history_cover")
                    if cover is not None and pooled.__dict__.get("_scene_replay"):
                        # 复用前先提交新卡的真实视口，避免先恢复 40px 再重排整张画布。
                        container = self._viewer_layout.parentWidget()
                        if cover.__dict__.get("_reserve_rows"):
                            pooled._reserve_rows = cover._reserve_rows
                        pooled.resize(container.width(), pooled.height())
                        pooled.setFixedHeight(pooled.clamp_surface_height(cover.initial_height()))
                    else:
                        pooled.setFixedHeight(40)
                    pooled.resume_geometry_after_reuse()
                    pooled.show()
                    # 🐛 复用卡片空白防护：正常路径下 reset_for_reuse 会**保留骨架**
                    # （只清空内容），JS 仍是就绪的，这里无需任何重载 —— 复用成本
                    # 因此只剩一次轻量 DOM 清理（大会话加载时的内存/CPU 关键）。
                    # 仅当骨架根本没加载成功（_is_js_ready=False，如首次加载被打断）
                    # 才补一次 _load_skeleton，避免把 runJavaScript 打在空页上
                    # （updateContent 不存在 → 静默失败 → 卡片永久空白）。
                    if not getattr(pooled, "_is_js_ready", False):
                        pooled._load_skeleton()
                    # 🐛 池化复用 JS 全局残留：window._toolCompactMode 只在骨架首次
                    # 就绪时同步一次，复用实例不重载骨架 → 残留上一张卡片的旧值，
                    # reorganizeContent 等守卫按旧模式归拢工具/思考块（"切换简洁
                    # 模式对复用卡片永不生效"）。绑定时按当前配置重同步。
                    pooled.sync_compact_mode_to_js()
                    # 字体同理：reset_for_reuse 保留骨架 → :root 里是上一任卡片
                    # 的字体变量。用户可能在这期间切过字体，这里按当前配置对齐
                    # （骨架字体规则读变量，一次 IPC 即可，无需重建骨架）。
                    pooled._apply_font_vars()
                    # 🐛 主题同理（池化复用残留旧主题的实锤根因）：viewer 入池后
                    # 挂在 WA_DontShowOnScreen 宿主上，不在任何窗口 widget 树，
                    # 主题刷新的 findChildren 扫不到它 → 池中页面停留旧主题 CSS
                    # 变量。跨主题切换后取用复用，body HTML（全 var() 引用）按旧
                    # 变量渲染 → 深色主题白字画在浅色卡片上（欢迎卡片截图实证）。
                    # refresh_theme 内部按 ThemeRefreshCoordinator 版本号幂等：
                    # 主题没变过零 IPC，变过才注入；此时不可见则置 _theme_css_pending
                    # 由 showEvent 补注入，两条路都闭合。
                    pooled.refresh_theme()
                    self.viewer = pooled
                except Exception:
                    # 骨架重载失败（C++ 对象已删除等）：弃用该实例，回退新建
                    try:
                        pooled.deleteLater()
                    except Exception:
                        pass
                    self.viewer = None
            if self.viewer is None:
                self.viewer = CodeWebViewer(
                    self, light=is_welcome, _shared_chat_owner=owner
                )
            # 高度去重只对当前 viewer 有效；归还后的视图已复位到起步高度。
            self._last_applied_viewer_height = self.viewer.height()
            # 高度语义标记：QWebEngine 渲染高度靠 JS 异步上报，`_lazy_rendered`
            # 置位时高度仍是起步值
            self._viewer_async_height = True
            self.viewer._lazy_markdown_cb = self._build_incremental_md
            if not is_welcome:
                # 标记是否为历史会话：非流式加载的历史消息自动折叠工具区
                # 仅"从磁盘加载的历史会话"折叠；本轮对话（流式进行中或已完成）
                # 保持展开 —— 后者若按 _streaming=False 判为历史，会在虚拟滚动
                # 回收重建后突然折叠，与首次渲染的展开态不一致。
                self.viewer._is_history = not (self._streaming or self._streaming_finished)
                # 🐛 流式态同步必须覆盖「已结束的本轮对话」：_is_history=False 只代表
                # 保持展开，不代表还在流式。新建 viewer 的 _streaming 初始 True（流式
                # 设计），池化实例经 reset_for_reuse 置 False——两条路径初始值不一致，
                # 若只处理历史分支，新建重建的已结束卡片会残留 _streaming=True →
                # 渲染走流式分支（流式形态/字数统计），叠加 _on_js_ready 坞态兑底
                # 误开 → 卡片重现流式结构（多 tab 并行时配额收缩+池被争抢，回退
                # 新建概率大增，后台标签页切回即触发）。
                # 反向同样必须同步：切回后台运行中会话时卡片 _streaming=True 且
                # viewer 来自池复用（reset_for_reuse 已置 False），只处理 False 分支
                # 会让 viewer 保持 False → 渲染走非流式完成态（简洁模式工具/思考区
                # 折叠），流式消息切回即被折叠。
                self.viewer._streaming = bool(self._streaming)
                # 让 viewer 的 restore 逻辑知道哪些工具结果已到达，
                # 避免全量重渲染时把已完成的运行框以“运行中”状态复活。
                self.viewer._restore_finished_ids = self._finished_streaming_ids
                # 历史卡折叠：池化复用实例保留骨架 → _on_js_ready 不会再次触发，
                # 而 reset_for_reuse 已摘掉 data-collapsed（等价展开）→ 必须在
                # 绑定后按本卡状态补一次。新建 viewer 时 JS 未就绪，此调用内部
                # 直接返回，由 _on_js_ready 承担。幂等：只在未应用过时执行。
                self.viewer._apply_history_collapsed()
            self._connect_viewer_signals()

            self._viewer_layout.addWidget(self.viewer)
            cover = self.__dict__.pop("_history_cover", None)
            if cover is not None:
                cover.attach_viewer(self.viewer)
            self._lazy_rendered = True
            # 创建 viewer 完成（不可见门控已放行），清除"推迟渲染"标记；
            # 若下方 set_content 因 JS 未就绪再次 deferred，由 _on_js_ready 兜底补渲。
            self._render_deferred = False

            # 如果有等待渲染的内容，现在渲染
            if self._pending_content is not None:
                self.set_content(self._pending_content)
                self._pending_content = None
            elif self._pending_welcome_md is not None:
                # 欢迎卡片懒渲染：set_welcome_content 在 viewer 创建前存的内容
                self.set_content(self._pending_welcome_md)
                self._pending_welcome_md = None

            if (
                sys.platform == "win32" and cover is None and not self._layout_height_pinned
                and self.role == "assistant" and isinstance(self.viewer, CodeWebViewer)
            ):
                self.viewer._prepare_cold_document(self.width())

            if (
                cover is not None and self.viewer.__dict__.get("_scene_replay")
                and self.viewer._is_js_ready and self.viewer._is_history and not self._streaming
                and self.viewer._v2_last is None and not self.viewer.__dict__.get("_history_text_job")
            ):
                # 占位恢复已持有完整块，复用网页无需再等非流式合并窗。
                self.viewer._schedule_render(immediate=True)
            # 通知懒渲染完成，让父组件可以修正滚动位置
            self.lazyRenderCompleted.emit()

        if delay_ms > 0:
            # 延迟加载，批量处理减少卡顿
            QTimer.singleShot(delay_ms, _do_ensure_rendered)
        else:
            _do_ensure_rendered()

    def _watch_result_views(self, block):
        """用宿主已有的排队信号；只保留注册项弱引用，跨线程不碰控件。"""
        if block.get("type") != "tool_result":
            return
        import weakref
        from ..dependencies import tools_registry

        signal = getattr(getattr(self, "_parent", None), "_tool_registry_changed", None)
        if signal is None:
            return
        if not hasattr(self, "_view_entries"):
            self._view_entries = {}
            signal.connect(self._refresh_result_views, Qt.QueuedConnection)
        name = block["name"]
        if name not in self._view_entries:
            entry = tools_registry().get(name)
            self._view_entries[name] = weakref.ref(entry) if entry else None

    def _refresh_result_views(self, _version):
        import weakref
        from ..contracts.tool_result_view import prepare_result_view
        from ..dependencies import tools_registry

        entries = getattr(self, "_view_entries", None)
        if not entries or not self._content_data:
            return
        changed = set()
        registry = tools_registry()
        for name, ref in entries.items():
            current = registry.get(name)
            if (ref is None and current is None) or (ref is not None and current is not None and ref() is current):
                continue
            entries[name] = weakref.ref(current) if current else None
            changed.add(name)
        if not changed:
            return
        dirty = False
        for block in self._content_data:
            if block.get("type") != "tool_result" or block.get("name") not in changed:
                continue
            had_view = "_result_view" in block
            prepare_result_view(block, self._parent)
            if had_view or "_result_view" in block:
                dirty = True
                block.pop("_bk", None)
                if self.viewer and hasattr(self.viewer, "_tool_md_cache"):
                    self.viewer._tool_md_cache.pop(block.get("tool_call_id"), None)
        if dirty and self._lazy_rendered and self.viewer and self._uses_tool_progress_blocks():
            self._height_cache.clear()
            self._render_tool_progress(immediate=True)

    def _prepare_result_views(self, blocks: list) -> None:
        from ..contracts.tool_result_view import prepare_result_view

        for block in blocks:
            if block.get("type") == "tool_result":
                prepare_result_view(block, getattr(self, "_parent", None))
                MessageCard._watch_result_views(self, block)

    def set_content(self, content: Any):
        self._dismiss_waiting_indicator()
        # [L3] 内容整体替换：此前的「宽度→高度」预测全部失效
        self._height_cache.clear()
        self._reset_collapse_guard()
        if self.role == "assistant":
            # 卡片自己构造的待渲染块已经规范化。首次挂载只需生成展示内容。
            owns_pending = isinstance(content, list) and content is self._content_data and content is self._pending_content
            if not owns_pending:
                if content is self._content_data:
                    self._solidify_text_blocks()
                self._content_data = engine_messages.ensure_content_blocks(content)
                # 规范化会重建块，旧引用不能继续定位思考和工具，整数位置仍作兜底。
                self._active_thinking_block = None
                self._tool_anchor_refs.clear()
                if hasattr(self, "_view_entries"):
                    self._view_entries.clear()
                self._prepare_result_views(self._content_data)
            # [PERF] 內容已整體替換，失效舊工具塊 markdown 緩存
            if self.viewer and hasattr(self.viewer, "_tool_md_cache"):
                self.viewer._tool_md_cache.clear()
        else:
            # 用户消息支持 multimodal 内容（含图片块的列表）
            if isinstance(content, list):
                # 使用 content_to_text 正确提取文本，图片块转为 [图片] 占位符
                self._content_data = content
            else:
                self._content_data = str(content or "")

        if not self._lazy_rendered:
            self._pending_content = self._content_data
            return

        if self.role == "assistant" or self._user_quote:
            rendered = content_to_markdown(self._content_data)
        elif isinstance(self._content_data, list):
            # 用户气泡的图片由下方缩略图条承载（set_image_attachments），正文只保留
            # 文本块。缩略图来源不可用时保留占位符，避免附件静默消失。
            rendered = engine_messages.content_to_text(self._content_data, include_image_placeholder=self._image_strip is None)
        else:
            rendered = self._content_data
        if self.role == "welcome" and isinstance(self.viewer, _EmptyWelcomeViewer):
            if self._is_builtin_empty_welcome(rendered):
                self.viewer.apply_style(self)
            else:
                # 插件 HTML 和直接设置的自定义正文交回完整网页渲染。
                # 旧标签留在布局内，等可见时由 ensure_rendered 一并替换。
                self.viewer = None
                self._lazy_rendered = False
                self._pending_content = content
                self.ensure_rendered()
            return
        if self.role == "welcome" and self.viewer is not None and self._is_builtin_empty_welcome(rendered):
            # 反向切换（插件 tab → 空态会话页）：此时 viewer 已是 CodeWebViewer，
            # 若继续走下方 set_text，空态会被渲染成 markdown 版「还没有会话」一行灰字，
            # 与首次进入的居中空态不一致（切 tab 再切回即复现）。
            # 摘掉网页（归还复用池）并重新进入懒渲染，由 ensure_rendered 建轻量空态。
            self._reset_to_empty_welcome(rendered)
            return

        # 修 #2：用户气泡 viewer 懒加载，首次 set_content 时创建（set_text 前确保存在）
        if self.role == "user" and not self._user_quote:
            if self.viewer is None:
                self._ensure_user_viewer()
            if self._attachment_text is not None:
                self.viewer.attachment_copy_text = rendered
                rendered = self._attachment_text
        if hasattr(self.viewer, "set_tool_progress_blocks"):
            self.viewer.set_tool_progress_blocks(self._content_data)
        if hasattr(self.viewer, "_markdown_text"):
            self.viewer._markdown_text = rendered
            # [B1] 内容整体替换：使差量渲染缓存失效（_stable_md_len 指向旧内容偏移，
            # 继续差量会重复渲染旧段），强制下次全量渲染建立新基线。
            self.viewer._needs_full_render = True
            self.viewer._stable_html = ""
            self.viewer._stable_md_len = 0
            self.viewer._schedule_render(immediate=True)
        elif hasattr(self.viewer, "set_text"):
            segments = getattr(self, "_attachment_segments", None)
            if self.role == "user" and segments:
                self.viewer.set_text(rendered, segments=segments)
            else:
                self.viewer.set_text(rendered)
        self._content_just_loaded = True

    def _reset_to_empty_welcome(self, welcome_md: str) -> None:
        """把已渲染的欢迎卡切回轻量空态（插件 tab → 空会话页）。

        CodeWebViewer 走 ``detach_viewer`` 归还复用池（欢迎卡切 tab 频繁，
        重建 Chromium 实例代价 100~500ms）；非池化 viewer 直接拆除。
        随后把空态 markdown 放回 ``_pending_welcome_md``，由 ensure_rendered
        走「欢迎卡 + 空态」分支重建 ``_EmptyWelcomeViewer``。
        """
        viewer = self.viewer
        if viewer is not None:
            pooled = False
            if isinstance(viewer, CodeWebViewer):
                try:
                    pooled = bool(self.detach_viewer())
                except Exception:
                    pooled = False
            if not pooled:
                try:
                    self._disconnect_viewer_signals()
                except Exception:
                    pass
                try:
                    self._viewer_layout.removeWidget(viewer)
                    viewer.hide()
                    viewer.deleteLater()
                except RuntimeError:
                    pass
                self.viewer = None
        self._lazy_rendered = False
        self._viewer_async_height = True
        self._pending_content = None
        self._pending_welcome_md = welcome_md
        self.ensure_rendered()

    def rerender_custom_blocks(self, plugin_name: str = "", *, changed_types: frozenset[str] | None = None) -> bool:
        """重新绘制已挂载的自定义块。显式类型集合包含已卸载的类型，空字符串匹配全部。"""
        blocks = getattr(self, "_content_data", None)
        if self.role != "assistant" and not self._user_quote:
            return False
        if not blocks or not self._lazy_rendered or self.viewer is None:
            return False
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "custom":
                continue
            kind = block.get("custom_type")
            if not isinstance(kind, str) or not kind:
                continue
            if changed_types is not None:
                if "" in changed_types or kind in changed_types:
                    break
            else:
                from ..ui_plugin_registry import UIPluginRegistry

                info = UIPluginRegistry.get_instance().get_content_renderer(kind)
                if info is not None and (not plugin_name or info.plugin_name == plugin_name):
                    break
        else:
            return False
        # 只有命中的消息需要固化流式片段。未挂载的卡片首次展示时自然使用最新入口。
        self._solidify_text_blocks()
        viewer = self.viewer
        rendered = content_to_markdown(blocks)
        # 渲染器可能同步切换会话或回收视图，旧结果不能交给另一张卡片。
        if self.viewer is not viewer or self._content_data is not blocks or not self._lazy_rendered:
            return False
        self._height_cache.clear()
        cache = getattr(self.viewer, "_block_cache", None)
        if cache is not None:
            cache.invalidate_custom()
        if hasattr(self.viewer, "_markdown_text"):
            self.viewer._markdown_text = rendered
            # 内容整体替换：失效差量渲染缓存，强制全量渲染建立新基线（同 set_content）
            self.viewer._needs_full_render = True
            self.viewer._stable_html = ""
            self.viewer._stable_md_len = 0
            if hasattr(self.viewer, "_tool_md_cache"):
                self.viewer._tool_md_cache.clear()
            self.viewer._schedule_render(immediate=True)
        elif hasattr(self.viewer, "set_text"):
            self.viewer.set_text(rendered)
        return True

    # ── 增量 markdown 構建（性能優化）───────────────
    def _build_incremental_md(self) -> str:
        """增量構建 markdown：已完成的 tool_result 塊從緩存讀取，跳過昂貴的全量重建

        Profile 實測：
        - 純文本 10 block: 1.7 μs（極快，不緩存）
        - 5 個工具結果: 319 μs → 首次 ~64 μs/塊，之後每次渲染 0 μs
        - 30 個工具結果: 2,428 μs → 首次 ~81 μs/塊，之後每次渲染 0 μs

        工具运行框仅用于界面预览，正文与缓存中的工具结果仍可直接拼接。
        """
        # [E6] 读权威方固化：块内 "_pend" 片段先 join 进正式字段，保证转换口径
        # 与逐 chunk 直拼一致（幂等；所有 _lazy_markdown_cb 消费点经此固化）。
        self._solidify_text_blocks()
        content = self._content_data
        if isinstance(content, str) or not isinstance(content, list):
            return content_to_markdown(content)

        cache = getattr(self.viewer, "_tool_md_cache", {}) if self.viewer else {}
        parts: List[str] = []
        # 临时工具框不进入导出文本。仅原生排版需要记录它位于哪两个 Markdown 片段之间。
        positions = []
        capture = getattr(self.viewer, "set_tool_progress_positions", None)

        for block in content:
            if not isinstance(block, dict):
                parts.append(str(block))
                continue

            bt = block.get("type")

            if bt == "tool_result":
                tid = block.get("tool_call_id", "")
                cached = cache.get(tid)
                if cached is not None:
                    parts.append(cached)
                    continue
                # 懶緩存：首次遇到未緩存的工具塊，轉換後快取
                single_md = content_to_markdown([block])
                if tid:
                    remember_tool_markdown(cache, tid, single_md)
                parts.append(single_md)

            elif bt == "text":
                text = str(block.get("text", ""))
                if text:
                    parts.append(text)

            elif bt == "reasoning":
                reasoning_content = str(block.get("content", "") or "")
                if reasoning_content:
                    parts.append(f"<think>{reasoning_content}</think>")

            elif bt in ("image_url", "input_image", "image"):
                image_url = ""
                if bt == "image_url":
                    image_data = block.get("image_url", {}) or {}
                    image_url = str(image_data.get("url", ""))
                if image_url and image_url.startswith("data:image"):
                    parts.append("![image](uploaded_image)")
                elif image_url:
                    parts.append(f"![image]({image_url})")
                else:
                    parts.append("[图片]")

            elif bt == "image_ref":
                # [A2] 落盘引用块：解析 persist 文件路径拼 file:/// 绝对 URL。
                # 拼接与加载口径对齐既有 file:// 预览路径（card_viewers
                # _on_preview_image 将 file:// 还原成本地路径；卡片
                # 页面 file:// 白名单直载），缺 file 字段回退占位。
                ref = block.get("image_ref", {}) or {}
                fname = str(ref.get("file", "") or "")
                if fname:
                    from pathlib import Path as _Path

                    from ..dependencies import base_paths

                    # resolve() 锚定 cwd 成绝对路径：get_app_data_dir() 可能返回
                    # 相对路径（.drifox），fromLocalFile 吃相对路径产出的 file: URL
                    # 缺 authority，QWebEngineView/预览解析都不认
                    fpath = (
                        _Path(base_paths.get_app_data_dir())
                        .resolve()
                        / "screenshots"
                        / "persisted"
                        / str(ref.get("session_id", "") or "")
                        / fname
                    )
                    parts.append(f"![image]({QUrl.fromLocalFile(str(fpath)).toString()})")
                else:
                    parts.append("[图片]")

            elif bt == "context_activity":
                if capture is not None:
                    positions.append((len(parts), block))
                else:
                    parts.append(content_to_markdown([block]))
            elif bt == "tool_streaming":
                if capture is not None:
                    positions.append((len(parts), block))
                continue
            else:
                # 自定义或未知块交给完整转换器。
                return content_to_markdown(content)

        if positions:
            capture(parts, positions)
        return "\n\n".join(part for part in parts if part).strip()

    def _context_activity_running(self) -> bool:
        blocks = self._content_data
        if not isinstance(blocks, list) or not blocks or not isinstance(blocks[-1], dict):
            return False
        return blocks[-1].get("type") == "context_activity" and blocks[-1]["event"]["kind"] == "running"

    def append_subagent_mail(self, meta: dict, delivery_id: str = "") -> bool:
        """实时流式中收到子代理来信：在当前开放正文末尾追加「内联引用段」custom 块。

        与后续 continue streaming 共用同一批块序列：custom 块之后的 text 块会自然
        排在引用段下方。幂等（按 delivery_id 去重），不重建卡片、不闪屏。
        """
        if self.role != "assistant" or not isinstance(meta, dict):
            return False
        from .subagent_mail import append_mail_custom_block

        return append_mail_custom_block(self, meta, delivery_id)

    def update_context_activity(self, event: dict, *, history: bool = False) -> None:
        """压缩是执行过程中的独立一行，分段摘要共用同一个位置。"""
        from ..dependencies import context_activity

        event = context_activity.clean_activity(event)
        if not event or self.role != "assistant" or not isinstance(self._content_data, list):
            return
        if history and event["kind"] == "running":
            return
        blocks = self._content_data
        block = {"type": "context_activity", "_output_phase": "process", "event": event}
        if self._context_activity_running():
            blocks[-1] = block
        else:
            blocks.append(block)
        self._height_cache.clear()
        if not self._lazy_rendered or not self.viewer:
            self._pending_content = blocks
        elif not history:
            self._dismiss_waiting_indicator()
            self._render_tool_progress(immediate=True)

    def append_history_blocks(self, blocks: list) -> None:
        # 历史卡首次挂载前，已有块已由本卡规范化并准备好插件视图。重复 set_content
        # 会使每条新正文重放此前的所有工具回调，还会替换思考块和工具锚点的引用。
        data = self._content_data
        if (
            self.role == "assistant"
            and not self._lazy_rendered
            and not self._streaming
            and isinstance(data, list)
            and (not data or data is self._pending_content)
        ):
            self._dismiss_waiting_indicator()
            self._height_cache.clear()
            self._reset_collapse_guard()
            added = engine_messages.ensure_content_blocks(blocks)
            self._prepare_result_views(added)
            data.extend(added)
            self._pending_content = data
            return
        self._solidify_text_blocks()
        self.set_content([*engine_messages.ensure_content_blocks(self._content_data), *blocks])

    def _discard_retry_output(self, text_chars: int, reasoning_chars: int) -> None:
        """只撤回本次模型调用的增量，保留之前的工具结果和共用同一块的旧文字。"""
        blocks = self._content_data
        if not (text_chars or reasoning_chars) or not isinstance(blocks, list):
            return
        self._solidify_text_blocks()
        remaining = {"text": text_chars, "reasoning": reasoning_chars}
        for i in reversed(range(len(blocks))):
            block = blocks[i]
            kind = block.get("type")
            if not (count := remaining.get(kind)):
                continue
            field = "text" if kind == "text" else "content"
            value = block.get(field) or ""
            remaining[kind] = max(0, count - len(value))
            if count < len(value):
                block[field] = value[:-count]
            else:
                del blocks[i]
            if not any(remaining.values()):
                break
        if text_chars:
            self._stream_text_acc = self._stream_text_snapshot()[:-text_chars]
            self._stream_text_cursor = min(self._stream_text_cursor, len(self._stream_text_acc))
            self._stream_last_text_t = None
        self._active_thinking_block = None
        self._proto_state_reset()
        self._set_fence_note(False)
        self._height_cache.clear()
        if self.viewer and self._lazy_rendered:
            self.viewer._needs_full_render = True
            self.viewer._reasoning_streaming_started = False
            self.viewer._think_text_streaming_started = False
            self._render_tool_progress(immediate=True)

    def finish_output_phase(self, phase: str):
        """工作线程确认工具轮或答复已结束。下一批文本从新块开始。"""
        text_chars = self.__dict__.pop("_phase_text_chars", 0)
        reasoning_chars = self.__dict__.pop("_phase_reasoning_chars", 0)
        if phase == "retry":
            self._discard_retry_output(text_chars, reasoning_chars)
            return
        if not self._output_mode.uses_phases or not isinstance(self._content_data, list):
            return
        for block in reversed(self._content_data):
            if block.get("type") == "text":
                if "_output_phase" in block:
                    break
                block["_output_phase"] = phase
        if self.viewer and self._lazy_rendered:
            self.viewer._lazy_markdown_cb = self._build_incremental_md
            self.viewer._schedule_render(immediate=True)

    def _set_fence_note(self, visible: bool) -> None:
        """占位只存在于当前流的页面上。最后一个分块可以没有行尾换行。"""
        viewer = self.viewer
        if viewer is None or visible == getattr(viewer, "_fence_note_shown", False):
            return
        viewer._fence_text_streaming = viewer._fence_note_shown = visible
        if getattr(viewer, "_is_js_ready", False) and (page := viewer.page()) is not None:
            action = 'show("正在生成图表/代码块…")' if visible else "hide()"
            page.runJavaScript(f"window._dfxStreamNote && window._dfxStreamNote.{action};")

    def append_text(self, text: str, immediate_render: bool = True, *, output_phase=None):
        """追加文本内容。

        Args:
            immediate_render: 批量加载路径传 False（T11），把本函数内的
                immediate 渲染请求降级为合并派发，避免 N 卡同帧全量重渲。
                非 immediate 的一处调用不受影响（本就合并）。
        """
        self._dismiss_waiting_indicator()
        # [L3] 内容增长：此前的「宽度→高度」预测失效（流式期间本就不写缓存，
        # 这里兜底处理流式中途插入内容等路径）
        self._height_cache.clear()
        self._reset_collapse_guard()
        # [render-diag] chunk 到达计数（停摆定位：对比 append 与各渲染分支计数）
        _v = getattr(self, "viewer", None)
        if _v is not None and hasattr(_v, "_rdiag_hit"):
            _v._rdiag_hit("append_text")
        if self.role == "user" and self.viewer is None:
            self._ensure_user_viewer()
        if self.role == "assistant":
            # 🆕 Bug B 方案 F：优先**原地**追加文本块（不重建列表）。
            # append_text_block 在末尾非 text 块时走 ensure_content_blocks 重建整个
            # 列表 → 所有块 dict 对象被替换 → _tool_anchor_refs 对象引用失效 →
            # append_tool_result 稳定锚点退化 → finish 完整重渲染时思考/工具顺序错乱。
            # 流式中 _content_data 已是标准块列表，原地追加/合并保住引用稳定。
            # [E6] 状态机懒建必须在早退之前：懒渲染未就绪的批也要推进协议状态
            # （下批以 carry 续扫，think 未闭合期间漏建会把劈开标记判成已闭合）。
            if getattr(self, "_proto_state", None) is None:
                self._proto_state_reset()
            assert self._proto_state is not None
            # [E6] 写入只 append 到块内 "_pend" 片段（O(1)），不逐 chunk 拼
            # block["text"]；读权威方经 _solidify_text_blocks 固化（幂等）。
            if (
                isinstance(self._content_data, list)
                and self._content_data
                and isinstance(self._content_data[-1], dict)
                and self._content_data[-1].get("type") == "text"
                and self._content_data[-1].get("_output_phase") == output_phase
            ):
                self._content_data[-1].setdefault("_pend", []).append(str(text or ""))
            elif isinstance(self._content_data, list) and (
                self._content_data is self._pending_content or all(isinstance(b, dict) for b in self._content_data)
            ):
                # 直接构造 text 块（避免 make_text_block 未导入），保持原地 append 不重建
                block = {"type": "text", "text": "", "_pend": [str(text or "")]}
                if output_phase:
                    block["_output_phase"] = output_phase
                self._content_data.append(block)
            else:
                self._content_data = engine_messages.append_text_block(self._content_data, text)
            # 优化：懒渲染模式下直接跳过 markdown 渲染，避免不必要的计算
            if not self._lazy_rendered or not self.viewer:
                # [E6] 状态机照常推进（本批标记进 carry，下批渲染分支续扫）
                self._proto_scan_chunk(self._proto_state, str(text or ""))
                # [E6] 非流式落定路径读 _content_data（经 set_content/content_to_markdown
                # 白名单重建块、会丢 "_pend"），先把片段固化进正式字段防丢内容。
                if self._content_data:
                    self._solidify_text_blocks(changed_block=self._content_data[-1])
                self._pending_content = self._content_data
                return
            # [PERF] 增量 markdown 構建：已完成的 tool_result 塊走緩存，只有文本塊即時轉換
            self.viewer._lazy_markdown_cb = self._build_incremental_md
            # 保留上批的半个标记，以便识别跨批到达的首段思考文字。
            chunk = str(text or "")
            carry = self._proto_state["carry"]
            was_thinking = self._proto_state["think_open"]
            _think_unclosed, _tag_unclosed, _tool_unclosed, _fence_unclosed = self._proto_scan_chunk(
                self._proto_state, chunk
            )
            language = self._proto_state.pop("code_language", None)
            if language and self._streaming and getattr(self.viewer, "_render_v2", False):
                if (job := prewarm_lexer(language)) is not None:
                    self.viewer._stream_lexer_job = job
            # 思考（含闭合片段）、工具和未闭合插件内容交给对应渲染器，避免闪入正文。
            # v1 的即时纯文本写入绕过 Markdown，遇到 SVG 后让完整块渲染接管。
            if getattr(self.viewer, "_render_v2", True) is False and (
                "<svg" in (carry + chunk).lower() or "<style" in (carry + chunk).lower()
            ):
                self._proto_state["svg_markup"] = True
            if (
                self._streaming
                and not self._proto_state.get("svg_markup")
                and not self._proto_state["carry"]
                and not was_thinking
                and not _think_unclosed
                and not _tag_unclosed
                and not _fence_unclosed
                and not _tool_unclosed
            ):
                self.viewer._append_text_incremental(text)
            if _think_unclosed:
                if not self.viewer._think_text_streaming_started:
                    # 开标签可能单独到达，首段可见文字仍应走即时渲染。
                    self.viewer._think_text_streaming_started = bool((carry + chunk).rpartition("<think>")[2].strip())
                    if getattr(self.viewer, "_render_v2", True) is False:
                        self.viewer._needs_full_render = True
                    self.viewer._thinking_finalized = False
                    self.viewer._schedule_render(immediate=immediate_render)
                elif not self._streaming_live_timer.isActive():
                    # 内联标签须重新解析整段，跟随上游批次合并刷新。
                    self._streaming_live_timer.start(80 if getattr(self.viewer, "_render_v2", False) else 250)
                self._content_just_loaded = True
                return
            # 🐛 插件注册 tag（<mood> 等）未闭合：增量注入已跳过（与 think 同策略）。
            # 状态翻转（tag 首现/闭合）时强制全量渲染一次——差量快路径的闭合段
            # append 与 tail 行内均被 tag 守卫拦截，占位行（"解析中…"）与完整
            # 卡片只能由全量管线的 _inject_tag_cards 产出；闭合翻转也走全量，
            # 卡片即刻展开而无需等下一个边界。
            if _tag_unclosed != getattr(self.viewer, "_tag_text_streaming", False):
                self.viewer._needs_full_render = True
                self.viewer._schedule_render(immediate=immediate_render)
            self.viewer._tag_text_streaming = _tag_unclosed
            # 🆕 协议段（未闭合 <tool>）状态翻转（首现/闭合）时强制全量渲染一次：
            # 「接收中...」占位框（运行指示）只能由全量管线的 _inject_tool_blocks
            # 产出；首现即渲（模型开始输出工具调用），闭合翻转也走全量（协议段
            # 无 id 被丢弃，占位随之消失，无需等下一个边界）。
            if _tool_unclosed != getattr(self.viewer, "_tool_text_streaming", False):
                self.viewer._needs_full_render = True
                self.viewer._schedule_render(immediate=immediate_render)
            self.viewer._tool_text_streaming = _tool_unclosed
            # [P0-1] 渲染型 fence（```echarts/mermaid 等）未闭合期间唯一可见反馈：
            # 增量注入跳过 + _render_tail_inline 直接 return + 差量不产出 → DOM
            # 无新内容。占位只进 DOM 不进 _content_data，持久化/历史加载零残留。
            self._set_fence_note(_fence_unclosed)
            if was_thinking and getattr(self.viewer, "_render_v2", True) is False:
                self.viewer._needs_full_render = True
            self._stop_existing_timer("_streaming_live_timer")
            # <think> 已闭合或无 think 标签：恢复正常渲染
            self.viewer._think_text_streaming_started = False
            # 恢复 _thinking_finalized：避免 _render_markdown_to_html 误剥离
            # 末尾闭合的 </think>（仅 reasoning_content 路径需要此行为）
            self.viewer._thinking_finalized = True
            # 首批直接建立 v2 活动块。即使结束信号在同一轮事件循环到达，
            # 终态也能沿用已显示的进度，不会取消首帧定时器后一次铺开所有正文。
            first_live = getattr(self.viewer, "_render_v2", False) and getattr(self.viewer, "_v2_last", None) is None
            # [E6] last_text 全文已不存在（text 字段不再逐 chunk 拼），boundary 判定
            # 用「固化段尾部 + pending 拼合」的 128 字符尾窗：空白跳转 + 尾标记判定
            # 只依赖尾部；极端「尾部空白 > 窗口且 </think> 在窗外」差异 = 渲染延迟
            # 一拍，无正确性影响。
            _last_block = self._content_data[-1] if self._content_data else None
            # 后续只有硬边界立即渲染，其他批次交给 viewer 合并。
            if self._streaming and (
                first_live
                or self.viewer._has_reached_clean_boundary(
                    _stream_boundary_tail(_last_block) if isinstance(_last_block, dict) else ""
                )
            ):
                self.viewer._schedule_render(immediate=immediate_render)
            else:
                self.viewer._schedule_render(immediate=False)
            self._content_just_loaded = True
            return

        self._content_data = str(self._content_data or "") + str(text or "")
        if self.viewer:
            self.viewer.append_chunk(str(text or ""))
            self._content_just_loaded = True

    def _tool_anchor_pos(self, tool_call_id: str) -> Optional[int]:
        """返回工具调用时刻的稳定逻辑位置（append_tool_result 插入位 / data-order 基准）。

        🆕 Bug B 方案 F：优先用块引用锚点——index(ref) + 1 在列表因其他工具结果
        插入、思考/正文追加而偏移后仍精确指向"工具调用时刻的逻辑末尾"。int 索引锚点
        （_tool_insert_anchors）在偏移后失效，是 finish 完整重渲染时"思考在前、
        工具在后"数据层错乱的根因。

        Returns:
            稳定位置（0..len）；无任何锚点（历史会话等非流式路径）→ None（调用方兜底 append）。
        """
        ref = self._tool_anchor_refs.get(tool_call_id)
        pos = self._tool_insert_anchors.get(tool_call_id)
        if ref is not None and isinstance(self._content_data, list):
            if pos and pos <= len(self._content_data) and self._content_data[pos - 1] is ref:
                return pos
            # 用对象身份（is）定位，避免内容相同的不同块误匹配
            for _i, _b in enumerate(self._content_data):
                if _b is ref:
                    return _i + 1
        return pos

    def _prepare_stream_event(self, *, dismiss_waiting: bool = True) -> bool:
        """已清理的卡片不再接收事件。若只销毁了视图，保留数据供下次挂载。"""
        if self._content_data is None or sip.isdeleted(self):
            return False
        if dismiss_waiting:
            self._dismiss_waiting_indicator()
        if isinstance(self.viewer, QObject) and sip.isdeleted(self.viewer):
            self.viewer = None
            self._lazy_rendered = False
            self._render_deferred = True
            self._solidify_text_blocks()
            self._pending_content = self._content_data
        return self._content_data is not None

    def append_tool_result(
        self,
        tool_name: str,
        arguments: Dict[str, Any] = None,
        result: Any = None,
        success: bool = True,
        tool_call_id: str = None,
        diff: str | None = None,
        echarts: str | None = None,
    ):
        if not self._prepare_stream_event():
            return
        block = engine_messages.make_tool_result_block(
            tool_name=tool_name,
            arguments=arguments,
            result=result,
            success=success,
            tool_call_id=tool_call_id,
            diff=diff,
            echarts=echarts,
        )
        # 🆕 Bug B（顺序错乱修复）：按锚点插入（工具调用发生的位置），而非恒 append 末尾。
        # 锚点 = 工具调用时 _content_data 的长度（update_tool_streaming 记录），
        # 使"思考→工具→正文→工具→正文"按实际到达顺序交错，而不是思考恒顶部、
        # 工具恒底部。同锚点多工具（一轮并行调用）：跳过所有"启动序号更早"的
        # 已插入工具块插到其后，保证按调用顺序排列（结果晚到也不乱序）。
        # 乱序兜底：无锚点（历史会话渲染等非流式路径）/ content 非 list / 锚点越界
        # → append 末尾，与修复前行为一致。
        # 🆕 Bug B 方案 F：用**块引用**锚点定位（_tool_anchor_pos），替代 int 索引。
        # int 索引在"其他工具结果插入 + 思考/正文追加"后偏移，导致工具结果插到
        # 错误位置 → _content_data 顺序错 → finish 完整重渲染时思考/工具错乱。
        # v2：运行框块在这里被换成 tool_result 块（一次 diff 替换，同帧完成）。
        from ..contracts.tool_result_view import prepare_result_view

        prepare_result_view(block, getattr(self, "_parent", None))
        MessageCard._watch_result_views(self, block)
        uses_blocks = self._uses_tool_progress_blocks()
        # 原生视图被销毁后，数据中仍可能有等待替换的运行框。
        pending = self.viewer is None and tool_call_id in self._tool_insert_anchors
        running = self._find_tool_progress(tool_call_id) if uses_blocks or pending else None
        if running is not None:
            # 结果沿用运行框的位置。并行调用保存的块引用也继续指向这里。
            running.clear()
            running.update(block)
        else:
            anchor = self._tool_anchor_pos(tool_call_id) if isinstance(self._content_data, list) else None
            if anchor is not None and isinstance(self._content_data, list) and 0 <= anchor <= len(self._content_data):
                my_order = self._tool_call_order.get(tool_call_id, 0)
                insert_at = anchor
                _n = len(self._content_data)
                while insert_at < _n:
                    _blk = self._content_data[insert_at]
                    if isinstance(_blk, dict) and _blk.get("type") == "tool_result":
                        _tid = _blk.get("tool_call_id", "")
                        if self._tool_call_order.get(_tid, 0) < my_order:
                            insert_at += 1
                            continue
                    break
                self._content_data.insert(insert_at, block)
            else:
                self._content_data.append(block)
        # 标记为已完成：后续 streaming 更新直接跳过，避免在完成态工具块上
        # 错误挂载 data-streaming 属性导致样式混乱
        if tool_call_id:
            self._finished_streaming_ids.add(tool_call_id)
            self._forget_tool_preview(tool_call_id)
            if self._streaming:
                self._last_stream_activity = time.monotonic()
        # 优化：懒渲染模式下直接跳过 markdown 渲染，避免不必要的计算
        if not self._lazy_rendered or not self.viewer:
            self._pending_content = self._content_data
            return
        # 只在流式期间恢复。文本已结束的卡片不应因迟到的结果重启流式渲染。
        if self._streaming:
            self.viewer._streaming = True
        self.viewer._restore_finished_ids = self._finished_streaming_ids
        # 块级渲染直接消费原始结果，展开时只需转换目标块。旧通道和原生 Qt
        # 仍用 Markdown 拼接，保留预计算以免每次追加都重新处理长结果。
        if tool_call_id and self.viewer:
            cache = getattr(self.viewer, "_tool_md_cache", None)
            if cache is not None:
                if getattr(self.viewer, "_render_v2", False) and callable(getattr(self.viewer, "_v2_blocks", None)):
                    cache.pop(tool_call_id, None)
                else:
                    cache[tool_call_id] = content_to_markdown([block])
        # 协议段指纹登记（2026-10-25）：工具完成后，模型正文照抄的未闭合协议段
        # （同名同参）在流式渲染中被抑制，防「接收中」占位与真实完成块重复并存
        try:
            from .card_render_core import _tool_fingerprint

            if self.viewer:
                fps = getattr(self.viewer, "_finished_tool_fingerprints", None)
                if fps is None:
                    fps = self.viewer._finished_tool_fingerprints = set()
                fps.add(_tool_fingerprint(tool_name, arguments or {}))
        except Exception:
            pass
        # 流式文本先于工具完成。原生视图同步构建终态，需先退出等待再计算分组和缓存；
        # 网页等待本轮渲染或 JS 注入提交，再收起工具区。
        if self._streaming_finished and not self._streaming and not self._has_active_tools():
            viewer = self.viewer
            if callable(sync := getattr(viewer, "_sync_streaming_dock", None)):
                if hasattr(viewer, "set_tool_progress_blocks"):
                    sync(False)
                else:
                    QTimer.singleShot(0, lambda: self._close_finished_tool_dock(viewer))
        if uses_blocks:
            self._render_tool_progress(immediate=True)
            return
        # 增量注入：直接通过 JS 追加工具块 HTML，跳过全量 markdown 重建
        # 避免 content_to_markdown() 遍历全部 content_data 持有 GIL 导致拖动卡顿
        try:
            # 编辑类工具注入到 content-placeholder，跳过回调与渲染避免闪烁。
            # DOM 已通过 JS 注入到位，markdown 缓存已就绪供后续全量渲染使用。
            _is_edit_tool = tool_name in _edit_tools()
            # 🐛 修复（停止吞框）：编辑工具结果也必须重设懒回调。finish_streaming
            # （停止/流式结束）的非流式渲染消费 _lazy_markdown_cb 刷新 _markdown_text；
            # 旧逻辑编辑分支跳过渲染时连 cb 一起跳过 → cb 停留 None（上一次流式渲染
            # 已消费）→ 停止渲染用旧 md（不含工具块）→ save 移除 DOM 完成框后，
            # restore 因 tid 已入 _finished_streaming_ids 不恢复 → 完成框被吞（永久消失）。
            # 此处只设 cb 不触发渲染，保持"编辑工具跳过即时渲染防闪烁"设计不变。
            self.viewer._lazy_markdown_cb = self._build_incremental_md
            if not _is_edit_tool:
                self.viewer._schedule_render(immediate=True)
            else:
                # 🐛 修复（编辑工具完成框被吞·在途异步渲染）：编辑工具不触发渲染
                # （防闪烁），但必须作废在途异步渲染——其 HTML 快照不含本工具完成块，
                # 落地时 save 把 DOM 完成框 el.remove()，restore 又因该 id 已 finished
                # 跳过恢复 → 完成框永久消失（长内容非流式渲染的时间窗口）。
                _invalidate = getattr(self.viewer, "invalidate_inflight_render", None)
                if _invalidate is not None:
                    _invalidate()

            # 简洁模式：工具块默认折叠；非简洁模式：默认展开便于查看结果
            _collapsed = self.viewer._tool_compact_mode if self.viewer else True
            block_html = render_tool_block(
                tool_name=tool_name,
                tool_args=arguments or {},
                result=str(result) if result is not None else None,
                success=success,
                collapsed=_collapsed,
                tool_call_id=tool_call_id,
                diff=diff,
                echarts=echarts,
                # 折叠/不可见时 body 只出空占位（展开时由 viewer 反查注入）
                lazy_body=self.viewer._tool_lazy_body if self.viewer else False,
            )
            # 🆕 方案 D：计算完成态工具块的 data-order（与 _inject_tool_streaming_html
            # 同口径）。无锚点（历史会话等非流式路径）→ 基准取当前末尾位置，与
            # _content_data.append 兜底行为一致（沉底不早于任何已有块）。
            # 🆕 Bug B 方案 F：用块引用锚点定位稳定位置（int 索引在列表偏移后失效）。
            _anchor = self._tool_anchor_pos(tool_call_id)
            _order = self._tool_call_order.get(tool_call_id) or 0
            _base = float(_count_think_tool_prefix(self._content_data, _anchor))
            _order_value_js = f"{_base + _order * 0.001:.3f}"
            safe_html = json.dumps(block_html).decode("utf-8")

            # 提取 inner HTML（去掉外层 <div> 包装），用于原地更新已有 DOM 节点
            # outerHTML 替换会销毁旧元素再创建新元素，在 WebEngine 渲染管线中
            # 可能形成"旧元素消失 → 新元素出现"的跨帧闪烁。
            # 原地更新保持同一 DOM 节点，消除闪烁。
            _inner_match = _TOOL_BLOCK_INNER_RE.match(block_html)
            if _inner_match:
                inner_html = _inner_match.group(1).strip()
            else:
                inner_html = block_html  # 兜底：整个当作 inner HTML
            safe_inner = json.dumps(inner_html).decode("utf-8")

            # 提取外层 <div> 的 style 属性（如 display: flex; align-items: center;）
            # 用于 INLINE_TOOLS 原地转换时应用到现有元素，保持 flex 布局
            _outer_style_match = _TOOL_BLOCK_OUTER_STYLE_RE.search(block_html)
            outer_style = _outer_style_match.group(1) if _outer_style_match else ""
            safe_outer_style = json.dumps(outer_style).decode("utf-8")

            # 提取 block_key（用于设置 data-block-key 属性）
            _key_match = _TOOL_BLOCK_KEY_RE.search(block_html)
            block_key = _key_match.group(1) if _key_match else ""
            # 失败标记（「工具与思考」头部分项计数依赖）
            _succ_false_js = "true" if 'data-tool-success="false"' in block_html else "false"

            # ── 增量更新解析：将 inner_html 拆分为 button 和 body 两部分 ──
            # 避免 existing.innerHTML = safe_inner 整体替换导致的子节点空窗期
            # （外层 div 子节点清空瞬间 margin 暴露为可见间距，详见 #间距修复）
            _btn_match = _TOOL_BLOCK_BUTTON_RE.match(inner_html)
            _body_match = _TOOL_COLLAPSIBLE_BODY_RE.search(inner_html)
            if _btn_match and _body_match:
                btn_inner = _btn_match.group(1)
                body_inner = _body_match.group(1)
                # 提取 body div 上可能携带的 style（如 expanded: height:auto）
                _body_style_match = _TOOL_COLLAPSIBLE_BODY_STYLE_RE.search(inner_html)
                body_style = _body_style_match.group(1) if _body_style_match else ""
                safe_btn_inner = json.dumps(btn_inner).decode("utf-8")
                safe_body_inner = json.dumps(body_inner).decode("utf-8")
                safe_body_style = json.dumps(body_style).decode("utf-8")
                _use_incremental = "true"
            else:
                safe_btn_inner = safe_body_inner = safe_body_style = '""'
                _use_incremental = "false"

            # 编辑类工具始终注入到正文区域，不进入"工具与思考"
            tool_target = "content-placeholder" if tool_name in _edit_tools() else self.viewer._tool_target_id

            js_code = f"""
            (function() {{
                var tc = document.getElementById('{tool_target}');
                if (!tc) {{
                    tc = document.getElementById('content-placeholder');
                }}
                // 🐛 修复（完成框沉底·就地插位）：完成块注入/转换后立即按 data-order
                // 插到正确位置，不依赖后续 reorganizeContent。工具完成后的渲染可能
                // 走差量快路径（不跑排序）或不再有下一拍（S1：正文先于工具结束，
                // 终渲染已落地）→ replaceChild/appendChild 的物理位置（restore 恢复
                // 的底部）永久固化 → 完成框沉底。跳过运行中块（1e9 沉底语义）与
                // 无 data-order 块；仅在工具区容器生效（编辑类工具保留正文语义，
                // 不参与 order 重排）。
                var _tgt = null;
                function _insertByOrder(el, container) {{
                    if (container.id !== 'tool-content') return;
                    var od = parseFloat(el.getAttribute('data-order'));
                    if (isNaN(od)) return;
                    var kids = container.children;
                    for (var i = 0; i < kids.length; i++) {{
                        var k = kids[i];
                        if (k === el) continue;
                        if (k.classList && k.classList.contains('tool-streaming-block')) continue;
                        var kod = parseFloat(k.getAttribute('data-order'));
                        // 🐛 用 >= 而非 >：data-order 存在双尺度（JS 注入块 = 锚点前
                        // think/tool 计数；D+ 补齐块 = 容器 blocks 序号），跨尺度相等
                        // 时（如工具 od=1.0 与紧随的思考 od=1.0）严格大于永远找不到
                        // 插入点 → 沉底滞留。相等时插到该块之前，语义正确（工具在
                        // 其调用位置之后、后续思考之前）；同锚点多工具由 0.001 细分，
                        // 不受影响。
                        if (!isNaN(kod) && kod >= od) {{ container.insertBefore(el, k); return; }}
                    }}
                }}
                // [sink-diag] 工具区快照（物理顺序 vs data-order），DRIFOX_SINK_DIAG=1 时回传 Python 打日志
                function _snap() {{
                    var out = [];
                    for (var i = 0; i < tc.children.length; i++) {{
                        var k = tc.children[i];
                        out.push([k.getAttribute('data-tool-call-id'),
                                  (k.getAttribute('data-block-key') || '').slice(0, 10),
                                  k.getAttribute('data-order'),
                                  (k.className || '').slice(0, 40)]);
                    }}
                    return out;
                }}
                // 优先查找已有流式块（同一 tool_call_id），原地转换为完成态块
                var existing = document.querySelector('[data-tool-call-id="{tool_call_id}"]');
                if (existing) {{
                    // 🐛 修复：检测 existing 是否为流式态块（tool-streaming-block）。
                    // 流式态块内部是 spinner + preview text，没有 .cm-collapsible__summary
                    // 和 .cm-collapsible__body 子元素，增量更新查找返回 null，
                    // 仅改 className 不改内部结构，导致运行框卡在"运行中"。
                    // 对流式态块走 outerHTML 整体替换为完成态折叠框。
                    var _isStreamingBlock = existing.classList.contains('tool-streaming-block');
                    if (_isStreamingBlock) {{
                        // 🆕 方案 D：替换流式块时继承原 data-order（JS 注入块的排序位置），
                        // 避免完成态块丢失 data-order 后在 reorganizeContent 中 getPos=1e9
                        // 沉底，导致"思考在前、工具在后"的顺序错乱。
                        var _odOld = existing.getAttribute('data-order');
                        var _wrap = document.createElement('div');
                        _wrap.innerHTML = {safe_html};
                        var _newBlock = _wrap.firstElementChild;
                        if (_newBlock && existing.parentNode) {{
                            if (_odOld) {{
                                _newBlock.setAttribute('data-order', _odOld);
                            }} else {{
                                _newBlock.setAttribute('data-order', {_order_value_js});
                            }}
                            existing.parentNode.replaceChild(_newBlock, existing);
                            _tgt = _newBlock;
                        }}
                    }} else {{
                        // 原地更新：保持同一 DOM 节点，只替换 className / 属性
                        // 避免 outerHTML 销毁+重建导致的"消失再出现"闪烁
                        _tgt = existing;
                        existing.className = 'cm-collapsible tool-block';
                        existing.setAttribute('data-block-key', '{block_key}');
                        existing.setAttribute('data-expanded', 'false');
                        existing.removeAttribute('data-streaming');
                        existing.removeAttribute('data-tool-injected');
                        // 失败标记同步：流式块转完成态时属性不随 innerHTML 走，
                        // 头部「失败操作」计数靠这个属性，漏同步会永远显示 0
                        if ({_succ_false_js}) existing.setAttribute('data-tool-success', 'false');
                        else existing.removeAttribute('data-tool-success');
                        existing.setAttribute('style', {safe_outer_style});
                        // 🆕 方案 D：原地更新保留原 data-order；缺失时注入（兜底）
                        if (!existing.getAttribute('data-order')) {{
                            existing.setAttribute('data-order', {_order_value_js});
                        }}

                        if ({_use_incremental}) {{
                            var btn = existing.querySelector('.cm-collapsible__summary');
                            if (btn) btn.innerHTML = {safe_btn_inner};
                            var body = existing.querySelector('.cm-collapsible__body');
                            if (body) {{
                                body.innerHTML = {safe_body_inner};
                                if ({safe_body_style}) {{
                                    body.setAttribute('style', {safe_body_style});
                                }}
                            }}
                        }} else {{
                            existing.innerHTML = {safe_inner};
                        }}
                    }}
                    // 就地插位 + 快照回传（修复完成框沉底：不依赖后续渲染的排序修正）
                    if (_tgt) _insertByOrder(_tgt, tc);
                    // 确保 tool-section 可见
                    if (window._toolCompactMode) {{
                        var ts = document.getElementById('tool-section');
                        if (ts) {{ ts.style.display = ''; _updateToolSectionHeader(); }}
                    }}
                    // 区域独立 II：完成块替换是纯工具区更新 → bodyOnly 不碰正文容器
                    {_stream_follow_js("_autoScrollStreamingBody(true)")}
                    if (typeof _scrollToolContentToBottom === 'function') _scrollToolContentToBottom();
                    reportHeight();
                    return _snap();
                }}
                // 无已有流式块时，追加新块（兜底逻辑）
                // 🐛 修复：不使用包装器 div（createElement+innerHTML+appendChild），
                // 改为直接追加 .tool-block 元素到 #tool-content。
                // 原包装器 div 不是 .tool-block，无 data-tool-call-id，
                // reorganizeContent 排序时 getPos=1e9 → 永远沉底，也无法被清理。
                var _wrap = document.createElement('div');
                _wrap.innerHTML = {safe_html};
                var _newBlock = _wrap.firstElementChild;
                if (_newBlock) {{
                    // 🆕 方案 D：追加完成块时注入 data-order（与流式注入同口径），
                    // 保证下次 reorganizeContent 排序能回到正确位置而非恒沉底。
                    _newBlock.setAttribute('data-order', {_order_value_js});
                    tc.appendChild(_newBlock);
                    // 🐛 修复（完成框沉底·就地插位）：appendChild 兑底同样立即归位，
                    // 不依赖后续渲染（S1 末轮无下一拍）。
                    _insertByOrder(_newBlock, tc);
                    _tgt = _newBlock;
                }}
                // 🐛 修复：追加新块后同步滚动 document.body，替换旧的 tc.scrollTop
                // 区域独立 II：追加完成块是纯工具区更新 → bodyOnly 不碰正文容器
                {_stream_follow_js("_autoScrollStreamingBody(true)")}
                // 🐛 修复：工具区内部自动滚底
                if (typeof _scrollToolContentToBottom === 'function') _scrollToolContentToBottom();
                // 确保 tool-section 可见
                if (window._toolCompactMode) {{
                    var ts2 = document.getElementById('tool-section');
                    if (ts2) ts2.style.display = '';
                }}
                reportHeight();
                return _snap();
            }})();
            """
            # [B2] 工具 DOM 已被 JS 增量注入 → 标记脏，下一次 _perform_update 必须走
            # save/restore 保护（否则 updateContent 整块替换会抹掉 JS 注入的工具块）。
            # 代际递增：使在途渲染回调放弃清除（防止旧回调误清新 dirty）。
            # 结果块已注入 → 该工具从 pending 移除：markdown 已含结果块，后续全量
            # 渲染可由 markdown 重新生成，不再依赖 save/restore 保护。
            try:
                self.viewer._tool_dom_dirty = True
                self.viewer._tool_dom_dirty_gen = getattr(self.viewer, "_tool_dom_dirty_gen", 0) + 1
                pending = getattr(self.viewer, "_injected_pending_tools", None)
                if pending is not None:
                    pending.discard(tool_call_id)
            except Exception:
                pass

            def _sink_diag(r) -> None:
                # [sink-diag] 完成框注入后的工具区快照（物理顺序 vs data-order）。
                # DRIFOX_SINK_DIAG=1 时打日志，用于"沉底"类问题的现场取证。
                if not os.environ.get("DRIFOX_SINK_DIAG") or not r:
                    return
                try:
                    logger.info(f"[sink-diag] {tool_call_id} tool-content: {r}")
                except Exception:
                    pass

            self.viewer.page().runJavaScript(js_code, _sink_diag)
        except Exception as e:
            logger.warning(f"增量工具块注入失败: {e}")

    def _close_finished_tool_dock(self, viewer):
        # 投递后可能已回收视图、开始下一轮或销毁卡片。
        if sip.isdeleted(self) or viewer is not self.viewer or self._streaming or self._has_active_tools():
            return
        if isinstance(viewer, QObject) and sip.isdeleted(viewer):
            return
        if not callable(sync := getattr(viewer, "_sync_streaming_dock", None)):
            return
        now = time.monotonic()
        self._finish_height_anim_until = now + FINISH_HEIGHT_ANIM_WINDOW_S
        self._finish_height_anim_left = FINISH_HEIGHT_ANIM_MAX_USES
        self._dock_collapse_until = now + DOCK_COLLAPSE_TRACK_WINDOW_S
        sync(False, collapse_after=True)

    def _copy_user_message(self, button=None):
        """用户卡片工具栏「复制」：直接复制全文，不走 actionRequested 信号链

        避免信号链引起的 _on_code_action（clipboard.setText + InfoBar 动画），
        消除主线程阻塞（大文本 clipboard 操作）和 InfoBar 滑入动画叠加造成的闪烁。
        传入 button 时复制成功后图标短暂切换为勾号。
        """
        if self._user_quote:
            QApplication.clipboard().setText(self.get_plain_text())
            self._flash_copy_icon(button)
        elif hasattr(self.viewer, "_copy_to_clipboard"):
            self.viewer._copy_to_clipboard(copy_selection=False)
            self._flash_copy_icon(button)

    def get_plain_text(self) -> str:
        if self._user_quote:
            return engine_messages.content_to_text(self._source_message["content"])
        if self.role == "assistant":
            # [E6] 导出/复制口径先固化 pending，保证与渲染落定一致
            self._solidify_text_blocks()
            return engine_messages.content_to_text(self._content_data, include_tool_results=True)
        if isinstance(self._content_data, list):
            return engine_messages.content_to_text(self._content_data)
        return str(self._content_data or "")

    def run_js(self, js_code: str):
        """运行 JavaScript 代码"""
        try:
            if self.viewer and hasattr(self.viewer, "page"):
                self.viewer.page().runJavaScript(js_code)
        except RuntimeError:
            pass

    def set_reasoning_content(self, content: str):
        """设置思考内容（用于 DeepSeek 思考模式）- 作为 reasoning block 写入 _content_data"""
        self._dismiss_waiting_indicator()
        self._content_data.insert(0, {"type": "reasoning", "content": content})
        if content and hasattr(self.viewer, "_markdown_text"):
            self.viewer._markdown_text = content_to_markdown(self._content_data)
            self.viewer._schedule_render(immediate=True)

    def set_html_direct(self, html: str):
        """直接设置 HTML，绕过打字机效果"""
        try:
            if self.viewer:
                self.viewer._markdown_text = html
                self.viewer._streaming = False
                self.viewer._perform_update()
        except RuntimeError:
            pass

    def start_new_thinking_block(self):
        """开始一个新的思考块（每轮工具迭代调用一次）

        将 reasoning 作为 _content_data 的一个 block，
        与文本、工具结果自然交错排列。

        关键：立即在 DOM 端标记所有已有的流式思考块为完成态，
        使新块获得独立的 data-streaming 状态。
        """
        self._dismiss_waiting_indicator()
        self._content_data.append({"type": "reasoning", "content": ""})
        # 🆕 Bug B：新块成为当前活动思考块。append_reasoning 只追加到它，
        # 避免后续 reasoning 内容合并进已完成的旧思考块导致多轮思考堆积顶部。
        self._active_thinking_block = self._content_data[-1]
        # 结束上一块的定时刷新。
        self._stop_existing_timer("_streaming_live_timer")
        # 新一轮思考开始，仅重置 streaming 标志。
        # _thinking_finalized 留在 True（上一轮已完成），直到新 reasoning chunk 到达
        # （append_reasoning 首 chunk）才置为 False，防止在两轮之间的窗口期，
        # 已完成 think-block 的 </think> 被 _render_markdown_to_html 错误剥离。
        if self.viewer:
            self.viewer._reasoning_streaming_started = False
            self.viewer._think_text_streaming_started = False
        # DOM 端：将所有 data-streaming="true" 的旧块标记为完成
        # 兼容两种渲染形式：think-block（折叠框完成态）和 think-streaming（流式纯文本）
        if self.viewer and getattr(self.viewer, "page", None):
            try:
                self.viewer.page().runJavaScript("""
                (function() {
                    var blocks = document.querySelectorAll(
                        '.think-block[data-streaming="true"], .think-streaming[data-streaming="true"]'
                    );
                    blocks.forEach(function(block) {
                        block.setAttribute('data-streaming', 'false');
                    });
                })();
                """)
            except RuntimeError:
                pass

    # ── 工具流式调用块 ──────────────────────────────────

    def _record_tool_anchor(self, tool_call_id: str):
        """工具启动时的正文末尾，保留前一个块的引用以跟踪并行工具造成的移位。"""
        blocks = self._content_data
        self._tool_insert_anchors[tool_call_id] = len(blocks) if isinstance(blocks, list) else 0
        if isinstance(blocks, list) and blocks:
            self._tool_anchor_refs[tool_call_id] = blocks[-1]

    def _find_tool_progress(self, tool_call_id: str) -> Optional[Dict[str, Any]]:
        blocks = self._content_data
        if isinstance(blocks, list):
            # 运行框通常仍在首次插入位置。并行调用可能使位置偏移，必须核对类型和调用 ID。
            pos = self._tool_insert_anchors.get(tool_call_id)
            # 前一块仍在原位置且后面还没有内容，首个预览无需全表查找。
            if pos == len(blocks) and blocks and self._tool_anchor_refs.get(tool_call_id) is blocks[-1]:
                return None
            if pos is not None and pos < len(blocks):
                block = blocks[pos]
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_streaming"
                    and block.get("tool_call_id") == tool_call_id
                ):
                    return block
            for index, block in enumerate(blocks):
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_streaming"
                    and block.get("tool_call_id") == tool_call_id
                ):
                    # 并行任务移除后只重新定位一次，锚点引用仍由 _tool_anchor_pos 校验。
                    if pos is not None:
                        self._tool_insert_anchors[tool_call_id] = index
                    return block
        return None

    def _uses_tool_progress_blocks(self) -> bool:
        viewer = getattr(self, "viewer", None)
        if viewer is None:
            return getattr(getattr(self, "_output_mode", None), "view_factory", None) is not None
        return bool(getattr(viewer, "_render_v2", False) or hasattr(viewer, "set_tool_progress_blocks"))

    def _render_tool_progress(self, *, immediate: bool) -> None:
        if hasattr(self.viewer, "set_tool_progress_blocks"):
            self.viewer.set_tool_progress_blocks(self._content_data)
        self.viewer._lazy_markdown_cb = self._build_incremental_md
        self.viewer._schedule_render(immediate=immediate)

    def _upsert_tool_streaming_block(
        self,
        tool_call_id: str,
        tool_name: str,
        preview: Optional[str],
        char_count: int = 0,
        completed: bool = False,
        add_lines: int = 0,
        del_lines: int = 0,
    ) -> None:
        """把运行框写进 ``_content_data`` 的 ``tool_streaming`` 块（同 id 原地更新）

        首次按工具调用锚点插入（与 ``append_tool_result`` 同口径），后续同 id 原地
        更新字段 —— 块级 diff 只替换该块节点，工具区顺序由补丁保证，不再有
        「JS 注入裸节点 + wrapper 正式块」两套体系混排导致的顺序跳与去重删除。

        ``preview is None`` 表示仅切换完成态（placeholder 阶段的 finish 调用），
        沿用已有预览文字。
        """
        blocks = self._content_data
        if not isinstance(blocks, list):
            return
        current = self._find_tool_progress(tool_call_id)
        if preview is None:
            if current is None or current.get("completed") == completed:
                return
            current["completed"] = completed
        else:
            fields = {
                "type": "tool_streaming",
                "tool_call_id": tool_call_id,
                "name": tool_name,
                "preview": preview,
                "char_count": char_count,
                "completed": completed,
                "add_lines": add_lines,
                "del_lines": del_lines,
            }
            if current is None:
                # 完整参数有时先于进度事件到达。也为这种运行框记录位置，避免迟到的首个事件重复插入。
                if tool_call_id not in self._tool_insert_anchors:
                    self._record_tool_anchor(tool_call_id)
                anchor = self._tool_anchor_pos(tool_call_id)
                blocks.insert(anchor if anchor is not None else len(blocks), fields)
            elif fields.items() <= current.items():
                return
            else:
                # 后续并行调用可能以本块为位置锚点，更新时保留对象身份。
                current.update(fields)
        if self.viewer:
            self._render_tool_progress(immediate=current is None)

    def _inject_tool_streaming_html(
        self,
        tool_call_id: str,
        tool_name: str,
        preview: Optional[str],
        char_count: int = 0,
        completed: bool = False,
        add_lines: int = 0,
        del_lines: int = 0,
    ):
        """通过 JS 注入/更新工具流式块

        已有同 ID 块时原地更新预览文本，不重建 DOM，保持折叠/展开状态不丢失。

        preview 为 None 时表示仅更新 data-streaming 状态，不修改任何文字内容。
        用于 placeholder 阶段的 finish_tool_streaming 调用（参数全是占位键时）。
        """
        # ── v2 通道：运行框纳入块系统（patchBlocks 统一管理）──
        # 背景：运行框曾走 JS 注入（裸节点，非 data-block-wrapper），完成框走块渲染，
        # 两套节点体系混排逼出一堆补丁（每批去重删除、插入位置要绕开裸节点、dirty
        # 保护）。纳入块系统后：位置由 diff/insert 保证，完成时同 id 块原地换成
        # tool_result（一次替换同帧完成），不再需要 JS 注入与去重。
        if self._uses_tool_progress_blocks() and isinstance(self._content_data, list):
            self._upsert_tool_streaming_block(
                tool_call_id,
                tool_name,
                preview,
                char_count=char_count,
                completed=completed,
                add_lines=add_lines,
                del_lines=del_lines,
            )
            return

        if not getattr(self, "viewer", None):
            return

        # 标记内容加载，确保后续卡片高度变化时 _on_message_card_height_changed
        # 触发消息列表滚底。工具流式块注入属于内容加载，应滚动。
        # ⚠️ 不在此处调用 _schedule_render：全量渲染会执行 updateContent()
        # 销毁所有 JS 注入的 [data-tool-injected] 元素，导致流式块闪灭→再现。
        # 流式文本已由 _append_text_incremental 增量推送，不需要全量渲染。
        # 🔧 不设置 _content_just_loaded：工具流式更新不应触发外部消息列表滚动，
        # 仅 tool-content 内部自动滚底（见 JS 注入代码）。

        # 构建预览文本（含 char_count），用于后续内容比较和 JS 注入
        _text_only = preview is None
        preview_content = escape(preview) if preview else "准备中..."
        # 徽标作为预览 span 的**兄弟节点**更新（长文本省略号不会把它裁掉）
        badge_html = "" if completed else _format_tool_progress_badge(char_count, add_lines, del_lines)

        # ── 内容去重：预览文本**与徽标**都相同才跳过 JS 执行，减少流式高频更新压力 ──
        # 🐛 修复（编辑工具流式徽标不更新）：原实现只比较 preview_content，而编辑类
        # 工具的预览文本在路径完整后就恒定（如「写入文件中」），导致此后每个进度事件
        # 都被去重跳过 —— +N/-M 行数与字符数徽标停更，运行框看上去"卡死"在首帧。
        _cache_key = (tool_call_id, completed)
        _cache_val = (preview_content, badge_html)
        _last = getattr(self, "_tool_streaming_preview_cache", None) or {}
        if _last.get(_cache_key) == _cache_val:
            # 🐛 修复（编辑工具框运行中消失）：preview 相同不重新注入，但 DOM 中
            # 运行框仍在 → 仍需 dirty 保护标记。否则 dirty 被某次渲染回调清除后，
            # 该工具框永远失去 save/restore 保护，下一次全量渲染裸 updateContent
            # 抹掉它，直到 append_tool_result 才重现（"运行中→完成"中间消失）。
            # 代际递增防止"在途渲染回调误清本标记"。
            try:
                self.viewer._tool_dom_dirty = True
                self.viewer._tool_dom_dirty_gen = getattr(self.viewer, "_tool_dom_dirty_gen", 0) + 1
            except Exception:
                pass
            return
        if not hasattr(self, "_tool_streaming_preview_cache"):
            self._tool_streaming_preview_cache = {}
        self._tool_streaming_preview_cache[_cache_key] = _cache_val

        # 🐛 修复（编辑工具框运行中消失）：dirty 标记必须**先于** _schedule_render
        # 设置。completed=True 时 _schedule_render(immediate=True) 会立即执行
        # _perform_update，若此时 dirty 还是旧值（False），该渲染判定
        # _needs_save_restore=False → 裸 updateContent 抹掉旧运行框（新完成态块
        # 尚未注入），产生"运行框闪灭"。
        # pending 集合：该工具结果未 append_tool_result → 运行框/预览框只在 DOM，
        # 不在 markdown → 全量渲染必须 save/restore 保护（_clear_tool_dom_dirty_guarded
        # 据此阻止 dirty 清除）。
        try:
            self.viewer._tool_dom_dirty = True
            self.viewer._tool_dom_dirty_gen = getattr(self.viewer, "_tool_dom_dirty_gen", 0) + 1
            self.viewer._injected_pending_tools = getattr(self.viewer, "_injected_pending_tools", set())
            if not completed or tool_call_id not in getattr(self, "_finished_streaming_ids", set()):
                self.viewer._injected_pending_tools.add(tool_call_id)
        except Exception:
            pass

        # ── 停掉全量渲染定时器：流式更新期间不跑全量重渲染 ──
        # 同时重调度一个"静默后渲染"兜底，确保流式结束后最终状态同步
        if hasattr(self, "viewer") and self.viewer:
            if hasattr(self.viewer, "_render_timer") and self.viewer._render_timer.isActive():
                self.viewer._render_timer.stop()
            # 非完成态时重调度一次兜底渲染（500ms 后，流式更新会持续重置）
            if not completed:
                self.viewer._schedule_render(immediate=False)
            else:
                self.viewer._schedule_render(immediate=True)
        try:
            block_html = _render_tool_streaming_block(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                preview=preview if preview else "",
                char_count=char_count,
                completed=completed,
                add_lines=add_lines,
                del_lines=del_lines,
            )
            # 编辑类工具流式块始终注入到正文区域
            _stream_target = "content-placeholder" if tool_name in _edit_tools() else self.viewer._tool_target_id

            # 🆕 方案 D：计算工具块的 data-order（与 reorganizeContent 的 posMap 同尺度），
            # 使 JS 注入的流式块在下次全量渲染排序时能回到正确位置，而非恒沉底
            # （"所有思考在前、所有工具在后"的根因）。锚点 = 工具调用时 _content_data
            # 长度；基准 = 锚点前 think/tool 块计数；同锚点多工具按启动序号细分。
            # 🆕 Bug B 方案 F：用块引用锚点定位稳定位置（int 索引在列表偏移后失效）。
            _anchor = self._tool_anchor_pos(tool_call_id)
            _order = self._tool_call_order.get(tool_call_id) or 0
            _base = float(_count_think_tool_prefix(self._content_data, _anchor))
            _order_value_js = f"{_base + _order * 0.001:.3f}"

            safe_html = json.dumps(block_html).decode("utf-8")
            safe_preview = json.dumps(preview or "准备中...").decode("utf-8")
            safe_badge = json.dumps(badge_html).decode("utf-8")
            streaming_flag = "true" if not completed else "false"
            _text_only_js = "true" if _text_only else "false"
            js_code = f"""
            (function() {{
                var tc = document.getElementById('{_stream_target}');
                if (!tc) {{
                    tc = document.getElementById('content-placeholder');
                }}
                var el = document.querySelector('[data-tool-call-id="{tool_call_id}"]');
                var hr = (typeof reportHeightDebounced === 'function') ? reportHeightDebounced : reportHeight;
                // 徽标（+N/-M 或字符数）是预览 span 的兄弟节点，避免长文本省略号把徽标裁掉
                var _dfxSetBadge = function(_bel, _bhtml) {{
                    var _b = _bel.querySelector('.tool-streaming-badge');
                    if (_bhtml) {{
                        if (_b) {{ _b.outerHTML = _bhtml; }}
                        else {{
                            var _bp = _bel.querySelector('.tool-streaming-preview');
                            if (_bp && _bp.parentNode) {{ _bp.insertAdjacentHTML('afterend', _bhtml); }}
                        }}
                    }} else if (_b) {{ _b.remove(); }}
                }};
                if (el) {{
                    // 🐛 FIX: 清除旧 data-tool-injected，消除 save-remove-restore 闪烁循环
                    el.removeAttribute('data-tool-injected');
                    var curStreaming = el.getAttribute('data-streaming');
                    // text-only 模式：仅更新 data-streaming 状态，不碰文字
                    if ({_text_only_js}) {{
                        el.setAttribute('data-streaming', '{streaming_flag}');
                        // 🐛 修复：状态更新后 body 自动滚底
                        // 区域独立 II：状态更新是纯工具区更新 → bodyOnly
                        window._suppressScrollEvent = true;
                        if (!window._userScrolledWithin) {{
                            _autoScrollStreamingBody(true);
                        }}
                        // 🐛 修复：工具区内部自动滚底
                        if (typeof _scrollToolContentToBottom === 'function') _scrollToolContentToBottom();
                        window._prevScrollTop = document.body.scrollTop;
                        window._autoScrollTime = performance.now();
                        window._suppressScrollEvent = false;
                        hr();
                        return;
                    }}
                    // 防止状态回退：已完成的块（data-streaming="false"）不允许
                    // 再切回流式态（data-streaming="true"），避免 spinner 反复闪烁
                    if ('{streaming_flag}' === 'true' && curStreaming === 'false') {{
                        var previewEl2 = el.querySelector('.tool-streaming-preview');
                        if (previewEl2) {{
                            updateToolPreview(previewEl2, {safe_preview});
                        }}
                        _dfxSetBadge(el, {safe_badge});
                    }} else {{
                        el.setAttribute('data-streaming', '{streaming_flag}');
                        var previewEl = el.querySelector('.tool-streaming-preview');
                        if (previewEl) {{
                            updateToolPreview(previewEl, {safe_preview});
                        }}
                        _dfxSetBadge(el, {safe_badge});
                    }}
                    // 🐛 修复：预览内容更新后 body 自动滚底
                    // 区域独立 II：预览内容更新是纯工具区更新 → bodyOnly
                    window._suppressScrollEvent = true;
                    if (!window._userScrolledWithin) {{
                        _autoScrollStreamingBody(true);
                    }} else {{
                        var _bd = Math.abs(document.body.scrollHeight - document.body.scrollTop - document.body.clientHeight);
                        if (_bd < {AUTO_SCROLL_THRESHOLD}) {{
                            _autoScrollStreamingBody(true);
                            window._userScrolledWithin = false;
                        }}
                    }}
                    // 🐛 修复：工具区（#tool-content）内部自动滚底
                    if (typeof _scrollToolContentToBottom === 'function') _scrollToolContentToBottom();
                    window._prevScrollTop = document.body.scrollTop;
                    window._autoScrollTime = performance.now();
                    window._suppressScrollEvent = false;
                    hr();
                }} else {{
                    // text-only 模式下不存在块：不创建
                    if ({_text_only_js}) return;
                    // 新块：直接插入
                    var tmp = document.createElement('div');
                    tmp.innerHTML = {safe_html};
                    var block = tmp.firstElementChild;
                    if (block) {{
                        // 🆕 方案 D：注入 data-order，供 reorganizeContent 排序定位
                        // （JS 注入块不在 #content-placeholder 中，无 posMap 记录，
                        // 无 data-order 会 getPos=1e9 恒沉底 → 思考/工具不交错）。
                        block.setAttribute('data-order', {_order_value_js});
                        tc.appendChild(block);
                    }}
                    // 🐛 修复：追加新块后 body 自动滚底，替换旧的 tc.scrollTop
                    // 区域独立 II：新流式块追加是纯工具区更新 → bodyOnly
                    {_stream_follow_js("_autoScrollStreamingBody(true)")}
                    // 工具区内部自动滚底（新块追加后）
                    if (typeof _scrollToolContentToBottom === 'function') _scrollToolContentToBottom();
                    // 确保 tool-section 可见
                    if (window._toolCompactMode) {{
                        var ts = document.getElementById('tool-section');
                        if (ts) {{ ts.style.display = ''; _updateToolSectionHeader(); }}
                    }}
                    hr();
                }}
            }})();
            """
            # [B2] 工具 DOM 已被 JS 增量注入 → 标记脏（已在函数开头 _schedule_render
            # 之前统一设置并维护 pending，此处不再重复设置——避免与开头逻辑分叉）。
            self.viewer.page().runJavaScript(js_code)
        except RuntimeError:
            pass

    def _maybe_finish_thinking_for_tool(self, tool_call_id: str):
        """当工具参数第一次到达时，标记当前思考块为完成态（💡）。

        修复 bug：reasoning 流结束 → tool_call 开始时，思考块 DOM 上还显示"思考中"。

        触发条件：update_tool_streaming / _on_tool_call_started 第一次被某个 tool_call_id 调用。

        实现：
        - 对 .think-block（已有折叠框结构）→ JS 更新 summary 文字为完成态
        - 对 .think-streaming（流式纯文本）→ Python 生成完整折叠框 HTML 替换

        🐛 修复：原实现只检查 _content_data[-1]，若 reasoning 后跟了空 text block
        则末尾为 text 类型，转换被跳过。改为向前遍历查找最后一个非空 reasoning block，
        与 append_reasoning 的查找逻辑保持一致。
        """
        if tool_call_id in self._tool_args_first_seen_ids:
            return
        self._tool_args_first_seen_ids.add(tool_call_id)

        # 检查 _content_data 中最后一个 reasoning block（允许其后存在空 text block）
        if not self._content_data or not isinstance(self._content_data, list):
            return
        # 🆕 Bug B：优先使用当前活动思考块（start_new_thinking_block 创建的新块），
        # 避免工具调用时误绑定到更早的已完成思考块（多轮思考堆积的根因之一）。
        last_block = self._active_thinking_block if isinstance(self._active_thinking_block, dict) else None
        if last_block is None:
            last_reasoning_idx = -1
            for i in reversed(range(len(self._content_data))):
                blk = self._content_data[i]
                if isinstance(blk, dict) and blk.get("type") == "reasoning":
                    last_reasoning_idx = i
                    break
                # 遇到非空非 reasoning block 停止向前查找（避免误绑定早期思考）
                if isinstance(blk, dict):
                    bt = blk.get("type")
                    if bt == "text" and (blk.get("text") or "").strip():
                        break
                    if bt in ("tool_result", "tool_streaming"):
                        break
                if isinstance(blk, str) and blk.strip():
                    break
            if last_reasoning_idx < 0:
                return
            last_block = self._content_data[last_reasoning_idx]
        if not isinstance(last_block, dict):
            return
        # [E6] 读权威方固化：content 传给 viewer 做 block-key 计算，必须与
        # _build_incremental_md（固化后）口径一致，否则折叠框 key 不匹配重建闪烁。
        self._solidify_text_blocks(changed_block=last_block)
        raw_content = last_block.get("content") or ""
        if not raw_content.strip():
            # 空 block（start_new_thinking_block 刚创建）跳过 — 等后续 reasoning chunks
            return
        # 🆕 Bug B：思考完成 → 活动块置空，后续 reasoning 不再追加到此块
        # （下一轮思考由 start_new_thinking_block 创建新块并重新登记）。
        self._active_thinking_block = None
        # 完成态会读取整块，取消待发的预览刷新。
        self._stop_existing_timer("_streaming_live_timer")
        # 保持原始 content 用于 block-key 计算，确保与 _inject_think_cards
        # （通过 _build_incremental_md）产生的 key 一致。
        # 否则每次 _perform_update → reorganizeContent 会因 key 不匹配
        # 删除已有的 think-block 再重新创建，触发 CSS 入场动画（消失→重现）。
        content = raw_content

        # 懒渲染未就绪 / viewer 未创建
        if not self._lazy_rendered or not self.viewer:
            return

        # 通知 viewer：思考已完成，后续全量渲染不要再剥离 </think>
        self.viewer._thinking_finalized = True

        if getattr(self.viewer, "_render_v2", True):
            self.viewer._lazy_markdown_cb = self._build_incremental_md
            self.viewer._schedule_render(immediate=True)
            return

        # [PERF-opt] 取消待处理的全量渲染定时器，防止覆盖增量 JS 思考框更新
        if hasattr(self.viewer, "_render_timer") and self.viewer._render_timer.isActive():
            self.viewer._render_timer.stop()

        # Python 端预生成状态 HTML（与 _render_think_block 一致，仅图标）
        think_icon = _get_think_icon_html()
        status_html = f'<span class="think-bulb">{think_icon}</span>'
        safe_status = json.dumps(status_html).decode("utf-8")

        # 预生成完成态折叠框 HTML（用于替换 .think-streaming 纯文本 div）
        compact = self.viewer._tool_compact_mode if self.viewer else False
        completed_html = _render_think_block(content, completed=True, compact=compact)
        safe_completed_html = json.dumps(completed_html).decode("utf-8")

        # 直接 JS 处理 DOM 上残留的"思考中"状态
        # 注意：不能走全量渲染 — `_render_markdown_to_html` 流式模式会去掉末尾 </think>，
        # 导致 markdown 仍被解析为 completed=False（"思考中"）。
        try:
            js_code = f"""
            (function() {{
                // ── 处理 .think-streaming 纯文本块：替换为完成态折叠框 ──
                var streamingBlocks = document.querySelectorAll('.think-streaming[data-streaming="true"]');
                streamingBlocks.forEach(function(block) {{
                    block.setAttribute('data-streaming', 'false');
                    var tmp = document.createElement('div');
                    tmp.innerHTML = {safe_completed_html};
                    var newBlock = tmp.firstElementChild;
                    if (newBlock) {{
                        // 标记为恢复块，跳过 CSS 入场动画（_toolBlockEnter opacity:0→1），
                        // 避免工具调用切换时思考折叠框"消失→重现"的视觉闪烁
                        newBlock.setAttribute('data-restored', 'true');
                        block.parentNode.replaceChild(newBlock, block);
                        // 🆕 方案 C：若替换后的 think-block 仍在 #content-placeholder
                        // （未被 reorganizeContent 迁移，如渲染节流/坞态切换），
                        // 立即迁移到 #tool-content，根治"思考框跑出折叠框"
                        // （正文区出现孤立思考框、折叠框内思考缺失）。
                        if (newBlock.parentNode === document.getElementById('content-placeholder')) {{
                            var _tc = document.getElementById('tool-content');
                            if (_tc) {{
                                _tc.appendChild(newBlock);
                            }}
                        }}
                    }}
                }});

                // ── 处理 .think-block 已有折叠框：只更新 summary 文字 ──
                var blocks = document.querySelectorAll('.think-block[data-streaming="true"]');
                blocks.forEach(function(block) {{
                    block.setAttribute('data-streaming', 'false');
                    var summary = block.querySelector('.think-block__summary');
                    if (summary) {{
                        var spans = summary.children;
                        var statusSpan = null;
                        for (var i = 0; i < spans.length; i++) {{
                            var s = spans[i];
                            var inline = s.getAttribute('style') || '';
                            if (inline.indexOf('white-space: nowrap') !== -1) {{
                                statusSpan = s;
                                break;
                            }}
                        }}
                        if (!statusSpan && spans.length >= 2) {{
                            statusSpan = spans[1];
                        }}
                        if (statusSpan) {{
                            statusSpan.innerHTML = {safe_status};
                        }}
                    }}
                }});
                if (typeof reportHeightDebounced === 'function') {{
                    reportHeightDebounced();
                }} else if (typeof reportHeight === 'function') {{
                    reportHeight();
                }}
            }})();
            """
            self.viewer.page().runJavaScript(js_code)
        except RuntimeError:
            pass

    # ── 插件内嵌面板（通用槽位；任务列表/成果栏/更改栏/子代理运行区都走此槽位）──

    def _insert_inline_panel(self, layout, panel, key):
        """正文之后按 (order, panel_id) 插入，异步到达不改变阅读顺序。"""
        panel.setProperty("inlinePanelOrder", key[0])
        panel.setProperty("inlinePanelId", key[1])
        for index in range(layout.count()):
            sibling = layout.itemAt(index).widget()
            order = sibling.property("inlinePanelOrder") if sibling is not None else None
            if order is not None and key < (order, sibling.property("inlinePanelId")):
                layout.insertWidget(index, panel)
                return
        layout.addWidget(panel)

    def ensure_inline_panel(self, panel_id: str, *, collapsed: bool = False):
        """按插件注册表懒创建内嵌面板并挂进气泡布局末尾。

        面板类与排布顺序由插件在 ``register_card_inline_panel`` 声明，本方法只负责
        实例化、挂载与高度记账接线。同一卡片内幂等；面板被外部摘除后重新挂回。

        Returns:
            面板实例；注册缺失 / 无气泡 / 创建失败返回 None。
        """
        panel = self._inline_panels.get(panel_id)
        if panel is not None:
            host = self._inline_panel_host
            if self._reply_panels is not None and panel_id in self._reply_panels.pages:
                return self.get_inline_panel(panel_id)
            if host is not None and host.indexOf(panel) < 0:
                self._insert_inline_panel(host, panel, (panel.property("inlinePanelOrder"), panel_id))
            return self.get_inline_panel(panel_id)
        bubble = self._assistant_bubble
        if bubble is None:
            return None
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            info = UIPluginRegistry.get_instance().get_card_inline_panel(panel_id)
        except Exception as e:  # noqa: BLE001 - 注册表异常降级为不渲染
            logger.warning(f"[MessageCard] 内嵌面板注册表不可用 {panel_id}: {e}")
            return None
        if info is None:
            return None
        transient = (getattr(info, "metadata", None) or {}).get("while_streaming", False)
        if transient and not self._streaming:
            return None
        try:
            content = info.widget_class(bubble)
            if info.title:
                panel = InlinePanelSection(content, info.title, info.icon, collapsed=collapsed, parent=bubble)
            else:
                panel = content
        except Exception as e:  # noqa: BLE001 - 插件面板构造失败不拖垮卡片
            logger.warning(f"[MessageCard] 内嵌面板创建失败 {panel_id}: {e}")
            return None
        height_signal = getattr(panel, "heightChanged", None)
        if height_signal is not None and hasattr(height_signal, "connect"):
            motions = panel.findChildren(DisclosureMotion)
            for motion in motions:
                motion.toggleRequested.connect(self.groupToggleRequested)
            height_signal.connect(
                lambda *_: self._on_inline_panel_height_changed(panel_id, toggling=any(m.toggling for m in motions))
            )
        # 图片单击 → 内置预览（与正文图片同一通道；面板可选提供该信号）
        preview_signal = getattr(content, "previewImageRequested", None)
        if preview_signal is not None and hasattr(preview_signal, "connect"):
            preview_signal.connect(self._on_preview_image)
        bubble_lay = bubble.layout()
        if bubble_lay is not None:
            self._insert_inline_panel(bubble_lay, panel, (info.order, panel_id))
            self._inline_panel_host = bubble_lay
        self._inline_panels[panel_id] = panel
        if transient:
            self.__dict__.setdefault("_streaming_panel_ids", set()).add(panel_id)
        if bubble_lay is not None and callable(getattr(panel, "inline_tab", None)):
            self._group_reply_panels()
        return content

    def _group_reply_panels(self):
        """第二个兼容面板抵达时才合并，独立面板沿用原有标题和开合行为。"""
        from .reply_panels import ReplyPanels

        members = {
            k: p
            for k, p in self._inline_panels.items()
            if callable(getattr(p, "inline_tab", None)) and callable(getattr(p, "set_tabbed", None))
        }
        if len(members) < 2:
            return
        group = self._reply_panels
        if group is None:
            group = self._reply_panels = ReplyPanels(self._assistant_bubble)
            group.toggleRequested.connect(self.groupToggleRequested)
            group.heightChanged.connect(lambda: self._on_inline_panel_height_changed("", toggling=True))
            self._inline_panel_host.addWidget(group)
        for key, panel in members.items():
            if key not in group.pages:
                self._inline_panel_height_cache[""] = self._inline_panel_height_cache.get(
                    "", 0
                ) + self._inline_panel_height_cache.pop(key, 0)
                group.add(key, panel)
        self._on_inline_panel_height_changed("", toggling=True)

    def get_inline_panel(self, panel_id: str):
        """取本卡已创建的内嵌面板（未创建返回 None，不触发创建）。"""
        panel = self._inline_panels.get(panel_id)
        return panel.content if isinstance(panel, InlinePanelSection) else panel

    def remove_inline_panel(self, panel_id: str) -> None:
        """摘除并销毁内嵌面板（迁卡/插件卸载路径）。"""
        panel = self._inline_panels.pop(panel_id, None)
        if streaming_ids := getattr(self, "_streaming_panel_ids", None):
            streaming_ids.discard(panel_id)
        self._inline_panel_height_cache.pop(panel_id, None)
        if panel is None:
            return
        host = self._inline_panel_host
        try:
            if self._reply_panels is not None and panel_id in self._reply_panels.pages:
                self._reply_panels.remove(panel_id)
            elif host is not None:
                host.removeWidget(panel)
        except RuntimeError:
            pass
        try:
            panel.setParent(None)
            panel.deleteLater()
        except RuntimeError:
            pass

    def _on_inline_panel_height_changed(self, panel_id: str, *, toggling: bool = False):
        """内嵌面板高度变化：按实际占高差上报锚定补偿

        取 ``max(sizeHint, height)`` 而非单取其一：面板刚重建/折叠切换时内部
        sizeHint 已刷新、Qt 尚未重排，两者不同源会让 delta 符号与实际变化相反
        （面板在涨却算出负 delta → 外层按收缩处理，卡片按增长落高，撑成虚高，
        下一拍布局收敛再缩回；2026-10-09 真机事故）。布局未跟上的那拍取大者，
        收敛后两者相等退化为精确值。
        """
        group = self._reply_panels
        if group is not None and (not panel_id or panel_id in group.pages):
            if group.syncing:
                return
            if panel_id:
                group.sync()
            panel_id, panel = "", group
        else:
            panel = self._inline_panels.get(panel_id)
        if panel is None:
            return
        try:
            if toggling and panel.isVisible() and (batch := self._resolve_height_batch()) is not None:
                # 收起首帧的 height 仍是旧值，按增量记账会漏掉该帧。先让布局和
                # 滚动条一起落定，再记录实高，避免外层重复补偿。
                previous = self._inline_panel_height_cache.get(panel_id, 0)
                batch.flush(panel=panel)
                self._inline_panel_height_cache[panel_id] = panel.height()
                if panel.height() != previous:
                    self._last_height_delta = 0
                    self.heightChanged.emit(self.height())
                return
            if not panel.isVisible():
                cur = 0
            else:
                cur = max(int(panel.sizeHint().height()), int(panel.height()))
            prev = self._inline_panel_height_cache.get(panel_id, 0)
            self._inline_panel_height_cache[panel_id] = cur
            delta = int(cur - prev)
            if not delta:
                return
            bubble = getattr(self, "_assistant_bubble", None)
            if bubble is not None:
                bubble.updateGeometry()
            self.updateGeometry()
            self._last_height_delta += delta
            self.heightChanged.emit(self.height())
        except RuntimeError:
            pass

    # ── 插件内嵌面板投递（通用槽位）──

    def push_inline_items(self, panel_id: str, items) -> int:
        """向本卡的插件内嵌面板增量推送条目（面板实现 ``update_items`` 契约）

        面板由 ``UIPluginRegistry.register_card_inline_panel`` 注册；插件未加载
        或面板不支持该契约时静默丢弃（返回 0），不阻塞工具结果渲染。

        ★ 不迁卡：成果属于产生它的那一轮，新卡不继承旧卡条目（与任务列表
        的迁卡语义相反）。合并去重由面板按 path 自己做。

        Returns:
            投递条目数（未找到面板返 0）。
        """
        if not items or self.role != "assistant":
            return 0
        panel = self.ensure_inline_panel(panel_id)
        updater = getattr(panel, "update_items", None) if panel is not None else None
        if not callable(updater):
            return 0
        try:
            updater(list(items))
        except RuntimeError:
            return 0
        return len(items)

    def reset_tool_progress(self) -> None:
        """整卡回放时丢弃旧块的位置、结果标记和预览，防止沿用离开时的锚点。"""
        self._tool_anchor_refs.clear()
        self._tool_insert_anchors.clear()
        self._tool_call_order.clear()
        self._tool_args_first_seen_ids.clear()
        self._tool_snapshot_lines.clear()
        self._finished_streaming_ids.clear()
        self.__dict__.pop("_tool_streaming_preview_cache", None)
        self.__dict__.pop("_footer_running_tools", None)

    def mark_tool_started(
        self, tool_call_id: str, tool_name: str, arguments: dict, *, started_at: float | None = None
    ) -> None:
        """记录真正的开始事件，重复通知不重置计时，不保留命令和参数。"""
        if not tool_call_id or tool_call_id in self._finished_streaming_ids:
            return
        title = (arguments or {}).get("description")
        title = " ".join(title[:100].split()) if isinstance(title, str) else ""
        title = title or tool_name or "工具"
        running = self.__dict__.setdefault("_footer_running_tools", {})
        if started_at is not None:
            # 同一台机器上的后端和前端共享单调时钟。切回时按原始起点续计。
            running[tool_call_id] = (started_at, title)
        else:
            running.setdefault(tool_call_id, (time.monotonic(), title))

    def update_tool_streaming(
        self,
        tool_call_id: str,
        tool_name: str,
        partial_args: dict = None,
    ):
        """更新工具流式参数预览 — 更新已注入的工具块预览文本

        预览文本使用自然语言描述（如"搜索xxx中"），代替原始 JSON。
        流式期间附加"中"后缀表示进行中状态。

        Args:
            tool_call_id: 工具调用唯一 ID
            tool_name: 工具名
            partial_args: 部分参数
        """
        self._dismiss_waiting_indicator()
        # 已完成参数接收或已追加工具结果的不再更新，防止完成态被退回 streaming 状态
        if tool_call_id in self._finished_streaming_ids:
            return
        self._last_stream_activity = time.monotonic()
        if tool_call_id not in self._tool_call_order:
            if tool_call_id not in self._tool_insert_anchors:
                self._record_tool_anchor(tool_call_id)
            self._tool_call_order[tool_call_id] = len(self._tool_call_order)
            # [v2] 工具调用开始 → 活动正文块已定型：立即把 live 纯文本尾态正式化。
            # 否则该块不再增长、正式化阈值永不满足，正文停在 markdown 源码形态
            # 直到流式结束（提问卡等阻塞工具等待回答期间最明显）。
            _finalize_vwr = getattr(self, "viewer", None)
            _finalize_cb = getattr(_finalize_vwr, "mark_live_tail_finalized", None) if _finalize_vwr else None
            if callable(_finalize_cb):
                _finalize_cb()
        # 🆕 第一次工具参数到达时，标记当前思考块为完成态（💡）
        # 修复 bug：reasoning 流结束 → tool_call 开始时，思考块 DOM 还显示"思考中"
        self._maybe_finish_thinking_for_tool(tool_call_id)
        preview = ""
        char_count = 0
        add_lines = 0
        del_lines = 0
        if partial_args:
            # tool_call_started 会再次送达无预览字段的原始参数，沿用工作线程的快照统计。
            snapshot = partial_args.get("_snapshot_lines")
            if isinstance(snapshot, (tuple, list)) and len(snapshot) == 2 and all(type(n) is int for n in snapshot):
                self._tool_snapshot_lines[tool_call_id] = (snapshot[0], snapshot[1])
            display = {k: v for k, v in partial_args.items() if not k.startswith("_")}
            if display:
                try:
                    natural = _format_natural_preview(tool_name, display)
                    if natural:
                        # 有实参时：显示自然语言描述 + "中"，不需要字符数进度
                        preview = natural + "中"
                        char_count = 0
                    else:
                        args_str = json.dumps(display).decode("utf-8")
                        if len(args_str) > 100:
                            preview = args_str[:100] + "..."
                        else:
                            preview = args_str
                        char_count = 0
                except Exception:
                    preview = "..."
            else:
                # 参数尚未到达或全是 _ 占位键
                # 用 _args_len 获取缓冲区实际接收长度作为字符数进度
                args_len = partial_args.get("_args_len", 0)
                # 缓冲区提前提取的 _path（运行时 regex 提取），用于预览带真实文件名
                _path = partial_args.get("_path", "")
                preview_args = {"path": _path} if _path else {}
                natural = _format_natural_preview(tool_name, preview_args)
                if natural:
                    preview = natural + "中"
                else:
                    # 🆕 编辑类工具在 path 未到达时不再空窗「准备中...」
                    _fallback = _FILE_EDIT_TOOLS_FALLBACK_TEXT.get(tool_name, "")
                    preview = f"{_fallback}中" if _fallback else "准备中..."
                char_count = args_len if args_len else len(preview)
                # 尚无可确认的差异时，编辑工具不显示参数字符数。
                if tool_name in _FILE_EDIT_TOOLS_FALLBACK_TEXT:
                    char_count = 0
                add_lines = int(partial_args.get("_add_lines") or 0)
                del_lines = int(partial_args.get("_del_lines") or 0)
            if tool_call_id in self._tool_snapshot_lines:
                add_lines, del_lines = self._tool_snapshot_lines[tool_call_id]
            elif display:
                add_lines, del_lines = tool_arg_lines.estimate_parsed_lines(tool_name, display)
        self._inject_tool_streaming_html(
            tool_call_id,
            tool_name,
            preview,
            char_count,
            completed=False,
            add_lines=add_lines,
            del_lines=del_lines,
        )

    def finish_tool_streaming(
        self,
        tool_call_id: str,
        tool_name: str,
        arguments: dict = None,
    ):
        """工具参数接收完成 — 将流式块转为完成态，显示自然语言预览

        使用自然语言描述代替原始 JSON，完成态不加"中"后缀。

        Args:
            tool_call_id: 工具调用唯一 ID
            tool_name: 工具名
            arguments: 完整参数
        """
        if tool_call_id in self._finished_streaming_ids:
            return
        preview = ""
        char_count = 0
        if arguments:
            display = {k: v for k, v in arguments.items() if not k.startswith("_")}
            if display:
                try:
                    natural = _format_natural_preview(tool_name, display)
                    if natural:
                        # 完成态：自然语言描述，不加"中"后缀
                        preview = natural
                        char_count = len(preview)
                    else:
                        args_str = json.dumps(display).decode("utf-8")
                        if len(args_str) > 100:
                            preview = args_str[:100] + "..."
                        else:
                            preview = args_str
                        char_count = len(args_str)
                except Exception:
                    preview = "..."
            else:
                # 参数全部是 _ 前缀占位键（preview 阶段），仅更新状态不覆盖文字
                self._inject_tool_streaming_html(tool_call_id, tool_name, preview=None, char_count=0, completed=True)
                return
        self._inject_tool_streaming_html(tool_call_id, tool_name, preview, char_count, completed=True)

    def _forget_tool_preview(self, tool_call_id: str) -> None:
        if running := self.__dict__.get("_footer_running_tools"):
            running.pop(tool_call_id, None)
        self._tool_snapshot_lines.pop(tool_call_id, None)
        if previews := self.__dict__.get("_tool_streaming_preview_cache"):
            previews.pop((tool_call_id, False), None)
            previews.pop((tool_call_id, True), None)

    def remove_tool_streaming(self, tool_call_id: str):
        """移除工具流式块 — 工具执行完成后清理"""
        self._forget_tool_preview(tool_call_id)
        # v2：运行框是块系统里的 tool_streaming 块，移出列表即由补丁删除 DOM
        if self._uses_tool_progress_blocks() and isinstance(self._content_data, list):
            before = len(self._content_data)
            self._content_data = [
                _b
                for _b in self._content_data
                if not (
                    isinstance(_b, dict)
                    and _b.get("type") == "tool_streaming"
                    and _b.get("tool_call_id") == tool_call_id
                )
            ]
            if len(self._content_data) != before:
                if self.viewer:
                    self._render_tool_progress(immediate=False)
                else:
                    self._pending_content = self._content_data
            return
        if not getattr(self, "viewer", None):
            return
        # 块从 DOM 移除 → 该工具不再需要 save/restore 保护（pending 移除）
        try:
            pending = getattr(self.viewer, "_injected_pending_tools", None)
            if pending is not None:
                pending.discard(tool_call_id)
        except Exception:
            pass
        try:
            js_code = f"""
            (function() {{
                var el = document.querySelector('[data-tool-call-id="{tool_call_id}"]');
                if (el) el.remove();
                reportHeight();
            }})();
            """
            self.viewer.page().runJavaScript(js_code)
        except RuntimeError:
            pass

    def append_reasoning(self, text: str, defer_render: bool = False, force_new_block: bool = False):
        """追加思考内容到当前最后一个思考块（流式模式）

        将 reasoning 直接写入 _content_data 的 reasoning block，
        使其与文本、工具结果按实际发生顺序交错渲染。

        Args:
            defer_render: 只写数据层（_content_data），跳过 live buffer / 渲染调度。
                历史批量加载用：N 条思考逐条立即渲染会打爆批量加载，渲染由末尾
                finish_streaming(history=True) 统一做。
            force_new_block: 跳过「追加到最后一个 reasoning 块」的兜底，直接新建块。
                历史加载的多条 assistant 消息各有独立思考，必须逐条独立成块，
                否则第二条会被合并进第一条（思考块堆积）。
        """
        if not self._prepare_stream_event():
            return
        if self._streaming and not defer_render:
            self._last_stream_activity = time.monotonic()
            self._phase_reasoning_chars = self.__dict__.get("_phase_reasoning_chars", 0) + len(text)
        # 工具结果可能插入列表中部，活动块用对象引用定位。历史回放的每条消息独立成块。
        target = None if force_new_block else self._active_thinking_block
        if target is None and not force_new_block:
            for block in reversed(self._content_data):
                if block.get("type") == "reasoning":
                    target = block
                    break
        viewer = self.viewer if self._lazy_rendered else None
        if target is None:
            # 首段已经是完整字符串，无需分配片段列表再立即拼回。
            target = {"type": "reasoning", "content": text}
            self._content_data.append(target)
        else:
            target.setdefault("_pend", []).append(text)
            if defer_render or viewer is None:
                self._solidify_text_blocks(changed_block=target)
        self._active_thinking_block = target
        if viewer is None:
            self._pending_content = self._content_data
            return
        if defer_render:
            return

        viewer._lazy_markdown_cb = self._build_incremental_md
        if not viewer._reasoning_streaming_started:
            viewer._reasoning_streaming_started = bool(text.strip())
            viewer._thinking_finalized = False
            viewer._schedule_render(immediate=True)
        elif getattr(viewer, "_render_v2", False):
            # 独立思考块可以和正文一样增量追加，无需额外等待预览定时器。
            viewer._schedule_render(immediate=False)
        elif not self._streaming_live_timer.isActive():
            self._streaming_live_timer.start(250)

    def _flush_streaming_live(self):
        """从当前块刷新预览，首帧、延迟挂载和定时更新使用同一份文本。"""
        if not self._prepare_stream_event(dismiss_waiting=False):
            return
        if not self._lazy_rendered or not self.viewer or self.viewer._thinking_finalized:
            return
        self.viewer._lazy_markdown_cb = self._build_incremental_md
        inline_think = self.viewer._think_text_streaming_started
        legacy_web = getattr(self.viewer, "_render_v2", True) is False
        if inline_think or not legacy_web:
            # 标签需重新解析。旧 Web 渲染器的正文差量路径会跳过未闭合标签。
            if legacy_web:
                self.viewer._needs_full_render = True
            self.viewer._schedule_render(immediate=True)
            return

        # 旧 Web 渲染器只更新活动预览，避免重建整张卡。使用快照可兼容首帧延迟。
        if not self._active_thinking_block:
            return
        self._solidify_text_blocks(changed_block=self._active_thinking_block)
        display = _think_display_text(self._active_thinking_block["content"], streaming=True)
        text = json.dumps(display).decode("utf-8")
        try:
            page = self.viewer.page()
            if page is not None:
                page.runJavaScript(f"""
                    (function() {{
                        var t = document.querySelector('.think-streaming[data-streaming="true"] .think-streaming-live-text');
                        if (!t) return;
                        t.textContent = {text};
                        var box = t.parentElement;
                        box.scrollTop = box.scrollHeight;
                        if (window._streamingActive && typeof _scrollToolContentToBottom === 'function') {{
                            _scrollToolContentToBottom();
                        }}
                    }})();
                """)
        except RuntimeError:
            pass

    def add_interactive_option(self, option: Dict[str, Any]):
        """添加交互选项"""
        self._interactive_options.append(option)

        option_widget = QWidget(self.options_widget)
        option_layout = QHBoxLayout(option_widget)
        option_layout.setContentsMargins(0, 0, 0, 0)
        option_layout.setSpacing(8)

        label = QLabel(f"• {option.get('label', '选项')}", self)
        label.setStyleSheet(f"color: #4a9eff; {get_font_family_css()} {font_size_css(13)} cursor: pointer;")
        label.setCursor(Qt.PointingHandCursor)
        label.option_data = option
        label.mousePressEvent = lambda e, opt=option: self._on_option_clicked(opt)

        option_layout.addWidget(label)
        option_layout.addStretch()

        self.options_layout.addWidget(option_widget)
        self.options_widget.setVisible(True)

    def add_interactive_options(self, options: List[Dict[str, Any]]):
        """批量添加交互选项"""
        if not options:
            return

        title_label = QLabel("👉 请选择：", self)
        title_label.setStyleSheet(f"color: #888; {get_font_family_css()} {font_size_css(12)} margin-top: 8px;")
        self.options_layout.addWidget(title_label)

        for option in options:
            self.add_interactive_option(option)

    def _on_option_clicked(self, option: Dict[str, Any]):
        """选项被点击"""
        self.optionSelected.emit(option)

    def set_intervention_mode(self, enabled: bool):
        """设置人工干预模式"""
        if enabled:
            self.interventionRequested.emit({"card_id": id(self), "message": "请求人工干预"})

    def finish_streaming(self, history: bool = False, force_dock_off: bool = False, immediate: bool = True):
        """流式结束收尾。

        Args:
            history: True 表示历史会话加载收尾（非流式渲染路径）。
                此时跳过 stop_streaming_anim()——它会置 _streaming_finished=True，
                使 ensure_rendered 把卡片误判为"本轮已结束的流式消息"
                （_is_history=False → 工具与思考不折叠、工具区按流式坞态限高），
                与"历史会话默认折叠"的产品预期冲突。历史卡片从未启动过
                流式动画，跳过 stop_streaming_anim 无副作用。
            force_dock_off: True 表示打断/错误收尾强制归位（忽略活跃工具）。
                正常结束时文本先于工具完成（S1）会 keep_dock 保留坞态，
                等最后一个工具结果经 append_tool_result 兑底归位；但打断/
                错误路径 worker 已终止，工具结果永不到达，兑底永不触发
                → 工具区永久停在流式限高态（流式结构残留 bug 根因），
                故打断/错误调用方必须传 True。
            immediate: 透传给 viewer.finish_streaming（T11）。批量加载路径传
                False，避免 N 卡同帧全量重渲；交互路径保持默认 True。
        """
        try:
            if force_dock_off and self.__dict__.get("_footer_running_tools"):
                self._show_tool_elapsed({})
                if getattr(self, "_footer_stat_streaming", False):
                    self._refresh_footer_stats(streaming=False)
            # 进度面板只在当前流中可见，正常收尾、中断和错误都由同一入口摘除。
            if not history:
                for panel_id in self.__dict__.pop("_streaming_panel_ids", ()):
                    self.remove_inline_panel(panel_id)
            if not history and self._context_activity_running():
                self.update_context_activity({"kind": "interrupted"})
            self._dismiss_waiting_indicator()
            self._stop_existing_timer("_streaming_live_timer")
            # 正常落定、报错和停止都可能没有下一段文本来撤下占位。
            self._set_fence_note(False)
            # 先停重试状态刷新，状态标记仍由 stop_streaming_anim 收尾。
            try:
                self._stop_existing_timer("_anim_timer")
            except RuntimeError:
                pass
            # [兜底] 停页脚耗时计时器：finish_streaming 是所有流式收尾路径的必经点
            # （正常完成 / 错误 / 手动停止 / 插话开新卡收尾旧卡）。插话场景旧卡被
            # _on_queued_user_injected 换下后不再是 _current_assistant_card，完成链路
            # 的 set_meta_info 只打新卡，旧卡计时器曾在此泄漏（页脚时间永久跳动）。
            # 正常路径 set_meta_info 已先停过，此处幂等；工具迭代的重启由
            # _on_stream_started 的 _elapsed_start_time is None 守卫负责，行为不变。
            try:
                self._stop_existing_timer("_elapsed_timer")
                self._elapsed_start_time = None
            except RuntimeError:
                pass
            # 挂起的延迟小收缩作废：finish 后由非流式 _update_height 全量收敛接管
            self._cancel_pending_shrink()
            # [T29] 流式追踪落定：防抖/追踪都停，避免结束后的非流式收敛与
            # 追踪 tick 双写 viewer 高度（追踪的 _target_viewer_height 是流式
            # 旧目标，结束后应交回 FINISH 窗口的缓动路径）。
            tick = self.__dict__.get("_stream_height_tick")
            if self._stream_height_anim_active or (tick is not None and tick.isActive()):
                self._stop_stream_height_track()
            # 🆕 打开结束态高度缓动窗口：坞态归位 + 最终重排后卡片高度会一次收敛
            # 数百 px，交由 _update_height 缓动（只服务一次，消费或超时即失效）。
            # 历史会话加载（history=True）不打开——那是首帧建卡，无需过渡。
            interrupted = force_dock_off and isinstance(self.viewer, CodeWebViewer) and self.viewer._render_v2
            if interrupted:
                # 停止后页面直接提交最终排版，不能再让 Qt 从旧高度缓动追赶。
                self._stop_existing_timer("_stream_height_timer")
                self._finish_height_anim_until = self._dock_collapse_until = 0.0
                self._finish_height_anim_left = 0
            elif not history:
                self._finish_height_anim_until = time.monotonic() + FINISH_HEIGHT_ANIM_WINDOW_S
                self._finish_height_anim_left = FINISH_HEIGHT_ANIM_MAX_USES
                # [T30 续] 本次会折叠工具区 → 折叠过渡窗口内高度追踪用流式口径
                # 快跟随（见 _stream_height_tick_step）。必须早于下方
                # viewer.finish_streaming 派发的折叠与首次中间上报（下游读它）。
                if self._will_collapse_tool_section():
                    self._dock_collapse_until = time.monotonic() + DOCK_COLLAPSE_TRACK_WINDOW_S
            if self.viewer is not None and hasattr(self.viewer, "finish_streaming"):
                _keep_dock = self._has_active_tools() and not (history or force_dock_off)
                # 实时首包可能和完成信号一起先于骨架到达。只给当前可见的
                # 新回复传递一次揭示意图，历史回放和后台恢复直接显示全文。
                if isinstance(self.viewer, CodeWebViewer):
                    self.viewer._interrupt_final_patch = interrupted
                    self.viewer._reveal_first_completion = bool(
                        self._streaming and not history and not force_dock_off
                        and self.viewer._v2_last is None and self._is_effectively_visible()
                    )
                self.viewer.finish_streaming(keep_dock=_keep_dock, immediate=immediate)
                if hasattr(self.viewer, "_cleanup_render_cache"):
                    self.viewer._cleanup_render_cache()
                # [T30] 简洁模式的「归位后折叠」已并入 viewer.finish_streaming 的
                # 坞态归位事务（_setStreamingDock(false, collapse_after=true)）：
                # 归位展开到自然高度峰值再折叠收起的两段式往返，是结束态剧烈
                # 抖动的主因，终态本就是折叠。此处不再单独派发折叠调用。
        except RuntimeError:
            pass
        if history:
            self._streaming = False
            self._set_footer_streaming(False, animate=False)
        else:
            self.stop_streaming_anim()
        # [B4] 轮次落定清零流式采样缓冲（与 _refresh_footer_stats elapsed 分支/
        # start_elapsed_tracking 的清零点对齐）：原文缓冲是流式期间累计的全文副本，
        # 一轮 100-300KB 残留到下次 start_elapsed_tracking 才清。
        self.__dict__.pop("_phase_text_chars", None)
        self.__dict__.pop("_phase_reasoning_chars", None)
        self._stream_text_clear(active=False)
        # [E6] 落定数据层清账：残留 "_pend" 固化进正式字段（防持久化/导出路径
        # 读到未拼全文），协议状态机一并复位。
        self._solidify_text_blocks()
        self._proto_state = None

    def _has_active_tools(self) -> bool:
        """是否有仍在执行中的工具（已登记但未完成）。

        dock 状态机的判据：只要还有工具在运行（流式文本已结束但工具结果未全部
        到达，S1 场景），工具区应保持流式坞态（限高内滚、不折叠）；全部完成后
        才归位折叠。
        """
        return not self._tool_call_order.keys() <= self._finished_streaming_ids

    def _will_collapse_tool_section(self) -> bool:
        """本次结束是否会触发工具区折叠过渡（判据与 viewer 侧同源）。

        供折叠过渡窗口用（窗口内高度追踪改走流式口径快跟随）。漏判只是失去
        快跟随、退回旧行为，不会让折叠本身失效。判据：简洁模式 + 非欢迎卡 +
        工具区有内容（已完成工具 id 集合，或正文含 ``<think>`` 协议块）。
        """
        viewer = self.viewer
        if viewer is None:
            return False
        if not getattr(viewer, "_tool_compact_mode", True):
            return False
        if getattr(viewer, "_light_skeleton", False):
            return False
        if getattr(viewer, "_restore_finished_ids", None):
            return True
        return "<think>" in (getattr(viewer, "_markdown_text", "") or "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 宽度同步由外层聊天窗口统一调度，避免卡片自身 resize 再次触发全量重算
        # 浮动按钮组不在布局里，需手工跟随卡片宽度变化重新贴靠时间戳左侧。
        if self.role == "user":
            self._sync_identity_header_width()
        elif self.role == "welcome":
            # tab 条按宽度折行：宽度变化后行数可能变，需重算宿主高度
            # （Qt5 对带 heightForWidth 子布局的 widget 估高偏大，见
            # _sync_welcome_tab_host_height，不能依赖布局自动收敛）
            self._sync_welcome_tab_host_height()

    def _disconnect_all_signals(self):
        """断开 MessageCard 发射的所有信号，打破信号-槽引用环路"""
        signals = [
            self.heightChanged,
            self.groupToggleRequested,
            self.openFileRequested,
            self.branchRequested,
            self.welcomeLayoutChanged,
            self.welcomeModeChanged,
            self.saveChartPngRequested,
            self.deleteRequested,
            self.undoRequested,
            self.actionRequested,
            self.contextActionRequested,
            self.optionSelected,
            self.interventionRequested,
            self.saveFileRequested,
            self.lazyRenderCompleted,
            self.modelLabelClicked,
            self.retryRequested,
        ]
        for sig in signals:
            try:
                if self.receivers(sig):
                    sig.disconnect()
            except (TypeError, RuntimeError):
                pass

    def cleanup(self):
        """
        清理 MessageCard 持有的资源，防止内存泄漏。
        应该在删除卡片前调用，或者在 closeEvent 中自动调用。
        """
        self.__dict__.pop("_preview_target", None)
        # N8：footer provider 健康状态随会话结束/卡片销毁清零
        if hasattr(self, "_view_entries"):
            self._view_entries.clear()
            try:
                self._parent._tool_registry_changed.disconnect(self._refresh_result_views)
            except (AttributeError, RuntimeError, TypeError):
                pass
            del self._view_entries
        if self.role == "user":
            for job in self._thumbnail_jobs:
                job.cancel()
            self._thumbnail_jobs.clear()
            self._attachment_text = self._attachment_segments = None
        if unsubscribe := self.__dict__.pop("_unsubscribe_welcome", None):
            self.destroyed.disconnect(unsubscribe)
            unsubscribe()
            self._welcome_refresh_cb = self._welcome_ctx_provider = None
        self._return_stream_loans()
        self._retrying = self._waiting_active = False
        self._elapsed_start_time = None
        if self._waiting_indicator is not None and not sip.isdeleted(self._waiting_indicator):
            self._waiting_indicator.hide()
        self._cancel_settled_refresh()
        self._set_footer_streaming(False, animate=False)
        for label in self._footer_stat_labels.values():
            if isinstance(label, _FooterStatLabel) and not sip.isdeleted(label):
                label.dismiss()
        self._footer_stats_info.clear()
        self._footer_provider_cost_ema.clear()
        self._footer_provider_slow_streak.clear()
        self._footer_provider_blocked.clear()
        # 停止所有定时器。消息卡会在流式、折叠确认、缩放恢复和复用
        # 多条异步链上同时存活，漏停一条就可能把旧高度写进新卡片。
        timer_names = (
            "_anim_timer",
            "_height_anim",
            "_elapsed_timer",
            "_stream_height_tick",
            "_stream_height_timer",
            "_shrink_timer",
            "_no_anim_release_timer",
            "_streaming_live_timer",
            "_collapse_confirm_timer",
            "_thaw_measure_timer",
            "_live_watch_timer",
            "_live_probe_timer",
            "_geom_poll_timer",
            "_finish_defer_timer",
            "_finish_measure_timer",
            "_v2_tail_settle_timer",
            "_doc_resize_quiet_timer",
            "_page_freeze_timer",
            "_height_debounce_timer",
        )
        for name in timer_names:
            timer = self.__dict__.get(name)
            if isinstance(timer, (QTimer, QVariantAnimation)) and not sip.isdeleted(timer):
                timer.stop()

        # 断开所有信号连接（打破引用环路）
        self._disconnect_all_signals()

        # [方案 4] viewer 回池：cleanup 时优先把 CodeWebViewer 归还复用池。
        # detach 成功自带 self.viewer=None → 下方 viewer 清理分支自然跳过；
        # detach 失败路径（None/流式/user 卡/非 CodeWebViewer/入池拒绝）自然回归
        # 原销毁行为。红线：禁止在 detach 失败路径补 deleteLater——detach 内部
        # 已处理失败分支的销毁，此处补会造成 double free。
        if self.viewer is not None:
            self.detach_viewer()

        # 调用 viewer 的清理方法（先清理后释放引用）
        # 🛡️ viewer 为 sip-deleted wrapper 时 hasattr 会抛 RuntimeError（既有隐患），
        # 这里同时保护方法查找与调用。
        try:
            if hasattr(self.viewer, "cleanup"):
                self.viewer.cleanup()
        except RuntimeError:
            pass
        # [B4-强回收] 防悬挂：MessageCard 清理时同步清零 renderer PID
        self.viewer = None  # 释放 viewer 引用，允许 GC

        # 清理大数据缓存
        self._streaming = False
        self._content_data = self._source_message = self._user_quote = None
        self._pending_welcome_md = self._proto_state = None
        self._interactive_options = []
        self._markdown_text = None  # 大 markdown 文本
        self._last_rendered_html = None  # 大 HTML 字符串
        self._last_rendered_markdown = None  # 可能很大的 markdown
        # 流式卡在落定前回收时也要释放累计原文。
        self._stream_text_clear(active=False)
        self._rendered_code_blocks = []  # 代码块缓存
        self._pending_content = None  # 待渲染内容
        self.reset_tool_progress()
        self._active_thinking_block = None

        # [PERF] preview 期间累积的 viewer 高度目标清理
        self._pending_viewer_height = None
        self._resize_preview_mode = False
        self._resize_preview_height = 0

        # 清理 markdown_cache 如果存在
        if hasattr(self, "_markdown_cache") and self._markdown_cache:
            self._markdown_cache.clear()
            self._markdown_cache = None
        # [M5] 宽度→高度预测缓存：卡销毁后仍被本对象持有，随 cleanup 一并释放
        # （键是宽度 int、值 int，量小但属清理遗漏；读取点 _last_synced_width
        # 为 0 时不写缓存，清空不会影响任何存活路径）。
        self._height_cache.clear()
        self._reset_collapse_guard()
        # [M4-附带] 插件内嵌面板「panel_id → 占高」缓存，cleanup 同样漏清
        # （键值为 str→int，量小；面板已卸载时条目永驻）。
        self._inline_panel_height_cache.clear()
        # [M4-附带] panel 的 parent 是卡内 _assistant_bubble（实测
        # panel.parent() 为 MessageBubble，c.isAncestorOf(panel) 为 True），
        # 卡销毁时 C++ 侧由 Qt 连带销毁（实测卡销毁后 sip.isdeleted(panel)
        # 为 True）；本 dict 只持 Python wrapper，不清则死 wrapper 常驻。
        # 故这里只断引用，不调 deleteLater（避免与卡的销毁链双删）。
        self._inline_panels.clear()
        self._inline_panel_host = None
        self._reply_panels = None

    def closeEvent(self, e):
        self.cleanup()
        super().closeEvent(e)


def resolve_initial_welcome_mode(saved_mode: str, saved_plugin_tab: str, registered_tabs: dict) -> str:
    """解析欢迎卡片初始 mode：上次选中的插件 tab 仍注册时优先，否则回退内置 mode

    - saved_plugin_tab: 配置里记忆的插件 mode_key（插件可能被卸载/停用）
    - registered_tabs: 当前 UIPluginRegistry 已注册的插件 tabs（dict，key 为 mode_key）
    """
    if saved_plugin_tab and saved_plugin_tab in registered_tabs:
        return saved_plugin_tab
    return saved_mode


def create_welcome_card(
    parent=None,
    agent_name: str = "",
    agent_description: str = "",
    recent_sessions: list = None,
    top_by_count: list = None,
    mode: str = "sessions",
    context_provider: Optional[Callable[[], Dict[str, Any]]] = None,
) -> MessageCard:
    """创建欢迎卡片

    Args:
        parent: 父控件
        agent_name: 当前智能体名称
        agent_description: 智能体描述
        recent_sessions: 旧调用兼容参数
        top_by_count: 旧调用兼容参数
        mode: 欢迎卡片模式（sessions / 插件注册 tab）
        context_provider: 窗口上下文提供者（无参回调 → dict）。多窗口隔离：
            渲染插件 tab 时注入当前窗口的 project_root / project_name /
            window_id，避免插件回读全局状态导致多标签页内容串项目。
    """
    # 首页已有狐狸的局部动效，页签过渡由 WelcomeFooter 接管。避免再将整张
    # 首页从透明开始合成，保证窗口首次绘制就能读到问候语。
    card = MessageCard(role="welcome", timestamp="就绪", parent=parent, animate_entry=mode != "sessions")
    # 一次性把数据 + 模式交给卡片：tabs 在 PyQt 层；body 由卡片内部渲染
    card.set_welcome_content(
        recent_sessions=recent_sessions,
        top_by_count=top_by_count,
        mode=mode,
        context_provider=context_provider,
    )
    return card


def _render_welcome_body(
    mode: str,
    recent_sessions: list,
    top_by_count: list,
    window_context: Optional[dict] = None,
) -> str:
    """渲染欢迎卡片 body（不含标题和 tabs）；按 mode 分发

    Args:
        mode: 欢迎卡片模式（sessions / 插件注册 tab）
        recent_sessions: 旧调用兼容参数，首页不展示历史
        top_by_count: 旧调用兼容参数，首页不展示历史
        window_context: 当前窗口的 UI 上下文（project_root / project_name /
            window_id / session_id 等）。多窗口隔离的关键：注入插件 render_func，
            保证每个窗口渲染自己项目的内容，避免插件回读全局状态串项目。

    注意：**不缓存 render_func 结果**。部分插件 tab 是异步采集模式——首次渲染
    返回「加载中」占位，后台采集完成后再次调用 render_func 返回真实图表；
    缓存占位内容会导致数据永远不显示（project-dashboard 踩坑）。
    插件如需缓存应在自己内部做（如 collector 数据缓存），主程序不越俎代庖。
    """
    # 插件注册的欢迎 tab：render_func 返回 HTML 片段，走现有 markdown 管线。
    # 外层 #welcome-plugin-root 是增量刷新的锚点：插件 tab 的数据刷新只换这层
    # innerHTML，问候语与 tab 栏原地保留，避免整页重建的闪动。
    plugin_html = _render_plugin_tab_html(mode, window_context)
    if plugin_html is not None:
        return f'<div id="welcome-plugin-root">{plugin_html}</div>'
    return _EMPTY_WELCOME_HTML


def _render_plugin_tab_html(mode: str, window_context: Optional[dict] = None) -> Optional[str]:
    """插件 tab 的纯 HTML 片段（不含宿主包根）；非插件 mode 返回 None。

    主题与窗口上下文在这里注入：插件 HTML 拿不到 Qt 主题，
    prefers-color-scheme 又跟随 OS 而非 Qt 主题，必须由主程序传入。
    """
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        tab = UIPluginRegistry.get_instance().get_welcome_tabs().get(mode)
        if tab is None:
            return None
        try:
            from ..utils.theme_manager import theme_manager

            is_dark = not theme_manager.is_light_theme()
        except Exception:
            is_dark = False
        ctx = {"is_dark": is_dark}
        if window_context:
            ctx.update(window_context)
        return tab.render_func(ctx) or ""
    except Exception as e:
        logger.warning(f"[_render_plugin_tab_html] 插件 tab 渲染失败 ({mode}): {e}")
        return None
