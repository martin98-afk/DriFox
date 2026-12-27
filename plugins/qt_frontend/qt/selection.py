"""保留 Qt 单选、三态、键盘与无障碍行为，仅在原生指示器区域绘制选中反馈。"""

from typing import cast
from weakref import ref

from PyQt5.QtCore import QPointF, QRectF, Qt, QVariantAnimation
from PyQt5.QtGui import QPainter, QPalette, QPen, QPolygonF
from PyQt5.QtWidgets import QAbstractButton, QCheckBox, QRadioButton, QStyle, QStyleOptionButton

from ..utils.design_tokens import Animations, Colors, qcolor_from_token, readable_text_on
from ..utils.motion import HoverMotion, retarget


class IndicatorHover(HoverMotion):
    """鼠标经过时才创建。只刷新勾选框、单选圆点或开关轨道，不重绘整行文字。"""

    def _apply(self, value):
        self.progress = value
        button = self.parent()
        if isinstance(button, (CheckBox, RadioButton)):
            button.update(button._selection._indicator_rect(button))
        elif isinstance(button, QAbstractButton):
            button.update(0, 0, 44, button.height())


class _Selection:
    def __init__(self, button: QCheckBox | QRadioButton):
        self._button = ref(button)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.animation = None
        self.hover = None
        self.progress = self.target = float(button.isChecked())
        button.toggled.connect(self._select)
        if isinstance(button, QRadioButton):
            self._indicator = QStyle.SubElement.SE_RadioButtonIndicator
            self._contents = QStyle.SubElement.SE_RadioButtonContents
            self._label = QStyle.ControlElement.CE_RadioButtonLabel
        else:
            self._indicator = QStyle.SubElement.SE_CheckBoxIndicator
            self._contents = QStyle.SubElement.SE_CheckBoxContents
            self._label = QStyle.ControlElement.CE_CheckBoxLabel

    def start_hover(self, button):
        if self.hover is None and button.isEnabled():
            self.hover = IndicatorHover(button)
            self.hover.set_hovered(True)

    def _select(self, checked):
        button = self._button()
        if button is None:
            return
        target = self.target = float(checked)
        if not button.isVisible() or not Animations.motion_enabled():
            self.settle(button.isChecked())
            return
        if self.animation is None:
            self.animation = QVariantAnimation(button)
            self.animation.valueChanged.connect(self._advance_selection)
        if not retarget(
            self.animation,
            self.progress,
            target,
            duration=round(Animations.HOVER_MS * abs(target - self.progress)),
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
        ):
            self._advance_selection(target)

    def _advance_selection(self, value):
        self.progress = value
        button = self._button()
        if button is not None:
            button.update(self._indicator_rect(button))

    def settle(self, checked):
        if self.animation is not None:
            self.animation.stop()
        self.progress = self.target = float(checked)

    def _indicator_rect(self, button):
        option = QStyleOptionButton()
        button.initStyleOption(option)
        return cast(QStyle, button.style()).subElementRect(self._indicator, option, button)

    def paint(self, button, event):
        # 配置回填可能暂时屏蔽信号。首次显示直接采用真实状态。
        if self.target != button.isChecked():
            self.settle(button.isChecked())
        painter = QPainter(button)
        rect = self._indicator_rect(button)
        if not rect.contains(event.rect()) and (button.text() or not button.icon().isNull()):
            option = QStyleOptionButton()
            button.initStyleOption(option)
            style = cast(QStyle, button.style())
            option.rect = style.subElementRect(self._contents, option, button)
            ink = qcolor_from_token(Colors.TEXT_PRIMARY if button.isEnabled() else Colors.TEXT_MUTED)
            option.palette.setColor(QPalette.ColorRole.WindowText, ink)
            option.palette.setColor(QPalette.ColorRole.ButtonText, ink)
            style.drawControl(self._label, option, painter, button)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not button.isEnabled():
            painter.setOpacity(0.45)
        progress = self.progress
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        hover = self.hover.progress if self.hover is not None else 0.0
        edge = accent if button.hasFocus() else qcolor_from_token(Colors.TEXT_MUTED)
        radio = isinstance(button, QRadioButton)
        size = min(rect.width(), rect.height())
        painter.translate(QRectF(rect).center())
        painter.scale(size / 16, size / 16)
        radius = 8 if radio else 4
        if button.hasFocus() and button.isEnabled():
            painter.setPen(QPen(accent, 1, Qt.PenStyle.DotLine, Qt.PenCapStyle.RoundCap))
            painter.drawRoundedRect(QRectF(-7.5, -7.5, 15, 15), radius, radius)
            painter.scale(0.78, 0.78)
        if button.isDown():
            painter.scale(0.9, 0.9)
        elif hover and button.isEnabled():
            painter.scale(1 + 0.04 * hover, 1 + 0.04 * hover)
        box = QRectF(-7, -7, 14, 14)
        painter.setPen(QPen(edge, 1.25))
        painter.drawRoundedRect(box, radius, radius)
        if hover and progress < 1 and button.isEnabled():
            painter.save()
            painter.setOpacity(hover * (1 - progress))
            painter.setPen(QPen(accent, 1.25))
            tint = qcolor_from_token(Colors.TEXT_ACCENT)
            tint.setAlpha(24)
            painter.setBrush(tint)
            painter.drawRoundedRect(box, radius, radius)
            painter.restore()
        if progress:
            painter.setOpacity(painter.opacity() * progress)
            painter.setBrush(accent)
            painter.setPen(QPen(accent, 1.25))
            painter.drawRoundedRect(box, radius, radius)
            mark = qcolor_from_token(readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT))
            painter.scale(progress, progress)
            if radio:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(mark)
                painter.drawEllipse(QPointF(), 3.25, 3.25)
            else:
                painter.setPen(QPen(mark, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                if isinstance(button, QCheckBox) and button.checkState() == Qt.CheckState.PartiallyChecked:
                    painter.drawLine(QPointF(-3.5, 0), QPointF(3.5, 0))
                else:
                    painter.drawPolyline(QPolygonF([QPointF(-4, 0), QPointF(-1, 3), QPointF(4, -3)]))
        painter.end()


class RadioButton(QRadioButton):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._selection = _Selection(self)

    def enterEvent(self, a0):
        self._selection.start_hover(self)
        super().enterEvent(a0)

    def hideEvent(self, a0):
        self._selection.settle(self.isChecked())
        super().hideEvent(a0)

    def paintEvent(self, a0):
        self._selection.paint(self, a0)


class CheckBox(QCheckBox):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._selection = _Selection(self)

    def enterEvent(self, a0):
        self._selection.start_hover(self)
        super().enterEvent(a0)

    def hideEvent(self, a0):
        self._selection.settle(self.isChecked())
        super().hideEvent(a0)

    def paintEvent(self, a0):
        self._selection.paint(self, a0)
