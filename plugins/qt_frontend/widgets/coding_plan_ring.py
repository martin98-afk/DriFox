# -*- coding: utf-8 -*-
"""
3层同心圆套餐用量控件

显示 5小时限额（外层）/ 一周限额（中层）/ 一月限额（内层）
三层同心圆弧，类似 ContextUsageRing 风格。
只有数据可用时才显示。

Tooltip 改造为自定义弹出控件（带 3 个进度条），显示用量百分比、
重置时刻，百分比独立右对齐。
"""

import time
from datetime import datetime, timedelta

from PyQt5.QtCore import QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter, QPen
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..utils.color_parse import parse_color as _parse_color_shared
from ..utils.design_tokens import font_size_css
from ..utils.appearance import get_font_family_css
from .usage_feedback import USAGE_RING_RADIUS, USAGE_RING_SIZE, UsageBar, position_usage_tip

# 各层对应的标签和颜色基调
LAYER_CONFIG = [
    {"key": "rolling", "label": "5小时用量", "hue": "#5aa9ff"},  # 蓝色系
    {"key": "weekly", "label": "每周用量", "hue": "#9b59b6"},  # 紫色系
    {"key": "monthly", "label": "每月用量", "hue": "#2ecc71"},  # 绿色系
]


def _rate_color(base_color: QColor, percent: int) -> QColor:
    """根据用量百分比调整颜色饱和度/明度"""
    if percent >= 90:
        return QColor("#ff6b6b")  # 红色
    if percent >= 70:
        return QColor("#f6c453")  # 黄色
    # 正常范围：用 base_color，稍微根据百分比调暗
    r = base_color.red()
    g = base_color.green()
    b = base_color.blue()
    factor = 1.0 - (percent / 100.0) * 0.3
    return QColor(
        min(255, int(r * factor + 50 * (1 - factor))),
        min(255, int(g * factor + 50 * (1 - factor))),
        min(255, int(b * factor + 50 * (1 - factor))),
    )


def _format_reset_abs(reset_ts, now: float | None = None) -> str:
    """绝对重置时刻：当天 HH:MM / 明天 HH:MM / 更远 MM/DD HH:MM，统一带「重置」后缀。"""
    if not reset_ts:
        return ""
    try:
        now_ts = time.time() if now is None else now
        dt = datetime.fromtimestamp(float(reset_ts))
        now_dt = datetime.fromtimestamp(now_ts)
        if dt.date() == now_dt.date():
            label = dt.strftime("%H:%M")
        elif dt.date() == (now_dt.date() + timedelta(days=1)):
            label = "明天 " + dt.strftime("%H:%M")
        else:
            label = dt.strftime("%m/%d %H:%M")
        return f"{label} 重置"
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _parse_color(value, fallback: str = "#212126") -> QColor:
    """将主题色字符串解析为 QColor（已收敛到 color_parse.parse_color）。"""
    return _parse_color_shared(value, fallback)


class CodingPlanTooltip(QWidget):
    """套餐用量浮动卡片 — 带 3 个进度条"""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowFlags(Qt.WindowType.ToolTip) | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._theme_version = self._current_theme_version()
        self._load_theme_colors()
        self._build_ui()

    @staticmethod
    def _current_theme_version() -> int:
        try:
            from ..utils.theme_refresh import ThemeRefreshCoordinator

            return ThemeRefreshCoordinator.get_version()
        except Exception:
            return -1

    def _apply_theme(self):
        """重读主题色并重建样式表 + 进度条轨道色"""
        self._theme_version = self._current_theme_version()
        self._load_theme_colors()
        self._apply_sheet()
        for _, _, _, bar in self._layer_rows:
            bar.refresh_theme()
        self.update()

    def _sync_theme(self) -> bool:
        """主题版本变化时才重建样式（set_data 每 60s 被轮询驱动，避免重复 repolish）"""
        if self._current_theme_version() == self._theme_version:
            return False
        self._apply_theme()
        return True

    def _load_theme_colors(self):
        """从当前主题读取卡片背景/边框/文字色"""
        try:
            from ..utils.design_tokens import current_theme

            theme = current_theme()
        except Exception:
            theme = {}
        self._card_bg = theme.get("card_bg_solid") or "rgba(33, 33, 38, 0.96)"
        self._border = theme.get("border") or "#3d3d3d"
        self._text_primary = theme.get("text_primary") or "#ffffff"
        self._text_secondary = theme.get("text_secondary") or "rgba(255, 255, 255, 0.5)"

    def _build_ui(self):
        self._layout = QVBoxLayout(self)
        self.setMinimumWidth(300)
        self._layout.setContentsMargins(12, 14, 12, 14)
        self._layout.setSpacing(6)

        # 标题
        self._title = QLabel("套餐用量")
        self._title.setObjectName("planTitle")
        self._layout.addWidget(self._title)

        # 3 层行容器（避免每次重建整个 layout）
        self._percent_labels = []
        self._layer_rows: list = []  # [(container, label_w, reset_w, bar), ...]

        for cfg in LAYER_CONFIG:
            container = QWidget(self)
            vlay = QVBoxLayout(container)
            vlay.setContentsMargins(0, 4, 0, 0)
            vlay.setSpacing(6)

            # 标题行：标签 + 下次重置时间
            hrow = QHBoxLayout()
            hrow.setSpacing(8)

            label_w = QLabel(cfg["label"], container)
            label_w.setObjectName("planLabel")

            reset_w = QLabel("", container)
            reset_w.setObjectName("planReset")

            hrow.addWidget(label_w)
            hrow.addStretch(1)
            hrow.addWidget(reset_w)
            percent = QLabel(container)
            percent.setObjectName("planPercent")
            percent.setAlignment(Qt.Alignment(Qt.AlignmentFlag.AlignRight) | Qt.AlignmentFlag.AlignVCenter)
            hrow.addWidget(percent)
            self._percent_labels.append(percent)
            vlay.addLayout(hrow)

            bar = UsageBar(container)
            vlay.addWidget(bar)

            self._layout.addWidget(container)
            self._layer_rows.append((container, label_w, reset_w, bar))

        # 批2：样式收敛——objectName 选择器 + 容器级一次 setStyleSheet，
        # 替代循环内逐 QLabel 逐次 set（构造期 7 次 → 1 次）
        self._apply_sheet()

    # ---------- 数据更新 ----------

    def set_data(self, layers: dict):
        """layers: {"rolling": {"percent": int, "reset_sec": int}, ...}"""
        self._sync_theme()

        has_any = False
        for i, cfg in enumerate(LAYER_CONFIG):
            key = cfg["key"]
            data = layers.get(key) or {}
            pct = data.get("percent")
            reset_sec = data.get("reset_sec")
            reset_at = data.get("reset_at")
            container, label_w, reset_w, bar = self._layer_rows[i]

            if pct is not None:
                has_any = True
                pct_int = max(0, min(100, int(pct)))
                if not reset_at and reset_sec and reset_sec > 0:
                    reset_at = time.time() + float(reset_sec)
                reset_w.setText(_format_reset_abs(reset_at) or "即将重置")
                container.setVisible(True)
                self._percent_labels[i].setText(f"{pct_int}%")
                bar.set_segments([(pct_int / 100, _rate_color(QColor(cfg["hue"]), pct_int))])
            else:
                container.setVisible(False)

        self._title.setVisible(has_any)
        self.adjustSize()

    def _apply_sheet(self):
        """容器级一次性样式表（批2：objectName 选择器替代逐 QLabel set）"""
        self.setStyleSheet(
            f"""
            QLabel#planTitle {{
                color: {self._text_primary}; font-weight: 600; {get_font_family_css()} {font_size_css(13)}
            }}
            QLabel#planLabel {{
                color: {self._text_primary}; {get_font_family_css()} {font_size_css(12)}
            }}
            QLabel#planPercent {{
                color: {self._text_primary}; font-weight: 600; {get_font_family_css()} {font_size_css(12)}
            }}
            QLabel#planReset {{
                color: {self._text_secondary}; {get_font_family_css()} {font_size_css(11)}
            }}
        """
        )
        for label in self._percent_labels:
            label.ensurePolished()
            label.setFixedWidth(label.fontMetrics().horizontalAdvance("100%") + 3)

    def refresh_theme(self):
        """主题切换时刷新配色（调用方已确认主题变化，无条件重建）"""
        self._apply_theme()

    # ---------- 绘制卡片背景 ----------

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


# ─── 主控件 ──────────────────────────────────


class CodingPlanRing(QWidget):
    """3层同心圆套餐用量显示

    最外层: 5小时限额 (rolling)
    中间层: 一周限额 (weekly)
    最内层: 一月限额 (monthly)

    只有数据可用时才显示，否则隐藏。
    """

    def __init__(self, parent=None):
        super().__init__(parent)

        # 三层数据
        self._layers: dict[str, dict] = {
            "rolling": {"percent": None, "reset_sec": None, "reset_at": None},
            "weekly": {"percent": None, "reset_sec": None, "reset_at": None},
            "monthly": {"percent": None, "reset_sec": None, "reset_at": None},
        }
        self._has_data = False

        # 样式参数
        self._track_color = self._compute_track_color()
        self._size = USAGE_RING_SIZE
        self.setFixedSize(self._size, self._size)
        self.setMouseTracking(True)

        self.setAccessibleName("套餐用量")
        self._tooltip_obj = None
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide_tooltip)
        self._tooltip_timer = QTimer(self)
        self._tooltip_timer.setSingleShot(True)
        self._tooltip_timer.timeout.connect(self._show_tooltip)

        # 初始隐藏
        self.setVisible(False)

    def export_live_state(self):
        return self._layers, self._has_data, self.accessibleDescription()

    def restore_live_state(self, state):
        self._layers, self._has_data, description = state
        self.setAccessibleDescription(description)
        return self._has_data == any(layer["percent"] is not None for layer in self._layers.values())

    def set_usage(
        self, rolling: dict | None = None, weekly: dict | None = None, monthly: dict | None = None
    ) -> bool:
        """设置三层用量数据。

        Args:
            rolling: dict with 'percent'(int 0-100) and 'reset_sec'(int)
            weekly: 同上
            monthly: 同上
            任一项为 None 表示该层无数据（不显示该层弧）。

        Returns:
            True 表示数据有更新
        """
        has_any = False
        for key, data in [("rolling", rolling), ("weekly", weekly), ("monthly", monthly)]:
            if data is not None:
                self._layers[key] = {
                    "percent": max(0, min(100, int(data.get("percent", 0)))),
                    "reset_sec": data.get("reset_sec"),
                    "reset_at": data.get("reset_at"),
                }
                has_any = True
            else:
                self._layers[key] = {"percent": None, "reset_sec": None, "reset_at": None}

        old = self._has_data
        self._has_data = has_any

        self.setAccessibleDescription(
            "，".join(
                f"{cfg['label']} {self._layers[cfg['key']]['percent']}%"
                for cfg in LAYER_CONFIG
                if self._layers[cfg["key"]]["percent"] is not None
            )
        )
        if has_any:
            self._rebuild_tooltip()
            self.setVisible(True)
            self.update()
        else:
            self.setVisible(False)

        return old != has_any

    def clear(self):
        """清除数据并隐藏"""
        self._has_data = False
        self.setAccessibleDescription("")
        for key in self._layers:
            self._layers[key] = {"percent": None, "reset_sec": None, "reset_at": None}
        self._hide_tooltip()
        self.setVisible(False)

    @staticmethod
    def _compute_track_color() -> QColor:
        """轨道颜色：浅色用深色半透明，深色用白色半透明"""
        try:
            from ..utils.theme_manager import theme_manager
            if theme_manager.is_light_theme():
                return QColor(0, 0, 0, 40)
        except Exception:
            pass
        return QColor(255, 255, 255, 40)

    def refresh_theme(self):
        """主题切换后刷新轨道颜色及 tooltip 主题色"""
        self._track_color = self._compute_track_color()
        # 显式强刷浮层样式：不依赖 ThemeRefreshCoordinator 版本号的推进时序
        if self._tooltip_obj is not None:
            self._tooltip_obj.refresh_theme()
            self._rebuild_tooltip()
        self.update()

    def refresh_font_size(self):
        if self._tooltip_obj is not None:
            self._tooltip_obj.refresh_theme()
            self._rebuild_tooltip()

    @property
    def _tooltip(self):
        if self._tooltip_obj is None:
            self._tooltip_obj = CodingPlanTooltip()
            self.destroyed.connect(self._tooltip_obj.deleteLater)
            self._tooltip_obj.set_data(self._layers)
        return self._tooltip_obj

    def _rebuild_tooltip(self):
        tip = self._tooltip_obj
        if tip is not None and tip.isVisible():
            tip.set_data(self._layers)
            position_usage_tip(self, tip)

    def _show_tooltip(self):
        if not self._has_data:
            return
        if self._tooltip_obj is not None:
            self._tooltip_obj.set_data(self._layers)
        tip = self._tooltip
        tip.ensurePolished()
        tip.adjustSize()
        position_usage_tip(self, tip)
        before = tip.size()
        tip.show()
        if tip.size() != before:
            position_usage_tip(self, tip)

    def _hide_tooltip(self):
        self._tooltip_timer.stop()
        self._hide_timer.stop()
        if self._tooltip_obj is not None:
            self._tooltip_obj.hide()

    def enterEvent(self, a0):
        self._hide_timer.stop()
        if self._tooltip_obj is None or not self._tooltip_obj.isVisible():
            self._tooltip_timer.start(300)

    def leaveEvent(self, a0):
        self._tooltip_timer.stop()
        if self._tooltip_obj is not None and self._tooltip_obj.isVisible():
            self._hide_timer.start(100)

    def hideEvent(self, a0):
        self._hide_tooltip()
        super().hideEvent(a0)

    def wheelEvent(self, a0):
        if a0 is not None:
            a0.ignore()

    # ── 绘制 ─────────────────────────────────────────

    def paintEvent(self, a0):
        if not self._has_data:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()
        cx = w / 2.0
        cy = h / 2.0

        # 起点：12点钟方向 (90° in Qt = 90*16)
        start_angle = 90 * 16

        # — 外层两个圆环（加粗） —
        ring_params = [
            {"radius": USAGE_RING_RADIUS - 1.5, "stroke": 3.0, "key": "rolling"},
            {"radius": 6.5, "stroke": 2.5, "key": "weekly"},
        ]

        for rp in ring_params:
            key = rp["key"]
            data = self._layers.get(key, {})
            pct = data.get("percent")
            r = rp["radius"]
            sw = rp["stroke"]
            rect = QRectF(cx - r, cy - r, r * 2, r * 2)

            # 背景轨道
            track_pen = QPen(self._track_color, sw)
            painter.setPen(track_pen)
            painter.drawArc(rect, 0, 360 * 16)

            # 用量弧
            if pct is not None and pct > 0:
                base_hue = "#5aa9ff"
                for cfg in LAYER_CONFIG:
                    if cfg["key"] == key:
                        base_hue = cfg["hue"]
                        break
                ring_color = _rate_color(QColor(base_hue), pct)
                span = int(-360 * 16 * (pct / 100.0))
                ring_pen = QPen(ring_color, sw)
                painter.setPen(ring_pen)
                painter.drawArc(rect, start_angle, span)

        # — 最内层：实心圆 + 扇形用量 —
        inner_data = self._layers.get("monthly", {})
        inner_pct = inner_data.get("percent")
        ri = 4.5
        inner_rect = QRectF(cx - ri, cy - ri, ri * 2, ri * 2)

        # 背景实心圆
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._track_color)
        painter.drawEllipse(inner_rect)

        # 用量扇形
        if inner_pct is not None and inner_pct > 0:
            base_hue = "#5aa9ff"
            for cfg in LAYER_CONFIG:
                if cfg["key"] == "monthly":
                    base_hue = cfg["hue"]
                    break
            inner_color = _rate_color(QColor(base_hue), inner_pct)
            span = int(-360 * 16 * (inner_pct / 100.0))
            painter.setBrush(inner_color)
            painter.drawPie(inner_rect, start_angle, span)

        painter.end()
