"""分享弹窗的封面和轮次列表。长会话只排版视口中的摘要。"""

from PyQt5.QtCore import QAbstractListModel, QModelIndex, QPointF, QRectF, QSize, Qt
from PyQt5.QtGui import (
    QColor,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PyQt5.QtWidgets import QStyle, QStyledItemDelegate, QWidget

from ....utils.appearance import get_unified_font
from ....utils.design_tokens import Colors, qcolor_from_token, readable_text_on, scale_font_size


class ShareCover(QWidget):
    """矢量绘制的航迹与折纸飞机，随窗口裁切，标题区留空。"""

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(bounds.adjusted(0, 0, 0, 18), 17, 17)
        p.setClipPath(clip)
        w, h = self.width(), self.height()
        sky = QLinearGradient(0, 0, w, h)
        sky.setColorAt(0, QColor("#102238"))
        sky.setColorAt(0.65, QColor("#143e55"))
        sky.setColorAt(1, QColor("#105465"))
        p.fillRect(bounds, sky)
        p.translate(w - 103, h / 2)
        glow = QRadialGradient(0, 8, 151)
        glow.setColorAt(0, QColor(53, 238, 216, 118))
        glow.setColorAt(1, QColor(22, 185, 204, 0))
        p.fillRect(-155, -h, 310, h * 2, glow)
        for i in range(22):
            y = i * 2.4
            path = QPainterPath(QPointF(-360, 65 + y))
            path.cubicTo(-190, 80 - 2 * y, -80, 95 + y, 132, -76 + y * 1.8)
            p.setPen(QPen(QColor(132, 247, 232, 60 - i * 2), 0.8))
            p.drawPath(path)
        for x, y, r in [(-141, -20, 1.2), (-89, 8, 2), (43, 13, 1.8), (-56, -34, 1.4), (13, 37, 1)]:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(196, 255, 246, 165))
            p.drawEllipse(QPointF(x, y), r, r)
        if w < 430:
            return
        trail = QPainterPath(QPointF(-175, 47))
        trail.cubicTo(-88, 42, -55, -34, -86, -11)
        trail.cubicTo(-111, 12, -84, 55, -9, 10)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(210, 255, 248, 185), 1.4, Qt.DashLine, Qt.RoundCap))
        p.drawPath(trail)
        p.setPen(Qt.NoPen)
        for color, points in [
            ("#e4fffa", [(-34, -5), (28, -26), (-13, 5)]),
            ("#54c8d0", [(-13, 5), (28, -26), (-8, 25)]),
            ("#20949f", [(-8, 25), (-4, 8), (6, 12)]),
            ("#a2fff0", [(-4, 8), (28, -26), (14, 23)]),
        ]:
            p.setBrush(QColor(color))
            p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))


class TurnModel(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.turns = []

    def reset_turns(self, turns):
        self.beginResetModel()
        self.turns = turns
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.turns)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.UserRole, Qt.AccessibleTextRole):
            return None
        turn = self.turns[index.row()]
        if role == Qt.UserRole:
            return turn
        return turn.summary[0]


class TurnDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(100, 26 + 2 * QFontMetrics(self._font(14)).height())

    @staticmethod
    def _font(size, bold=False):
        font = get_unified_font()
        font.setPixelSize(scale_font_size(size))
        font.setWeight(font.DemiBold if bold else font.Normal)
        return font

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        selected = bool(option.state & QStyle.State_Selected)
        rect = option.rect.adjusted(0, 0, -4, -1)
        if option.state & (QStyle.State_MouseOver | QStyle.State_HasFocus):
            painter.fillRect(rect, qcolor_from_token(Colors.HOVER_BG))
        painter.setPen(qcolor_from_token(Colors.DIVIDER_COLOR))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.translate(19, rect.center().y())
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        painter.setPen(QPen(accent if selected else qcolor_from_token(Colors.TEXT_MUTED), 1.3))
        painter.setBrush(accent if selected else Qt.NoBrush)
        painter.drawRoundedRect(QRectF(-8, -8, 16, 16), 5, 5)
        if selected:
            ink = qcolor_from_token(readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT))
            painter.setPen(QPen(ink, 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline(QPolygonF([QPointF(-4, 0), QPointF(-1, 3), QPointF(4, -3)]))
        else:
            painter.setOpacity(0.58)
        turn = index.data(Qt.UserRole)
        title, answer = turn.summary
        painter.setFont(self._font(11))
        stamp = turn.time or f"#{index.row() + 1:02d}"
        width = rect.width() - 70
        stamp_width = painter.fontMetrics().horizontalAdvance(stamp)
        painter.setPen(qcolor_from_token(Colors.TEXT_MUTED))
        painter.drawText(24 + width - stamp_width, -7, stamp)
        painter.setFont(self._font(14, True))
        painter.setPen(qcolor_from_token(Colors.TEXT_PRIMARY))
        painter.drawText(24, -6, painter.fontMetrics().elidedText(title, Qt.ElideRight, width - stamp_width - 12))
        painter.setFont(self._font(13))
        painter.setPen(qcolor_from_token(Colors.TEXT_SECONDARY))
        painter.drawText(
            24, painter.fontMetrics().height(), painter.fontMetrics().elidedText(answer, Qt.ElideRight, width)
        )
        painter.restore()
