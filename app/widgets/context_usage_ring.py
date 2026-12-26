# -*- coding: utf-8 -*-

from PyQt5.QtCore import QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QWidget

from app.utils.design_tokens import Colors
from app.widgets.context_usage_tooltip import ContextBreakdownTooltip
from app.widgets.usage_feedback import position_usage_tip


class ContextUsageRing(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._percent = 0
        self._ring_color = QColor("#5aa9ff")
        self._compacted_color = QColor("#9b59b6")
        self._track_color = self._compute_track_color()
        self._normal_tokens = 0
        self._compacted_tokens = 0

        self._used_tokens = 0
        self._budget_tokens = 0
        self._compaction = {}
        self._breakdown = []

        self._cache_hit_rate = 0.0
        self._cache_per_request_hit_rate = 0.0
        self._cache_total_input_hit_rate = 0.0
        self._cache_read_tokens = 0
        self._cache_write_tokens = 0
        self._cache_cost_savings = 0.0
        self._cache_hits = 0
        self._cache_misses = 0
        self._requests = 0
        self._cache_data = {}

        self.setAccessibleName("上下文占用")
        self.setFixedSize(22, 22)
        self.setMouseTracking(True)

        # [PERF T35] tooltip 懒创建：ContextBreakdownTooltip 构造含 13 处
        # setStyleSheet + legend 子控件树构建，而 set_usage 以 2Hz 频率调用，
        # 大多数会话从未 hover 过圆环 → 白付构造开销。
        # 内部用 _tooltip_obj 持有实例，_tooltip 暴露为惰性 property：
        # 任何外部读（含既有测试 / 其他调用点）都拿到已构造实例，零调用方改动。
        self._tooltip_obj = None
        self._tooltip_timer = QTimer(self)
        self._tooltip_timer.setSingleShot(True)
        self._tooltip_timer.timeout.connect(self._show_tooltip)

    @property
    def _tooltip(self):
        """惰性 tooltip（首次读取时构造，并立即用当前状态补一次数据）

        补数据的原因：set_usage 高频路径走 _rebuild_tooltip 早退（不构造），
        首次读取发生在数据已更新之后 —— 若不补，调用方会看到空 tooltip。
        """
        if self._tooltip_obj is None:
            self._tooltip_obj = ContextBreakdownTooltip()
            self._rebuild_tooltip()  # 此时 _tooltip_obj 非 None，不会递归早退
        return self._tooltip_obj

    def _ensure_tooltip(self):
        """显式确保 tooltip 已构造（读取即构造，语义等同访问 _tooltip）"""
        return self._tooltip

    def set_usage(
        self,
        percent: int,
        used_tokens: int,
        budget_tokens: int,
        compaction: dict | None = None,
        normal_tokens: int = 0,
        compacted_tokens: int = 0,
        breakdown: list | None = None,
        pruned_tokens: int = 0,
    ):

        self._percent = max(0, min(100, int(percent)))
        self.setAccessibleDescription(f"已用 {used_tokens} / {budget_tokens} tokens，{self._percent}%")
        self._used_tokens = used_tokens
        self._budget_tokens = budget_tokens
        self._normal_tokens = normal_tokens
        self._compacted_tokens = compacted_tokens
        self._compaction = compaction or {}
        self._breakdown = breakdown or []
        self._pruned_tokens = max(0, int(pruned_tokens or 0))

        Colors.refresh()
        ring_normal = QColor(Colors.RING_NORMAL)
        ring_warning = QColor(Colors.RING_WARNING)
        ring_danger = QColor(Colors.RING_DANGER)
        ring_compacted = QColor(Colors.RING_COMPACTED)

        if self._percent >= 90:
            self._ring_color = ring_danger
        elif self._percent >= 70:
            self._ring_color = ring_warning
        else:
            self._ring_color = ring_normal
        self._compacted_color = ring_compacted

        self._rebuild_tooltip()
        self.update()

    def set_cache_stats(
        self,
        hit_rate: float = 0.0,
        read_tokens: int = 0,
        write_tokens: int = 0,
        cost_savings: float = 0.0,
        per_request_hit_rate: float = 0.0,
        total_input_hit_rate: float = 0.0,
        cache_hits: int = 0,
        cache_misses: int = 0,
        requests: int = 0,
        cache_unknown: int = 0,
    ):
        self._cache_hit_rate = max(0.0, min(1.0, hit_rate))
        self._cache_per_request_hit_rate = max(0.0, min(1.0, per_request_hit_rate))
        self._cache_total_input_hit_rate = max(0.0, min(1.0, total_input_hit_rate))
        self._cache_read_tokens = read_tokens
        self._cache_write_tokens = write_tokens
        self._cache_cost_savings = cost_savings
        self._cache_hits = cache_hits
        self._cache_misses = cache_misses
        self._requests = requests

        self._cache_data = {
            "hit_rate": self._cache_hit_rate,
            "read_tokens": self._cache_read_tokens,
            "write_tokens": self._cache_write_tokens,
            "cost_savings": self._cache_cost_savings,
            "per_request_hit_rate": self._cache_per_request_hit_rate,
            "total_input_hit_rate": self._cache_total_input_hit_rate,
            "cache_hits": self._cache_hits,
            "cache_misses": self._cache_misses,
            "requests": self._requests,
            "cache_unknown": cache_unknown,
        }

        self._rebuild_tooltip()
        self.update()

    def _rebuild_tooltip(self, force: bool = False):
        # [PERF T35] 未构造则早退：set_usage 2Hz 调用本方法，tooltip 未 hover
        # 过时构造它纯属浪费（构造含 13 处 setStyleSheet + legend 重建）。
        if self._tooltip_obj is None:
            return
        self._tooltip.set_data(
            {
                "empty": not (self._budget_tokens or self._percent or self._breakdown or self._cache_data),
                "used_tokens": self._used_tokens,
                "budget_tokens": self._budget_tokens,
                "percent": self._percent,
                "ring_color": self._ring_color.name(),
                "compaction": self._compaction,
                "normal_tokens": self._normal_tokens,
                "compacted_tokens": self._compacted_tokens,
                "breakdown": self._breakdown,
                "cache": self._cache_data,
                "pruned_tokens": getattr(self, "_pruned_tokens", 0),
            },
            force=force,
        )
        # 可见期间数据更新（流式 2Hz）会改变气泡高度；不跟随重定位的话，
        # 向上弹出的气泡会向下长、盖住圆环和鼠标
        if self._tooltip_obj.isVisible():
            self._position_tooltip()

    def _position_tooltip(self):
        tip = self._tooltip
        tip.prepare_for_show()
        position_usage_tip(self, tip)

    def _show_tooltip(self):
        tip = self._ensure_tooltip()
        self._rebuild_tooltip(force=True)
        if tip.isVisible():
            return
        # 首帧前完成字体度量和定位，避免气泡在指针下方闪现。
        tip.winId()
        self._position_tooltip()
        before = tip.size()
        tip.show()
        if tip.size() != before:
            self._position_tooltip()

    @staticmethod
    def _compute_track_color() -> QColor:
        """计算轨道颜色：浅色主题用深色半透明，深色主题用白色半透明"""
        try:
            from app.utils.theme_manager import theme_manager

            if theme_manager.is_light_theme():
                return QColor(0, 0, 0, 40)
        except Exception:
            pass
        return QColor(255, 255, 255, 40)

    def refresh_theme(self):
        """主题切换后刷新环颜色、轨道颜色及 tooltip 主题色

        调用者保证在调用前 Colors 已 refresh（dispatch_refresh 或 _apply_runtime_ui_settings
        的 preamble 中均会调用），因此此处直接读取 Colors 缓存值。
        """
        # 重新读取环主色（Colors 随主题变化）
        ring_normal = QColor(Colors.RING_NORMAL)
        ring_warning = QColor(Colors.RING_WARNING)
        ring_danger = QColor(Colors.RING_DANGER)
        ring_compacted = QColor(Colors.RING_COMPACTED)

        if self._percent >= 90:
            self._ring_color = ring_danger
        elif self._percent >= 70:
            self._ring_color = ring_warning
        else:
            self._ring_color = ring_normal
        self._compacted_color = ring_compacted

        # 轨道颜色
        self._track_color = self._compute_track_color()

        # tooltip 主题色随主题变化
        self._rebuild_tooltip()
        self.update()

    def refresh_font_size(self):
        """字号变化后刷新 tooltip 内 QLabel 字号

        ContextBreakdownTooltip 不是 main_window 的子组件（独立 Tooltip 窗口），
        apply_font_size_to_widget() 的 findChildren 找不到它，所以这里手动触发
        _rebuild_tooltip() 让 _refresh() 用新的 font_size_css(N) 重新设置 stylesheet。
        """
        self._rebuild_tooltip()
        self.update()

    def enterEvent(self, a0):
        self._tooltip_timer.start(300)

    def leaveEvent(self, a0):
        self._tooltip_timer.stop()
        if self._tooltip_obj is not None:
            self._tooltip_obj.hide()

    def hideEvent(self, a0):
        self._tooltip_timer.stop()
        if self._tooltip_obj is not None:
            self._tooltip_obj.hide()
        super().hideEvent(a0)

    def wheelEvent(self, a0):
        if a0 is not None:
            a0.ignore()

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()
        margin = 3
        stroke_w = 2.0

        # === 水填效果：缓存命中率 ===
        if self._cache_hit_rate >= 0.05:
            inner_rect = QRectF(margin + 1, margin + 1, w - 2 * (margin + 1), h - 2 * (margin + 1))
            fill_h = inner_rect.height() * self._cache_hit_rate

            # 裁剪到圆形区域
            clip_path = QPainterPath()
            clip_path.addEllipse(inner_rect)
            painter.setClipPath(clip_path)

            # 渐变填充 (从底部向上)
            grad = QLinearGradient(
                inner_rect.center().x(), inner_rect.bottom(), inner_rect.center().x(), inner_rect.top()
            )
            if self._cache_hit_rate >= 0.8:
                grad.setColorAt(0.0, QColor(74, 222, 128, 160))
                grad.setColorAt(1.0, QColor(74, 222, 128, 60))
            elif self._cache_hit_rate >= 0.5:
                grad.setColorAt(0.0, QColor(250, 204, 21, 160))
                grad.setColorAt(1.0, QColor(250, 204, 21, 60))
            else:
                grad.setColorAt(0.0, QColor(248, 113, 113, 160))
                grad.setColorAt(1.0, QColor(248, 113, 113, 60))

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(grad)
            painter.drawRect(
                int(inner_rect.left()), int(inner_rect.bottom() - fill_h), int(inner_rect.width()), int(fill_h) + 1
            )

            painter.setClipping(False)

        # === 背景轨道 ===
        rect = self.rect().adjusted(margin, margin, -margin, -margin)
        start_angle = 90 * 16
        track_pen = QPen(self._track_color, stroke_w)
        painter.setPen(track_pen)
        painter.drawArc(rect, 0, 360 * 16)

        total_tokens = self._normal_tokens + self._compacted_tokens
        total_span = int(360 * 16 * (self._percent / 100.0))

        if total_tokens > 0 and self._compacted_tokens > 0 and total_span > 0:
            # 压缩段按真实比例只占已用弧的极小角（7% × 5% ≈ 1.2°，22px 环上不足
            # 1px，实际看不见）。给压缩段保底 10° 可见角，剩余角度给保留段；
            # 总弧长仍等于占用量，不改变「用了多少」的语义。
            real_compacted = total_span * self._compacted_tokens / total_tokens
            min_compacted_span = 10 * 16  # 10°
            if real_compacted >= min_compacted_span:
                compacted_span = int(real_compacted)
            else:
                compacted_span = min(min_compacted_span, total_span // 2)
            normal_span = total_span - compacted_span

            compacted_pen = QPen(self._compacted_color, stroke_w)
            painter.setPen(compacted_pen)
            painter.drawArc(rect, start_angle, -compacted_span)

            ring_pen = QPen(self._ring_color, stroke_w)
            painter.setPen(ring_pen)
            painter.drawArc(rect, start_angle - compacted_span, -normal_span)
        else:
            ring_pen = QPen(self._ring_color, stroke_w)
            painter.setPen(ring_pen)
            painter.drawArc(rect, start_angle, -total_span)
