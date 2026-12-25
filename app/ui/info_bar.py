"""窗口内通知。通知跟随宿主尺寸并按位置堆叠，关闭后立即让位。"""

from enum import Enum, auto
from weakref import WeakKeyDictionary

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout

from app.utils.app_icon import AppIcon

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
    def paintEvent(self, event):
        if self._icon is not InfoBarIcon.INFORMATION:
            return super().paintEvent(event)
        from PyQt5.QtGui import QPainter

        from . import icon

        source = icon.writeSvg(self._icon.path(), [0], fill=themeColor().name())
        icon.drawSvgIcon(source.encode(), QPainter(self), self.rect())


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
        group = self.infoBars.setdefault(parent, [])
        if bar not in group:
            group.append(bar)
        self._layout(parent)

    def remove(self, bar):
        parent = bar.parentWidget()
        if parent is not None and parent in self.infoBars:
            group = self.infoBars[parent]
            if bar in group:
                group.remove(bar)
            if group:
                self._layout(parent)
            else:
                parent.removeEventFilter(self)
                del self.infoBars[parent]

    def _layout(self, parent):
        group = self.infoBars[parent]
        group[:] = [bar for bar in group if not sip.isdeleted(bar)]
        offset = 14
        for bar in group:
            bar.setMaximumWidth(max(120, parent.width() - 28))
            bar.adjustSize()
            x = (parent.width() - bar.width()) // 2
            if self.position == InfoBarPosition.TOP_RIGHT:
                x = parent.width() - bar.width() - 14
            y = parent.height() - bar.height() - offset if self.position == InfoBarPosition.BOTTOM else offset
            bar.move(max(0, x), max(0, y))
            offset += bar.height() + 8

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and obj in self.infoBars:
            self._layout(obj)
        return False


class InfoBar(QFrame):
    closedSignal = pyqtSignal()

    def __init__(
        self,
        icon,
        title,
        content="",
        orient=Qt.Horizontal,
        isClosable=True,
        position=InfoBarPosition.TOP,
        duration=2500,
        parent=None,
    ):
        super().__init__(parent)
        from app.utils.design_tokens import Colors

        self.position = position
        self.duration = duration
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setObjectName("drifoxNotification")
        edge = {InfoBarIcon.ERROR: "#e55454", InfoBarIcon.WARNING: "#e7a033", InfoBarIcon.SUCCESS: "#28a477"}.get(
            icon, Colors.INFO
        )
        self.setStyleSheet(f"""#drifoxNotification {{background:{Colors.CONTENT_BG};border:1px solid {Colors.BORDER};border-left:3px solid {edge};border-radius:8px;}}
        #drifoxNotification QLabel {{color:{Colors.TEXT_PRIMARY};background:transparent;}}""")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 12, 10)
        row.setSpacing(10)
        self.iconWidget = InfoIconWidget(icon, self)
        row.addWidget(self.iconWidget, 0, Qt.AlignTop if orient == Qt.Vertical else Qt.AlignVCenter)
        self.widgetLayout = QVBoxLayout() if orient == Qt.Vertical else QHBoxLayout()
        row.addLayout(self.widgetLayout)
        self.titleLabel = QLabel(title, self)
        self.contentLabel = QLabel(content, self)
        for label in (self.titleLabel, self.contentLabel):
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            label.setVisible(bool(label.text()))
            self.widgetLayout.addWidget(label)
        font = self.titleLabel.font()
        font.setBold(True)
        self.titleLabel.setFont(font)
        self.closeButton = TransparentToolButton(AppIcon.CLOSE, self)
        self.closeButton.setAccessibleName("关闭")
        self.closeButton.clicked.connect(self.close)
        self.closeButton.setVisible(isClosable)
        row.addWidget(self.closeButton, 0, Qt.AlignTop)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.close)

    def addWidget(self, widget):
        self.widgetLayout.addWidget(widget)

    def showEvent(self, event):
        super().showEvent(event)
        if self.position != InfoBarPosition.NONE:
            InfoBarManager.make(self.position).add(self)
        self.raise_()
        if self.duration > 0:
            self._timer.start(self.duration)

    def hideEvent(self, event):
        self._timer.stop()
        if self.position != InfoBarPosition.NONE:
            InfoBarManager.make(self.position).remove(self)
        super().hideEvent(event)

    def closeEvent(self, event):
        self.closedSignal.emit()
        super().closeEvent(event)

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
