# -*- coding: utf-8 -*-
"""agent_trace.TurnListWidget — 中央条目表格（对齐 Chrome DevTools Network）。

与旧版（纯 label + 时长两列）的差异：

- **多列表格**：``Name | Type | Size | Time | Waterfall`` —— 与浏览器 Network
  面板同构（Name/Status/Type/Size/Time/Waterfall）。
- **Waterfall 列**：每行内嵌迷你甘特条，比例与顶部时间线共用同一 ``(t0, t1)``。
- **列头可点击排序**：Size / Time / Type / Name（再点一次反向，第三次回到
  时间序）。
- **滚动条用主程序统一样式**（``get_unified_scrollbar_style``），不再用默认
  系统滚动条。
- 颜色一律走 :class:`ThemePalette`（QColor 已解析 rgba）—— 修深色主题下
  次级文字变黑的历史 bug。
- **tail 增量化**：``set_tail`` 只增删尾部 in-flight 行，主列表 items 不重建
  → 不会滚动跳顶/闪烁。
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from PyQt5.QtCore import QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from drifox_zero.sdk import install_fast_wheel
from PyQt5.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .trace_models import (
    EntryKind,
    ThemePalette,
    TraceRecord,
    format_duration,
    format_tokens,
    kind_color,
    with_alpha,
)

# 类型过滤 chips（label 与 kind）。key="error" 按失败状态筛（不是按类型），
# 单独处理：工具报错散落在长列表里，没有这个入口只能靠肉眼扫红色状态点。
FILTER_CHIPS = (
    ("all", "全部", None),
    ("system", "系统", EntryKind.SYSTEM),
    ("user", "用户", EntryKind.USER),
    ("context", "钩子", EntryKind.CONTEXT),
    ("assistant", "助手", EntryKind.ASSISTANT),
    ("tool", "工具", EntryKind.TOOL),
)

# 列定义：(key, 标题, 默认宽, 对齐)
# 列宽按「紧凑优先」：Time 列已并入 Waterfall（条 + 右侧占用时长），
# Size 列换成更短的 Tokens（占用）。
_COLUMNS = (
    ("name", "消息", 0, Qt.AlignLeft),  # 0 = 自适应
    ("type", "角色", 78, Qt.AlignLeft),  # 实际宽由 set_type_width 按最长标签实测
    ("tokens", "Tokens", 58, Qt.AlignRight),
    ("waterfall", "时间分布", 150, Qt.AlignLeft),
)
_PAD_L = 15
_PAD_R = 12
_HEADER_H = 30
_FILTER_H = 45


class _Columns:
    """列宽计算器 — 表头与行 delegate 共用，保证像素级对齐。"""

    def __init__(self) -> None:
        self.fixed = {k: w for k, _t, w, _a in _COLUMNS if w}
        self.min_waterfall = 120

    def set_type_width(self, width: int) -> None:
        """Type 列宽按最长类型标签（ASSISTANT）实测，杜绝文字被裁。"""
        self.fixed["type"] = max(64, width)

    def name_w(self, total_w: int) -> int:
        rest = sum(self.fixed.values())
        return max(120, total_w - _PAD_L - _PAD_R - rest)

    def waterfall_w(self, total_w: int) -> int:
        w = self.fixed["waterfall"]
        spare = total_w - (_PAD_L + _PAD_R + sum(v for k, v in self.fixed.items() if k != "waterfall") + 120)
        if spare < w:
            return max(self.min_waterfall, spare)
        return w

    def rect_of(self, key: str, total_w: int, y: int, h: int) -> QRect:
        x = _PAD_L
        for k, _t, _w, _a in _COLUMNS:
            w = self.name_w(total_w) if k == "name" else (self.waterfall_w(total_w) if k == "waterfall" else self.fixed[k])
            if k == key:
                return QRect(x, y, w, h)
            x += w
        return QRect(x, y, 0, h)


class _HeaderWidget(QFrame):
    """可点击排序的列头（Network 面板风格：底边线 + 排序箭头）。"""

    sortChanged = pyqtSignal(str, bool)  # (column_key, descending)

    _ORDER = ("name", "type", "tokens", "waterfall")

    def __init__(self, cols: _Columns, parent: QWidget = None) -> None:
        super().__init__(parent)
        self._cols = cols
        self._pal = ThemePalette()
        self._base_px = 13
        self._sort_key: Optional[str] = None
        self._desc = False
        self.setFixedHeight(_HEADER_H)
        self.setCursor(Qt.ArrowCursor)

    def set_palette(self, pal: ThemePalette, base_px: int) -> None:
        self._pal = pal
        self._base_px = base_px
        # Type 列宽按最长标签实测（ASSISTANT），否则徽章文字会被裁掉
        f = QFont(pal.font_family)
        f.setPixelSize(max(9, base_px - 2))
        f.setBold(True)
        fm = QFontMetrics(f)
        self._cols.set_type_width(fm.horizontalAdvance("ASSISTANT") + 18)
        self._cols.fixed["tokens"] = max(60, fm.horizontalAdvance("≈999.9K") + 16)
        self.update()

    def set_sort(self, key: Optional[str], desc: bool) -> None:
        self._sort_key, self._desc = key, desc
        self.update()

    def _font(self, bold: bool = False) -> QFont:
        """列头用**系统 UI 字体**（不是等宽）：与主程序界面同一套字。"""
        f = QFont(self._pal.font_family)
        f.setPixelSize(max(9, self._base_px - 2))
        f.setBold(bold)
        return f

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.TextAntialiasing, True)
            p.setFont(self._font())
            total = self.width()
            for key, title, _w, align in _COLUMNS:
                if key == "waterfall":
                    w = self._cols.waterfall_w(total)
                elif key == "name":
                    w = self._cols.name_w(total)
                else:
                    w = self._cols.fixed[key]
                x = _PAD_L
                for k2, _t2, _w2, _a2 in _COLUMNS:
                    if k2 == key:
                        break
                    x += (
                        self._cols.name_w(total)
                        if k2 == "name"
                        else (self._cols.waterfall_w(total) if k2 == "waterfall" else self._cols.fixed[k2])
                    )
                rect = QRect(x, 0, w, self.height())
                active = self._sort_key == key
                p.setPen(QColor(self._pal.accent if active else self._pal.text_muted))
                label = title
                if active:
                    label = f"{title} {'▼' if self._desc else '▲'}"
                if key in self._ORDER and key != self._sort_key:
                    p.setPen(QColor(self._pal.text_muted))
                p.drawText(rect.adjusted(0, 0, -6 if align == Qt.AlignRight else 0, 0), align | Qt.AlignVCenter, label)
            p.setPen(QPen(self._pal.line_at(30), 1))
            p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        finally:
            p.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        total = self.width()
        x = _PAD_L
        for key, _t, _w, _a in _COLUMNS:
            w = (
                self._cols.name_w(total)
                if key == "name"
                else (self._cols.waterfall_w(total) if key == "waterfall" else self._cols.fixed[key])
            )
            if key in self._ORDER and x <= event.pos().x() < x + w:
                if self._sort_key == key:
                    if self._desc:
                        self._sort_key, self._desc = None, False  # 第三次 → 回到时间序
                    else:
                        self._desc = True
                else:
                    self._sort_key, self._desc = key, key in ("tokens", "waterfall")
                self.sortChanged.emit(self._sort_key or "index", self._desc)
                self.update()
                return
            x += w
        super().mousePressEvent(event)


class _RowDelegate(QStyledItemDelegate):
    """自绘一行 entry（状态点 + Name + Type 徽章 + Size + Time + Waterfall）。"""

    def __init__(self, cols: _Columns, parent: QWidget = None) -> None:
        super().__init__(parent)
        self._cols = cols
        self._pal = ThemePalette()
        self._base_px = 13
        self._bounds = (0.0, 1.0)
        self._search_text = ""

    # ── 配置 ──

    def set_search(self, text: str) -> None:
        """注入当前搜索词 → 命中片段高亮（不参与过滤，只影响绘制）。"""
        self._search_text = (text or "").strip().lower()

    def small_font(self) -> QFont:
        """徽章字体（与 paint 内的 ``small_font`` 同源，供命中区几何复用）。"""
        return self._font(-2, bold=True)

    def set_palette(self, pal: ThemePalette, base_px: int) -> None:
        self._pal = pal
        self._base_px = max(10, min(24, base_px))

    def set_bounds(self, t0: float, t1: float) -> None:
        self._bounds = (t0, t1 if t1 > t0 else t0 + 1.0)

    @property
    def row_h(self) -> int:
        return max(40, 2 * self._base_px + 16)

    def _font(self, delta_px: int = 0, bold: bool = False) -> QFont:
        """正文用**系统 UI 字体**（Name 列 / 类型徽章 / Turn 徽章）。"""
        f = QFont(self._pal.font_family)
        f.setPixelSize(max(9, self._base_px + delta_px))
        f.setBold(bold)
        return f

    def _num_font(self, delta_px: int = 0, bold: bool = False) -> QFont:
        """数字列（Size / Time / Waterfall）用等宽，保证右对齐时列位对齐。"""
        f = QFont(self._pal.mono_family)
        f.setStyleHint(QFont.Monospace)
        f.setPixelSize(max(9, self._base_px + delta_px))
        f.setBold(bold)
        return f

    # ── 绘制 ──

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        # 宽度必须返回 0：行宽由 QListView 静态布局给出（恒=视口宽）。
        # 若返回 option.rect.width()，contents 宽会回流成下次 sizeHint 的输入，
        # 形成正反馈自锁——窗口变窄后行宽冻结在旧值，横向滚动条出现且拖动时
        # 内容不随 option.rect.x() 平移（表现为「滚动无作用」）。
        return QSize(0, self.row_h)

    def helpEvent(self, event, view, option, index) -> bool:  # noqa: N802
        """tooltip 懒生成：item 不再预存 tooltip 字符串，悬停时现拼一次。

        ``_make_item`` 逐条 ``setToolTip`` 会在长会话全量重建时构造上万次
        多行字符串（实测约占 item 构造成本四成），改到悬停时才生成。
        """
        rec: Optional[TraceRecord] = index.data(Qt.UserRole)
        if rec is None:
            return super().helpEvent(event, view, option, index)
        QToolTip.showText(
            event.globalPos(),
            f"{rec.kind.label} · {rec.label}\n"
            f"{rec.absolute_time} · {format_duration(rec.duration_ms)} · {rec.tokens} tok\n"
            f"{rec.source}",
            view,
        )
        return True

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        rec: Optional[TraceRecord] = index.data(Qt.UserRole)
        if rec is None:
            return

        rect = option.rect
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        pal = self._pal
        cols = self._cols

        painter.save()
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.TextAntialiasing, True)

            # 行背景
            if selected:
                painter.fillRect(rect, with_alpha(pal.accent, 36))
                painter.fillRect(QRect(rect.x(), rect.y() + 8, 3, rect.height() - 16), pal.accent)
            elif hovered:
                painter.fillRect(rect, pal.line_at(12))

            main_font = self._font()
            small_font = self._font(-2, bold=True)  # 徽章：小号加粗 UI 字体
            num_font = self._num_font(-1)
            color = pal.danger if rec.is_error else kind_color(rec.kind)

            # ── Name 列 ──
            name_rect = cols.rect_of("name", rect.width(), rect.y(), rect.height())
            x = name_rect.x()
            badge_rect = _turn_badge_geometry(rec, rect.y(), rect.height(), _PAD_L, small_font)
            if badge_rect is not None:
                painter.setPen(Qt.NoPen)
                painter.setBrush(with_alpha(pal.accent, 26))
                painter.drawRoundedRect(QRectF(badge_rect), 4, 4)
                painter.setPen(pal.text_secondary)
                painter.setFont(small_font)
                painter.drawText(badge_rect, Qt.AlignCenter, f"T{rec.turn_no}")
                x = badge_rect.right() + 7

            # 第一行读内容，第二行定位时间与来源。工具名保留作标题，入参作副标题。
            preview = rec.preview.replace("\n", " ").strip()
            heading = rec.label if rec.kind in (EntryKind.TOOL, EntryKind.CONTEXT) else preview or rec.label
            secondary = preview if rec.kind in (EntryKind.TOOL, EntryKind.CONTEXT) else rec.meta.get("model", "")
            subline = "  ·  ".join(part for part in (rec.absolute_time if rec.start_ts else "", secondary) if part)
            avail = max(20, name_rect.right() - x - 8)
            mid = rect.y() + rect.height() // 2
            title_rect = QRect(x, rect.y() + 3, avail, rect.height() // 2)
            painter.setFont(main_font)
            painter.setPen(pal.text)
            fm = QFontMetrics(main_font)
            self._paint_search_highlight(painter, fm, title_rect, heading)
            painter.drawText(title_rect, Qt.AlignVCenter, fm.elidedText(heading, Qt.ElideRight, avail))
            subfont = self._font(-2)
            painter.setFont(subfont)
            painter.setPen(pal.text_muted)
            painter.drawText(QRect(x, mid, avail, rect.height() // 2 - 2), Qt.AlignVCenter,
                             QFontMetrics(subfont).elidedText(subline, Qt.ElideRight, avail))

            # ── Type 列：类型徽章 ──
            type_rect = cols.rect_of("type", rect.width(), rect.y(), rect.height())
            painter.setFont(small_font)
            bfm = QFontMetrics(small_font)
            bw = min(type_rect.width() - 6, bfm.horizontalAdvance(rec.kind.label) + 14)
            badge = QRect(type_rect.x(), rect.y() + (rect.height() - 17) // 2, bw, 17)
            painter.setPen(Qt.NoPen)
            painter.setBrush(with_alpha(color, 42))
            painter.drawRoundedRect(QRectF(badge), 3, 3)
            painter.setPen(color if pal.is_dark else color.darker(175))
            painter.drawText(badge, Qt.AlignCenter, rec.kind.label)

            # ── Tokens 列（占用）──
            tk_rect = cols.rect_of("tokens", rect.width(), rect.y(), rect.height())
            painter.setFont(num_font)
            painter.setPen(QColor(pal.text_muted))
            tokens = rec.tokens
            token_label = format_tokens(tokens) if tokens else "—"
            if tokens and not rec.meta.get("tokens_exact"):
                token_label = f"≈{token_label}"
            painter.drawText(tk_rect.adjusted(0, 0, -8, 0), Qt.AlignVCenter | Qt.AlignRight, token_label)

            # ── Waterfall 列（条 + 右侧占用时长；点列头按时间排序）──
            wf_rect = cols.rect_of("waterfall", rect.width(), rect.y(), rect.height())
            self._paint_waterfall(painter, rec, wf_rect, color)

            # 行分隔线
            painter.setPen(QPen(pal.line_at(16), 1))
            painter.drawLine(rect.x() + 3, rect.bottom(), rect.right(), rect.bottom())
        finally:
            painter.restore()

    def _paint_search_highlight(self, painter: QPainter, fm: QFontMetrics, rect: QRect, text: str) -> None:
        """在文字下方画命中片段的高亮底（搜索框非空时才画）。

        只高亮可见区内的第一处命中：一行里多处命中时全画会让预览看起来像
        荧光板；用户需要的是「这条为什么被搜出来」，一处足够定位。
        """
        needle = self._search_text
        if not needle or not text:
            return
        pos = text.lower().find(needle)
        if pos < 0:
            return
        x0 = rect.x() + fm.horizontalAdvance(text[:pos])
        x1 = x0 + fm.horizontalAdvance(text[pos : pos + len(needle)])
        if x1 <= rect.x() or x0 >= rect.right():
            return
        x0, x1 = max(x0, rect.x()), min(x1, rect.right())
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(with_alpha(QColor(self._pal.accent), 60))
        y = rect.y() + (rect.height() - fm.height()) // 2
        painter.drawRoundedRect(QRectF(x0 - 1, y + 1, max(2, x1 - x0 + 2), max(6, fm.height() - 3)), 2, 2)
        painter.restore()

    def _paint_waterfall(self, painter: QPainter, rec: TraceRecord, rect: QRect, color: QColor) -> None:
        """行内迷你甘特条 + 右侧占用时长（Time 列已并入本列）。

        条带用 **span（占用区间）** 而不是 end_ts：瞬时消息 end=0，用 end 会让
        所有条塌成最小宽度的碎点；数字同样显示 span_ms，与条宽一致。
        """
        pal = self._pal
        t0, t1 = self._bounds
        span = max(1e-6, t1 - t0)
        track_y = rect.y() + (rect.height() - 10) // 2
        label_w = 64  # 右侧占用时长文字位
        track_w = max(30, rect.width() - label_w - 8)
        painter.setPen(Qt.NoPen)
        painter.setBrush(pal.track)
        painter.drawRoundedRect(QRectF(rect.x(), track_y, track_w, 10), 3, 3)

        # 右侧时长文字（错误红 / 进行中金 / 完成暗）
        painter.setFont(self._num_font(-2))
        painter.setPen(QColor(pal.danger if rec.is_error else (pal.warning if rec.is_pending else pal.text_muted)))
        painter.drawText(
            QRect(rect.x() + track_w + 8, rect.y(), label_w, rect.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            format_duration(rec.duration_ms) if rec.duration_ms > 0 else "—",
        )

        if rec.start_ts <= 0:
            return
        s = rec.start_ts
        e = max(rec.span_end_ts, s)
        a = max(0.0, min(1.0, (s - t0) / span))
        b = max(0.0, min(1.0, (e - t0) / span))
        x0 = rect.x() + a * track_w
        w = (b - a) * track_w
        # 瞬时事件（同秒注入，span=0）→ 画成 3px 竖线标记，而不是最小条带
        painter.setBrush(with_alpha(color, 150) if rec.is_pending else with_alpha(color, 215))
        painter.drawRoundedRect(QRectF(x0, track_y, max(3.0, w), 10), 2 if w > 3 else 1, 2 if w > 3 else 1)
        if rec.is_pending:  # 未完成：条尾渐隐，视觉上"还在跑"
            painter.setBrush(with_alpha(color, 70))
            painter.drawRoundedRect(QRectF(x0 + w, track_y, min(8, rect.x() + track_w - x0 - w), 10), 2, 2)


def _copy(text: str) -> None:
    """复制到系统剪贴板（空文本不动作，避免清掉用户剪贴板里的东西）。"""
    if not text:
        return
    from PyQt5.QtWidgets import QApplication

    cb = QApplication.clipboard()
    if cb is not None:
        cb.setText(str(text))


def _content_key(rec: TraceRecord) -> str:
    """身份二次确认用的内容指纹（label + 预览前缀）。

    只用于「同一条记录」的判定，不做唯一性约束：同名的两次工具调用可能指纹
    相同，调用方会在多命中时放弃恢复。预览本身会被截断到 140 字符，这里再
    收紧到 120，避免尾部差异（timing/状态）影响指纹稳定性。
    """
    return f"{rec.label}\x00{(rec.preview or '')[:120]}"

def _turn_badge_geometry(rec: TraceRecord, row_y: int, row_h: int, pad_l: int, font: QFont) -> Optional[QRect]:
    """行首 ``T{n}`` 徽章的命中矩形（绘制与点击共用，保证像素级一致）。

    只有带 ``turn_start`` 且 ``turn_no > 0`` 的行才有徽章（与 delegate 绘制条件
    同源）；其余返回 None。x 依次是：左边距 → 6px 状态点 → 8px 间距。
    """
    if not rec.meta.get("turn_start") or rec.turn_no <= 0:
        return None
    fm = QFontMetrics(font)
    tw = fm.horizontalAdvance(f"T{rec.turn_no}") + 10
    h = min(row_h - 4, fm.height() + 2)
    return QRect(pad_l, row_y + (row_h - h) // 2, tw, h)


class TurnListWidget(QWidget):
    """中央表格：可排序列头 + QListWidget 条目（+ in-flight 尾巴）。"""

    recordSelected = pyqtSignal(int)  # record 索引（visible_records 空间）
    # 用户点掉「时间区间」chip → 卡片同步清掉时间线上的选区
    timeRangeCleared = pyqtSignal()
    searchCleared = pyqtSignal()
    # 当前筛选结果里的失败条数（底部统计栏加「N 失败」用）
    errorCountChanged = pyqtSignal(int)
    # Esc 且本无筛选 → 向上冒泡给卡片（收起详情面板）
    cleared = pyqtSignal()
    # 「从这里分支」→ 卡片转发给主程序（参数为列表行号）
    branchRequested = pyqtSignal(int)
    # 轮次过滤变化（0 = 清除）→ 卡片把泳道图聚焦到该轮
    turnFilterChanged = pyqtSignal(int)

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self._records: List[TraceRecord] = []
        self._tail: List[TraceRecord] = []
        self._visible_map: List[int] = []  # 可见行 → record 索引
        self._selected_rec_idx: Optional[int] = None
        self._filter_kind: Optional[EntryKind] = None
        self._search_text: str = ""
        self._time_range: Optional[Tuple[float, float]] = None  # 时间线拖选出的区间
        self._turn_filter: int = 0  # >0 = 只看该轮（点 list 中的 Turn 分隔线）
        self._error_only: bool = False  # 只看失败条目
        self._error_count: int = 0  # 当前筛选结果里的失败数
        # 用户是否主动上滚离开底部；贴底时新消息自动跟随滚到底部，离底时保留阅读位置。
        self._stick_to_bottom: bool = True
        self._bounds = (0.0, 1.0)  # 会话时间边界（算区间相对秒数用）
        self._sort_key = "index"
        self._sort_desc = False
        self._pal = ThemePalette()
        self._base_px = 13
        self._cols = _Columns()
        self._build_ui()

    # ──────────────────── 搭建 ────────────────────

    def _build_ui(self) -> None:
        self.setObjectName("traceList")
        self.setAttribute(Qt.WA_StyledBackground)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 6)
        outer.setSpacing(0)

        # ① 类型过滤条（时间线下方、列表上方 —— 顶栏只留搜索/视图/操作）
        self._filter_bar = self._build_filter_bar()
        outer.addWidget(self._filter_bar)

        # ② 可排序列表头
        self._header = _HeaderWidget(self._cols, self)
        self._header.sortChanged.connect(self._on_sort_changed)
        outer.addWidget(self._header)

        self._delegate = _RowDelegate(self._cols, self)
        self._list = QListWidget(self)
        self._list.setItemDelegate(self._delegate)
        self._list.setUniformItemSizes(True)
        self._list.setSelectionMode(QListWidget.SingleSelection)
        self._list.setFrameShape(QFrame.NoFrame)
        self._list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        # 列为自适应压缩设计（对齐 Chrome DevTools Network：窄时省略/裁剪，
        # 无横向滚动概念）——显式关掉横向滚动条，防 sizeHint 回归再引入横滚。
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list.verticalScrollBar().valueChanged.connect(self._on_vscroll_value_changed)
        self._list.currentRowChanged.connect(self._on_current_row_changed)
        # 右键复制菜单（Name / 入参 / 结果 / tool_call_id）
        self._list.setContextMenuPolicy(Qt.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._on_context_menu)
        install_fast_wheel(self._list)  # 平滑滚动（与主程序同款引擎）
        outer.addWidget(self._list, 1)

        # 空态提示（无脚本运行时）
        self._empty_label = _EmptyHint(self._list)
        self._empty_label.reset.clicked.connect(self._clear_filters)
        self._empty_label.hide()

    def _build_filter_bar(self) -> QWidget:
        """类型过滤 chips + 结果计数（独占一行，放在时间线与列表之间）。"""
        bar = QFrame(self)
        bar.setFixedHeight(_FILTER_H)
        bar.setObjectName("agentTraceFilterBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 0, 12, 0)
        lay.setSpacing(4)
        self._chip_group = QButtonGroup(bar)
        self._chip_group.setExclusive(True)
        for key, label, kind in FILTER_CHIPS:
            btn = QPushButton(label, bar)
            btn.setCheckable(True)
            btn.setFixedHeight(24)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(key == "all")
            if key == "all":
                self._all_chip = btn
            btn.clicked.connect(lambda _=False, k=kind: self.set_filter_kind(k))
            self._chip_group.addButton(btn)
            lay.addWidget(btn)

        # 时间线拖选出的区间 chip（默认隐藏，点它清除时间过滤）
        self._range_chip = QPushButton(bar)
        self._range_chip.setObjectName("agentTraceRangeChip")
        self._range_chip.setFixedHeight(24)
        self._range_chip.setCursor(Qt.PointingHandCursor)
        self._range_chip.setToolTip("点击清除时间区间过滤")
        self._range_chip.clicked.connect(self._on_range_chip_clicked)
        self._range_chip.hide()
        lay.addWidget(self._range_chip)

        # Turn chip（点列表分隔线/时间线选中某一轮时出现，点它清除）
        self._turn_chip = QPushButton(bar)
        self._turn_chip.setObjectName("agentTraceRangeChip")
        self._turn_chip.setFixedHeight(24)
        self._turn_chip.setCursor(Qt.PointingHandCursor)
        self._turn_chip.setToolTip("点击清除轮次过滤")
        self._turn_chip.clicked.connect(self._on_turn_chip_clicked)
        self._turn_chip.hide()
        lay.addWidget(self._turn_chip)

        # 错误 chip（默认隐藏，只在当前筛选结果里有失败时出现；点它只看失败）
        self._error_chip = QPushButton("失败", bar)
        self._error_chip.setObjectName("agentTraceErrorChip")
        self._error_chip.setCheckable(True)
        self._error_chip.setFixedHeight(24)
        self._error_chip.setCursor(Qt.PointingHandCursor)
        self._error_chip.setToolTip("只看失败的条目")
        self._error_chip.toggled.connect(self._on_error_chip_toggled)
        self._error_chip.hide()
        lay.addWidget(self._error_chip)

        lay.addStretch(1)
        self._count_label = QLabel(bar)
        lay.addWidget(self._count_label)
        return bar

    # ──────────────────── 公开 API ────────────────────

    def set_records(self, records: List[TraceRecord]) -> None:
        self._records = list(records)
        self._refilter()
        # 全量重置（首次打开/切会话）后定位到最新记录，别让面板停在顶部的 System Prompt。
        self._stick_to_bottom = True
        self.scroll_to_bottom()

    def _on_vscroll_value_changed(self, value: int) -> None:
        bar = self._list.verticalScrollBar()
        self._stick_to_bottom = value >= bar.maximum() - 4

    def maybe_follow_latest(self) -> None:
        """用户处在底部附近时自动跟随追加的新记录（对齐 DevTools Network 默认行为）。"""
        if self._stick_to_bottom:
            self.scroll_to_bottom()

    def append_records(self, records: List[TraceRecord]) -> None:
        base = len(self._records)
        self._records.extend(records)
        self._append_if_visible(list(range(base, len(self._records))))
        if any(rec.is_error for rec in records):
            self._update_error_chip()

    def update_records(self, start: int, records: List[TraceRecord]) -> None:
        end = start + len(records)
        before = self._records[start:end]
        self._records[start:end] = records
        if self._sort_key != "index" or any(self._match(a) != self._match(b) for a, b in zip(before, records)):
            self._refilter()
            return
        for row, idx in enumerate(self._visible_map):
            if start <= idx < end:
                self._list.item(row).setData(Qt.UserRole, self._records[idx])
        if any(a.is_error != b.is_error for a, b in zip(before, records)):
            self._update_error_chip()

    def set_tail(self, tail: List[TraceRecord]) -> None:
        """增量化：只调整尾部 in-flight 行，主列表 items 不动、滚动不跳。"""
        old_tail = self._tail
        self._tail = list(tail)
        old_n, new_n = len(old_tail), len(self._tail)
        if new_n < old_n:
            for _ in range(old_n - new_n):
                if self._list.count() > len(self._visible_map):
                    self._list.takeItem(self._list.count() - 1)
        for i, rec in enumerate(self._tail):
            row = len(self._visible_map) + i
            if row < self._list.count():
                item = self._list.item(row)
                if item is not None:
                    item.setData(Qt.UserRole, rec)
            else:
                item = QListWidgetItem()
                item.setData(Qt.UserRole, rec)
                item.setFlags(Qt.NoItemFlags)
                item.setSizeHint(QSize(0, self._delegate.row_h))
                self._list.addItem(item)
        self._update_empty()
        self._list.viewport().update()

    def set_search(self, text: str) -> None:
        query = (text or "").strip().lower()
        if query == self._search_text:
            return
        self._search_text = query
        self._delegate.set_search(self._search_text)  # 命中片段高亮（只影响绘制）
        self._refilter()

    def set_filter_kind(self, kind: Optional[EntryKind]) -> None:
        self._filter_kind = kind
        self._refilter()

    # ──────────────────── 时间区间过滤（时间线拖选）────────────────────

    def set_time_range(self, t0: Optional[float], t1: Optional[float]) -> None:
        """只保留与 [t0, t1] **有重叠**的条目；传 None 清除过滤。"""
        if t0 is None or t1 is None:
            self._time_range = None
        else:
            self._time_range = (min(t0, t1), max(t0, t1))
        self._update_range_chip()
        self._refilter()

    def clear_time_range(self) -> None:
        """外部（时间线空白单击）清除过滤 —— 不回发 timeRangeCleared，避免回环。

        ⚠️ 幂等短路：本就无选区时直接返回。``_pull_records`` 每次全量推送都
        会调到这里，而不短路会在长会话下白白多跑一次全量 ``_refilter``
        （实测 1.8 万条 ≈ 220ms，占切换路径一半耗时）。
        """
        if self._time_range is None:
            return
        self._time_range = None
        self._update_range_chip()
        self._refilter()

    def _on_range_chip_clicked(self) -> None:
        self._time_range = None
        self._update_range_chip()
        self._refilter()
        self.timeRangeCleared.emit()

    def _on_turn_chip_clicked(self) -> None:
        self.set_turn_filter(0)

    def _on_error_chip_toggled(self, checked: bool) -> None:
        self._error_only = bool(checked)
        self._refilter()

    # ──────────────────── 轮次 / 失败过滤 ────────────────────

    def set_turn_filter(self, turn_no: int) -> None:
        """只看某一轮（0 = 清除）。点列表 Turn 分隔线 / 详情标题的 Turn 徽章触发。"""
        turn_no = int(turn_no or 0)
        if turn_no == self._turn_filter:
            return
        self._turn_filter = turn_no
        self._update_turn_chip()
        self._refilter()
        self.turnFilterChanged.emit(turn_no)

    def _update_turn_chip(self) -> None:
        if self._turn_filter <= 0:
            self._turn_chip.hide()
            return
        self._turn_chip.setText(f"Turn {self._turn_filter}  ✕")
        self._turn_chip.show()

    @property
    def error_count(self) -> int:
        """当前筛选结果里的失败条数。"""
        return self._error_count

    def _update_error_chip(self) -> None:
        """失败 chip 只在有失败时出现（无误报少一个常驻控件）；文案带计数。"""
        n = sum(1 for r in self._records if r.is_error)
        self._error_count = n
        if n <= 0:
            if self._error_only:
                self._error_only = False
                self._error_chip.blockSignals(True)
                self._error_chip.setChecked(False)
                self._error_chip.blockSignals(False)
            self._error_chip.hide()
        else:
            self._error_chip.setText(f"失败 {n}")
            self._error_chip.show()
        self.errorCountChanged.emit(n)

    def _update_range_chip(self) -> None:
        rng = self._time_range
        if rng is None:
            self._range_chip.hide()
            return
        base = self._bounds[0] if self._bounds[0] > 0 else 0.0
        a = max(0.0, rng[0] - base)
        b = max(0.0, rng[1] - base)
        self._range_chip.setText(f"{a:.1f}s – {b:.1f}s  ✕")
        self._range_chip.show()

    def set_bounds(self, t0: float, t1: float) -> None:
        """注入时间边界（与顶部时间线共用比例）→ Waterfall 列 + 区间 chip 文案。"""
        self._bounds = (t0, t1)
        self._delegate.set_bounds(t0, t1)
        self._update_range_chip()
        self._list.viewport().update()

    def repaint_pending(self) -> None:
        """心跳重绘（pending 行时长实时计算）。"""
        self._list.viewport().update()

    def scroll_to_bottom(self) -> None:
        """跟随最新条目（对齐 Network 面板的 auto-scroll）。"""
        self._stick_to_bottom = True
        bar = self._list.verticalScrollBar()
        bar.setValue(bar.maximum())

    def clear_selection(self) -> None:
        self._selected_rec_idx = None
        self._list.setCurrentRow(-1)

    @property
    def selected_record_idx(self) -> Optional[int]:
        return self._selected_rec_idx

    def selected_identity(self) -> Optional[Tuple[EntryKind, int, str]]:
        """当前选中记录的稳定身份 ``(kind, msg_index, 内容指纹)``。

        全量重置后不能按索引找回：reset 的索引空间是重新投影出来的，压缩 /
        截断 / 头部改写都会让同一条消息整体前移。``meta["msg_index"]`` 是
        messages 里的绝对序号，只要消息位置没动就找得回来；内容指纹用于确认
        「这个序号现在还是不是同一条」，并给整体前移的场景做兜底。
        """
        rec = self._selected_record()
        if rec is None:
            return None
        mi = rec.meta.get("msg_index")
        if not isinstance(mi, int):
            return None
        return (rec.kind, mi, _content_key(rec))

    def index_of_identity(self, ident: Optional[Tuple[EntryKind, int, str]]) -> Optional[int]:
        """把身份键换回当前 ``_records`` 索引（找不到返回 None）。

        两步：序号 + 内容双命中（最可信）；否则按内容指纹唯一命中（上下文
        压缩把前面的消息换成 summary，序号整体前移）。多条内容相同则不认，
        宁可收起详情也不能显示成另一条。
        """
        if ident is None:
            return None
        kind, mi, key = ident
        for i, rec in enumerate(self._records):
            if rec.kind == kind and rec.meta.get("msg_index") == mi and _content_key(rec) == key:
                return i
        hits = [i for i, rec in enumerate(self._records) if rec.kind == kind and _content_key(rec) == key]
        return hits[0] if len(hits) == 1 else None

    def clear(self) -> None:
        self._records = []
        self._tail = []
        self._visible_map = []
        self._selected_rec_idx = None
        self._turn_filter = 0
        self._error_only = False
        self._update_turn_chip()
        self._list.clear()
        self._update_empty()

    def select_record(self, idx: int) -> bool:
        """选中指定记录；该记录被当前筛选挡住时返回 False（调用方需回退）。"""
        row = self._row_of_record(idx)
        if row is None:
            return False
        self._list.setCurrentRow(row)
        return True

    @property
    def shown_count(self) -> int:
        return len(self._visible_map) + len(self._tail)

    @property
    def total_count(self) -> int:
        return len(self._records) + len(self._tail)

    def first_visible_row(self) -> Optional[int]:
        """第一条可见行的行号（搜索回车跳转用）；无结果返回 None。"""
        return 0 if self._visible_map else None

    def select_row(self, row: int) -> None:
        """选中并滚动到指定行（越界静默忽略）。"""
        if 0 <= row < self._list.count():
            self._list.setCurrentRow(row)
            self._list.scrollToItem(self._list.item(row), QListWidget.PositionAtCenter)

    def toggle_error_only(self) -> None:
        """切「只看失败」（底部统计栏点一下 → 切到只看失败；再点回全部）。"""
        self._error_chip.setChecked(not self._error_only)

    def turn_bounds(self, turn_no: int) -> Optional[Tuple[float, float]]:
        """某一轮在**全量时间轴**上的 (t0, t1)；该轮无可用时间戳时返回 None。

        时间线聚焦用：只看 Turn N 时把视口收窄到这一轮的实际时间跨度
        （取整轮条带的最小起点 / 最大终点）。
        """
        if turn_no <= 0:
            return None
        starts: List[float] = []
        ends: List[float] = []
        for rec in self._records:
            if rec.turn_no != turn_no or rec.start_ts <= 0:
                continue
            starts.append(rec.start_ts)
            ends.append(max(rec.span_end_ts, rec.start_ts))
        if not starts:
            return None
        return min(starts), max(ends)

    # ──────────────────── 主题 / 字体 ────────────────────

    def set_colors(self, colors: dict, is_dark: bool = True) -> None:
        if not colors:
            return
        self._pal = ThemePalette.from_theme(colors, is_dark, mono_family=self._pal.mono_family)
        self._apply_palette()

    def set_palette(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._apply_palette()

    def _apply_palette(self) -> None:
        pal = self._pal
        fs = self._base_px
        self._delegate.set_palette(pal, self._base_px)
        self._header.set_palette(pal, self._base_px)
        rh = QSize(0, self._delegate.row_h)
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item is not None:
                item.setSizeHint(rh)
        self.setStyleSheet(_list_qss(pal))
        # 过滤条：chips 用系统 UI 字体
        self._filter_bar.setStyleSheet(
            f"QFrame#agentTraceFilterBar {{ background: transparent;"
            f" border-bottom: 1px solid {pal.q('border')}; }}"
            f"QFrame#agentTraceFilterBar QPushButton {{"
            f"  background: transparent; color: {pal.q('text_secondary')};"
            f"  border: 1px solid transparent; border-radius: 5px; padding: 0 8px;"
            f"  font-family: '{pal.font_family}'; font-size: {max(10, fs - 1)}px; }}"
            f"QFrame#agentTraceFilterBar QPushButton:hover {{ background: {pal.q('line', 22)}; }}"
            f"QFrame#agentTraceFilterBar QPushButton:checked {{"
            f"  color: {pal.q('text')}; border: 1px solid transparent;"
            f"  background: {pal.q('accent', 26)}; }}"
            # 时间区间 chip：虚线边框 + 更具体的选择器（盖掉上面的通用规则）
            f"QFrame#agentTraceFilterBar QPushButton#agentTraceRangeChip {{"
            f"  color: {pal.q('accent')}; border: 1px dashed {pal.q('accent')};"
            f"  background: {pal.q('accent', 22)}; padding: 0 8px;"
            f"  font-family: '{pal.font_family}'; font-size: {max(10, fs - 2)}px; }}"
            f"QFrame#agentTraceFilterBar QPushButton#agentTraceRangeChip:hover {{"
            f"  background: {pal.q('accent', 44)}; }}"
            # 失败 chip：危险色描边；未选中也可见（有失败时才显示）
            f"QFrame#agentTraceFilterBar QPushButton#agentTraceErrorChip {{"
            f"  color: {pal.q('danger')}; border: 1px solid {pal.q('danger', 150)};"
            f"  background: {pal.q('danger', 20)}; padding: 0 8px;"
            f"  font-family: '{pal.font_family}'; font-size: {max(10, fs - 2)}px; }}"
            f"QFrame#agentTraceFilterBar QPushButton#agentTraceErrorChip:hover {{"
            f"  background: {pal.q('danger', 44)}; }}"
            f"QFrame#agentTraceFilterBar QPushButton#agentTraceErrorChip:checked {{"
            f"  color: #FFFFFF; background: {pal.q('danger')};"
            f"  border: 1px solid {pal.q('danger')}; }}"
        )
        self._count_label.setStyleSheet(
            f"color: {pal.q('text_muted')}; font-family: '{pal.font_family}'; font-size: {max(10, fs - 2)}px;"
        )
        self._empty_label.set_palette(pal)
        self._list.viewport().update()

    def _apply_font(self, font: QFont) -> None:
        px = font.pixelSize()
        if px <= 0:
            ptf = font.pointSizeF()
            px = int(round(ptf * 4 / 3)) if ptf > 0 else 13
        self._base_px = max(10, min(24, px))
        fam = font.family()
        if fam:
            self._pal.font_family = fam
        self._apply_palette()

    # ──────────────────── 内部 ────────────────────

    def _on_sort_changed(self, key: str, desc: bool) -> None:
        self._sort_key = key or "index"
        self._sort_desc = desc
        self._refilter()

    def _match(self, rec: TraceRecord) -> bool:
        if self._filter_kind is not None and rec.kind != self._filter_kind:
            return False
        if self._turn_filter > 0 and rec.turn_no != self._turn_filter:
            return False
        if self._error_only and not rec.is_error:
            return False
        if self._time_range is not None:
            # 用「占用区间与选区是否重叠」判定：跨越选区边界的长条目也该留下
            t0, t1 = self._time_range
            s = rec.start_ts if rec.start_ts > 0 else 0.0
            e = rec.span_end_ts if rec.span_end_ts > s else s
            # 完全无时间信息（s==e==0）→ 无法判断与选区关系，剔除
            if e <= 0:
                return False
            if s > t1 or e < t0:
                return False
        if self._search_text:
            hay = f"{rec.label}\n{rec.preview}\n{rec.raw}".lower()
            if self._search_text not in hay:
                return False
        return True

    def _sorted_indices(self) -> List[int]:
        idxs = [i for i, r in enumerate(self._records) if self._match(r)]
        if self._sort_key == "index":
            return idxs
        reverse = self._sort_desc
        if self._sort_key == "tokens":
            key = lambda i: self._records[i].tokens  # noqa: E731
        elif self._sort_key == "waterfall":
            key = lambda i: self._records[i].start_ts or 0.0  # noqa: E731
        elif self._sort_key == "type":
            key = lambda i: self._records[i].kind.value  # noqa: E731
        else:  # name
            key = lambda i: (self._records[i].label or "").lower()  # noqa: E731
        try:
            return sorted(idxs, key=key, reverse=reverse)
        except Exception:
            return idxs

    def _refilter(self) -> None:
        self._update_error_chip()
        selected = self._selected_rec_idx
        self._visible_map = self._sorted_indices()
        self._rebuild_items()
        self._restore_selection()
        if selected is not None and self._selected_rec_idx is None:
            self.cleared.emit()

    def _rebuild_items(self) -> None:
        self._list.clear()
        for i in self._visible_map:
            self._list.addItem(self._make_item(i, self._records[i]))
        for rec in self._tail:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, rec)
            item.setFlags(Qt.NoItemFlags)
            item.setSizeHint(QSize(0, self._delegate.row_h))
            self._list.addItem(item)
        self._update_empty()

    def _append_if_visible(self, record_indices: List[int]) -> None:
        if self._sort_key != "index":
            # 非时间序 → 增量插入会破坏排序，直接整体重建（追加频率低）
            self._refilter()
            return
        tail_start_row = self._list.count() - len(self._tail)
        inserted = 0
        for i in record_indices:
            if 0 <= i < len(self._records) and self._match(self._records[i]):
                row = tail_start_row + inserted
                self._list.insertItem(row, self._make_item(i, self._records[i]))
                self._visible_map.append(i)
                inserted += 1
        if inserted:
            self._visible_map.sort()
        self._update_empty()

    def _make_item(self, idx: int, rec: TraceRecord) -> QListWidgetItem:
        item = QListWidgetItem()
        item.setData(Qt.UserRole, rec)
        item.setData(Qt.UserRole + 1, idx)
        item.setSizeHint(QSize(0, self._delegate.row_h))
        # tooltip 懒生成（_RowDelegate.helpEvent）：全量重建路径上不再逐条拼字符串
        return item

    def _row_of_record(self, idx: int) -> Optional[int]:
        for row, rec_i in enumerate(self._visible_map):
            if rec_i == idx:
                return row
        return None

    def _restore_selection(self) -> None:
        if self._selected_rec_idx is not None and self._row_of_record(self._selected_rec_idx) is not None:
            row = self._row_of_record(self._selected_rec_idx)
            self._list.setCurrentRow(row if row is not None else -1)
        else:
            self._selected_rec_idx = None
            self._list.setCurrentRow(-1)

    def _on_current_row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._visible_map):
            return
        rec_idx = self._visible_map[row]
        self._selected_rec_idx = rec_idx
        self.recordSelected.emit(rec_idx)

    # ──────────────────── 右键菜单 / 键盘 ────────────────────

    def _record_at_row(self, row: int) -> Optional[TraceRecord]:
        """行号 → 记录（含 tail 尾部 in-flight 行）。"""
        if 0 <= row < len(self._visible_map):
            return self._records[self._visible_map[row]]
        k = row - len(self._visible_map)
        if 0 <= k < len(self._tail):
            return self._tail[k]
        return None

    def _selected_record(self) -> Optional[TraceRecord]:
        row = self._list.currentRow()
        if row < 0:
            return None
        return self._record_at_row(row)

    def record_at_row(self, row: int) -> Optional[TraceRecord]:
        """公开版 ``_record_at_row``（卡片转发「从这里分支」时用）。"""
        return self._record_at_row(row)

    # 行首 ``T{n}`` 徽章的命中区（点击 = 只看该轮）。
    # 几何由字体 + 轮次号确定性算出，与 _RowDelegate 绘制共用同一个函数 ——
    # 不缓存绘制结果（paint 按可见行顺序走，缓存最后一次会张冠李戴）。
    def _turn_badge_rect(self, row: int) -> Optional[QRect]:
        if row < 0:
            return None
        rec = self._record_at_row(row)
        item = self._list.item(row) if row < self._list.count() else None
        if rec is None or item is None:
            return None
        row_rect = self._list.visualItemRect(item)
        return _turn_badge_geometry(rec, row_rect.y(), row_rect.height(), _PAD_L, self._delegate.small_font())

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """点行首的 ``T{n}`` 徽章 = 只看该轮（再点同一徽章取消）。"""
        if event.button() == Qt.LeftButton and self._list.geometry().contains(event.pos()):
            inner = self._list.viewport().mapFrom(self, event.pos())
            item = self._list.itemAt(inner)
            if item is not None:
                badge = self._turn_badge_rect(self._list.row(item))
                if badge is not None and badge.contains(inner):
                    rec = self._record_at_row(self._list.row(item))
                    if rec is not None and rec.turn_no > 0:
                        self.set_turn_filter(0 if self._turn_filter == rec.turn_no else rec.turn_no)
                        return
        super().mousePressEvent(event)

    def _apply_menu_style(self, menu) -> None:
        """右键菜单走项目统一样式（系统 UI 字体 + 主题配色）。

        ⚠️ QMenu 默认用 Qt 内置样式 + 默认字体：在这个全系统字体的面板里
        一眼就是不搭的异类（旧版菜单字体小、间距挤、无圆角）。风格对齐
        file-tree / history-manager 的菜单写法。
        """
        pal = self._pal
        fs = max(10, self._base_px - 2)
        menu.setStyleSheet(
            f"QMenu {{ background: {pal.q('card_bg')}; border: 1px solid {pal.q('border')};"
            f" border-radius: 8px; padding: 4px; }}"
            f"QMenu::item {{ padding: 6px 22px 6px 12px; color: {pal.q('text')};"
            f"  font-family: '{pal.font_family}'; font-size: {fs}px; }}"
            f"QMenu::item:selected {{ background: {pal.q('accent', 46)}; border-radius: 4px; }}"
            f"QMenu::item:disabled {{ color: {pal.q('text_muted')}; }}"
            f"QMenu::separator {{ height: 1px; background: {pal.q('border')}; margin: 4px 8px; }}"
            f"QMenu::icon {{ padding-left: 10px; }}"
        )

    def _on_context_menu(self, pos) -> None:
        """右键：复制可读信息 / 从此处分支 / 跳该轮 / 只看失败。

        以前要拿一条工具的入参或结果，只能进 Raw tab 手工划选 —— 追踪一条
        失败调用时最常做的就是「把报错原文贴出来」。
        """
        item = self._list.itemAt(pos)
        if item is None:
            return
        row = self._list.row(item)
        rec = self._record_at_row(row)
        if rec is None:
            return
        from PyQt5.QtWidgets import QMenu

        menu = QMenu(self)
        self._apply_menu_style(menu)
        # 粒度是选中的**这一条**：文案带上消息序号，让用户确认切在哪。
        # SYSTEM 是合成记录（不对应任何 messages 条目）→ 不显示分支项。
        mi = rec.meta.get("msg_index")
        act_branch = None
        if isinstance(mi, int):
            act_branch = menu.addAction(f"从这里分支（截至 messages[{mi}]）")
            act_branch.setToolTip("以此条消息为界，把之前的消息复制成新会话（自动修补工具调用配对）")
            menu.addSeparator()
        elif rec.turn_no > 0:
            act_branch = menu.addAction(f"从这里分支（截至 Turn {rec.turn_no}）")
            act_branch.setToolTip("以此条所属轮次为界，把之前的消息复制成新会话")
            menu.addSeparator()
        act_name = menu.addAction("复制名称")
        act_summary = menu.addAction("复制摘要（名称 + 预览）")
        act_args = menu.addAction("复制入参") if rec.meta.get("arguments") else None
        act_result = menu.addAction("复制结果") if rec.meta.get("result") else None
        act_raw = menu.addAction("复制完整内容")
        menu.addSeparator()
        act_turn = menu.addAction(f"只看 Turn {rec.turn_no}") if rec.turn_no > 0 else None
        act_err = menu.addAction("只看失败") if rec.is_error else None

        chosen = menu.exec_(self._list.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if act_branch is not None and chosen is act_branch:
            self.branchRequested.emit(row)
        elif chosen is act_name:
            _copy((rec.meta.get("name") or rec.label) if rec.kind == EntryKind.TOOL else rec.label)
        elif chosen is act_summary:
            _copy(f"{rec.label}\t{rec.preview}" if rec.preview else rec.label)
        elif chosen is act_args:
            _copy(str(rec.meta.get("arguments") or ""))
        elif chosen is act_result:
            _copy(str(rec.meta.get("result") or ""))
        elif chosen is act_raw:
            _copy(rec.raw or "")
        elif act_turn is not None and chosen is act_turn:
            self.set_turn_filter(rec.turn_no)
        elif act_err is not None and chosen is act_err:
            self._error_only = True
            self._error_chip.blockSignals(True)
            self._error_chip.setChecked(True)
            self._error_chip.blockSignals(False)
            self._refilter()

    def _has_filters(self) -> bool:
        return bool(self._search_text or self._turn_filter or self._error_only or self._time_range or self._filter_kind)

    def _clear_filters(self) -> None:
        # 一次性还原所有条件，避免对长会话整表反复重建。
        had_range, had_turn = self._time_range is not None, self._turn_filter > 0
        self._filter_kind = None
        self._all_chip.setChecked(True)
        self._time_range = None
        self._turn_filter = 0
        self._update_range_chip()
        self._update_turn_chip()
        self._error_only = False
        self._error_chip.blockSignals(True)
        self._error_chip.setChecked(False)
        self._error_chip.blockSignals(False)
        self._search_text = ""
        self._delegate.set_search("")
        self.searchCleared.emit()
        self._refilter()
        if had_range:
            self.timeRangeCleared.emit()
        if had_turn:
            self.turnFilterChanged.emit(0)
        self._list.setFocus()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            if self._has_filters():
                self._clear_filters()
            else:
                self.cleared.emit()
            return
        super().keyPressEvent(event)

    def _update_empty(self) -> None:
        empty = self._list.count() == 0
        self._empty_label.setVisible(empty)
        if empty:
            filtered = self._has_filters()
            self._empty_label.message.setText("没有符合条件的记录" if filtered else "暂无轨迹记录")
            self._empty_label.reset.setVisible(filtered)
            self._empty_label.setGeometry(self._list.viewport().rect())
        self._update_count()

    def _update_count(self) -> None:
        total = self.total_count
        shown = self.shown_count
        self._count_label.setText(f"{total} 条" if shown == total else f"{shown} / {total} 条")

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._empty_label.isVisible():
            self._empty_label.setGeometry(self._list.viewport().rect())
        self._header.update()


class _EmptyHint(QFrame):
    """空态提示（列表无内容时居中显示）。"""

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addStretch()
        self.message = QLabel(self)
        layout.addWidget(self.message, 0, Qt.AlignCenter)
        self.reset = QPushButton("清除全部筛选", self)
        self.reset.setCursor(Qt.PointingHandCursor)
        layout.addWidget(self.reset, 0, Qt.AlignCenter)
        layout.addStretch()
        self.set_palette(ThemePalette())

    def set_palette(self, pal: ThemePalette) -> None:
        self.message.setStyleSheet(f"color: {pal.q('text_muted')}; font-size: {max(11, pal.font_px)}px")
        self.reset.setStyleSheet(
            f"QPushButton {{ color: {pal.q('text')}; background: {pal.q('accent', 28)};"
            f"font-size: {max(12, pal.font_px)}px; border: none; border-radius: 6px; padding: 6px 12px; }}"
            f"QPushButton:hover, QPushButton:focus {{ background: {pal.q('accent', 54)}; }}"
        )


def _fallback_scrollbar(pal: ThemePalette) -> str:
    """主程序样式不可用时的兜底（同一套视觉：细长圆角、无箭头）。"""
    return (
        "QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }"
        f"QScrollBar::handle:vertical {{ background: {pal.q('line', 60)}; border-radius: 4px; min-height: 30px; }}"
        f"QScrollBar::handle:vertical:hover {{ background: {pal.q('line', 95)}; }}"
        "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
        "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }"
        "QScrollBar:horizontal { background: transparent; height: 8px; margin: 0; }"
        f"QScrollBar::handle:horizontal {{ background: {pal.q('line', 60)}; border-radius: 4px; min-width: 30px; }}"
        "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }"
        "QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: none; }"
    )


def unified_scrollbar(width: int = 8) -> str:
    """主程序统一滚动条样式（``plugins.qt_frontend.utils.design_tokens``），失败回退内联。"""
    try:
        from drifox_zero.sdk import get_unified_scrollbar_style

        return get_unified_scrollbar_style(width)
    except Exception:
        return ""


def _list_qss(pal: ThemePalette) -> str:
    bar = unified_scrollbar(8) or _fallback_scrollbar(pal)
    return (
        "QListWidget { background: transparent; border: none; outline: none; }"
        "QListWidget::item { border: none; background: transparent; }"
        "QListWidget::item:selected { background: transparent; }"
        + bar
    )
