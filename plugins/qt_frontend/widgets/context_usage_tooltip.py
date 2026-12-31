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

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QVBoxLayout,
    QWidget,
)

from ..utils.color_parse import parse_color as _parse_color_shared
from ..utils.design_tokens import font_size_css, scale_font_size, set_style_sheet_if_changed
from ..utils.appearance import get_font_family_css
from .usage_feedback import UsageBar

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
    plugins.qt_frontend.utils.color_parse.parse_color（语义并集）。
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


class _UsageRow(QWidget):
    """图例、压缩明细共用一行，更新数据时不替换控件。"""

    def __init__(self, parent):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.swatch = QLabel(self)
        self.swatch.setFixedSize(8, 8)
        self.name = QLabel(self)
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.value = QLabel(self)
        self.pct = QLabel(self)
        self.pct.setAlignment(Qt.Alignment(Qt.AlignmentFlag.AlignRight) | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.swatch)
        layout.addWidget(self.name)
        layout.addStretch(1)
        layout.addWidget(self.value)
        layout.addWidget(self.pct)

    def bind(self, tip, color, label, tokens, pct):
        self.name.setText(label)
        self.value.setText(f"{tokens:,}")
        self.pct.setText(f"{pct}%")
        # 同一轮刷新所有行共用主题、字号和百分比列宽。数值变化不重新设置固定宽度。
        style = (tip._style_key, color)
        if getattr(self, "_row_style", None) == style:
            return
        self._row_style = style
        self.pct.setFixedWidth(_pct_column_width())
        font = f"{get_font_family_css()} {font_size_css(12)}"
        set_style_sheet_if_changed(self.swatch, f"background: {color}; border-radius: 2px;")
        set_style_sheet_if_changed(self.name, f"color: {tip._text_primary}; {font}")
        set_style_sheet_if_changed(self.value, f"color: {tip._text_secondary}; {font}")
        set_style_sheet_if_changed(self.pct, f"color: {tip._text_muted}; {font}")


def format_context_percent(percent: float) -> str:
    if 0 < percent < 0.01:
        return "<0.01%"
    return f"{percent:.2f}".rstrip("0").rstrip(".") + "%"


class ContextBreakdownTooltip(QWidget):
    """上下文占比浮动卡片"""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowFlags(Qt.WindowType.ToolTip) | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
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
            from ..utils.design_tokens import current_theme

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
        self._pct.setAlignment(Qt.Alignment(Qt.AlignmentFlag.AlignRight) | Qt.AlignmentFlag.AlignVCenter)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self._title, 0, Qt.AlignmentFlag.AlignTop)
        header.addStretch(1)
        header.addWidget(self._pct, 0, Qt.AlignmentFlag.AlignTop)
        self._layout.addLayout(header)

        self._usage = QLabel("")
        self._layout.addSpacing(2)
        self._layout.addWidget(self._usage)

        # 堆叠比例条
        self._layout.addSpacing(8)
        self._bar = UsageBar(self)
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

        # 图例容器
        self._legend_host = QWidget(self)
        self._legend_layout = QVBoxLayout(self._legend_host)
        self._legend_layout.setContentsMargins(0, 0, 0, 0)
        self._legend_layout.setSpacing(4)
        self._layout.addWidget(self._legend_host)

        # 压缩块（外包裹带上边距，整块隐藏时不留空隙）
        self._compact_wrap = QWidget(self)
        cw = self._compact_wrap_layout = QVBoxLayout(self._compact_wrap)
        cw.setContentsMargins(0, 12, 0, 0)
        cw.setSpacing(0)
        self._compact_panel = QFrame(self._compact_wrap)
        self._compact_panel.setObjectName("ctxCompactPanel")
        cp = self._compact_panel_layout = QVBoxLayout(self._compact_panel)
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

    def _apply_theme_styles(self):
        """把主题色回填到静态控件（每次显示前调用，跟随主题切换）。"""
        fam = get_font_family_css()
        style = (
            fam,
            font_size_css(11),
            font_size_css(12),
            font_size_css(13),
            self._text_primary,
            self._text_secondary,
            self._text_muted,
            self._soft_bg,
            self._divider,
        )
        if getattr(self, "_style_key", None) == style:
            return
        self._style_key = style
        self._title.setStyleSheet(f"color: {self._text_primary}; font-weight: 600; {fam} {font_size_css(13)}")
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
            val_lb.setStyleSheet(f"color: {self._text_primary}; font-weight: 600; {fam} {font_size_css(12)}")

    # ---------- 数据更新 ----------
    def set_data(self, data: Dict, force: bool = False):
        self._data = data or {}
        self._refresh(force=force)

    def update_cache_stats(self, cache: Dict) -> bool:
        """已有用量时只刷新统计行。空状态切换仍由整卡刷新处理。"""
        if not self._data or self._data.get("empty"):
            return False
        if self._data.get("cache") == cache:
            return True
        self._data["cache"] = cache
        if not self.isVisible():
            self._refresh_pending = True
        else:
            self._rebuild_stats(cache, self._data.get("pruned_tokens", 0))
            self.adjustSize()
        return True

    def showEvent(self, a0):
        super().showEvent(a0)
        # show 前已确定最终尺寸，只有隐藏时暂缓的更新需要补刷。
        if self._refresh_pending:
            self._refresh()

    def prepare_for_show(self):
        """在 show 之前把布局尺寸稳定到最终值。

        legend 行等子控件未 polish 时 QSS 字体度量不生效，直接 adjustSize()
        得到的是偏小尺寸（实测 111 vs 真实 190）。拿这个尺寸定位会让向上弹出的
        气泡错位、show 后尺寸跳变产生闪烁。此处递归 polish + 激活全部布局，
        确保 adjustSize() 一次算准。
        """
        # 显示后新增的行已在 _update_rows 内逐个 polish。布局仍需激活，尤其是行数减少时。
        if not self.isVisible():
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
            self._usage.setText("开始对话后，可在这里查看用量。")
            self._bar.refresh_theme()
            self._bar.set_segments([])
            self._rebuild_legend([])
            self._legend_head_wrap.setVisible(False)
            self._rebuild_compaction({}, 0, 0)
            self._rebuild_stats({}, 0)
            self.adjustSize()
            return

        used = int(data.get("used_tokens", 0) or 0)
        budget = int(data.get("budget_tokens", 0) or 0)
        percent = float(data.get("percent", 0) or 0)
        ring_color = data.get("ring_color", "#5aa9ff")
        breakdown: List[Dict] = data.get("breakdown", []) or []

        # 占比文字（变色）
        self._set_pct_text(format_context_percent(percent) if budget else "—", ring_color)
        budget_txt = f"{budget:,}" if budget else "—"
        self._usage.setText(f"已用 {used:,} / {budget_txt} tokens")

        self._bar.refresh_theme()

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
        self._bar.set_segments([(frac, _parse_color(color, "#888888")) for frac, color in segments])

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
        set_style_sheet_if_changed(
            self._pct, f"color: {color}; font-weight: 700; {get_font_family_css()} {font_size_css(21)}"
        )

    def _update_rows(self, layout, rows):
        while layout.count() > len(rows):
            old = layout.takeAt(layout.count() - 1).widget()
            old.hide()
            old.deleteLater()
        for index, values in enumerate(rows):
            if index < layout.count():
                layout.itemAt(index).widget().bind(self, *values)
                continue
            row = _UsageRow(layout.parentWidget())
            row.bind(self, *values)
            layout.addWidget(row)
            row.show()
            row.ensurePolished()
            for child in row.findChildren(QLabel):
                child.ensurePolished()
        layout.activate()

    def _rebuild_legend(self, breakdown: List[Dict]):
        tokens = [int(b.get("tokens", 0) or 0) for b in breakdown]
        rows = [
            (b.get("color", "#888888"), b.get("label", ""), value, pct)
            for b, value, pct in zip(breakdown, tokens, _split_percents(tokens))
        ]
        self._update_rows(self._legend_layout, rows)

    def _rebuild_compaction(self, compaction: Dict, normal_tokens: int, compacted_tokens: int):
        if not compaction.get("active"):
            self._compact_wrap.setVisible(False)
            return
        self._compact_wrap.setVisible(True)
        total = normal_tokens + compacted_tokens
        self._compact_rows_host.setVisible(total > 0)
        if total > 0:
            from ..utils.design_tokens import Colors

            Colors.refresh()
            pcts = _split_percents([compacted_tokens, normal_tokens])
            retained_color = self._data.get("ring_color", "#5aa9ff")
            self._update_rows(
                self._compact_rows_layout,
                [
                    (Colors.RING_COMPACTED, "压缩摘要", compacted_tokens, pcts[0]),
                    (retained_color, "未压缩（保留）", normal_tokens, pcts[1]),
                ],
            )
            self._compact_panel_layout.activate()
            self._compact_wrap_layout.activate()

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
        requests = int(cache.get("requests") or 0)
        unknown = int(cache.get("cache_unknown") or 0)
        if hit > 0 or requests > unknown:
            parts.append(f"{int(round(hit * 100))}%")
        if unknown:
            parts.append(f"{unknown} 次未上报" if unknown < requests else "未上报")
        if savings > 0 and not unknown:
            parts.append(f"省 ${savings:.2f}" if savings >= 0.01 else "省 < $0.01")
        has_cache = bool(parts)
        if has_cache:
            self._cache_key.setText("缓存命中")
            self._cache_val.setText(" · ".join(parts))
        self._cache_row.setVisible(has_cache)

        self._stats_wrap.setVisible(has_pruned or has_cache)

    # ---------- 绘制卡片背景（圆角 + 边框） ----------
    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        bg = _parse_color(self._card_bg, "#212126")
        painter.setBrush(bg)
        r = 12
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), r, r)

        # 边框
        painter.setPen(_parse_color(self._border, "#3d3d3d"))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), r, r)
        painter.setPen(Qt.PenStyle.NoPen)
