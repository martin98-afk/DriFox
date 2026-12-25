# -*- coding: utf-8 -*-

from PyQt5.QtCore import QPoint, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QApplication, QWidget

from app.utils.design_tokens import Colors
from app.widgets.context_usage_tooltip import ContextBreakdownTooltip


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
        compaction: dict = None,
        normal_tokens: int = 0,
        compacted_tokens: int = 0,
        breakdown: list = None,
        pruned_tokens: int = 0,
    ):

        self._percent = max(0, min(100, int(percent)))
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

    def _calc_tooltip_pos(self, size) -> tuple:
        """按触发控件位置计算气泡左上角：窗口下半部向上弹，上半部向下弹"""
        widget_global = self.mapToGlobal(QPoint(0, 0))
        widget_center_x = widget_global.x() + self.width() // 2
        pos_width = max(size.width(), 1)
        window = self.window()
        window_center = window.y() + window.height() / 2
        if widget_global.y() > window_center:
            x = widget_center_x - pos_width // 2
            y = widget_global.y() - size.height() - 4
        else:
            x = widget_center_x - pos_width // 2
            y = widget_global.y() + self.height() + 4
        screen_geom = self.screen().geometry() if self.screen() else QApplication.primaryScreen().geometry()
        if x < screen_geom.left():
            x = screen_geom.left() + 5
        if x + pos_width > screen_geom.right():
            x = screen_geom.right() - pos_width - 5
        if y < screen_geom.top():
            y = screen_geom.top() + 5
        if y + size.height() > screen_geom.bottom():
            y = screen_geom.bottom() - size.height() - 5
        return x, y

    def _position_tooltip(self):
        # 先稳定尺寸再算坐标：set_data 刚重建 legend，布局可能还停在中间态
        self._tooltip_obj.prepare_for_show()
        x, y = self._calc_tooltip_pos(self._tooltip_obj.size())
        self._tooltip_obj.move(x, y)

    def _show_tooltip(self):
        # 每次显示前刷新 tooltip 数据，确保主题色/字体等与当前主题同步。
        # force=True：隐藏态 _refresh 会短路，不强制则 adjustSize() 拿到的是
        # 空内容尺寸，定位后 showEvent 才填充放大 → 首次 hover 错位。
        self._ensure_tooltip()
        self._rebuild_tooltip(force=True)

        # 即使没有会话 / 模型配置，也给出一个轻量提示，避免「hover 圆环却毫无反馈」。
        # 仅当「既没有预算、也没有占比、也没有明细、也没有缓存」时，构造空状态引导文案。
        if self._budget_tokens <= 0 and self._percent <= 0 and not self._breakdown and not self._cache_data:
            # 空状态覆盖 _rebuild_tooltip 设置的数据（同样需要 force，定位前尺寸必须真实）
            self._tooltip.set_data(
                {
                    "used_tokens": 0,
                    "budget_tokens": 0,
                    "percent": 0,
                    "ring_color": self._ring_color.name(),
                    "compaction": {},
                    "normal_tokens": 0,
                    "compacted_tokens": 0,
                    "breakdown": [],
                    "cache": {},
                    "empty": True,
                },
                force=True,
            )

        # show 前把尺寸定死：递归 polish + 激活布局后再取尺寸，否则子控件
        # QSS 字体未生效时 adjustSize() 偏小，定位后 show 才变大 → 位置错 + 闪烁
        self._tooltip.prepare_for_show()
        tip_size = self._tooltip.size()

        # tooltip 定位：紧贴 widget 上方或下方显示
        x, y = self._calc_tooltip_pos(tip_size)

        # 预创建原生窗口句柄，确保 move 直接作用于 HWND，
        # 避免 hide() 后 show() 新建窗口时 WM 在默认位置闪一帧。
        self._tooltip.winId()
        self._tooltip.move(x, y)
        self._tooltip.show()

        # showEvent 里 _refresh 会触发 QSS polish 并 adjustSize；polish 前后字体
        # 度量不同（QSS font-size 不反映到 polish 前的 sizeHint），show 后的真实
        # 尺寸可能与定位用的尺寸不一致 → 用最终尺寸同帧重校正一次位置。
        final_size = self._tooltip.size()
        if (final_size.width(), final_size.height()) != (tip_size.width(), tip_size.height()):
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

    def enterEvent(self, event):
        self._tooltip_timer.start(300)

    def leaveEvent(self, event):
        self._tooltip_timer.stop()
        if self._tooltip_obj is not None:
            self._tooltip_obj.hide()

    def wheelEvent(self, event):
        event.ignore()

    def paintEvent(self, event):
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

            painter.setPen(Qt.NoPen)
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
