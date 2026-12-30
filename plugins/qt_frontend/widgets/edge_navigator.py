"""可嵌入插件视口的刻度导航与预览卡。"""

from bisect import bisect_left
from dataclasses import dataclass
from typing import cast

from loguru import logger
from PyQt5.QtCore import (
    QAbstractAnimation,
    QEvent,
    QPoint,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtBoundSignal,
    pyqtSignal,
)
from PyQt5.QtGui import QColor, QCursor, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PyQt5.QtWidgets import QAbstractButton, QAbstractScrollArea, QApplication, QDialog, QWidget

from ..utils.color_parse import parse_color
from ..utils.design_tokens import Animations, Colors
from ..utils.motion import retarget
from ..utils.appearance import get_unified_font
from .composer_buttons import HoverMotion


@dataclass(frozen=True, slots=True)
class _EdgeItem:
    key: str
    title: str
    excerpt: str = ""

    def __post_init__(self):
        if not all(isinstance(field, str) for field in (self.key, self.title, self.excerpt)):
            raise TypeError("刻度条目的 key、title 和 excerpt 必须为字符串")


# 祖先链上绝大多数事件是重绘、布局通知或输入，避免每次都跨 PyQt 查询多组枚举。
_LAYER_EVENTS = frozenset(
    (
        QEvent.WindowActivate,
        QEvent.WindowDeactivate,
        QEvent.WindowStateChange,
        QEvent.Resize,
        QEvent.Move,
        QEvent.Show,
        QEvent.ParentChange,
        QEvent.Hide,
    )
)

_RAIL_WIDTH = 44
_PITCH = 12
_PAD = 5
_WINDOW_FLAGS = (
    Qt.WindowFlags(Qt.WindowType.Tool)
    | Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.NoDropShadowWindowHint
    | Qt.WindowType.WindowDoesNotAcceptFocus
)


class _Surface(QWidget):
    """无焦点原生浮层，保持在聊天内嵌网页之上。"""

    def __init__(self, nav):
        if nav.native_overlay:
            super().__init__(nav.window(), _WINDOW_FLAGS)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        else:
            super().__init__(nav.layer_parent)
        self.nav = nav
        nav.destroyed.connect(self.deleteLater)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, a0):
        self.nav.leave_timer.stop()

    def leaveEvent(self, a0):
        self.nav.enter_timer.stop()
        if self.nav.opened and not self.nav.keyboard:
            self.nav.leave_timer.start()


class _Rail(_Surface):
    def paintEvent(self, a0):
        nav = self.nav
        painter = QPainter(self)
        # Windows 层叠窗口的零透明像素会穿透，刻度之间也要能命中。
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        reading_slot = nav.slot_for_row(nav.reading)
        dirty = a0.rect() if a0 is not None else self.rect()
        first = max(0, (dirty.top() - _PAD) // _PITCH)
        stop = min(nav.count_visible(), (dirty.bottom() - _PAD) // _PITCH + 1)
        max_length = max(1, self.width() - 5)
        color = QColor(nav.ink)
        last = nav.count_visible() - 1
        for slot in range(first, stop):
            distance = abs(slot - nav.lens)
            emphasis = (1 - distance / 4) ** 1.5 * nav.progress if distance < 4 else 0.0
            reading = slot == reading_slot
            major = last >= 9 and (slot % 5 == 0 or slot == last)
            base = 16 if reading else 11 if major else 6
            length = min(base + (30 - base) * emphasis, max_length)
            ink = QColor(nav.accent) if reading or emphasis >= 0.75 else color
            alpha = 208 if reading else 104 if major else 65
            ink.setAlpha(round(alpha + (249 - alpha) * emphasis**2))
            painter.setBrush(ink)
            y = _PAD + (slot + 0.5) * _PITCH
            painter.drawRoundedRect(QRectF(0, y - 1.1, length, 2.2), 0.5, 0.5)
            if nav.bookmark_in_slot(slot) is not None:
                painter.setBrush(nav.accent)
                painter.drawEllipse(QRectF(2 + length, y - 1.25, 2.5, 2.5))

    def row_at(self, pos):
        slot = min(self.nav.count_visible() - 1, max(0, (pos.y() - _PAD) // _PITCH))
        return self.nav.row_for_slot(slot)

    def _cursor_position(self):
        """当前真实光标位置；测试可替换为合成事件的坐标。"""
        return self.nav._cursor_position()

    def _point(self, pos, *, source="move"):
        nav = self.nav
        if not nav.rows or not self.rect().contains(pos):
            return
        nav._set_keyboard(False)
        nav.select(self.row_at(pos))
        if not nav.opened and not nav.enter_timer.isActive():
            logger.debug(
                f"[EdgeNavigator] hover source={source} pos={pos.x()},{pos.y()} "
                f"cursor={self._cursor_position().x()},{self._cursor_position().y()} "
                f"rail={self.mapToGlobal(QPoint()).x()},{self.mapToGlobal(QPoint()).y()} "
                f"{self.width()}x{self.height()}"
            )
            nav.enter_timer.start()

    def enterEvent(self, a0):
        # 手动展开只认真实鼠标移动：切标签页/窗口提升时浮层在静止光标下重新
        # 显示，AppKit 会补发进入事件，光标位置在条内但用户根本没要悬停。
        super().enterEvent(a0)

    def mouseMoveEvent(self, a0):
        if a0 is None:
            return
        event = a0
        pos = event.pos()
        cursor = self._cursor_position()
        # 切标签页/窗口提升时 AppKit 会给浮层补发过期的移动事件，坐标并不在
        # 真实光标处（半屏外也能收到）。对不上就丢弃，只认真实指针移动。
        if (self.mapToGlobal(pos) - cursor).manhattanLength() > 1:
            return
        # 光标位置未变也说明事件是补发的：真移动必然产生位移。
        last = self.nav._last_cursor
        if last is not None and (cursor - last).manhattanLength() <= 1:
            return
        self.nav._last_cursor = QPoint(cursor)
        self._point(pos, source="move")

    def mousePressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.button() == Qt.MouseButton.LeftButton:
            if not self.nav.rows:
                return
            row = self.row_at(event.pos())
            logger.debug(
                f"[EdgeNavigator] click pos={event.pos().x()},{event.pos().y()} row={row} "
                f"rows={len(self.nav.rows)} slots={self.nav.count_visible()} "
                f"opened={self.nav.opened} progress={self.nav.progress:.2f} rail={self.width()}x{self.height()}"
            )
            # 消费点击：默认实现 ignore 会把事件继续冒泡给主窗口
            event.accept()
            self.nav.choose(row, mouse=True)
            return
        super().mousePressEvent(event)

    def wheelEvent(self, a0):
        if a0 is None:
            return
        event = a0
        nav = self.nav
        if not nav.rows:
            return
        nav.browse_group(event, self.row_at(event.pos()))


class _BookmarkButton(QAbstractButton):
    def __init__(self, preview: "_Preview"):
        super().__init__(preview)
        self.nav = preview.nav
        self.setFixedSize(26, 26)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName("书签")
        self.setToolTip("切换书签")
        self._hover = HoverMotion(self)
        self._level = 0.0
        self._fill = QVariantAnimation(self)
        self._fill.valueChanged.connect(self._set_level)

    def _set_level(self, value):
        self._level = value
        self.update()

    def set_marked(self, marked, *, animate=False):
        self.setChecked(marked)
        target = float(marked)
        if not animate or not self.isVisible():
            self._fill.stop()
            self._set_level(target)
        elif not retarget(
            self._fill,
            self._level,
            target,
            duration=Animations.HOVER_MS,
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
        ):
            self._set_level(target)

    def hideEvent(self, event):
        self.set_marked(self.isChecked())
        super().hideEvent(event)

    def paintEvent(self, e):
        nav = self.nav
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setOpacity(nav.progress)
        if self._hover.progress or self.isDown():
            tint = QColor(nav.accent)
            tint.setAlpha(round(22 * self._hover.progress) + (16 if self.isDown() else 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawRoundedRect(QRectF(0, 0, 26, 26), 7, 7)
        path = QPainterPath()
        path.moveTo(7.5, 8)
        path.quadTo(7.5, 6, 9.5, 6)
        path.lineTo(16.5, 6)
        path.quadTo(18.5, 6, 18.5, 8)
        path.lineTo(18.5, 20)
        path.lineTo(13, 17)
        path.lineTo(7.5, 20)
        path.closeSubpath()
        painter.setPen(QPen(nav.accent if self.isChecked() else nav.secondary, 1.4))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        if self._level:
            # 从下往上填色。点击立即更新真实状态，浏览到另一条时不重播。
            painter.setClipRect(QRectF(6, 20 - 14 * self._level, 14, 15))
            painter.fillPath(path, nav.accent)


class _Preview(_Surface):
    _wrap = (
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere
    )

    def __init__(self, nav):
        super().__init__(nav)
        self.bookmark = _BookmarkButton(self)
        self.bookmark.clicked.connect(nav.toggle_bookmark)
        self.layout_key = None
        self.title = self.body = ""
        self._card_image = None
        self._body_cache = {}
        self.scrub_rect = QRect()
        self._scrubbing = False
        self._group_key = None

    def prepare(self, row, width, max_height):
        nav = self.nav
        key = (id(row), width, max_height, nav.count_visible())
        if key == self.layout_key:
            return
        self.layout_key = key
        self._card_image = None
        fm = QFontMetrics(nav.font())
        title_metrics = QFontMetrics(nav.title_font)
        self.title_height = max(26, title_metrics.height())
        self.title = title_metrics.elidedText(row.title, Qt.TextElideMode.ElideRight, max(0, width - 64))
        group_key = (nav.slot_for_row(nav.current), width, max_height, nav.count_visible())
        if group_key != self._group_key:
            self._prepare_group(width, max_height)
            self._group_key = group_key
        if self.caption_height:
            self.caption = f"{self._prefix}{nav.current + 1}{self._suffix}"
        # 预览最多三行，限制插件提供的任意长正文进入 Qt 排版的长度。
        excerpt = row.excerpt
        body = excerpt[:1024] + "…" if len(excerpt) > 1024 else excerpt
        limit = min(fm.height() + 2 * fm.lineSpacing(), max_height - self.title_height - self.caption_height - 38)
        # 只留最近几条裁切后的文本和高度，拖动往返无需反复二分排版，也不缓存整页图片。
        key = (body, width, limit, nav.font().key(), self.logicalDpiY())
        if key not in self._body_cache:
            if len(self._body_cache) >= 12:
                del self._body_cache[next(iter(self._body_cache))]
            self._body_cache[key] = self._fit_body(fm, body, width, limit)
        self.body, body_height = self._body_cache[key]
        height = 32 + self.title_height + self.caption_height + (4 + body_height if self.body else 0)
        # 固定组内轨道的屏幕位置，短答与长答交替时仍可在原处滚轮微调。
        self.resize(width, min(max_height, height))
        self.anchor_height = self.height()
        if self.scrub_rect.isValid():
            self.anchor_height = min(max_height, 36 + self.title_height + self.caption_height + max(0, limit))
        self.bookmark.move(width - 42, 15)
        self.bookmark.set_marked(row.key in nav.bookmarks)
        self.setAccessibleName(row.title)
        self.setAccessibleDescription(self.body)

    def _prepare_group(self, width, max_height):
        nav = self.nav
        start, end = nav.slot_bounds(nav.slot_for_row(nav.current))
        self.scrub_rect = QRect()
        self.caption = ""
        self.caption_height = 0
        if end - start <= 1:
            return
        fm = QFontMetrics(nav.caption_font)
        available = max_height - self.title_height - 38
        line = fm.height() + 3
        if available < line:
            return
        self.caption_height = line
        hint = f"滚轮逐{nav.item_unit}浏览"
        # 窄卡优先保留可拖动区域，放不下两个端点数字时只显示轮号。
        track_height = max(22, line)
        if end - start >= 8 and width >= 128 and available >= line + track_height + 4:
            self.scrub_rect = QRect(18, 19 + self.title_height + line, width - 36, track_height)
            inset = 29 + max(fm.horizontalAdvance(str(start + 1)), fm.horizontalAdvance(str(end)))
            self.track_labels = width >= 2 * inset + 80
            if not self.track_labels:
                inset = 24
            self.track_left, self.track_right = inset, width - inset - 1
            self.caption_height += track_height + 4
            hint = "拖动或滚轮细选"
        # 同一分组用末项预留宽度，拖过十进制位数边界时提示不闪动。
        total = len(nav.rows)
        suffix = f" / {total} {nav.item_unit}"
        for prefix, tail in (("第 ", f"{suffix}  ·  {hint}"), ("第 ", suffix), ("", f"/{total}"), ("", "")):
            self._prefix, self._suffix = prefix, tail
            if fm.horizontalAdvance(f"{prefix}{end}{tail}") <= width - 36:
                break

    def _fit_body(self, fm, body, width, limit):
        if not body or limit < fm.height():
            return "", 0
        bounds = QRect(0, 0, max(1, width - 36), 10000)

        def height(text):
            return fm.boundingRect(bounds, self._wrap, text).height()

        full = height(body)
        if full <= limit:
            return body, full
        lo, hi = 0, len(body)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if height(body[:mid] + "…") <= limit:
                lo = mid
            else:
                hi = mid - 1
        body = body[:lo].rstrip() + "…"
        return body, height(body)

    def paintEvent(self, a0):
        nav = self.nav
        # 缓存当前卡片的高 DPI 栅格。移动和透明度动画只合成这一张图。
        dpr = self.devicePixelRatioF()
        if self._card_image is None or self._card_image.devicePixelRatioF() != dpr:
            image = QPixmap(round(self.width() * dpr), round(self.height() * dpr))
            image.setDevicePixelRatio(dpr)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            self._paint_card(painter)
            painter.end()
            self._card_image = image
        painter = QPainter(self)
        painter.setOpacity(nav.progress)
        painter.drawPixmap(0, 0, self._card_image)

    def _paint_card(self, painter):
        nav = self.nav
        painter.setRenderHint(QPainter.Antialiasing)
        card = QRectF(self.rect()).adjusted(6.5, 4.5, -6.5, -8.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 4))
        for spread in range(5, 0, -1):
            painter.drawRoundedRect(card.adjusted(-spread, 2 - spread, spread, 2 + spread), 13 + spread, 13 + spread)
        painter.setPen(nav.border)
        painter.setBrush(nav.background)
        painter.drawRoundedRect(card, 13, 13)
        painter.setPen(nav.ink)
        painter.setFont(nav.title_font)
        painter.drawText(QRect(18, 15, self.width() - 64, self.title_height), Qt.AlignmentFlag.AlignVCenter, self.title)
        painter.setPen(nav.secondary)
        y = 19 + self.title_height
        if self.caption:
            painter.setFont(nav.caption_font)
            fm = QFontMetrics(nav.caption_font)
            caption = fm.elidedText(self.caption, Qt.TextElideMode.ElideRight, self.width() - 36)
            painter.drawText(QRect(18, y, self.width() - 36, fm.height() + 3), Qt.AlignmentFlag.AlignVCenter, caption)
        if self.scrub_rect.isValid():
            painter.save()
            self._paint_track(painter)
            painter.restore()
        painter.setFont(nav.font())
        painter.drawText(QRect(18, y + self.caption_height, self.width() - 36, self.height()), self._wrap, self.body)

    def _paint_track(self, painter):
        nav = self.nav
        start, end = nav.slot_bounds(nav.slot_for_row(nav.current))
        left, right = self.track_left, self.track_right
        y = self.scrub_rect.center().y()
        x = left + round((right - left) * (nav.current - start) / (end - start - 1))
        if self.track_labels:
            painter.drawText(self.scrub_rect, Qt.AlignLeft | Qt.AlignVCenter, str(start + 1))
            painter.drawText(self.scrub_rect, Qt.AlignRight | Qt.AlignVCenter, str(end))
        painter.setPen(Qt.PenStyle.NoPen)
        muted = QColor(nav.secondary)
        muted.setAlpha(60)
        painter.setBrush(muted)
        painter.drawRoundedRect(QRectF(left, y - 1.5, right - left, 3), 1.5, 1.5)
        painter.setBrush(nav.accent)
        painter.drawRoundedRect(QRectF(left, y - 1.5, x - left, 3), 1.5, 1.5)
        painter.drawEllipse(QPoint(x, y), 5, 5)

    def _scrub(self, x):
        start, end = self.nav.slot_bounds(self.nav.slot_for_row(self.nav.current))
        span = self.track_right - self.track_left
        offset = min(span, max(0, x - self.track_left))
        self.nav.select(start + round(offset * (end - start - 1) / span))

    def wheelEvent(self, event):
        if self.nav.opened and self.nav.rows:
            self.nav.browse_group(event, self.nav.current)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.nav.opened:
            if self.scrub_rect.contains(event.pos()):
                self._scrubbing = True
                self._scrub(event.x())
            else:
                self.nav.choose(self.nav.current, mouse=True)

    def mouseMoveEvent(self, event):
        if self._scrubbing and self.scrub_rect.isValid() and self.nav.opened:
            self._scrub(event.x())

    def mouseReleaseEvent(self, event):
        if self._scrubbing and event.button() == Qt.MouseButton.LeftButton:
            self._scrubbing = False
            if self.scrub_rect.isValid() and self.nav.opened:
                self._scrub(event.x())

    def hideEvent(self, event):
        self._scrubbing = False


class EdgeNavigator(QWidget):
    """附着在视口左侧的刻度导航，按可用高度分组，悬停可预览和收藏条目。"""

    itemActivated = pyqtSignal(int)
    bookmarkToggled = pyqtSignal(str, bool)
    _keep_open_on_mouse_activation = False

    def __init__(self, viewport, *, native_overlay=False, item_unit="项", accessible_name="条目刻度"):
        super().__init__(viewport)
        self.viewport = viewport
        self._top_inset = self._bottom_inset = 0
        self.native_overlay = native_overlay
        self.item_unit = item_unit
        self.rows = []
        self._slot_marks: list[int | None] = []
        self.marked_rows: list[int] = []
        self.current = self.reading = 0
        self.progress = self.lens = self.wheel_remainder = 0.0
        self.opened = self.keyboard = False
        self.surface = self.preview = None
        self._last_cursor = QCursor.pos()
        self.bookmarks = set()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(accessible_name)
        self.setAccessibleDescription("回车展开，方向键逐条选择，PageUp 和 PageDown 切换分组，B 切换书签")
        self.resize(1, 1)
        self.enter_timer = self._delay_timer(65)
        self.leave_timer = self._delay_timer(150)
        # macOS 子窗口之间移动时 leave 事件可能丢失，悬停展开期间靠轮询兜底。
        self.pointer_timer = self._delay_timer(150)
        self.pointer_timer.setSingleShot(False)
        self.pointer_timer.timeout.connect(self._check_pointer)
        # 通知滑入、移走未必引起焦点变化；仅在本会话显示刻度期间检查弹层。
        self._popup_region = QRegion()
        self._layout_timer = self._delay_timer(0)
        self._layout_timer.timeout.connect(self._sync)
        self.occlusion_timer = self._delay_timer(300)
        self.occlusion_timer.setSingleShot(False)
        self.occlusion_timer.timeout.connect(self._recheck_occlusion)
        self.enter_timer.timeout.connect(self.expand)
        self.leave_timer.timeout.connect(self._leave)
        self.anim = QVariantAnimation(self)
        self.anim.valueChanged.connect(self._frame)
        self.track = QVariantAnimation(self)
        self.track.valueChanged.connect(self._track_frame)
        self._ancestors = []
        # macOS 原生拖动循环内由 AppKit 带着子窗口移动，Qt 不再逐帧重定位。
        self._mac_layers = {}
        self._mac_overlay = bool(native_overlay) and QGuiApplication.platformName() == "cocoa"
        self._watch_ancestors()
        self.refresh_style()
        self.hide()
        app = QApplication.instance()
        if native_overlay and isinstance(app, QApplication):
            app.focusChanged.connect(self._on_app_focus_changed)

    def _delay_timer(self, interval):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(interval)
        return timer

    def _watch_ancestors(self):
        for widget in self._ancestors:
            widget.removeEventFilter(self)
        self._ancestors = []
        widget = self.viewport
        while widget is not None:
            widget.installEventFilter(self)
            self._ancestors.append(widget)
            widget = widget.parentWidget() if self.native_overlay else None
        self.panel = self._anchor_panel()
        # QListView 等会物理移动 viewport 的所有子控件。用其同级浮层锚定可视区域。
        area = self.viewport.parentWidget()
        self.layer_parent = (
            area if isinstance(area, QAbstractScrollArea) and area.viewport() is self.viewport else self.viewport
        )

    def _anchor_panel(self):
        return self.viewport

    def refresh_style(self):
        self.setFont(get_unified_font(11))
        self.title_font = get_unified_font(11, bold=True)
        self.caption_font = get_unified_font(9)
        self.background = parse_color(Colors.CARD_BG.format(alpha=255))
        self.ink = parse_color(Colors.TEXT_PRIMARY)
        self.accent = parse_color(Colors.TEXT_ACCENT)
        self.secondary = parse_color(Colors.TEXT_SECONDARY)
        self.border = parse_color(Colors.DIVIDER_COLOR)
        if self.preview:
            self.preview.layout_key = self.preview._group_key = None
        self._sync()

    refresh_theme = refresh_style

    def set_items(self, items):
        """替换插件条目；key、title 为字符串，excerpt 可省略。"""
        rows = [_EdgeItem(**item) for item in items]
        if len({row.key for row in rows}) != len(rows):
            raise ValueError("刻度条目的 key 必须唯一")
        self._set_rows(rows)

    def _set_rows(self, previews, *, reset=False):
        if reset or not previews:
            self.collapse(immediate=True)
            self.current = self.reading = 0
            self.lens = self.wheel_remainder = 0.0
        self.rows = previews
        self._index_bookmarks()
        self.reading = min(self.reading, max(0, len(previews) - 1))
        self.current = min(self.current, max(0, len(previews) - 1))
        if previews and self.surface is None:
            self.surface = _Rail(self)
            self.surface.setAccessibleName(self.accessibleName())
            self.preview = _Preview(self)
        if self.preview:
            self.preview.layout_key = self.preview._group_key = None
            self.preview._body_cache.clear()
            self.preview._card_image = None
        self._sync_lens()
        self.setVisible(bool(previews))
        self._sync()

    def set_bookmarks(self, keys):
        self.bookmarks = set(keys)
        self._index_bookmarks()
        if self.rows and self.preview and self.surface:
            self.preview.bookmark.set_marked(self.rows[self.current].key in self.bookmarks)
            self.surface.update()

    def toggle_bookmark(self):
        if self.opened and self.rows and self.preview and self.surface:
            key = self.rows[self.current].key
            self.bookmarks.symmetric_difference_update({key})
            self._index_bookmarks()
            checked = key in self.bookmarks
            self.preview.bookmark.set_marked(checked, animate=True)
            slot = self.slot_for_row(self.current)
            self.surface.update(0, _PAD + slot * _PITCH, self.surface.width(), _PITCH)
            cast(pyqtBoundSignal, self.bookmarkToggled).emit(key, checked)

    def _index_bookmarks(self):
        self.marked_rows = [i for i, row in enumerate(self.rows) if row.key in self.bookmarks] if self.bookmarks else []
        self._refresh_slots()

    def set_viewport_insets(self, top, bottom):
        """滚动区有悬浮控件时，刻度和预览均限制在可阅读范围。"""
        self._top_inset, self._bottom_inset = top, bottom
        if self.isVisible() and self.rows:
            self._refresh_slots()
            self._sync_lens()
            self._layout_timer.start(0)

    def _available_height(self):
        return max(0, self.viewport.height() - self._top_inset - self._bottom_inset)

    def _refresh_slots(self):
        # 每格只记首个书签。几何或书签变化时计算一次，绘制和命中不再反复读取视口高度。
        capacity = max(1, (self._available_height() * 2 // 3 - 2 * _PAD) // _PITCH)
        count = min(len(self.rows), capacity)
        self._slot_marks = [None] * count
        if self.marked_rows:
            for slot in range(count):
                start, end = self.slot_bounds(slot)
                pos = bisect_left(self.marked_rows, start)
                if pos < len(self.marked_rows) and self.marked_rows[pos] < end:
                    self._slot_marks[slot] = self.marked_rows[pos]

    def bookmark_in_slot(self, slot):
        return self._slot_marks[slot]

    def count_visible(self):
        return len(self._slot_marks)

    def slot_for_row(self, row):
        return row * len(self._slot_marks) // len(self.rows) if self.rows else 0

    def slot_bounds(self, slot):
        count = self.count_visible()
        n = len(self.rows)
        return (slot * n + count - 1) // count, ((slot + 1) * n + count - 1) // count

    def row_for_slot(self, slot):
        if (self.opened or self.enter_timer.isActive()) and self.slot_for_row(self.current) == slot:
            return self.current
        marked = self.bookmark_in_slot(slot)
        if marked is not None:
            return marked
        start, end = self.slot_bounds(slot)
        return end - 1 if end == len(self.rows) else start

    def browse_group(self, event, row):
        slot = self.slot_for_row(row)
        if self.slot_for_row(self.current) != slot or event.phase() == Qt.ScrollPhase.ScrollBegin:
            self.wheel_remainder = 0.0
        self.wheel_remainder += event.pixelDelta().y() / _PITCH or event.angleDelta().y() / 120
        steps = int(self.wheel_remainder)
        self.wheel_remainder -= steps
        start, end = self.slot_bounds(slot)
        self.select(max(start, min(end - 1, row - steps)))
        self.expand()
        event.accept()

    def _sync_lens(self):
        self.track.stop()
        self.lens = float(self.slot_for_row(self.current))

    def set_reading(self, row):
        if 0 <= row < len(self.rows) and self.reading != row:
            old_slot = self.slot_for_row(self.reading)
            self.reading = row
            if not self.opened and not self.enter_timer.isActive() and self.progress == 0:
                self._follow_reading()
            slot = self.slot_for_row(row)
            if slot != old_slot and self.surface:
                for changed in (old_slot, slot):
                    self.surface.update(0, _PAD + changed * _PITCH, self.surface.width(), _PITCH)

    def _follow_reading(self):
        self.current = self.reading
        self._sync_lens()

    def select(self, row):
        if not 0 <= row < len(self.rows):
            return
        target = float(self.slot_for_row(row))
        tracking_target = self.track.state() == QAbstractAnimation.State.Running and self.track.endValue() == target
        if tracking_target or (self.lens == target and self.track.state() != QAbstractAnimation.State.Running):
            if self.current != row:
                # 组内拖动只换预览内容，纵向刻度和跟随动画保持原样。
                self.current = row
                self._sync(preview_only=True)
            return
        self.current = row
        if not retarget(
            self.track,
            self.lens,
            target,
            epsilon=0.01,
            duration=Animations.HOVER_MS if self.progress else 0,
            curve=Animations.EASE_HOVER,
        ):
            self.lens = target
        self._sync()

    def _visible_popup_region(self) -> QRegion:
        """收集实际弹层的屏幕范围，供侧栏动画复用。"""
        from ..qt.info_bar import InfoBar

        owner = self.window()
        region = QRegion()
        for parent in self._ancestors:
            # InfoBar 与遮罩对话框是窗口内控件，通常直接挂在主窗或会话页上。
            for widget in parent.findChildren((InfoBar, QDialog), options=Qt.FindChildOption.FindDirectChildrenOnly):
                if widget.isVisible() and not widget.isWindow():
                    region |= QRegion(QRect(widget.mapToGlobal(QPoint()), widget.size()))

        active = (QApplication.activeModalWidget(), QApplication.activePopupWidget(), QApplication.activeWindow())
        for popup in QApplication.topLevelWidgets():
            kind = popup.windowType()
            if not popup.isVisible() or popup in (owner, self.surface, self.preview):
                continue
            if kind not in (Qt.WindowType.Dialog, Qt.WindowType.Popup, Qt.WindowType.ToolTip) and not (
                kind == Qt.WindowType.Tool and popup in active
            ):
                continue
            parent = popup.parentWidget()
            if popup in active or (parent is not None and parent.window() is owner):
                region |= QRegion(popup.frameGeometry())
        return region

    def _on_app_focus_changed(self, _old, _new):
        if self.occlusion_timer.isActive():
            self._recheck_occlusion()

    def _recheck_occlusion(self):
        region = self._visible_popup_region()
        if region != self._popup_region:
            self._popup_region = region
            self._sync()

    def _rail_origin(self, height):
        if self.native_overlay:
            x = self.panel.mapToGlobal(QPoint()).x()
            y = self.viewport.mapToGlobal(QPoint()).y()
            origin = QPoint(x, y)
        else:
            origin = self.viewport.mapTo(self.layer_parent, QPoint())
        return origin + QPoint(0, self._top_inset + (self._available_height() - height) // 2)

    def _set_layer_visible(self, widget, visible):
        widget.setVisible(visible)
        if not self._mac_overlay:
            return
        # AppKit 挂接子窗口时会将它显示出来，刻度和预览必须各自按显隐挂接。
        try:
            if not visible:
                layer = self._mac_layers.pop(widget, None)
                if layer is not None and (owner := layer.parentWindow()) is not None:
                    owner.removeChildWindow_(layer)
                return
            if widget in self._mac_layers:
                return
            from AppKit import NSWindowAbove
            from qframelesswindow.utils.mac_utils import getNSWindow

            owner = getNSWindow(self.window().winId())
            layer = getNSWindow(widget.winId())
            if owner is not None and layer is not None:
                if layer.parentWindow() != owner:
                    owner.addChildWindow_ordered_(layer, NSWindowAbove)
                self._mac_layers[widget] = layer
        except Exception:
            logger.warning("[EdgeNavigator] macOS 子窗口显隐同步失败", exc_info=True)

    def move_native_layers(self, offset: QPoint) -> None:
        # 拖动只移动当前可见的窗口，避免在系统移动循环内刷新预览内容或改变显隐。
        if not self.native_overlay or self.surface is None or not self.surface.isVisible():
            return
        self.surface.move(self._rail_origin(self.surface.height()) + offset)
        if self.preview is not None and self.preview.isVisible():
            self._move_preview()

    def _sync(self, *, preview_only=False):
        if self.surface is None or self.preview is None:
            return
        # macOS 拖动循环内 AppKit 已同步移动子窗口；此时 Qt 的全局坐标可能滞后，
        # 重定位会把刻度拉回旧位置，等拖动结束后的防抖 _sync 再校正。
        if self._mac_layers:
            from ..utils import window_drag_state as _wds

            if _wds.any_window_dragging:
                return
        if preview_only and self.preview.isVisible() and not self._layout_timer.isActive():
            self._sync_preview(self.preview.width(), self._available_height())
            return
        window = self.window()
        self._layout_timer.stop()
        if not self.isVisible() or not self.rows or window is None or not window.isVisible() or window.isMinimized():
            self.occlusion_timer.stop()
            self._popup_region = QRegion()
            self._set_layer_visible(self.surface, False)
            self._set_layer_visible(self.preview, False)
            return
        if self.native_overlay and not self.occlusion_timer.isActive():
            self._popup_region = self._visible_popup_region()
            self.occlusion_timer.start()
        bounds = self.viewport.rect()
        bounds.setHeight(self._available_height())
        height = min(bounds.height(), 2 * _PAD + self.count_visible() * _PITCH)
        origin = self._rail_origin(height)
        left = origin.x() - self.viewport.mapToGlobal(QPoint()).x() if self.native_overlay else 0
        # 只使用面板已有留白；窄屏热区收为细条，悬停后在原位浮出。
        idle_width = min(_RAIL_WIDTH, max(12, -left))
        width = min(bounds.width(), round(idle_width + (_RAIL_WIDTH - idle_width) * self.progress))
        self.surface.setGeometry(origin.x(), origin.y(), width, height)
        if self._popup_region.intersects(self.surface.geometry()):
            self._set_layer_visible(self.surface, False)
        else:
            self._set_layer_visible(self.surface, True)
            self.surface.update()
        width = min(374, bounds.width() - left - _RAIL_WIDTH)
        if self.progress <= 0 or width < 84 or bounds.height() < 58:
            self._set_layer_visible(self.preview, False)
            return
        self._sync_preview(width, bounds.height())

    def _sync_preview(self, width, max_height):
        if self.preview is None:
            return
        self.preview.prepare(self.rows[self.current], width, max_height)
        self._move_preview()
        if self._popup_region.intersects(self.preview.geometry()):
            self._set_layer_visible(self.preview, False)
            return
        self._set_layer_visible(self.preview, True)
        self.preview.update()
        self.preview.bookmark.update()

    def _move_preview(self):
        if self.surface is None or self.preview is None:
            return
        rail = self.surface.geometry()
        viewport_height = self._available_height()
        top = (viewport_height - rail.height()) // 2
        height = self.preview.anchor_height
        y = round(top + _PAD + (self.lens + 0.5) * _PITCH - height / 2)
        y = max(0, min(y, viewport_height - height))
        self.preview.move(rail.right() + 1, rail.top() - top + y)

    def _track_frame(self, value):
        previous = self.lens
        self.lens = float(value)
        if not self.surface or not self.surface.isVisible():
            return
        # 光标只影响前后四格，预览内容已在选中条目变化时准备好。
        first = max(0, int(min(previous, self.lens)) - 4)
        last = int(max(previous, self.lens)) + 4
        self.surface.update(0, _PAD + first * _PITCH, self.surface.width(), (last - first + 1) * _PITCH)
        if self.preview and self.preview.isVisible():
            self._move_preview()

    def _frame(self, value):
        self.progress = float(value)
        self._sync()

    def _settled(self):
        if not self.opened and not self.enter_timer.isActive():
            self._follow_reading()
            self._sync()

    def _slide(self, target):
        duration = Animations.ENTER_MS if target else Animations.EXIT_MS
        if not retarget(
            self.anim,
            self.progress,
            target,
            epsilon=1 / 255,
            duration=round(duration * abs(target - self.progress)),
            curve=Animations.EASE_ENTER if target else Animations.EASE_EXIT,
            on_finished=self._settled,
        ):
            self._frame(target)
            self._settled()

    def _set_keyboard(self, keyboard):
        self.keyboard = keyboard
        if keyboard:
            self.pointer_timer.stop()
        elif self.opened and not self.pointer_timer.isActive():
            self.pointer_timer.start()

    def expand(self, keyboard=False):
        window = self.window()
        if self.rows and self.isVisible() and window is not None and not window.isMinimized():
            self.leave_timer.stop()
            if self.opened:
                self._set_keyboard(keyboard)
            else:
                # 最后一道闸：非键盘展开时，真实光标必须落在刻度条或预览卡上。
                # 切标签页/窗口提升会让 AppKit 补发伪造的进入或移动事件，仅靠
                # 事件坐标会半屏外弹出预览。
                if not keyboard and not self._pointer_over_layers():
                    logger.debug(
                        f"[EdgeNavigator] expand rejected cursor={self._cursor_position().x()},{self._cursor_position().y()} "
                        f"rail={self.surface.mapToGlobal(QPoint()).x()},{self.surface.mapToGlobal(QPoint()).y()} "
                        f"{self.surface.width()}x{self.surface.height()}"
                    )
                    return
                self.opened = True
                logger.debug(
                    f"[EdgeNavigator] expand keyboard={keyboard} "
                    f"cursor={self._cursor_position().x()},{self._cursor_position().y()} "
                    f"rail={self.surface.mapToGlobal(QPoint()).x()},{self.surface.mapToGlobal(QPoint()).y()} "
                    f"{self.surface.width()}x{self.surface.height()} active={self.window() is not None and self.window().isActiveWindow()}"
                )
                self._set_keyboard(keyboard)
                self._slide(1.0)

    def collapse(self, immediate=False):
        self.enter_timer.stop()
        self.leave_timer.stop()
        self.pointer_timer.stop()
        self.keyboard = False
        self.opened = False
        if immediate:
            self.track.stop()
            self.anim.stop()
            self._frame(0.0)
        elif self.progress or self.anim.state() == QAbstractAnimation.State.Running:
            self._slide(0.0)

    def _check_pointer(self):
        # 鼠标移开的最后一手：不依赖浮层收到 leave 事件（macOS 原生拖拽/
        # 子窗口切换会丢），直接看处理时刻光标是否还在条或预览卡上。
        if not self.opened or self.keyboard:
            return
        self._leave()

    def _cursor_position(self):
        """当前真实光标位置；测试可替换成合成事件坐标。"""
        return QCursor.pos()

    def _pointer_over_layers(self):
        cursor = self._cursor_position()
        return any(
            w and w.isVisible() and QRect(w.mapToGlobal(QPoint()), w.size()).contains(cursor)
            for w in (self.surface, self.preview)
        )

    def _leave(self):
        # ⚠️ geometry() 是父窗口坐标，QCursor.pos() 是全局坐标：两者直接比较时
        # 只有主窗口恰好在屏幕 (0,0) 才成立，其余情况恒判「在外部」而提前收起。
        if self.preview and self.preview._scrubbing:
            return
        if not self._pointer_over_layers():
            self.collapse()

    def choose(self, idx, *, mouse=False):
        if 0 <= idx < len(self.rows):
            logger.debug(f"[EdgeNavigator] choose row={idx} rows={len(self.rows)}")
            if not (mouse and self._keep_open_on_mouse_activation):
                self.collapse()
            cast(pyqtBoundSignal, self.itemActivated).emit(idx)
        else:
            logger.warning(f"[EdgeNavigator] choose ignored row={idx} rows={len(self.rows)}")

    def keyPressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if self.opened:
                self.choose(self.current)
            else:
                self.select(self.reading)
                self.expand(keyboard=True)
        elif key == Qt.Key.Key_Escape:
            self.collapse()
        elif self.opened and key == Qt.Key.Key_B:
            self.toggle_bookmark()
        elif self.opened and key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            self._set_keyboard(True)
            self.leave_timer.stop()
            slot = self.slot_for_row(self.current)
            target = slot + (1 if key == Qt.Key.Key_PageDown else -1)
            if 0 <= target < self.count_visible():
                start, end = self.slot_bounds(target)
                offset = self.current - self.slot_bounds(slot)[0]
                self.select(min(start + offset, end - 1))
        elif self.opened and key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End):
            self._set_keyboard(True)
            self.leave_timer.stop()
            destinations: dict[int, int] = {
                Qt.Key.Key_Up: self.current - 1,
                Qt.Key.Key_Down: self.current + 1,
                Qt.Key.Key_Home: 0,
                Qt.Key.Key_End: len(self.rows) - 1,
            }
            self.select(destinations[key])
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, a0):
        if self.keyboard:
            self.collapse()
        super().focusOutEvent(a0)

    def showEvent(self, a0):
        self._refresh_slots()
        self._sync_lens()
        self._sync()

    def hideEvent(self, a0):
        if not hasattr(self, "enter_timer"):
            return
        self.collapse(immediate=True)
        if self.surface and self.preview:
            self._set_layer_visible(self.preview, False)
            self._set_layer_visible(self.surface, False)

    def eventFilter(self, a0, a1):
        if a1 is None or not hasattr(self, "surface"):
            return False
        obj, event = a0, a1
        typ = event.type()
        if typ not in _LAYER_EVENTS:
            return False
        if typ in (QEvent.Type.WindowActivate, QEvent.Type.WindowDeactivate) and obj is self.window():
            # 弹窗抢到激活 → 收起；弹窗关闭/主窗口重新激活 → 恢复刻度。
            if self.occlusion_timer.isActive():
                self._recheck_occlusion()
        if typ == QEvent.Type.WindowStateChange and isinstance(obj, QWidget) and obj.isMinimized():
            self.collapse(immediate=True)
        elif typ in (QEvent.Type.Resize, QEvent.Type.Move):
            if self.isVisible() and self.rows:
                if typ == QEvent.Type.Resize and obj is self.viewport:
                    self._refresh_slots()
                    self._sync_lens()
                # 分隔条移动会同时调整多层祖先，定位只需读取本轮最终几何。
                # macOS 拖动窗口时 AppKit 已同步移动子窗口，拖动中不逐帧重定位，
                # 停下后再做一次几何校正。
                if typ == QEvent.Type.Move and self._mac_layers and isinstance(obj, QWidget) and obj.isWindow():
                    self._layout_timer.start(120)
                else:
                    self._layout_timer.start(0)
        elif typ in (QEvent.Type.WindowStateChange, QEvent.Type.Show):
            self._sync()
        elif typ == QEvent.Type.ParentChange:
            self._watch_ancestors()
            parent = self.window() if self.native_overlay else self.layer_parent
            if self.surface and self.preview and self.surface.parentWidget() is not parent:
                for layer in (self.surface, self.preview):
                    self._set_layer_visible(layer, False)
                    if self.native_overlay:
                        layer.setParent(parent, _WINDOW_FLAGS)
                    else:
                        layer.setParent(parent)
            self._sync()
        elif typ == QEvent.Type.Hide and self.surface and self.preview:
            self._set_layer_visible(self.preview, False)
            self._set_layer_visible(self.surface, False)
        return False
