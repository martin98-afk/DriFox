"""输入区按钮的绘制和短时悬停过渡。"""

from PyQt5.QtCore import QPointF, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QToolButton

from ..utils.design_tokens import Animations, Colors, font_size_css, qcolor_from_token
from ..utils.motion import HoverMotion as HoverMotion, retarget
from ..utils.appearance import get_font_family_css


def model_button_text(model_id: str) -> str:
    """只缩写输入框内的路由名称。完整标识用于提示、选模和请求。"""
    if "://" in model_id or model_id.startswith(("/", "./", "../")):
        return model_id
    return model_id.rsplit("/", 1)[-1] or model_id


class ComposerButton(QToolButton):
    """模型选择器和工具按钮共享主题色高光，保留插件原图标。"""

    _popup_level = 0.0

    def set_popup_progress(self, progress):
        # 和浮层共用一条时间线，快速反向时箭头、底色和列表逐帧对齐。
        if self._model and progress != self._popup_level:
            self._popup_level = progress
            self.update()

    def __init__(self, parent, *, model=False, inline=False):
        super().__init__(parent)
        self._model = model
        self._hover = HoverMotion(self)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAutoRaise(True)
        self.setFixedHeight(28)
        if model or inline:
            self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        else:
            self.setFixedWidth(28)
            self.setIconSize(QSize(16, 16))

    def sizeHint(self):
        if self.layout():
            return self.layout().sizeHint()
        if self.text() and getattr(self, "_inline_caption", False):
            return QSize(32 + self.fontMetrics().horizontalAdvance(self.text()), 28)
        return QSize(28, 28)

    def sync_plugin_caption(self, has_recipient: bool):
        """插件可为普通输入和指定收件人的输入提供短标签。空间不足时只绘图标。"""
        info = self._plugin_input_info
        options = info.metadata or {}
        caption = options.get("inline_label")
        if not caption:
            return
        alternate = has_recipient and options.get("recipient_label")
        label = str(alternate or caption)
        if label == self.text():
            return
        self._inline_caption = True
        self.setMaximumWidth(16777215)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setText(label)
        self.setAccessibleName(label)
        self.setToolTip(label if alternate else info.tooltip or label)
        self.updateGeometry()

    def minimumSizeHint(self):
        if self.layout():
            return self.layout().minimumSize()
        return QSize(28, 28)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        hover = self._hover.progress
        if not self.isEnabled():
            painter.setOpacity(0.45)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        base = 14 if self._model else 0
        intensity = base + round(21 * max(hover, self._popup_level)) + (14 if self.isDown() else 0)
        if intensity or self.hasFocus():
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            fill = QLinearGradient(rect.topLeft(), rect.bottomRight())
            accent.setAlpha(intensity)
            fill.setColorAt(0, accent)
            accent.setAlpha(intensity // 2)
            fill.setColorAt(1, accent)
            if self._model and 0 < hover < 1:
                accent.setAlpha(round(intensity * (1 - 0.5 * hover) + 72 * hover * (1 - hover)))
                fill.setColorAt(hover, accent)
            accent.setAlpha(145 if self.hasFocus() else round(intensity * 1.5))
            painter.setPen(QPen(accent, 1))
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 9, 9)

        self._draw_content(painter, hover)

    def _draw_content(self, painter, hover):
        lift = hover if Animations.motion_enabled() else 0.0
        if self._model:
            painter.translate(self.width() - 13, self.height() / 2 - lift * (1 - self._popup_level))
            painter.rotate(180 * self._popup_level)
            active = max(hover, self._popup_level) > 0.5
            ink = qcolor_from_token(Colors.TEXT_ACCENT if active else Colors.TEXT_SECONDARY)
            painter.setPen(QPen(ink, 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawPolyline(QPolygonF([QPointF(-3.5, 1.5), QPointF(0, -2), QPointF(3.5, 1.5)]))
        else:
            painter.translate(0, 0 if self.isDown() else -lift)
            if self.isEnabled():
                painter.setOpacity(0.78 + 0.22 * hover)
            icon = self.icon()
            size = self.iconSize().width()
            text = self.text() if getattr(self, "_inline_caption", False) else ""
            show_label = bool(text) and self.width() >= self.sizeHint().width()
            x = 6 if show_label else (self.width() - size) // 2
            icon.paint(painter, x, (self.height() - size) // 2, size, size, Qt.AlignCenter, QIcon.Normal)
            if show_label:
                painter.setPen(qcolor_from_token(Colors.TEXT_ACCENT if hover > 0.5 else Colors.TEXT_PRIMARY))
                painter.drawText(self.rect().adjusted(x + size + 4, 0, -4, 0), Qt.AlignVCenter | Qt.AlignLeft, text)


def _paperclip_path():
    path = QPainterPath(QPointF(5.5, 14))
    path.lineTo(5.5, 8)
    path.arcTo(QRectF(5.5, 1.5, 13, 13), 180, -180)
    path.lineTo(18.5, 18)
    path.arcTo(QRectF(9.5, 13.5, 9, 9), 0, -180)
    path.lineTo(9.5, 8)
    path.arcTo(QRectF(9.5, 5.5, 5, 5), 180, -180)
    path.lineTo(14.5, 17)
    return path


_PAPERCLIP = _paperclip_path()


def draw_paperclip(painter, center, size, ink):
    """以相同的回形针标识附件按钮和拖放提示。"""
    painter.save()
    painter.translate(center)
    painter.rotate(40)
    painter.scale(size / 24, size / 24)
    painter.translate(-12, -12)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(ink, 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawPath(_PAPERCLIP)
    painter.restore()


class AttachmentButton(ComposerButton):
    """回形针轮廓使用当前主题的文字颜色。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAccessibleName("添加附件")
        self.setToolTip("添加附件（左键选文件，右键选文件夹；也可以把文件拖到对话窗口）")

    def _draw_content(self, painter, hover):
        ink = qcolor_from_token(Colors.TEXT_ACCENT if hover > 0.5 else Colors.TEXT_SECONDARY)
        draw_paperclip(painter, QRectF(self.rect()).center(), 0.82 * 24, ink)


class EffortButton(ComposerButton):
    """以短标签和刻度显示思考强度，切换时只对刻度做过渡。"""

    _LABELS = {
        "minimal": "极简",
        "low": "轻量",
        "medium": "均衡",
        "high": "深入",
        "xhigh": "极致",
        "max": "最高",
        "auto": "自动",
    }
    _OFF = {"none", "no_think", "nothink", "off", "disabled"}

    def __init__(self, parent):
        super().__init__(parent, inline=True)
        self.setObjectName("effortCycleBtn")
        self.label = QLabel(self)
        self.label.setTextFormat(Qt.PlainText)
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(23, 0, 5, 0)
        layout.addWidget(self.label)
        self._amount = self._target = 0.0
        self._level_state = None
        self._transition = QVariantAnimation(self)
        self._transition.valueChanged.connect(self._set_amount)

    def export_live_state(self):
        return self._level_state

    def restore_live_state(self, state):
        if state is not None:
            self.set_level(*state)
            self._transition.stop()
            self._set_amount(self._target)
        return self._level_state == state

    def _set_amount(self, amount):
        self._amount = amount
        self.update()

    def set_level(self, effort: str, values):
        """按模型实际支持的顺序点亮刻度，提示里保留原始值。"""
        key = effort.lower()
        levels = [str(v).lower() for v in (values or [])]
        self._level_state = (effort, tuple(levels))
        active = [v for v in levels if v not in self._OFF]
        title = "关闭" if key in self._OFF else self._LABELS.get(key, effort)
        style = (
            f"background: transparent; border: none; color: {Colors.TEXT_PRIMARY}; "
            f"{get_font_family_css()} {font_size_css(10)}"
        )
        if self.label.styleSheet() != style:
            self.label.setStyleSheet(style)
        self.label.setText(self.label.fontMetrics().elidedText(title, Qt.ElideMiddle, 78))
        self.setAccessibleName(f"思考强度 · {title}")
        hint = " · 点击切换" if len(levels) > 1 else ""
        self.setToolTip(f"思考强度 · {title}（{effort}）{hint}" if effort else "")
        self.setCursor(Qt.PointingHandCursor if len(levels) > 1 else Qt.ArrowCursor)
        if not effort or key in self._OFF:
            target = 0.0
        elif len(active) > 1 and key in active:
            target = 1.0 + 3.0 * active.index(key) / (len(active) - 1)
        else:
            target = {"minimal": 1.0, "low": 1.0, "high": 3.0, "xhigh": 4.0, "max": 4.0}.get(key, 2.0)
        if target == self._target:
            return
        self._target = target
        duration = Animations.EXIT_MS if self.isVisible() and effort else 0
        if not retarget(self._transition, self._amount, target, duration=duration, epsilon=0.01):
            self._set_amount(target)

    def hideEvent(self, event):
        self._transition.stop()
        self._set_amount(self._target)
        super().hideEvent(event)

    def _draw_content(self, painter, hover):
        # 每格依次增高并点亮，未点亮的格子保留细浅的轮廓。
        ink = qcolor_from_token(Colors.TEXT_ACCENT)
        track = qcolor_from_token(Colors.TEXT_SECONDARY)
        track.setAlpha(66)
        lift = hover if Animations.motion_enabled() and not self.isDown() else 0
        painter.setPen(Qt.NoPen)
        for i in range(4):
            amount = max(0.0, min(1.0, self._amount - i))
            height = 5 + i * 2.5 + (1 + lift) * amount
            bar = QRectF(5 + 3.5 * i, 20 - height, 2.5, height)
            painter.setBrush(track)
            painter.drawRoundedRect(bar, 1.25, 1.25)
            if amount:
                ink.setAlpha(round(255 * amount))
                painter.setBrush(ink)
                painter.drawRoundedRect(bar, 1.25, 1.25)
