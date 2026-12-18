# -*- coding: utf-8 -*-
"""
上下文占比条 Tooltip — WorkBuddy 风格

替代原生 QToolTip 纯文本，渲染：
  - 标题 / 已用 / 预算 + 大号占比（按占比变色）
  - 单条堆叠比例条（各类型上下文占比）
  - 构成图例：色块 + 类型名 + token 数 + 占已用百分比（最大余数凑整到 100%）
  - 压缩块：压缩摘要 / 未压缩（保留），颜色与圆环一致
  - 收益块：工具结果截断节省 / 缓存命中（若命中）

纯自绘 + 布局混合，深浅色主题自适应。
"""

from typing import Dict, List

from PyQt5.QtCore import QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPainterPath
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QVBoxLayout,
    QWidget,
)

from app.utils.color_parse import parse_color as _parse_color_shared
from app.utils.design_tokens import font_size_css, scale_font_size
from app.utils.utils import get_font_family_css

# 百分比列宽按「100%」实测宽度缓存：固定 34px 在放大字号下会裁掉首位数字
_pct_col_key: tuple = ()
_pct_col_width_cache: int = 0


def _pct_column_width() -> int:
    key = (get_font_family_css(), scale_font_size(12))
    global _pct_col_key, _pct_col_width_cache
    if _pct_col_width_cache and _pct_col_key == key:
        return _pct_col_width_cache
    probe = QLabel("100%")
    probe.setStyleSheet(f"{key[0]} {font_size_css(12)}")
    probe.ensurePolished()
    width = max(30, probe.sizeHint().width() + 2)
    probe.deleteLater()
    _pct_col_key = key
    _pct_col_width_cache = width
    return width


def _parse_color(value, fallback: str = "#212126") -> QColor:
    """将主题色字符串解析为 QColor。

    QColor 的字符串构造函数只认 #rrggbb / #aarrggbb / 具名色，
    不认 CSS 的 rgba()/rgb() 写法；主题里大量使用 rgba(r,g,b,a)，
    直接丢给 QColor 会解析失败退化为黑色。已收敛到
    app.utils.color_parse.parse_color（语义并集）。
    """
    return _parse_color_shared(value, fallback)


def _split_percents(values: List[int]) -> List[int]:
    """把一组 token 数换算成整数百分比，最大余数法凑整到 100。

    各自四舍五入会出现「各项之和 101% / 99%」与标题占比打架
    （实测 2+1+1+1+1+2=8% 对 7%）；最大余数法保证合计恒为 100%。
    """
    clean = [max(0, int(v or 0)) for v in values]
    total = sum(clean)
    if total <= 0:
        return [0 for _ in clean]
    raw = [v * 100.0 / total for v in clean]
    floors = [int(x) for x in raw]
    remainder = 100 - sum(floors)
    order = sorted(range(len(clean)), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in order[:remainder]:
        floors[i] += 1
    return floors


class _StackedBar(QWidget):
    """单条堆叠比例条（带圆角裁剪），只画分段，不写字。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(10)
        self._segments: List[tuple] = []  # [(fraction, color_str), ...]
        self._track = QColor(255, 255, 255, 26)

    def set_theme_colors(self, track_color: QColor):
        """设置主题感知的轨道底色"""
        self._track = track_color
        self.update()

    def set_segments(self, segments: List[tuple]):
        """设置堆叠分段（按占整个上下文预算的比例）"""
        self._segments = segments or []
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)

        rect = self.rect()
        w_total = rect.width()
        radius = rect.height() / 2.0

        # 裁剪到圆角矩形，使分段看起来是一条圆角条
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(rect), radius, radius)
        painter.setClipPath(clip)

        # 背景轨道（代表整个上下文预算）
        painter.setBrush(self._track)
        painter.drawRoundedRect(rect, radius, radius)

        # 各分段按「占整个上下文预算」的比例绘制，空闲部分留为轨道
        x = 0
        for frac, color in self._segments:
            if frac <= 0:
                continue
            if x >= w_total:
                break
            w = int(w_total * frac)
            if x + w > w_total:
                w = w_total - x
            if w <= 0:
                # 极小分段保底 1px，避免占比条上整类消失
                if x + 1 > w_total:
                    break
                w = 1
            painter.setBrush(_parse_color(color, "#888888"))
            painter.drawRect(int(x), rect.top(), w, rect.height())
            x += w


class ContextBreakdownTooltip(QWidget):
    """上下文占比浮动卡片"""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # 定宽 300（内容更长或字号放大时允许撑宽，不裁字）
        self.setMinimumWidth(300)
        self._data: Dict = {}
        # 隐藏期间 set_data 被短路后置位，showEvent 据此决定是否需要补刷
        self._refresh_pending = False
        self._load_theme_colors()
        self._build_ui()
        self._apply_theme_styles()

    def _load_theme_colors(self):
        """从当前主题读取卡片/文字/底色（跟随主题，替代硬编码黑底）"""
        try:
            from app.utils.design_tokens import current_theme

            theme = current_theme()
        except Exception:
            theme = {}
        self._card_bg = theme.get("card_bg_solid") or "rgba(33, 33, 38, 0.96)"
        self._border = theme.get("border") or "#3d3d3d"
        self._text_primary = theme.get("text_primary") or "#ffffff"
        self._text_secondary = theme.get("text_secondary") or "rgba(255, 255, 255, 0.5)"
        self._text_muted = theme.get("text_muted") or self._text_secondary
        self._divider = theme.get("divider_color") or self._border
        self._soft_bg = theme.get("card_bg_dim") or "rgba(255, 255, 255, 0.05)"

    # ---------- UI 构建 ----------
    def _build_ui(self):
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 15, 12, 14)
        self._layout.setSpacing(0)

        # 头部：第一行 标题 + 大号占比；第二行 用量单独成行（不与占比并排，避免撑宽）
        self._title = QLabel("上下文占用")
        self._pct = QLabel("")
        self._pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self._title, 0, Qt.AlignTop)
        header.addStretch(1)
        header.addWidget(self._pct, 0, Qt.AlignTop)
        self._layout.addLayout(header)

        self._usage = QLabel("")
        self._layout.addSpacing(2)
        self._layout.addWidget(self._usage)

        # 堆叠比例条
        self._layout.addSpacing(8)
        self._bar = _StackedBar(self)
        self._layout.addWidget(self._bar)

        # 列头（构成 / 占已用）：外包裹带上下留白，整块隐藏时不留空隙
        self._legend_head_wrap = QWidget(self)
        lhw = QVBoxLayout(self._legend_head_wrap)
        lhw.setContentsMargins(0, 12, 0, 4)
        lhw.setSpacing(0)
        self._legend_head = QWidget(self._legend_head_wrap)
        lh = QHBoxLayout(self._legend_head)
        lh.setContentsMargins(0, 0, 0, 0)
        lh.setSpacing(0)
        self._legend_head_l = QLabel("构成")
        self._legend_head_r = QLabel("占已用")
        lh.addWidget(self._legend_head_l)
        lh.addStretch(1)
        lh.addWidget(self._legend_head_r)
        lhw.addWidget(self._legend_head)
        self._layout.addWidget(self._legend_head_wrap)

        # 图例容器（动态重建）
        self._legend_host = QWidget(self)
        self._legend_layout = QVBoxLayout(self._legend_host)
        self._legend_layout.setContentsMargins(0, 0, 0, 0)
        self._legend_layout.setSpacing(4)
        self._layout.addWidget(self._legend_host)

        # 压缩块（外包裹带上边距，整块隐藏时不留空隙）
        self._compact_wrap = QWidget(self)
        cw = QVBoxLayout(self._compact_wrap)
        cw.setContentsMargins(0, 12, 0, 0)
        cw.setSpacing(0)
        self._compact_panel = QFrame(self._compact_wrap)
        self._compact_panel.setObjectName("ctxCompactPanel")
        cp = QVBoxLayout(self._compact_panel)
        cp.setContentsMargins(8, 9, 8, 8)
        cp.setSpacing(0)
        self._compact_title = QLabel("压缩")
        self._compact_mode = QLabel("")
        chead = QHBoxLayout()
        chead.setContentsMargins(0, 0, 0, 0)
        chead.setSpacing(8)
        chead.addWidget(self._compact_title)
        chead.addStretch(1)
        chead.addWidget(self._compact_mode)
        cp.addLayout(chead)
        cp.addSpacing(4)
        self._compact_rows_host = QWidget(self._compact_panel)
        self._compact_rows_layout = QVBoxLayout(self._compact_rows_host)
        self._compact_rows_layout.setContentsMargins(0, 0, 0, 0)
        self._compact_rows_layout.setSpacing(3)
        cp.addWidget(self._compact_rows_host)
        self._compact_note = QLabel("")
        cp.addSpacing(4)
        cp.addWidget(self._compact_note)
        cw.addWidget(self._compact_panel)
        self._compact_wrap.setVisible(False)
        self._layout.addWidget(self._compact_wrap)

        # 收益统计：分隔线 + 键值行（比双 tile 窄；单行时也不拉满整行）
        self._stats_wrap = QWidget(self)
        sw = QVBoxLayout(self._stats_wrap)
        sw.setContentsMargins(0, 12, 0, 0)
        sw.setSpacing(0)
        self._stats_divider = QFrame(self._stats_wrap)
        self._stats_divider.setFixedHeight(1)
        sw.addWidget(self._stats_divider)
        sw.addSpacing(8)
        self._stats_rows_host = QWidget(self._stats_wrap)
        self._stats_rows_layout = QVBoxLayout(self._stats_rows_host)
        self._stats_rows_layout.setContentsMargins(0, 0, 0, 0)
        self._stats_rows_layout.setSpacing(4)
        sw.addWidget(self._stats_rows_host)
        self._pruned_row, self._pruned_key, self._pruned_val = self._make_stat_row(self._stats_rows_host)
        self._cache_row, self._cache_key, self._cache_val = self._make_stat_row(self._stats_rows_host)
        self._stats_wrap.setVisible(False)
        self._layout.addWidget(self._stats_wrap)

    def _make_stat_row(self, parent):
        row = QWidget(parent)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)
        key = QLabel("", row)
        val = QLabel("", row)
        rl.addWidget(key)
        rl.addStretch(1)
        rl.addWidget(val)
        self._stats_rows_layout.addWidget(row)
        return row, key, val

    def _make_row(self, parent, color: str, label: str, tokens: int, pct: str) -> QWidget:
        """图例/压缩块通用行：色块 + 名称 + token 数 + 百分比。"""
        fam = get_font_family_css()
        row = QWidget(parent)
        rlay = QHBoxLayout(row)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(8)

        swatch = QLabel(row)
        swatch.setFixedSize(8, 8)
        swatch.setStyleSheet(f"background: {color}; border-radius: 2px;")

        name = QLabel(label, row)
        name.setStyleSheet(f"color: {self._text_primary}; {fam} {font_size_css(12)}")

        val = QLabel(f"{tokens:,}", row)
        val.setStyleSheet(f"color: {self._text_secondary}; {fam} {font_size_css(12)}")

        pc = QLabel(pct, row)
        pc.setStyleSheet(f"color: {self._text_muted}; {fam} {font_size_css(12)}")
        pc.setFixedWidth(_pct_column_width())
        pc.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        rlay.addWidget(swatch)
        rlay.addWidget(name)
        rlay.addStretch(1)
        rlay.addWidget(val)
        rlay.addWidget(pc)
        return row

    def _apply_theme_styles(self):
        """把主题色回填到静态控件（每次显示前调用，跟随主题切换）。"""
        fam = get_font_family_css()
        self._title.setStyleSheet(
            f"color: {self._text_primary}; font-weight: 600; {fam} {font_size_css(13)}"
        )
        self._usage.setStyleSheet(f"color: {self._text_secondary}; {fam} {font_size_css(12)}")
        self._legend_head_l.setStyleSheet(f"color: {self._text_muted}; {fam} {font_size_css(11)}")
        self._legend_head_r.setStyleSheet(f"color: {self._text_muted}; {fam} {font_size_css(11)}")
        self._compact_panel.setStyleSheet(
            f"QFrame#ctxCompactPanel {{ background-color: {self._soft_bg}; border-radius: 8px; }}"
        )
        self._compact_title.setStyleSheet(f"color: {self._text_muted}; {fam} {font_size_css(11)}")
        self._compact_mode.setStyleSheet(f"color: {self._text_muted}; {fam} {font_size_css(11)}")
        self._compact_note.setStyleSheet(f"color: {self._text_muted}; {fam} {font_size_css(11)}")
        self._stats_divider.setStyleSheet(f"background-color: {self._divider};")
        for key_lb, val_lb in (
            (self._pruned_key, self._pruned_val),
            (self._cache_key, self._cache_val),
        ):
            key_lb.setStyleSheet(f"color: {self._text_secondary}; {fam} {font_size_css(12)}")
            val_lb.setStyleSheet(
                f"color: {self._text_primary}; font-weight: 600; {fam} {font_size_css(12)}"
            )

    # ---------- 数据更新 ----------
    def set_data(self, data: Dict, force: bool = False):
        self._data = data or {}
        self._refresh(force=force)

    def showEvent(self, event):
        super().showEvent(event)
        # 仅当隐藏期间有数据被短路未刷新时才补刷。无条件刷新会在 show 的同一帧
        # 重建 legend（takeAt 先移除旧行），尺寸瞬间缩水再逐级长回 → 可见闪烁。
        if self._refresh_pending:
            self._refresh()

    def prepare_for_show(self):
        """在 show 之前把布局尺寸稳定到最终值。

        legend 行等子控件未 polish 时 QSS 字体度量不生效，直接 adjustSize()
        得到的是偏小尺寸（实测 111 vs 真实 190）。拿这个尺寸定位会让向上弹出的
        气泡错位、show 后尺寸跳变产生闪烁。此处递归 polish + 激活全部布局，
        确保 adjustSize() 一次算准。
        """
        self.ensurePolished()
        for child in self.findChildren(QWidget):
            child.ensurePolished()
        # 内层布局（legend 行）先激活，顶层再算一次，避免逐级传播的中间态
        for layout in self.findChildren(QLayout):
            layout.activate()
        self._layout.activate()
        self.adjustSize()

    def _refresh(self, force: bool = False):
        # 隐藏时短路：流式期间 set_usage 2Hz 调 set_data → _refresh，tooltip 隐藏时
        # 十几处 setStyleSheet + legend rebuild 全是无效工作。
        # force=True 供 _show_tooltip() 定位前使用：此时必须拿到填充后的真实尺寸，
        # 否则 adjustSize() 按空内容尺寸算坐标，showEvent 填充放大后位置已定死 →
        # 首次 hover 气泡错位（盖住鼠标），第二次 hover 才落对位置。
        if not force and not self.isVisible():
            self._refresh_pending = True
            return
        self._refresh_pending = False
        data = self._data
        # 跟随主题：每次显示前重新读取主题色并回填静态控件样式
        self._load_theme_colors()
        self._apply_theme_styles()
        # 触发 paintEvent 重绘卡片背景/边框（_card_bg / _border 在 _load_theme_colors 中更新）
        self.update()

        # 空状态：未选择会话 / 模型（刚进入软件时常见），给出友好引导而非空白
        if data.get("empty"):
            self._set_pct_text("—", self._text_primary)
            self._usage.setText("未选择会话或模型")
            self._bar.set_theme_colors(self._track_color())
            self._bar.set_segments([])
            self._rebuild_legend([])
            self._legend_head_wrap.setVisible(False)
            self._rebuild_compaction({}, 0, 0)
            self._rebuild_stats({}, 0)
            self.adjustSize()
            return

        used = int(data.get("used_tokens", 0) or 0)
        budget = int(data.get("budget_tokens", 0) or 0)
        percent = int(data.get("percent", 0) or 0)
        ring_color = data.get("ring_color", "#5aa9ff")
        breakdown: List[Dict] = data.get("breakdown", []) or []

        # 占比文字（变色）
        self._set_pct_text(f"{percent}%", ring_color)
        budget_txt = f"{budget:,}" if budget else "—"
        self._usage.setText(f"已用 {used:,} / {budget_txt} tokens")

        self._bar.set_theme_colors(self._track_color())

        # 堆叠条：按「占整个上下文预算」的比例绘制，剩余部分显示为空闲轨道
        if breakdown and budget > 0:
            segments = [(b.get("tokens", 0) / budget, b.get("color", "#888888")) for b in breakdown]
        elif breakdown:
            # 无预算信息时退化为：按已用上下文内部占比
            total = sum(b.get("tokens", 0) for b in breakdown) or 1
            segments = [(b.get("tokens", 0) / total, b.get("color", "#888888")) for b in breakdown]
        else:
            # 无明细：按占比画单色条
            frac = max(0.0, min(1.0, used / budget)) if budget else 0.0
            segments = [(frac, ring_color)] if frac > 0 else []
        self._bar.set_segments(segments)

        # 图例
        self._legend_head_wrap.setVisible(bool(breakdown))
        self._rebuild_legend(breakdown)

        # 压缩块 / 收益统计
        self._rebuild_compaction(
            data.get("compaction") or {},
            int(data.get("normal_tokens", 0) or 0),
            int(data.get("compacted_tokens", 0) or 0),
        )
        self._rebuild_stats(data.get("cache") or {}, int(data.get("pruned_tokens", 0) or 0))

        self.adjustSize()

    def _set_pct_text(self, text: str, color: str):
        self._pct.setText(text)
        self._pct.setStyleSheet(
            f"color: {color}; font-weight: 700; {get_font_family_css()} {font_size_css(21)}"
        )

    def _track_color(self) -> QColor:
        try:
            from app.utils.theme_manager import theme_manager

            is_light = theme_manager.is_light_theme()
        except Exception:
            is_light = False
        return QColor(15, 23, 42, 28) if is_light else QColor(255, 255, 255, 26)

    @staticmethod
    def _clear_layout(layout: QLayout):
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                # 必须先 hide() 再 setParent(None)：悬浮窗可见时刷新会重建行，
                # 旧行直接 setParent(None) 脱离父控件即变独立顶层窗口（无父），
                # 下一拍事件循环被系统当普通窗口显示在屏幕左上角一闪而过（幽灵窗口）。
                # hide() 先摘掉可见态，再断父引用 + deleteLater 排队销毁。
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _polish_rows(self, rows: List[QWidget], layout: QLayout):
        # 新建行的 QSS 字体在 polish 前不参与尺寸计算；且 addWidget 的 reparent
        # 会把行置为隐藏（Qt setParent 语义），隐藏控件不计入布局 → sizeHint 为空，
        # adjustSize() 拿到旧高度。先 show 再 polish，让本次刷新尺寸一次到位。
        for row in rows:
            row.show()
            row.ensurePolished()
            for child in row.findChildren(QWidget):
                child.ensurePolished()
        layout.activate()

    def _rebuild_legend(self, breakdown: List[Dict]):
        self._clear_layout(self._legend_layout)
        if not breakdown:
            self._legend_layout.activate()
            self._layout.activate()
            return

        tokens_list = [int(b.get("tokens", 0) or 0) for b in breakdown]
        pcts = _split_percents(tokens_list)
        new_rows: List[QWidget] = []
        for b, tokens, pct in zip(breakdown, tokens_list, pcts):
            row = self._make_row(
                self._legend_host,
                color=b.get("color", "#888888"),
                label=b.get("label", ""),
                tokens=tokens,
                pct=f"{pct}%",
            )
            self._legend_layout.addWidget(row)
            new_rows.append(row)
        self._polish_rows(new_rows, self._legend_layout)

    def _rebuild_compaction(self, compaction: Dict, normal_tokens: int, compacted_tokens: int):
        self._clear_layout(self._compact_rows_layout)
        if not compaction.get("active"):
            self._compact_wrap.setVisible(False)
            self._compact_rows_layout.activate()
            return
        self._compact_wrap.setVisible(True)

        total = normal_tokens + compacted_tokens
        new_rows: List[QWidget] = []
        if total > 0:
            pcts = _split_percents([compacted_tokens, normal_tokens])
            try:
                from app.utils.design_tokens import Colors

                Colors.refresh()
                compacted_color = Colors.RING_COMPACTED
            except Exception:
                compacted_color = "#9b59b6"
            # 保留段用圆环当前主色（正常蓝 / 警告黄 / 危险红），与圆环同一套编码
            retained_color = self._data.get("ring_color", "#5aa9ff")
            new_rows.append(
                self._make_row(
                    self._compact_rows_host, compacted_color, "压缩摘要", compacted_tokens, f"{pcts[0]}%"
                )
            )
            new_rows.append(
                self._make_row(
                    self._compact_rows_host, retained_color, "未压缩（保留）", normal_tokens, f"{pcts[1]}%"
                )
            )
            for row in new_rows:
                self._compact_rows_layout.addWidget(row)
            self._compact_rows_host.setVisible(True)
            self._polish_rows(new_rows, self._compact_rows_layout)
            # 嵌套布局逐级激活：压缩块比图例深两层，只激活行布局则外层
            # sizeHint 仍是旧值（80 vs 真实 130），show 后气泡会突然长高
            self._compact_panel.layout().activate()
            self._compact_wrap.layout().activate()
        else:
            self._compact_rows_host.setVisible(False)
            self._compact_rows_layout.activate()

        summarized = int(compaction.get("summarized_count", 0) or 0)
        kept = int(compaction.get("kept_count", 0) or 0)
        self._compact_note.setText(f"已压缩 {summarized} 条 · 保留 {kept} 条")
        note = str(compaction.get("note", "") or "").strip()
        mode = ""
        if note:
            # note 形如「会话压缩 · 本地摘录」，只取后半段模式名（放面板标题行右侧）
            mode = note.split("·")[-1].strip() or note
        self._compact_mode.setText(mode)

    def _rebuild_stats(self, cache: Dict, pruned: int):
        has_pruned = pruned > 0
        if has_pruned:
            self._pruned_key.setText("工具结果截断节省")
            self._pruned_val.setText(f"{pruned:,} tokens")
        self._pruned_row.setVisible(has_pruned)

        hit = float(cache.get("hit_rate", 0) or 0)
        savings = float(cache.get("cost_savings", 0) or 0)
        parts = []
        if hit > 0:
            parts.append(f"{int(round(hit * 100))}%")
        if savings > 0:
            parts.append(f"省 ${savings:.2f}" if savings >= 0.01 else "省 < $0.01")
        has_cache = bool(parts)
        if has_cache:
            self._cache_key.setText("缓存命中")
            self._cache_val.setText(" · ".join(parts))
        self._cache_row.setVisible(has_cache)

        self._stats_wrap.setVisible(has_pruned or has_cache)

    # ---------- 绘制卡片背景（圆角 + 边框） ----------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        bg = _parse_color(self._card_bg, "#212126")
        painter.setBrush(bg)
        r = 12
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), r, r)

        # 边框
        painter.setPen(_parse_color(self._border, "#3d3d3d"))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), r, r)
        painter.setPen(Qt.NoPen)
