# -*- coding: utf-8 -*-

from functools import lru_cache
from math import cos, sin, tau

from PyQt5.QtCore import QAbstractAnimation, QRectF, Qt, QTimer, QVariantAnimation
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PyQt5.QtWidgets import QAbstractButton

from ..utils.design_tokens import Animations, Colors, qcolor_from_token
from ..utils.motion import retarget
from .context_usage_tooltip import ContextBreakdownTooltip, format_context_percent
from .usage_feedback import USAGE_RING_RADIUS, USAGE_RING_SIZE, position_usage_tip


_WATER_RADIUS = USAGE_RING_RADIUS - 2.75  # 1× 屏对角像素也不侵入半径 9 的外环


# 动画每 50 ms 重画。只复用单位坐标下的静态图元，实际栅格化仍由当前屏幕的 painter 完成。
_WAVE_POINTS = tuple((x, 3.1 * x, 3.8 * x, 6.4 * x) for x in (i / 8 - 1 for i in range(17)))


@lru_cache(maxsize=1)
def _water_sphere():
    sphere = QPainterPath()
    sphere.addEllipse(QRectF(-1, -1, 2, 2))
    shade = QRadialGradient(0, 0, 1)
    shade.setColorAt(0.58, Qt.GlobalColor.transparent)
    shade.setColorAt(1, QColor(0, 30, 39, 130))
    glint = QRadialGradient(-0.38, -0.55, 0.32)
    glint.setColorAt(0, QColor(223, 255, 246, 94))
    glint.setColorAt(1, Qt.GlobalColor.transparent)
    return sphere, shade, glint


@lru_cache(maxsize=8)
def _water_colors(dark, light, center_y):
    tint = QColor(light)
    tint.setAlpha(110)
    base = QRadialGradient(-0.2, center_y, 1.45)
    base.setColorAt(0, QColor(light))
    base.setColorAt(1, QColor(dark))
    return tint, base


@lru_cache(maxsize=8)
def _flat_water(surface):
    # 满水位和关闭动效时两条水平线不随相位变化。保留相同的采样点与闭合方向。
    paths = []
    for y in (surface - 0.045, surface):
        path = QPainterPath()
        path.moveTo(-1, 1)
        for x, *_ in _WAVE_POINTS:
            path.lineTo(x, y)
        path.lineTo(1, 1)
        path.closeSubpath()
        paths.append(path)
    return tuple(paths)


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
        self._cache_session_id = ""
        self._cache_pending = False
        self._cache_live = False
        self._hit_flash = None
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
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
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

    def export_live_state(self):
        # 只迁移业务快照。定时器、动画、浮层和信号连接由新实例独立持有。
        return {
            "usage": (
                self._percent,
                self._used_tokens,
                self._budget_tokens,
                dict(self._compaction),
                self._normal_tokens,
                self._compacted_tokens,
                list(self._breakdown),
                getattr(self, "_pruned_tokens", 0),
            ),
            "cache": dict(self._cache_data),
            "session": getattr(self, "_cache_session_id", ""),
            "pending": getattr(self, "_cache_pending", False),
            "live": getattr(self, "_cache_live", False),
        }

    def restore_live_state(self, state):
        self.set_usage(*state["usage"])
        if state["cache"]:
            self.set_cache_stats(**state["cache"], session_id=state["session"], pending=state["pending"])
            # 迁移已有命中记录无需重放本轮命中动画。
            self._cache_live = state["live"]
        return self.export_live_state() == state

    @property
    def _tooltip(self):
        """惰性 tooltip（首次读取时构造，并立即用当前状态补一次数据）

        补数据的原因：set_usage 高频路径走 _rebuild_tooltip 早退（不构造），
        首次读取发生在数据已更新之后 —— 若不补，调用方会看到空 tooltip。
        """
        if self._tooltip_obj is None:
            self._tooltip_obj = ContextBreakdownTooltip()
            # 独立浮层没有 Qt 父对象，旧环退役时外部即使还持有 Python 引用也要释放它。
            self.destroyed.connect(self._tooltip_obj.deleteLater)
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
        # 大窗口按整百分比绘制会让数千个新增 Token 在圆环上完全不可见。
        value = used_tokens * 100 / budget_tokens if budget_tokens > 0 else percent
        self._percent = max(0, min(100, value))
        if budget_tokens:
            self.setAccessibleDescription(f"已用 {used_tokens} / {budget_tokens} tokens，{format_context_percent(self._percent)}")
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
            if (
                motion is not None
                and motion.state() == QAbstractAnimation.State.Running
                and motion.endValue() == target
            ):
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
        *,
        session_id: str = "",
        pending: bool = False,
        live: bool = False,
    ):
        switched = session_id != self._cache_session_id
        # 聚合命中率可能连续相同，按本轮新增命中次数触发，历史快照不重播。
        new_hit = (
            live
            and cache_hits > 0
            and (not self._cache_live or requests < self._requests or cache_hits > self._cache_hits)
        )
        self._cache_session_id = session_id
        self._cache_pending = pending
        self._cache_live = live
        self._cache_hit_rate = max(0.0, min(1.0, hit_rate))
        if switched:
            self._water_level = self._cache_hit_rate
            self._wave_phase = 0.0
        if (switched and not live) or pending:
            self._hit_flash = None
        elif new_hit:
            self._hit_flash = 0.0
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
        if self._cache_hit_rate > 0 and self.isVisible() and Animations.motion_enabled():
            if not self._wave_timer.isActive():
                self._wave_timer.start()
        else:
            self._wave_timer.stop()
            self._water_level = self._cache_hit_rate
            self._wave_phase = 0.0
            self._hit_flash = None

    def _step_water(self):
        # 只插值绘制水位，命中率数字和颜色始终按最新统计显示。
        delta = self._cache_hit_rate - self._water_level
        self._water_level += delta if abs(delta) < 0.005 else delta * 0.35
        self._wave_phase = (self._wave_phase + (0.16 if self._cache_pending else 0.10)) % tau
        if self._hit_flash is not None:
            self._hit_flash += self._wave_timer.interval() / 800
            if self._hit_flash >= 1:
                self._hit_flash = None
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

    def focusOutEvent(self, e):
        self._hide_tooltip()
        super().focusOutEvent(e)

    def keyPressEvent(self, e):
        if e is None:
            return
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        elif e.key() == Qt.Key.Key_Escape and self._tooltip_obj is not None and self._tooltip_obj.isVisible():
            self._hide_tooltip()
        else:
            super().keyPressEvent(e)

    def showEvent(self, a0):
        super().showEvent(a0)
        self._sync_water()

    def hideEvent(self, a0):
        self._wave_timer.stop()
        self._hit_flash = None
        self._water_level = self._cache_hit_rate
        if self._arc_motion is not None:
            self._arc_motion.stop()
        self._shown_percent = float(self._percent)
        self._hide_tooltip()
        super().hideEvent(a0)

    def wheelEvent(self, a0):
        if a0 is not None:
            a0.ignore()

    def _paint_water(self, painter, center):
        # 以球半径为单位。所有光带先淡至透明，再由球面暗边收光，不画外发光。
        painter.save()
        painter.translate(center)
        painter.scale(_WATER_RADIUS, _WATER_RADIUS)
        sphere, shade, glint = _water_sphere()
        painter.setClipPath(sphere)
        phase = self._wave_phase
        level = self._water_level
        if self._cache_hit_rate >= 0.8:
            dark, light = "#04695c", "#55f6ba"
        elif self._cache_hit_rate >= 0.5:
            dark, light = "#ab6511", "#ffd669"
        else:
            dark, light = "#a54115", "#ffa05b"

        # 两层反向水波；接近满载时逐渐收平波峰，避免顶端闪出空洞。
        # 极低的正命中至少留约一像素；浮层始终使用原始数值。
        surface = 1 - 2 * max(0.06, level)
        amplitude = 0.085 * min(1.0, (1 - level) * 10) if self._wave_timer.isActive() else 0.0
        if amplitude:
            back, water = QPainterPath(), QPainterPath()
            back.moveTo(-1, 1)
            water.moveTo(-1, 1)
            for x, a, b, c in _WAVE_POINTS:
                back.lineTo(x, surface - 0.045 + amplitude * sin(a - phase))
                water.lineTo(x, surface + amplitude * (sin(b + phase) + 0.33 * sin(c - phase)))
            for path in (back, water):
                path.lineTo(1, 1)
                path.closeSubpath()
        else:
            back, water = _flat_water(surface)
        tint, base = _water_colors(dark, light, min(0.9, surface + 0.42))
        painter.fillPath(back, tint)
        painter.setClipPath(water, Qt.ClipOperation.IntersectClip)
        painter.fillPath(sphere, base)

        if level >= 0.9:
            # 椭圆光斑绕球心交错，满载时也不依赖顶部仅剩的几个像素。
            strength = min(1.0, (level - 0.9) * 20)
            for offset, color in ((0, "#006777"), (2.1, "#66ffe0"), (4.2, "#c2ffdb")):
                angle = phase + offset
                dx, dy = cos(angle), sin(angle)
                painter.save()
                painter.translate(0.36 * dx, 0.46 * dy)
                painter.rotate(-32 + 22 * dy)
                painter.scale(1.25, 0.38 + 0.1 * dx)
                glow = QRadialGradient(0, 0, 1)
                tint = QColor(color)
                alpha = 215 if not offset else 155
                if level >= 0.995:
                    alpha *= 0.85 + 0.15 * sin(phase * 2)
                tint.setAlpha(round(alpha * strength))
                glow.setColorAt(0, tint)
                tint.setAlpha(0)
                glow.setColorAt(1, tint)
                painter.fillRect(QRectF(-1, -1, 2, 2), glow)
                painter.restore()
        if self._hit_flash is not None:
            progress = self._hit_flash
            pos = 3.2 * progress - 1.6
            beam = QLinearGradient(pos - 0.55, 0, pos + 0.33, -0.44)
            peak = QColor(225, 255, 246, round(185 * sin(progress * tau / 2)))
            beam.setColorAt(0, Qt.GlobalColor.transparent)
            beam.setColorAt(0.5, peak)
            beam.setColorAt(1, Qt.GlobalColor.transparent)
            painter.fillPath(sphere, beam)
        painter.fillPath(sphere, shade)
        painter.fillPath(sphere, glint)
        painter.restore()

    # 离屏热更新检查通过此签名定位绘制入口，保留原参数名。
    def paintEvent(self, a0):  # pyright: ignore[reportIncompatibleMethodOverride]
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
        if not self._shown_percent and not self._cache_hit_rate:
            ink = qcolor_from_token(Colors.TEXT_SECONDARY)
            painter.setPen(QPen(ink, stroke_w))
            painter.drawEllipse(rect)
            painter.translate(cx, cy)
            painter.setPen(QPen(ink, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPoint(0, -5)
            painter.drawLine(0, 0, 0, 5)
            return

        if self._cache_hit_rate > 0:
            self._paint_water(painter, rect.center())

        # === 背景轨道 ===
        start_angle = 90 * 16
        track_pen = QPen(self._track_color, stroke_w)
        painter.setPen(track_pen)
        painter.drawArc(rect, 0, 360 * 16)

        total_tokens = self._normal_tokens + self._compacted_tokens
        total_span = max(int(self._shown_percent > 0), round(360 * 16 * (self._shown_percent / 100.0)))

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
