"""运行时页脚和悬停统计卡。图形均由当前消息的数值绘制。"""

from typing import cast

from PyQt5.QtCore import QPointF, QRectF, Qt, pyqtBoundSignal, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PyQt5.QtWidgets import QFrame


def _palette(dark):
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


def _text(painter, x, y, text, color, size=None, bold=False, right=False, width=None):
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
    painter.drawText(QPointF(x - (advance if right else 0), y + (metrics.ascent() - metrics.descent()) / 2 - 0.5), text)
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
    _, ink, muted, _, accent = _palette(dark)
    p.setRenderHint(QPainter.Antialiasing)
    y = label.height() / 2
    if label.underMouse() or label.hasFocus():
        p.setPen(_pen(_alpha(accent, 54)))
        p.setBrush(_alpha(accent, 22))
        p.drawRoundedRect(QRectF(label.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
    speed, amount = data
    x = 4
    if speed:
        x += _text(p, x, y, speed, accent, bold=True) + 2
        x += _text(p, x, y, "t/s", muted) + 7
    if amount:
        _text(p, x, y, amount, muted if amount == "$—" else ink)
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

    def __init__(self, ctx, stats):
        super().__init__()
        self.setObjectName("runtimeTurnDetails")
        self.setFixedSize(216, 224)
        self.colors = _palette(ctx.get("is_dark", False))
        self.card_id = id(ctx["card"])
        self.refresh_stats = ctx.get("refresh_stats")
        self.streaming = ctx["streaming"]
        self.revision = 0
        self.loading = False
        self.next_read = 0.0
        self.record = None
        self.other_turns = None
        self.session_loaded.connect(self.set_session)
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
        for y in (87, 165):
            p.setPen(_pen(border))
            p.drawLine(14, y, 202, y)

        columns = (
            (14, "首字", f"{self.ttft / 1000:.2f}s" if self.ttft else "—", 53),
            (76, "本轮 tok", s["output"], 65),
            (150, "耗时", f"{self.elapsed:.1f}s" if self.elapsed is not None else "—", 53),
        )
        for x, caption, value, space in columns:
            _text(p, x, 135, caption, sub, 11)
            _text(p, x, 152, value, ink, 13, True, width=space)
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

    def _context(self, p, sub, ink, accent):
        s = self.stats
        fallback = self.record["context"]["last_request_tokens"] if self.record else None
        count = s["context"] or fallback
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
