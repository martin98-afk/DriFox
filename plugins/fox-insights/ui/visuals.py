"""Fox 页脚和悬停统计卡。图形均由当前消息的数值绘制。"""

from PyQt5.QtCore import QPointF, QRectF, Qt, pyqtSignal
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


def _pen(color, width=1):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _line(painter, color, *points):
    painter.setPen(_pen(color, 1.5))
    painter.setBrush(Qt.NoBrush)
    painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))


def _text(painter, x, y, text, color, size=None, bold=False, right=False, width=None):
    font = QFont(painter.font())
    if size:
        font.setPixelSize(size)
    font.setWeight(QFont.DemiBold if bold else QFont.Normal)
    metrics = QFontMetrics(font)
    while width and font.pixelSize() > 10 and metrics.elidedText(text, Qt.ElideRight, width) != text:
        font.setPixelSize(font.pixelSize() - 1)
        metrics = QFontMetrics(font)
    if width:
        text = metrics.elidedText(text, Qt.ElideRight, width)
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
    x = label.width() - 7
    _line(p, accent if active else muted, (x - 3, y - 1), (x, y + 2), (x + 3, y - 1))


def paint_elapsed(p, label, data, dark):
    muted = _palette(dark)[2]
    p.setRenderHint(QPainter.Antialiasing)
    y = label.height() / 2
    p.setPen(_pen(muted, 1.3))
    p.drawEllipse(QPointF(7, y), 5.4, 5.4)
    _line(p, muted, (7, y - 3), (7, y), (9, y + 1.4))
    _text(p, 18, y, label.text(), muted)


def format_percentage(ratio, streaming, stats):
    prefix = "≈" if stats["projected"] else ""
    if streaming and stats["output"] != "—":
        return f"{prefix}{ratio:.1%}"
    return f"{prefix}{ratio:.0%}"


def paint_metrics(p, label, data, dark):
    _, ink, muted, _, accent = _palette(dark)
    p.setRenderHint(QPainter.Antialiasing)
    y = label.height() / 2
    if label.underMouse() or label.hasFocus():
        p.setPen(_pen(_alpha(accent, 54)))
        p.setBrush(_alpha(accent, 22))
        p.drawRoundedRect(QRectF(label.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
    speed, context, ratio = data
    x = 7
    if speed:
        _line(p, accent, (x, y), (x + 3, y), (x + 5, y - 5), (x + 9, y + 5),
              (x + 11, y - 1), (x + 13, y), (x + 15, y))
        x += 20
        x += _text(p, x, y, speed, accent, bold=True)
        x += _text(p, x, y, " t/s", muted) + 13
    if context:
        if ratio is not None:
            rect = QRectF(x, y - 5, 10, 10)
            p.setPen(_pen(_alpha(accent, 65), 2.4))
            p.drawEllipse(rect)
            p.setPen(_pen(accent, 2.4))
            p.drawArc(rect, 90 * 16, -round(min(1, ratio) * 360 * 16))
            x += 16
        _text(p, x, y, context, ink)
    elif not speed:
        _text(p, x, y, label.text(), muted)


def _chart(p, values, accent):
    """横轴按实际出字时间，纵轴为相邻采样间估算的 tokens/s。"""
    first, last = values[0][0], values[-1][0]
    peak = max(value for _, value in values)
    if last <= first or not peak:
        return
    points = [QPointF(153 + 182 * (t - first) / (last - first), 118 - 48 * value / peak) for t, value in values]
    for y in (70, 94, 118):
        p.setPen(_pen(_alpha(accent, 25)))
        p.drawLine(153, y, 335, y)
    path = QPainterPath(points[0])
    for one, two in zip(points, points[1:]):
        mid = (one.x() + two.x()) / 2
        path.cubicTo(mid, one.y(), mid, two.y(), two.x(), two.y())
    region = QPainterPath(path)
    region.lineTo(335, 120)
    region.lineTo(153, 120)
    region.closeSubpath()
    gradient = QLinearGradient(0, 62, 0, 120)
    gradient.setColorAt(0, _alpha(accent, 74))
    gradient.setColorAt(1, _alpha(accent, 0))
    p.fillPath(region, gradient)
    p.setPen(_pen(accent, 1.8))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.setPen(Qt.NoPen)
    p.setBrush(_alpha(accent, 32))
    p.drawEllipse(points[-1], 7, 7)
    p.setBrush(QColor(accent))
    p.drawEllipse(points[-1], 3, 3)


class Details(QFrame):
    loaded = pyqtSignal(object)

    def __init__(self, ctx, stats):
        super().__init__()
        self.setObjectName("foxTurnDetails")
        self.setFixedSize(364, 320)
        self.colors = _palette(ctx.get("is_dark", False))
        self.card_id = id(ctx["card"])
        self.streaming = ctx["streaming"]
        self.revision = 0
        self.loading = False
        self.next_read = 0.0
        self.record = None
        self.status = "读取中"
        self.refresh(ctx, stats)
        self.loaded.connect(self.render, Qt.QueuedConnection)

    def refresh(self, ctx, stats):
        self.stats = stats
        self.elapsed = ctx.get("elapsed")
        self.ttft = (ctx.get("token_usage") or {}).get("ttft_ms")
        self.update()

    def render(self, result):
        revision, data = result
        if revision != self.revision:
            return
        self.loading = False
        if not data and self.streaming and self.record:
            return
        self.record = data
        statuses = {"running": "运行中", "completed": "已完成", "failed": "失败", "cancelled": "已取消"}
        self.status = statuses.get(data["status"], data["status"]) if data else "消息统计"
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        bg, ink, sub, border, accent = self.colors
        gradient = QLinearGradient(320, 0, 260, 132)
        gradient.setColorAt(0, _alpha(accent, 22))
        gradient.setColorAt(1, _alpha(accent, 0))
        rect = QRectF(0.5, 0.5, 363, 310)
        p.setPen(_pen(border))
        p.setBrush(QColor(bg))
        p.drawRoundedRect(rect, 18, 18)
        p.setPen(Qt.NoPen)
        p.setBrush(gradient)
        p.drawRoundedRect(rect, 18, 18)
        p.setBrush(QColor(bg))
        p.drawPolygon(QPolygonF([QPointF(172, 309), QPointF(182, 319), QPointF(192, 309)]))
        _line(p, border, (173, 311), (182, 319), (191, 311))
        self._header(p, ink, sub, accent)
        s = self.stats
        _text(p, 22, 63, "整轮平均速度" if s["average"] else "生成速度", sub, 12)
        width = _text(p, 20, 98, s["speed"], ink, 37, True, width=100)
        if s["speed"] != "—":
            _text(p, 26 + width, 105, "t/s", accent, 14, True)
        if len(s["series"]) >= 2:
            _chart(p, s["series"], accent)
        else:
            _text(p, 341, 91, "等待采样" if self.streaming else "本轮无曲线采样", sub, 12, right=True)
        self._context(p, sub, ink, accent)
        for y in (134, 260):
            p.setPen(_pen(border))
            p.drawLine(22, y, 342, y)
        columns = (
            ("首字延迟", f"{self.ttft:,.0f} ms" if self.ttft else "—"),
            ("输出量", s["output"] + " tokens" if s["output"] != "—" else "—"),
            ("整轮耗时", f"{self.elapsed:.2f} s" if self.elapsed is not None else "—"),
        )
        for index, (caption, value) in enumerate(columns):
            x = 22 + index * 113
            if index:
                p.setPen(_pen(border))
                p.drawLine(x - 15, 206, x - 15, 243)
            _text(p, x, 212, caption, sub, 12)
            _text(p, x, 235, value, ink, 15, True, width=99)
        if self.record:
            count = self.record["context"]["sends"]
            tools = self.record["evidence"]
            failed = f"（失败 {tools['failed']}）" if tools["failed"] else ""
            permissions = self.record["permissions"]
            _text(p, 22, 284, f"请求  {count} 次", sub, 12)
            _text(p, 132, 284, f"工具  {tools['results']} 次" + failed, sub, 12, width=120)
            _text(p, 342, 284, f"审批  {permissions['requested']} 次", sub, 12, right=True)
        else:
            _text(p, 22, 284, "正在读取运行记录…" if self.status == "读取中" else "本轮暂无 Fox 运行记录", sub, 12)
        p.end()

    def _header(self, p, ink, sub, accent):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(accent))
        p.drawPolygon(QPolygonF([QPointF(20, 17), QPointF(30, 22), QPointF(40, 17),
                                 QPointF(37, 29), QPointF(30, 35), QPointF(23, 29)]))
        p.setBrush(_alpha("#ffffff", 145))
        p.drawPolygon(QPolygonF([QPointF(23, 29), QPointF(30, 35), QPointF(37, 29)]))
        _text(p, 49, 26, "Fox Runtime" if self.record else "DriFox", ink, 14, True)
        _text(p, 150 if self.record else 111, 26, "/   本轮统计", sub, 11)
        color = {"已完成": "#27b887", "运行中": accent, "失败": "#ed6357"}.get(self.status, sub)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(294, 26), 3.3, 3.3)
        _text(p, 343, 26, self.status, sub, 12, right=True, width=44)

    def _context(self, p, sub, ink, accent):
        s = self.stats
        fallback = self.record["context"]["last_request_tokens"] if self.record else None
        count = s["context"] or fallback
        estimate = "≈" if s["projected"] else ""
        limit = s["limit"]
        ratio = count / limit if limit and count else None
        caption = "当前上下文" if self.streaming else "末次请求上下文"
        width = _text(p, 22, 157, caption, ink, 12, True)
        if ratio is not None:
            percent = format_percentage(ratio, self.streaming, s)
            _text(p, 30 + width, 157, percent, accent, 12, True, width=48)
        value = f"{estimate}{count:,}" if count else "—"
        _text(p, 342, 157, value + (f"  /  {limit:,}" if limit else " tokens"), sub, 13, right=True, width=188)
        if ratio is not None:
            p.setPen(Qt.NoPen)
            for i in range(50):
                segment = QRectF(22 + i * 6.43, 174, 4.55, 10)
                p.setBrush(_alpha(accent, 28))
                p.drawRoundedRect(segment, 1.8, 1.8)
                fill = min(1.0, max(0.0, ratio * 50 - i))
                if fill:
                    segment.setWidth(segment.width() * fill)
                    p.setBrush(QColor(accent))
                    p.drawRoundedRect(segment, 1.8, 1.8)
        else:
            _text(p, 22, 180, "未记录上下文用量或容量", sub, 11)
