"""看板的浅深色表面、成员标识与状态色。"""

from PyQt5.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QFontMetrics, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QHeaderView,
    QScrollBar,
    QStyle,
    QStyleOptionSlider,
    QStyledItemDelegate,
    QTableView,
    QToolTip,
)
from html import escape
from hashlib import md5

from app.plugins.sdk import scale_font_size

from .flow import FlowModel, clock_text

class BoardColors:
    def __init__(self, dark):
        self.canvas, self.surface, self.tint = (
            ("#171b22", "#202530", "#292f3c") if dark else ("#f4f6fa", "#ffffff", "#edf1f7")
        )
        # 表格盘面半透明：壁纸从外层透进来，单元格文字仍靠不透明填充保证可读
        self.surface_wash = QColor(self.surface)
        self.surface_wash.setAlpha(205)
        self.surface_rgba = (
            f"rgba({self.surface_wash.red()}, {self.surface_wash.green()}, {self.surface_wash.blue()}, 205)"
        )
        self.ink, self.muted, self.line = (
            ("#edf1fa", "#a5b1c4", "#353d4c") if dark else ("#202b41", "#5d6b82", "#dfe5ef")
        )
        self.selected = "#303951" if dark else "#edf2ff"
        self.roles = (
            ("#a5a7ff", "#59d8be", "#f0b574", "#e89bc7") if dark else ("#575bc1", "#087c70", "#a75e25", "#a64779")
        )
        self.status = dict(
            zip(
                ("发送", "待处理", "重新排队", "进行中", "已完成", "受阻", "回复"),
                (self.roles[0], self.muted, self.roles[2], self.roles[0], self.roles[1], self.roles[3], self.roles[1]),
            )
        )

def member_color(name):
    """成员色与 Tab 栏成员头像同源：md5 稳定色相 + 固定饱和度/亮度。"""
    hue = int(md5(str(name).encode("utf-8")).hexdigest(), 16) % 360
    return QColor.fromHsl(hue, 166, 128)

def pen_text(p, rect, text, color, size, bold=False, align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter):
    font = p.font()
    font.setPixelSize(scale_font_size(size))
    font.setBold(bold)
    p.setFont(font)
    p.setPen(QColor(color))
    display = QFontMetrics(font).elidedText(
        " ".join(str(text).split()), Qt.TextElideMode.ElideRight, max(0, int(rect.width()) - 1)
    )
    p.drawText(rect, align, display)

def pill(p, x, y, text, color, height=22):
    font = p.font()
    font.setPixelSize(scale_font_size(11))
    font.setBold(True)
    height = scale_font_size(height)
    width = QFontMetrics(font).horizontalAdvance(text) + scale_font_size(16)
    box = QRectF(x - width / 2, y - height / 2, width, height)
    wash = QColor(color)
    wash.setAlpha(25)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(wash)
    p.drawRoundedRect(box, height / 2, height / 2)
    pen_text(p, box, text, color, 11, True, Qt.AlignmentFlag.AlignCenter)
    return width

class BoardHeader(QHeaderView):
    def __init__(self, board, view, lanes=False):
        super().__init__(Qt.Orientation.Horizontal, view)
        self.board = board
        self.lanes = lanes
        self.refresh_font_size()

    def refresh_font_size(self):
        """表头高度随全局字号缩放（refresh_theme 里字号变化时重调）。"""
        height = scale_font_size(38)
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)
        self.setMinimumSectionSize(scale_font_size(56))

    def event(self, e):
        """成员名被列宽截断时，悬停显示完整名字。"""
        if e.type() == QEvent.ToolTip and self.lanes:
            col = self.logicalIndexAt(e.pos())
            model = self.model()
            label = (model.headerData(col, Qt.Orientation.Horizontal) or "") if model is not None and col >= 2 else ""
            if label:
                QToolTip.showText(e.globalPos(), label, self)
                return True
        return super().event(e)

    def paintSection(self, painter, rect, logicalIndex):
        p, col = painter, logicalIndex
        if p is None or not rect.isValid():
            return
        c = self.board.colors
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipRect(rect)
        p.fillRect(rect, c.surface_wash)
        model = self.model()
        label = (model.headerData(col, Qt.Orientation.Horizontal) or "") if model is not None else ""
        box = QRectF(rect)
        if self.lanes and col >= 2:
            color = member_color(label).name()
            pen_text(p, box, label, color, 13, True, Qt.AlignmentFlag.AlignCenter)
        else:
            pen_text(p, box.adjusted(scale_font_size(12), 0, -4, 0), label, c.muted, 11, True)
        p.setPen(QColor(c.line))
        p.drawLine(rect.bottomLeft(), rect.bottomRight())
        p.restore()

class ThinScrollBar(QScrollBar):
    """细轨滚动条：平时一条细线，鼠标进入或拖动滑块时加粗变深。

    完全自绘（不调父类 paintEvent）：QSS 的 :hover 改不了滑块厚度，
    实测悬停前后像素完全一致。命中区域仍按 subControlRect 的整条宽/高算，
    所以视觉细、点击不必精准对准。
    """

    def __init__(self, board, orientation, parent=None):
        super().__init__(orientation, parent)
        self.board = board
        self._hovered = False

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        c = self.board.colors
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), c.surface_wash)
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        slider = self.style().subControlRect(QStyle.CC_ScrollBar, opt, QStyle.SC_ScrollBarSlider, self)
        active = self._hovered or self.isSliderDown()
        thick = 8 if active else 4
        horizontal = self.orientation() == Qt.Orientation.Horizontal
        if horizontal:
            box = QRectF(slider.left(), (self.height() - thick) / 2, slider.width(), thick)
        else:
            box = QRectF((self.width() - thick) / 2, slider.top(), thick, slider.height())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(c.muted if active else c.line))
        p.drawRoundedRect(box, thick / 2, thick / 2)
        p.end()

class LaneView(QTableView):
    """泳道视图：单元格逐格裁剪，画不出跨行图形，处理时段条在这里叠加绘制。

    每个泳道画一条罩住处理区间的竖框，长度即这段占用的消息行数。同一泳道里
    并发处理的几封邮件没有先后之分、最终都会结束，所以按行区间取并集画一条，
    不横向叠成多层。未结束的时段用虚线表示。
    """

    def __init__(self, board, parent=None):
        super().__init__(parent)
        self.board = board

    def wheelEvent(self, event):
        """Shift+滚轮或横向滚轮平移泳道，不必去瞄横滚动条。"""
        bar = self.horizontalScrollBar()
        delta = event.angleDelta()
        if bar is None:
            super().wheelEvent(event)
            return
        if delta.x() and abs(delta.x()) >= abs(delta.y()):
            bar.setValue(bar.value() + delta.x())
        elif delta.y() and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            bar.setValue(bar.value() - delta.y())
        else:
            super().wheelEvent(event)
            return
        event.accept()

    def paintEvent(self, e):
        super().paintEvent(e)
        model = self.model()
        spans = model.spans if isinstance(model, FlowModel) else ()
        header, viewport = self.horizontalHeader(), self.viewport()
        assert header is not None and viewport is not None
        if not spans:
            return
        bands = self._bands(model, spans, header, viewport)
        if not bands:
            return
        c = self.board.colors
        p = QPainter(viewport)
        p.setRenderHint(QPainter.Antialiasing)
        for col, left, size, top, bottom, _rows, ended in bands:
            name = model.name_at(col) if isinstance(model, FlowModel) else ""
            color = member_color(name)
            wash, edge = QColor(color), QColor(color)
            wash.setAlpha(9)
            edge.setAlpha(150 if ended else 120)
            box = QRectF(left + 6, top + 2, size - 12, bottom - top - 4)
            if box.width() < 20 or box.height() < 8:
                continue
            p.setBrush(wash)
            p.setPen(QPen(edge, 1.2, Qt.PenStyle.SolidLine if ended else Qt.PenStyle.DashLine))
            p.drawRoundedRect(box, 9, 9)
            p.setBrush(edge)
            p.setPen(Qt.PenStyle.NoPen)
            for y in (box.top(), box.bottom()):
                p.drawEllipse(QPointF(box.center().x(), y), 2.4, 2.4)
        p.end()

    def _bands(self, model, spans, header, viewport):
        """按泳道把处理时段合并成行区间，再折算屏幕坐标；完全滚出视口则跳过。"""
        height, width = viewport.height(), viewport.width()
        last_row = model.rowCount() - 1
        if last_row < 0:
            return []
        groups = {}
        for span in spans:
            col = model.columns.get(span.window)
            if col is None or header.isSectionHidden(col):
                continue
            left, size = header.sectionViewportPosition(col), header.sectionSize(col)
            if left + size <= 0 or left >= width or size < 16:
                continue
            groups.setdefault(col, (left, size, []))[2].append(
                (span.first, min(span.last, last_row), bool(span.ended))
            )
        bands = []
        for col, (left, size, items) in groups.items():
            for first, last, ended in self._merge(items):
                top = self.rowViewportPosition(first)
                bottom = self.rowViewportPosition(last) + self.rowHeight(last)
                top, bottom = max(top, 0), min(bottom, height)
                if bottom - top < 10:
                    continue
                bands.append((col, left, size, top, bottom, last - first + 1, ended))
        return sorted(bands, key=lambda band: band[0])

    @staticmethod
    def _merge(items):
        """行区间取并集：重叠或首尾相接的时段算同一段，全部结束才算已结束。"""
        merged = []
        for first, last, ended in sorted(items):
            if merged and first <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], last)
                merged[-1][2] = merged[-1][2] and ended
            else:
                merged.append([first, last, ended])
        return merged

class BoardDelegate(QStyledItemDelegate):
    def __init__(self, board, view, lanes=False):
        super().__init__(view)
        self.board = board
        self.lanes = lanes

    def helpEvent(self, event, view, option, index):
        if event is None or not index.isValid():
            return False
        if self.lanes and index.column() >= 2:
            model = index.model()
            span = model.span_at(index.row(), model.events[index.row()].target) if isinstance(model, FlowModel) else None
            if span is not None:
                ended = clock_text(span.ended) if span.ended else "进行中"
                QToolTip.showText(
                    event.globalPos(),
                    f"处理时段 {clock_text(span.started)} → {ended}　·　跨 {span.rows} 行",
                    view.viewport(),
                    option.rect,
                    2800,
                )
                return True
        # 只有实际画不下的标题才显示单行摘要，正文保留在详情栏。
        if index.column() == (1 if self.lanes else 0):
            raw = str(index.data() or "")
            title = " ".join(raw[:160].split())
            font = option.font
            font.setPixelSize(scale_font_size(12 if self.lanes else 13))
            font.setBold(not self.lanes)
            metrics = QFontMetrics(font)
            if metrics.horizontalAdvance(title) > option.rect.width() - 17 or len(raw) > 160:
                preview = metrics.elidedText(title, Qt.TextElideMode.ElideRight, 280)
                QToolTip.showText(
                    event.globalPos(), f"<span>{escape(preview)}</span>", view.viewport(), option.rect, 2800
                )
                return True
        QToolTip.hideText()
        return True

    def paint(self, painter, option, index):
        p = painter
        if p is None:
            return
        c = self.board.colors
        box = QRectF(option.rect)
        col = index.column()
        p.save()
        p.setClipRect(option.rect)
        p.setRenderHint(QPainter.Antialiasing)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            # 单元格不再铺满底色，半透明盘面由 viewport 背景提供；选中行叠一层淡高亮
            highlight = QColor(c.selected)
            highlight.setAlpha(170)
            p.fillRect(box, highlight)
        if selected and col == 0:
            p.fillRect(box.adjusted(0, 5, 3 - box.width(), -5), QColor(c.roles[0]))
        if self.lanes:
            self._flow_cell(p, box, index, c)
        else:
            value = index.data() or ""
            pad = scale_font_size(35)
            if col == 1:
                pill(p, box.left() + pad, box.center().y(), value, c.status.get(value, c.muted))
            else:
                pen_text(
                    p,
                    box.adjusted(scale_font_size(12), 0, -scale_font_size(5), 0),
                    value,
                    c.ink if col == 0 else c.muted,
                    13 if col == 0 else 12,
                    col == 0,
                )
        p.restore()

    def _flow_cell(self, p, box, index, c):
        model, col = index.model(), index.column()
        e = model.events[index.row()]
        if col == 0:
            pen_text(p, box.adjusted(scale_font_size(12), 0, -3, 0), clock_text(e.at)[-8:], c.muted, 11)
            return
        if col == 1:
            pen_text(
                p,
                box.adjusted(scale_font_size(12), 0, -scale_font_size(5), 0),
                e.subject,
                c.ink if e.step == 0 else c.muted,
                12,
            )
            return
        start, end = model.columns[e.source], model.columns[e.target]
        x, mid = box.center().x(), box.center().y()
        p.setPen(QPen(QColor(c.line), 1))
        p.drawLine(QPointF(x, box.top()), QPointF(x, box.bottom()))
        if not min(start, end) <= col <= max(start, end):
            return
        if start == end:
            pill(p, x, mid, e.label, c.status.get(e.label, c.muted))
            return
        color = member_color(model.name_at(start))
        direction = 1 if start < end else -1
        y = mid - 4
        entry, exit_x = (box.left(), box.right()) if direction == 1 else (box.right(), box.left())
        p.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(x if col == start else entry, y), QPointF(x if col == end else exit_x, y))
        if col == start:
            p.setBrush(QColor(c.surface))
            p.drawEllipse(QPointF(x, y), 3.5, 3.5)
        if col == end:
            p.setBrush(color)
            p.drawPolygon(
                QPolygonF([QPointF(x, y), QPointF(x - 5 * direction, y - 3), QPointF(x - 5 * direction, y + 3)])
            )
            pen_text(
                p,
                box.adjusted(2, box.height() / 2, -2, 0),
                e.label,
                color.name(),
                10,
                align=Qt.AlignmentFlag.AlignCenter,
            )
