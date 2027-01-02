"""运行时页脚和悬停统计卡。图形均由当前消息的数值绘制。"""

from math import ceil, cos, radians, sin
from typing import cast

from PyQt5.QtCore import QPointF, QRectF, Qt, pyqtBoundSignal, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PyQt5.QtWidgets import QFrame


def _palette(dark, style="curve"):
    if style == "dial":
        return "#131f29", "#e7f7ff", "#9eb6c8", "#2c414e", "#4de3c7"
    if style == "ring":
        if dark:
            return "#28201e", "#f7e9dc", "#cdb5a8", "#483730", "#ff8a55"
        return "#fffcf8", "#302824", "#79695d", "#e8dcd3", "#f26328"
    if dark:
        return "#182232", "#ecf3ff", "#adbed5", "#33445b", "#78afff"
    return "#ffffff", "#172336", "#5c6e87", "#dbe4f0", "#2769f7"


def _alpha(color, opacity):
    result = QColor(color)
    result.setAlpha(opacity)
    return result


def _pen(color, width: float = 1):
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _line(painter, color, *points):
    painter.setPen(_pen(color, 1.5))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))


def _ui_scale():
    """悬停卡按界面字号等比缩放：设计基准是 11px 说明文字（scale_font_size(11)）。"""
    try:
        from drifox_zero.sdk import scale_font_size

        return scale_font_size(11) / 11
    except Exception:
        return 1.0


def _ui_font_family():
    try:
        from drifox_zero.sdk import global_font_family

        return global_font_family()
    except Exception:
        return ""


def _text(painter, x, y, text, color, size=None, bold=False, right=False, width=None, center=False):
    font = QFont(painter.font())
    if size:
        font.setPixelSize(size)
    font.setWeight(QFont.DemiBold if bold else QFont.Normal)
    metrics = QFontMetrics(font)
    while width and font.pixelSize() > 10 and metrics.elidedText(text, Qt.TextElideMode.ElideRight, width) != text:
        font.setPixelSize(font.pixelSize() - 1)
        metrics = QFontMetrics(font)
    if width:
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, width)
    painter.save()
    painter.setFont(font)
    painter.setPen(QColor(color))
    advance = metrics.horizontalAdvance(text)
    offset = advance / 2 if center else advance if right else 0
    painter.drawText(QPointF(x - offset, y + (metrics.ascent() - metrics.descent()) / 2 - 0.5), text)
    painter.restore()
    return advance


def paint_model(p, label, data, dark):
    _, ink, muted, _, accent = _palette(dark)
    p.setRenderHint(QPainter.Antialiasing)
    y = label.height() / 2
    active = label.underMouse() or label.hasFocus()
    _text(p, 0, y, label.text(), accent if active else ink)
    x = label.width() - 5
    _line(p, accent if active else muted, (x - 3, y - 1), (x, y + 2), (x + 3, y - 1))


def format_percentage(ratio, streaming, stats):
    prefix = "≈" if stats["projected"] else ""
    if streaming and (stats["output"] != "—" or stats["tool_phase"]):
        return f"{prefix}{ratio:.1%}"
    return f"{prefix}{ratio:.0%}"


def turn_cost(metrics):
    if metrics.get("priced_requests"):
        return dict(usd=metrics["cost_usd"], estimated=metrics.get("cost_is_estimate"),
                    partial=bool(metrics.get("unpriced_requests")))


def money(cost, *, compact=False):
    if not cost:
        return "—"
    value = cost["usd"]
    prefix = "≈" if cost.get("estimated") else ""
    if cost.get("partial"):
        prefix = "≥" if not prefix else "≈"
    digits = 2 if value >= 1 else (3 if compact and value >= 0.01 else 4)
    if 0 < value < 10 ** -digits:
        return "<$0.0001"
    return f"{prefix}${value:.{digits}f}"


def paint_metrics(p, label, data, dark):
    style, speed, extras = data
    _, ink, muted, _, accent = _palette(dark)
    if style == "dial":
        accent = "#4de3c7" if dark else "#008976"
    elif style == "ring":
        accent = "#ff905a" if dark else "#dc5415"
    p.setRenderHint(QPainter.Antialiasing)
    y = label.height() / 2
    if label.underMouse() or label.hasFocus():
        p.setPen(_pen(_alpha(accent, 54)))
        p.setBrush(_alpha(accent, 22))
        p.drawRoundedRect(QRectF(label.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
    x = 4
    if speed:
        if style == "dial":
            _line(p, accent, (4, y), (7, y), (9, y - 5), (12, y + 5), (14, y), (17, y))
            x += 17
        elif style == "ring":
            p.setBrush(QColor(accent))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPolygon(QPolygonF([QPointF(12, y - 7), QPointF(5, y + 1), QPointF(10, y + 1),
                                     QPointF(8, y + 7), QPointF(16, y - 2), QPointF(11, y - 2)]))
            x += 15
        x += _text(p, x, y, speed, accent, bold=True) + 2
        x += _text(p, x, y, "t/s", muted) + 7
    if extras:
        _text(p, x, y, extras, muted if extras == "$—" else ink)
    elif not speed:
        _text(p, x, y, label.text(), muted)


def _chart(p, values, accent):
    """横轴按实际出字时间，纵轴为相邻采样间估算的 tokens/s。"""
    first, last = values[0][0], values[-1][0]
    peak = max(value for _, value in values)
    if last <= first or not peak:
        return
    points = [QPointF(110 + 86 * (t - first) / (last - first), 76 - 30 * value / peak) for t, value in values]
    for y in (46, 61, 76):
        p.setPen(_pen(_alpha(accent, 25)))
        p.drawLine(110, y, 196, y)
    path = QPainterPath(points[0])
    for one, two in zip(points, points[1:]):
        mid = (one.x() + two.x()) / 2
        path.cubicTo(mid, one.y(), mid, two.y(), two.x(), two.y())
    region = QPainterPath(path)
    region.lineTo(196, 78)
    region.lineTo(110, 78)
    region.closeSubpath()
    gradient = QLinearGradient(0, 42, 0, 78)
    gradient.setColorAt(0, _alpha(accent, 74))
    gradient.setColorAt(1, _alpha(accent, 0))
    p.fillPath(region, gradient)
    p.setPen(_pen(accent, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_alpha(accent, 32))
    p.drawEllipse(points[-1], 5, 5)
    p.setBrush(QColor(accent))
    p.drawEllipse(points[-1], 2.4, 2.4)


class Details(QFrame):
    loaded = pyqtSignal(object)
    session_loaded = pyqtSignal(object)

    def __init__(self, ctx, stats, style="curve"):
        super().__init__()
        self.setObjectName("runtimeTurnDetails")
        # 画布按 216×224 的设计坐标绘制，整体随界面字号缩放，文字与版式同比例放大。
        self.ui_scale = _ui_scale()
        self.setFixedSize(ceil(216 * self.ui_scale), ceil(224 * self.ui_scale))
        if family := _ui_font_family():
            self.setFont(QFont(family))
        self.visual_style = style
        self.colors = _palette(ctx.get("is_dark", False), style)
        self.card_id = id(ctx["card"])
        self.refresh_stats = ctx.get("refresh_stats")
        self.streaming = ctx["streaming"]
        self.revision = 0
        self.loading = False
        self.next_read = 0.0
        self.record = None
        self.other_turns = None
        cast(pyqtBoundSignal, self.session_loaded).connect(self.set_session)
        self.status = "读取中"
        self.refresh(ctx, stats)
        cast(pyqtBoundSignal, self.loaded).connect(self.show_record)

    @pyqtSlot(object)
    def set_session(self, other_turns):
        self.other_turns = other_turns
        self.update()

    def session_total(self):
        other = self.other_turns
        current = self.stats.get("cost")
        if other is None or not (current or other.get("priced_requests")):
            return "会话总额", "—"
        cost = current or {}
        partial = not current or cost.get("partial") or other.get("unpriced_requests")
        amount = dict(usd=other.get("cost_usd", 0) + cost.get("usd", 0),
                      estimated=other.get("cost_is_estimate") or cost.get("estimated"))
        return ("会话小计 · 部分缺价" if partial else "会话总额"), money(amount)

    def refresh(self, ctx, stats):
        self.stats = stats
        self.elapsed = ctx.get("elapsed")
        self.ttft = stats["ttft_ms"]
        self._apply_record()
        self.update()

    def _apply_record(self):
        if not self.record:
            return
        ctx = self.record["context"]
        self.ttft = self.ttft or ctx.get("ttft_ms")
        if not self.stats.get("cost"):
            self.stats["cost"] = turn_cost(ctx)
        self.stats["limit"] = self.stats["limit"] or ctx.get("limit")
        if self.streaming:
            if not self.stats["context"]:
                self.stats["context"] = ctx.get("measured_input_tokens") or ctx.get("last_request_tokens")
                self.stats["projected"] = not ctx.get("measured_input_tokens")
            return
        if self.elapsed is None and self.record.get("elapsed_ms"):
            self.elapsed = self.record["elapsed_ms"] / 1000
        if ctx.get("last_request_tokens") and (not self.stats["context"] or self.stats["projected"]):
            self.stats["context"] = ctx["last_request_tokens"]
            self.stats["projected"] = ctx.get("input_is_estimate", True)
        if self.stats["output"] == "—" or self.stats["estimate"]:
            prefix = "≈" if ctx.get("output_is_estimate") else ""
            if tokens := ctx.get("output_tokens"):
                self.stats["output"] = f"{prefix}{tokens:,}"
            if ctx.get("timed_tokens") and ctx.get("generation_ms", 0) >= 100:
                self.stats["speed"] = f"{prefix}{ctx['timed_tokens'] * 1000 / ctx['generation_ms']:.1f}"
                self.stats["average"] = False

    @pyqtSlot(object)
    def show_record(self, result):
        revision, data = result
        if revision != self.revision:
            return
        self.loading = False
        if not data and self.streaming and self.record:
            return
        changed = self.record != data
        self.record = data
        self._apply_record()
        statuses = {"running": "运行中", "completed": "已完成", "failed": "失败", "cancelled": "已取消"}
        self.status = str(statuses.get(data["status"], data["status"])) if data else "消息统计"
        self.update()
        if changed and self.streaming and self.isVisible() and self.refresh_stats:
            self.refresh_stats()

    def paintEvent(self, a0):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(self.ui_scale, self.ui_scale)
        bg, ink, sub, border, accent = self.colors
        gradient = QLinearGradient(180, 0, 140, 80)
        gradient.setColorAt(0, _alpha(accent, 24))
        gradient.setColorAt(1, _alpha(accent, 0))
        rect = QRectF(0.5, 0.5, 215, 215)
        p.setPen(_pen(border))
        p.setBrush(QColor(bg))
        p.drawRoundedRect(rect, 13, 13)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(gradient)
        p.drawRoundedRect(rect, 13, 13)
        p.setBrush(QColor(bg))
        p.drawPolygon(QPolygonF([QPointF(100, 215), QPointF(108, 223), QPointF(116, 215)]))
        _line(p, border, (100, 215), (108, 223), (116, 215))
        self._header(p, ink, sub, accent)
        Charts(self.stats, self.streaming).paint(p, self.visual_style, self.colors, self.ttft, self.elapsed)
        _line(p, border, (14, 165), (202, 165))
        caption, amount = self.session_total()
        _text(p, 14, 179, caption, sub, 11)
        _text(p, 202, 179, amount, ink, 13, True, right=True, width=96)
        if self.record:
            count = self.record["context"]["sends"]
            tools = self.record["evidence"]
            failed = f" ({tools['failed']}失败)" if tools["failed"] else ""
            permissions = self.record["permissions"]
            _text(p, 14, 198, f"请求 {count}", sub, 11, width=46)
            _text(p, 68, 198, f"工具 {tools['results']}" + failed, sub, 11, width=84)
            _text(p, 202, 198, f"审批 {permissions['requested']}", sub, 11, right=True, width=46)
        else:
            _text(p, 14, 198, "正在读取运行记录…" if self.status == "读取中" else "本轮暂无运行记录", sub, 11)
        p.end()

    def _header(self, p, ink, sub, accent):
        p.setPen(_pen(accent, 1.8))
        p.drawPolyline(QPolygonF([QPointF(13, 19), QPointF(17, 19), QPointF(20, 13),
                                  QPointF(24, 25), QPointF(27, 19), QPointF(31, 19)]))
        p.setPen(Qt.PenStyle.NoPen)
        label = (self.record or {}).get("runtime_label") or "运行时统计"
        _text(p, 36, 19, label, ink, 13, True, width=106)
        color = {"已完成": "#27b887", "运行中": accent, "失败": "#ed6357"}.get(self.status, sub)
        p.setBrush(QColor(color))
        width = _text(p, 202, 19, self.status, sub, 11, right=True, width=48)
        p.drawEllipse(QPointF(194 - width, 19), 3, 3)


class Charts:
    """设置缩略图与实际悬浮卡共用绘制逻辑，预览只使用固定示例数据。"""

    def __init__(self, stats, streaming=False):
        self.stats = stats
        self.streaming = streaming

    def paint(self, p, style, colors, ttft, elapsed):
        _, ink, sub, border, accent = colors
        s = self.stats
        columns = (
            (14, "首字", f"{ttft / 1000:.2f}s" if ttft else "—", 53),
            (76, "本轮 tok", s["output"], 65),
            (150, "耗时", f"{elapsed:.1f}s" if elapsed is not None else "—", 53),
        )
        if style == "dial":
            self._dial(p, columns, sub, ink, accent)
        else:
            if style == "ring":
                self._ring(p, sub, ink, accent)
            else:
                self._curve(p, sub, ink, accent)
                _line(p, border, (14, 87), (202, 87))
            for x, caption, value, space in columns:
                _text(p, x, 135, caption, sub, 11)
                _text(p, x, 152, value, ink, 13, True, width=space)

    def _curve(self, p, sub, ink, accent):
        s = self.stats
        _text(p, 14, 42, "整轮均速" if s["average"] else "生成速度", sub, 11)
        width = _text(p, 13, 65, s["speed"], ink, 25, True, width=69)
        if s["speed"] != "—":
            _text(p, 17 + width, 69, "t/s", accent, 11, True)
        if len(s["series"]) >= 2:
            _chart(p, s["series"], accent)
        else:
            hint = "已采样 1 次" if s["series"] else ("等待采样" if self.streaming else "暂无曲线")
            _text(p, 202, 61, hint, sub, 11, right=True)
        self._context(p, sub, ink, accent)

    def _dial(self, p, columns, sub, ink, accent):
        s = self.stats
        speed = float(s["speed"].removeprefix("≈")) if s["speed"] != "—" else 0
        # 按本轮峰值自动选择量程，最小为 100 t/s。
        peak = max((val for _, val in s["series"]), default=0)
        scale = max(100, 50 * (int(max(speed, peak) / 50) + 1))
        fraction = speed / scale
        center = QPointF(56, 80)
        for i in range(45):
            angle = radians(216 - 252 * i / 44)
            unit = QPointF(cos(angle), -sin(angle))
            p.setPen(_pen(accent if i / 45 < fraction else _alpha(accent, 44), 1.5))
            p.drawLine(center + unit * (36 if i % 4 == 0 else 38), center + unit * 42)
        p.setBrush(Qt.BrushStyle.NoBrush)
        rect = QRectF(24, 48, 64, 64)
        p.setPen(_pen(_alpha(accent, 35), 2.5))
        p.drawArc(rect, 216 * 16, -252 * 16)
        if speed:
            p.setPen(_pen(accent, 2.5))
            p.drawArc(rect, 216 * 16, -round(252 * fraction * 16))
            angle = radians(216 - 252 * fraction)
            dot = center + QPointF(cos(angle), -sin(angle)) * 32
            p.setBrush(QColor(ink))
            p.drawEllipse(dot, 2.6, 2.6)
        _text(p, 56, 77, s["speed"], ink, 19, True, width=54, center=True)
        _text(p, 56, 95, "TOKENS/S", accent, 9, True, center=True)
        for index, (_, label, value, _) in enumerate(columns):
            y = 52 + 27 * index
            _text(p, 109, y, "输出" if index == 1 else label, sub, 11)
            _text(p, 202, y, value + (" tok" if index == 1 and value != "—" else ""), ink, 12, True,
                  right=True, width=67)
        p.save()
        p.translate(0, 34)
        self._context(p, sub, ink, accent)
        p.restore()

    def _ring(self, p, sub, ink, accent):
        s = self.stats
        count, limit = s["context"], s["limit"]
        ratio = count / limit if count and limit else None
        _text(p, 14, 41, "上下文占用", sub, 11)
        percent = format_percentage(ratio, self.streaming, s) if ratio is not None else "—"
        _text(p, 13, 65, percent, ink, 24, True, width=108)
        value = ("≈" if s["projected"] else "") + f"{count:,}" if count else "—"
        _text(p, 14, 88, value + (f" / {limit:,}" if limit else " tok"), sub, 11, width=113)
        center = QPointF(166, 65)
        for i in range(40):
            angle = radians(i * 9)
            unit = QPointF(sin(angle), -cos(angle))
            fill = min(1, max(0, (ratio or 0) * 40 - i))
            p.setPen(_pen(_alpha(accent, round(38 + 217 * fill)), 2.4))
            p.drawLine(center + unit * 26, center + unit * 34)
        _line(p, accent, (151, 65), (157, 65), (162, 55), (168, 75), (173, 65), (181, 65))
        width = _text(p, 14, 111, s["speed"], ink, 17, True, width=65)
        if s["speed"] != "—":
            _text(p, 18 + width, 113, "t/s", accent, 10, True)
        values = [value for _, value in s["series"][-26:]]
        if len(values) >= 2:
            peak = max(values) or 1
            p.setPen(_pen(accent, 2.5))
            # 将相邻采样线性插值到固定柱宽，短回复也能看清趋势。
            for i in range(26):
                pos = i * (len(values) - 1) / 25
                left = min(int(pos), len(values) - 2)
                value = values[left] + (values[left + 1] - values[left]) * (pos - left)
                x = 100 + i * 4
                p.drawLine(x, 119, x, 118 - round(value / peak * 16))
        else:
            hint = "已采样 1 次" if values else ("等待采样" if self.streaming else "暂无曲线")
            _text(p, 202, 111, hint, sub, 11, right=True)

    def _context(self, p, sub, ink, accent):
        s = self.stats
        count = s["context"]
        estimate = "≈" if s["projected"] else ""
        limit = s["limit"]
        ratio = count / limit if limit and count else None
        _text(p, 14, 100, "上下文", ink, 11, True)
        width = 0
        if ratio is not None:
            percent = format_percentage(ratio, self.streaming, s)
            width = _text(p, 51, 100, percent, accent, 11, True, width=45)
        value = f"{estimate}{count:,}" if count else "—"
        usage = value + (f" / {limit:,}" if limit else " tok")
        if limit and len(usage) > 17:
            usage = usage.replace(",", "").replace(" / ", " / ")
        _text(p, 202, 100, usage, sub, 11, right=True, width=147 - width)
        if ratio is not None:
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(32):
                segment = QRectF(14 + i * 5.94, 111, 4, 7)
                p.setBrush(_alpha(accent, 28))
                p.drawRoundedRect(segment, 1.6, 1.6)
                fill = min(1.0, max(0.0, ratio * 32 - i))
                if fill:
                    segment.setWidth(segment.width() * fill)
                    p.setBrush(QColor(accent))
                    p.drawRoundedRect(segment, 1.6, 1.6)
        else:
            _text(p, 14, 115, "未记录上下文用量或容量", sub, 10)
