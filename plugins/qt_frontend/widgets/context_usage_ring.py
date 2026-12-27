# -*- coding: utf-8 -*-

from math import sin, tau

from PyQt5.QtCore import QRectF, Qt, QTimer, QVariantAnimation
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QAbstractButton

from ..utils.design_tokens import Animations, Colors, qcolor_from_token
from ..utils.motion import retarget
from .context_usage_tooltip import ContextBreakdownTooltip
from .usage_feedback import USAGE_RING_RADIUS, USAGE_RING_SIZE, position_usage_tip


_MIN_WATER_RATE = 0.05


class ContextUsageRing(QAbstractButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._percent = 0
        self._shown_percent = 0.0
        self._arc_motion = None
        self._sync_colors()
        self._track_color = self._compute_track_color()
        self._normal_tokens = 0
        self._compacted_tokens = 0

        self._used_tokens = 0
        self._budget_tokens = 0
        self._compaction = {}
        self._breakdown = []

        self._cache_hit_rate = 0.0
        self._water_level = 0.0
        self._wave_phase = 0.0
        self._wave_timer = QTimer(self)
        self._wave_timer.setInterval(50)
        self._wave_timer.timeout.connect(self._step_water)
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
        self.setAccessibleDescription("暂无用量数据")
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(self._show_tooltip)
        self.setFixedSize(USAGE_RING_SIZE, USAGE_RING_SIZE)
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

        previous_budget = self._budget_tokens
        self._percent = max(0, min(100, int(percent)))
        if budget_tokens:
            self.setAccessibleDescription(f"已用 {used_tokens} / {budget_tokens} tokens，{self._percent}%")
        else:
            self.setAccessibleDescription(f"已用 {used_tokens} tokens" if used_tokens else "暂无用量数据")
        self._used_tokens = used_tokens
        self._budget_tokens = budget_tokens
        self._normal_tokens = normal_tokens
        self._compacted_tokens = compacted_tokens
        self._compaction = compaction or {}
        self._breakdown = breakdown or []
        self._pruned_tokens = max(0, int(pruned_tokens or 0))

        Colors.refresh()
        self._sync_colors()
        self._rebuild_tooltip()
        self._sync_arc(animate=previous_budget == budget_tokens)

    def _sync_colors(self):
        token = (
            Colors.RING_DANGER
            if self._percent >= 90
            else (Colors.RING_WARNING if self._percent >= 70 else Colors.RING_NORMAL)
        )
        self._ring_color = qcolor_from_token(token)
        self._compacted_color = qcolor_from_token(Colors.RING_COMPACTED)

    def _set_arc(self, value):
        self._shown_percent = value
        self.update()

    def _sync_arc(self, *, animate):
        # 文字和警戒色立即切换。首次显示、清空和不足一像素的变化都直接落位。
        target = float(self._percent)
        motion = self._arc_motion
        if animate and self.isVisible() and self._budget_tokens and target and Animations.motion_enabled():
            if motion is not None and motion.state() == motion.Running and motion.endValue() == target:
                self.update()
                return
            if abs(target - self._shown_percent) >= 2:
                if motion is None:
                    motion = self._arc_motion = QVariantAnimation(self)
                    motion.valueChanged.connect(self._set_arc)
                if retarget(
                    motion, self._shown_percent, target, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER
                ):
                    return
        if motion is not None:
            motion.stop()
        self._set_arc(target)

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

        self._sync_water()
        # 缓存统计紧跟用量更新，不再重复构建图例、压缩明细和堆叠条。
        tip = self._tooltip_obj
        if tip is not None:
            if self._empty() or not tip.update_cache_stats(self._cache_data):
                self._rebuild_tooltip()
            elif tip.isVisible():
                position_usage_tip(self, tip)
        self.update()

    def _sync_water(self):
        if self._cache_hit_rate >= _MIN_WATER_RATE and self.isVisible() and Animations.motion_enabled():
            if not self._wave_timer.isActive():
                self._wave_timer.start()
        else:
            self._wave_timer.stop()
            self._water_level = self._cache_hit_rate
            self._wave_phase = 0.0

    def _step_water(self):
        # 只插值绘制水位，命中率数字和颜色始终按最新统计显示。
        delta = self._cache_hit_rate - self._water_level
        self._water_level += delta if abs(delta) < 0.005 else delta * 0.35
        self._wave_phase = (self._wave_phase + tau / 44) % tau
        self.update()

    def _empty(self) -> bool:
        # 切换到空白会话时，缓存统计是字段齐全、数值全零的字典。
        return not (
            self._budget_tokens
            or self._used_tokens
            or self._percent
            or self._breakdown
            or any(self._cache_data.values())
        )

    def _rebuild_tooltip(self, force: bool = False):
        # [PERF T35] 未构造则早退：set_usage 2Hz 调用本方法，tooltip 未 hover
        # 过时构造它纯属浪费（构造含 13 处 setStyleSheet + legend 重建）。
        if self._tooltip_obj is None:
            return
        self._tooltip.set_data(
            {
                "empty": self._empty(),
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
        self._tooltip_timer.stop()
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
            from ..utils.theme_manager import theme_manager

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
        self._sync_colors()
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

    def _hide_tooltip(self):
        self._tooltip_timer.stop()
        if self._tooltip_obj is not None:
            self._tooltip_obj.hide()

    def leaveEvent(self, a0):
        self._hide_tooltip()

    def focusOutEvent(self, event):
        self._hide_tooltip()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
        elif event.key() == Qt.Key_Escape and self._tooltip_obj is not None and self._tooltip_obj.isVisible():
            self._hide_tooltip()
        else:
            super().keyPressEvent(event)

    def showEvent(self, a0):
        super().showEvent(a0)
        self._sync_water()

    def hideEvent(self, a0):
        self._wave_timer.stop()
        self._water_level = self._cache_hit_rate
        if self._arc_motion is not None:
            self._arc_motion.stop()
        self._shown_percent = float(self._percent)
        self._hide_tooltip()
        super().hideEvent(a0)

    def wheelEvent(self, a0):
        if a0 is not None:
            a0.ignore()

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        stroke_w = 2.0
        cx, cy = self.width() / 2, self.height() / 2
        radius = USAGE_RING_RADIUS - stroke_w / 2
        rect = QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius)

        if self.hasFocus():
            painter.setPen(QPen(qcolor_from_token(Colors.TEXT_ACCENT), 1))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)

        # 没有可画的进度和缓存水位时显示信息图标，避免空环看起来像单选框。
        if not self._shown_percent and self._cache_hit_rate < _MIN_WATER_RATE:
            ink = qcolor_from_token(Colors.TEXT_SECONDARY)
            painter.setPen(QPen(ink, stroke_w))
            painter.drawEllipse(rect)
            painter.translate(cx, cy)
            painter.setPen(QPen(ink, 2, Qt.SolidLine, Qt.RoundCap))
            painter.drawPoint(0, -5)
            painter.drawLine(0, 0, 0, 5)
            return

        # === 水填效果：缓存命中率 ===
        if self._cache_hit_rate >= _MIN_WATER_RATE:
            inner_rect = rect.adjusted(1, 1, -1, -1)
            surface = inner_rect.bottom() - inner_rect.height() * self._water_level

            # 裁剪到圆形区域
            clip_path = QPainterPath()
            clip_path.addEllipse(inner_rect)
            painter.setClipPath(clip_path)

            # 渐变填充 (从底部向上)
            grad = QLinearGradient(
                inner_rect.center().x(), inner_rect.bottom(), inner_rect.center().x(), inner_rect.top()
            )
            token = (
                Colors.REALTIME_SUCCESS
                if self._cache_hit_rate >= 0.8
                else (Colors.RING_WARNING if self._cache_hit_rate >= 0.5 else Colors.REALTIME_ERROR)
            )
            fill = QColor(qcolor_from_token(token))
            fill.setAlpha(160)
            grad.setColorAt(0.0, fill)
            fill.setAlpha(60)
            grad.setColorAt(1.0, fill)

            water = QPainterPath()
            water.moveTo(inner_rect.bottomLeft())
            amplitude = 1.2 if self._wave_timer.isActive() else 0.0
            for i in range(17):
                t = i / 16
                y = surface + amplitude * sin(tau * t - self._wave_phase)
                water.lineTo(inner_rect.left() + t * inner_rect.width(), y)
            water.lineTo(inner_rect.bottomRight())
            water.closeSubpath()
            painter.fillPath(water, grad)
            painter.setClipping(False)

        # === 背景轨道 ===
        start_angle = 90 * 16
        track_pen = QPen(self._track_color, stroke_w)
        painter.setPen(track_pen)
        painter.drawArc(rect, 0, 360 * 16)

        total_tokens = self._normal_tokens + self._compacted_tokens
        total_span = int(360 * 16 * (self._shown_percent / 100.0))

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
