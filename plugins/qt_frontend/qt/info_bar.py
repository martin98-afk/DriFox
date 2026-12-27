"""窗口内通知。通知跟随宿主尺寸并按位置堆叠，关闭后立即让位。"""

from enum import Enum, auto
from typing import cast
from weakref import WeakKeyDictionary

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QSize, Qt, QTimer, QVariantAnimation, pyqtBoundSignal, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPixmap
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..utils.app_icon import AppIcon

from .config import Theme, isDarkTheme, themeColor
from .controls import TransparentToolButton, setFont
from .icon import IconWidget, ThemeIcon


class InfoBarPosition(Enum):
    TOP = auto()
    TOP_RIGHT = auto()
    BOTTOM = auto()
    NONE = auto()


class InfoBarIcon(ThemeIcon, Enum):
    INFORMATION = AppIcon.INFO
    SUCCESS = AppIcon.ACCEPT
    WARNING = AppIcon.WARNING
    ERROR = AppIcon.CLOSE

    def path(self, theme=Theme.AUTO):
        if theme is Theme.AUTO:
            theme = Theme.DARK if isDarkTheme() else Theme.LIGHT
        return self.value.path(theme)


class InfoIconWidget(IconWidget):
    _tone = None

    def set_tone(self, tone):
        from ..utils.design_tokens import qcolor_from_token

        self._tone = qcolor_from_token(tone)
        self._badge_key = None
        self.setFixedSize(24, 24)

    def paintEvent(self, event):
        if self._tone is not None and isinstance(self._icon, InfoBarIcon):
            painter = QPainter(self)
            # 补位动画逐帧重绘，状态图标只在内容、主题或显示比例改变时重新着色。
            ratio = self.devicePixelRatioF()
            dark = isDarkTheme()
            key = self._icon, self.size(), ratio, dark
            if key != self._badge_key:
                self._badge = QPixmap(self.size() * ratio)
                self._badge.setDevicePixelRatio(ratio)
                self._badge.fill(Qt.GlobalColor.transparent)
                brush = QPainter(self._badge)
                brush.setRenderHint(QPainter.Antialiasing)
                brush.setPen(Qt.PenStyle.NoPen)
                tint = QColor(self._tone)
                tint.setAlpha(38 if dark else 26)
                brush.setBrush(tint)
                brush.drawEllipse(self.rect())
                self._icon.render(brush, self.rect().adjusted(4, 4, -4, -4), fill=self._tone)
                brush.end()
                self._badge_key = key
            painter.drawPixmap(0, 0, self._badge)
            return
        if self._icon is not InfoBarIcon.INFORMATION:
            return super().paintEvent(event)

        from . import icon

        source = icon.writeSvg(self._icon.path(), [0], fill=themeColor().name())
        icon.drawSvgIcon(source.encode(), QPainter(self), self.rect())


class _NoticeLabel(QLabel):
    def sizeHint(self):
        # QLabel 的默认折行宽度偏窄，简短提示也可能只剩一个字掉到第二行。
        hint = super().sizeHint()
        text = self.text()
        if self.wordWrap() and 0 < len(text) <= 64 and "\n" not in text:
            metrics = self.fontMetrics()
            width = metrics.horizontalAdvance(text) + 2
            if hint.width() < width <= 480:
                return QSize(width, metrics.height())
        return hint


class _NoticeStack(list):
    """同一宿主、同一方向只用一条时间线，连发时各条通知保持相对顺序。"""

    def __init__(self):
        super().__init__()
        self.motion = QVariantAnimation()
        self.motion.valueChanged.connect(self._step)
        self.moves = []

    def _step(self, progress):
        for bar, start, target in self.moves:
            if sip.isdeleted(bar):
                continue
            y = round(start + (target - start) * progress)
            if y != bar.y():
                bar.move(bar.x(), y)

    def settle(self):
        from ..utils.motion import Animations, retarget

        if self.moves and not retarget(
            self.motion, 0.0, 1.0, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER, epsilon=0.01
        ):
            self._step(1.0)


class InfoBarManager(QObject):
    _managers = {}

    @classmethod
    def make(cls, position):
        if position not in cls._managers:
            cls._managers[position] = cls(position)
        return cls._managers[position]

    def __init__(self, position):
        super().__init__()
        self.position = position
        self.infoBars = WeakKeyDictionary()

    def add(self, bar):
        parent = bar.parentWidget()
        if parent is None:
            return
        if parent not in self.infoBars:
            parent.installEventFilter(self)
            self.infoBars[parent] = _NoticeStack()
        group = self.infoBars[parent]
        if bar not in group:
            bar.installEventFilter(self)
            group.append(bar)
            self._layout(parent, entering=bar)

    def remove(self, bar):
        parent = bar.parentWidget()
        if parent is not None and parent in self.infoBars:
            group = self.infoBars[parent]
            if bar in group:
                bar.removeEventFilter(self)
                group.remove(bar)
            if group:
                self._layout(parent, compact=True)
            else:
                group.motion.stop()
                group.moves.clear()
                parent.removeEventFilter(self)
                del self.infoBars[parent]

    def _layout(self, parent, *, entering=None, compact=False, changed=None):
        from ..utils.design_tokens import Animations

        group = self.infoBars[parent]
        group.motion.stop()
        group.moves.clear()
        group[:] = [bar for bar in group if not sip.isdeleted(bar)]
        bottom = self.position == InfoBarPosition.BOTTOM
        # 窗口改宽/改高时直接跟住宿主，避免跟手操作拖尾。
        animate = (entering is not None or compact) and parent.isVisible()
        # 无边框窗口的标题栏会在布局切换时置顶，顶部通知需避开其按钮。
        title_bar = getattr(parent, "titleBar", None)
        offset = 14
        if not bottom and isinstance(title_bar, QWidget) and title_bar.isVisibleTo(parent):
            offset = max(offset, title_bar.geometry().bottom() + 7)
        previous = None
        limit = max(120, parent.width() - 28)
        for bar in group:
            if bar is entering or bar is changed or limit != bar.maximumWidth():
                bar.setMaximumWidth(limit)
                preferred = bar._measured_hint = bar.sizeHint()
                width = min(limit, preferred.width())
                height = bar.heightForWidth(width)
                bar.resize(width, height if height > 0 else preferred.height())
            x = (parent.width() - bar.width()) // 2
            if self.position == InfoBarPosition.TOP_RIGHT:
                x = parent.width() - bar.width() - 14
            y = max(0, parent.height() - bar.height() - offset if bottom else offset)
            start = bar.y() if animate else y
            if animate and bar is entering:
                # 前一条可能仍在补位，从它的外沿出发，避免穿过按钮或正文。
                if bottom:
                    start = y - Animations.FADE_SLIDE_Y
                    if previous is not None:
                        start = min(start, previous.y() - bar.height() - 8)
                else:
                    start = y + Animations.FADE_SLIDE_Y
                    if previous is not None:
                        start = max(start, previous.y() + previous.height() + 8)
            bar.move(max(0, x), start)
            if start != y:
                group.moves.append((bar, start, y))
            previous = bar
            offset += bar.height() + 8
        # 短时间连续替换时上一条可能还没挪开。整组直接补位，保证新通知在窗口内。
        if entering is not None and (entering.y() < 0 or entering.geometry().bottom() >= parent.height()):
            group._step(1.0)
        else:
            group.settle()

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if event is None or obj is None:
            return False
        if event.type() == QEvent.Type.Resize and obj in self.infoBars:
            self._layout(obj)
        elif event.type() == QEvent.Type.LayoutRequest and isinstance(obj, InfoBar) and obj.isVisible():
            parent = obj.parentWidget()
            if parent is not None and parent in self.infoBars and obj._measured_hint != obj.sizeHint():
                self._layout(parent, changed=obj)
        return False


class InfoBar(QFrame):
    closedSignal = pyqtSignal()

    def __init__(
        self,
        icon,
        title,
        content="",
        orient=Qt.Orientation.Horizontal,
        isClosable=True,
        position=InfoBarPosition.TOP,
        duration=2500,
        parent=None,
    ):
        super().__init__(parent)
        from ..utils.design_tokens import CardStyles, Colors, font_size_css

        self.position = position
        self._measured_hint = None
        self.duration = duration
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName("drifoxNotification")
        edge = {
            InfoBarIcon.ERROR: Colors.ERROR,
            InfoBarIcon.WARNING: Colors.WARNING,
            InfoBarIcon.SUCCESS: Colors.SUCCESS,
        }.get(icon, Colors.SYSTEM_ACCENT)
        self.setStyleSheet(
            CardStyles.floating("#drifoxNotification", alpha=255)
            + f"""
            #drifoxNotification QLabel {{
                color: {Colors.TEXT_PRIMARY};
                background: transparent;
                {font_size_css(13)}
            }}
            #drifoxNotification QLabel#notificationDetail {{ color: {Colors.TEXT_SECONDARY}; }}
        """
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 10, 10)
        row.setSpacing(10)
        self.iconWidget = InfoIconWidget(icon, self)
        if isinstance(icon, InfoBarIcon):
            self.iconWidget.set_tone(edge)
        alignment = Qt.AlignmentFlag.AlignTop if orient == Qt.Orientation.Vertical else Qt.AlignmentFlag.AlignVCenter
        row.addWidget(self.iconWidget, 0, alignment)
        self.widgetLayout = QVBoxLayout() if orient == Qt.Orientation.Vertical else QHBoxLayout()
        row.addLayout(self.widgetLayout)
        self.titleLabel = _NoticeLabel(title, self)
        self.contentLabel = _NoticeLabel(content, self)
        if title:
            self.contentLabel.setObjectName("notificationDetail")
        self.widgetLayout.setSpacing(4 if orient == Qt.Orientation.Vertical else 8)
        for label in (self.titleLabel, self.contentLabel):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setVisible(bool(label.text()))
            self.widgetLayout.addWidget(label)
        font = self.titleLabel.font()
        font.setBold(True)
        self.titleLabel.setFont(font)
        self.closeButton = TransparentToolButton(AppIcon.CLOSE, self)
        self.closeButton.setAccessibleName("关闭")
        self.closeButton.clicked.connect(self._dismiss)
        self.closeButton.setVisible(isClosable)
        self.closeButton.setFixedSize(24, 24)
        self.closeButton.setIconSize(QSize(14, 14))
        row.addWidget(self.closeButton, 0, alignment)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._dismiss)

    def _dismiss(self):
        self.close()

    def addWidget(self, widget):
        self.widgetLayout.addWidget(widget)

    def showEvent(self, a0):
        super().showEvent(a0)
        if self.position != InfoBarPosition.NONE:
            InfoBarManager.make(self.position).add(self)
        self.raise_()
        if self.duration > 0:
            self._timer.start(self.duration)

    def hideEvent(self, a0):
        self._timer.stop()
        if self.position != InfoBarPosition.NONE:
            InfoBarManager.make(self.position).remove(self)
        super().hideEvent(a0)

    def closeEvent(self, a0):
        cast(pyqtBoundSignal, self.closedSignal).emit()
        super().closeEvent(a0)

    @classmethod
    def new(cls, *args, **kwargs):
        bar = cls(*args, **kwargs)
        bar.show()
        return bar

    @classmethod
    def success(cls, *args, **kwargs):
        return cls.new(InfoBarIcon.SUCCESS, *args, **kwargs)

    @classmethod
    def info(cls, *args, **kwargs):
        return cls.new(InfoBarIcon.INFORMATION, *args, **kwargs)

    @classmethod
    def warning(cls, *args, **kwargs):
        return cls.new(InfoBarIcon.WARNING, *args, **kwargs)

    @classmethod
    def error(cls, *args, **kwargs):
        return cls.new(InfoBarIcon.ERROR, *args, **kwargs)


class InfoBadgePosition(Enum):
    LEFT = auto()


class InfoBadge(QLabel):
    @classmethod
    def attension(cls, value, parent, target, position=InfoBadgePosition.LEFT):
        badge = cls(str(value), parent)
        setFont(badge, 11)
        badge.setStyleSheet("background:#d94848;color:white;border-radius:8px;padding:1px 5px;")
        badge.adjustSize()
        badge.move(target.x() - badge.width() // 2, target.y())
        return badge
