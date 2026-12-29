"""窗口内通知。通知跟随宿主尺寸并按位置堆叠，关闭后立即让位。"""

from enum import Enum, auto
from typing import cast
from weakref import WeakKeyDictionary

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QSize, Qt, QTimer, QVariantAnimation, pyqtBoundSignal, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPixmap
from PyQt5.QtWidgets import QApplication, QBoxLayout, QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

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


class _NoticePointer(QObject):
    """每个窗口只监听一次穿透点击，跳过排队中和带操作按钮的通知。"""

    bars = ()

    def track(self, bars):
        if bool(self.bars) != bool(bars):
            app = QApplication.instance()
            if bars:
                app.installEventFilter(self)
            else:
                app.removeEventFilter(self)
        self.bars = bars

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.MouseMove, QEvent.MouseButtonPress):
            host = self.parent()
            if not isinstance(watched, QWidget) or watched.window() is not host.window():
                return False
            pos = host.mapFromGlobal(event.globalPos())
            for bar in self.bars:
                if (
                    not sip.isdeleted(bar)
                    and bar.isVisible()
                    and bar.testAttribute(Qt.WA_TransparentForMouseEvents)
                    and bar.geometry().contains(pos)
                ):
                    bar.close()
                    break
        return False


class _NoticeStack(list):
    """同一宿主、同一方向只用一条时间线，连发时各条通知保持相对顺序。"""

    def __init__(self):
        super().__init__()
        self.area = None
        self.pointer = None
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
        # 侧栏拖动、设置切换及多行输入只改变子布局，不一定触发主窗口 Resize。
        self._follow = QTimer(self)
        self._follow.setInterval(80)
        self._follow.timeout.connect(self._follow_content)
        from ..utils.theme_manager import theme_manager

        # 生命周期与位置管理器一致。短时间发布大量通知也只登记一个主题回调。
        theme_manager.register_refresh_target(self)

    def refresh_theme(self):
        for parent, group in tuple(self.infoBars.items()):
            if sip.isdeleted(parent):
                continue
            for bar in tuple(group):
                if not sip.isdeleted(bar):
                    bar.refresh_theme()

    def _follow_content(self):
        for parent, group in list(self.infoBars.items()):
            if sip.isdeleted(parent) or not hasattr(parent, "notification_area"):
                continue
            if parent.notification_area() != group.area:
                self._layout(parent)
        if not any(hasattr(p, "notification_area") for p in self.infoBars if not sip.isdeleted(p)):
            self._follow.stop()

    def add(self, bar):
        parent = bar.parentWidget()
        if parent is None:
            return
        if parent not in self.infoBars:
            parent.installEventFilter(self)
            self.infoBars[parent] = _NoticeStack()
            if hasattr(parent, "notification_area"):
                self._follow.start()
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
                if group.pointer is not None:
                    group.pointer.track(())
                    group.pointer.deleteLater()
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
        area = parent.rect()
        previous_area = group.area
        if hasattr(parent, "notification_area"):
            group.area = parent.notification_area()
            if group.area.isValid():
                area = group.area.intersected(area)
                offset = 8
        previous = None
        limit = max(120, area.width() - (16 if group.area else 28))
        # 侧栏或工作台仅平移内容区时无需再次测量所有通知的文字。
        size_changed = previous_area != group.area and (
            previous_area is None or group.area is None or previous_area.size() != group.area.size()
        )
        for bar in group:
            if bar is entering or bar is changed or limit != bar.maximumWidth() or size_changed:
                bar._fit(limit, max(80, area.height() - 16) if group.area else None)
        # 常驻确认按请求顺序展示，其余优先展示最近的反馈，避免上下两端同时挤出内容区。
        visible = set(group)
        if group.area:
            remaining = area.height() - offset
            persistent = [bar for bar in group if bar.duration <= 0]
            timed = [bar for bar in reversed(group) if bar.duration > 0]
            visible.clear()
            for bar in persistent + timed:
                if visible and bar.height() + 8 > remaining:
                    continue
                visible.add(bar)
                remaining -= bar.height() + 8
        for bar in group:
            if bar not in visible:
                # 不触发 hideEvent（会从队列移除），超时和异步撤销仍然生效。
                bar.move(-bar.width(), 0)
                bar._waiting = True
                bar.setEnabled(False)
                continue
            resumed = bar._waiting
            if resumed:
                bar._waiting = False
                bar.setEnabled(True)
            x = area.x() + (area.width() - bar.width()) // 2
            if self.position == InfoBarPosition.TOP_RIGHT:
                x = area.right() + 1 - bar.width() - 14
            x = min(x, parent.width() - bar.width())
            y = area.bottom() + 1 - bar.height() - offset if bottom else area.top() + offset
            y = max(0, min(y, parent.height() - bar.height()))
            start = bar.y() if animate and not resumed else y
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
            if group.area and start < area.top():
                start = y
            bar.move(max(0, x), start)
            if start != y:
                group.moves.append((bar, start, y))
            previous = bar
            offset += bar.height() + 8
        passive = tuple(bar for bar in visible if bar.testAttribute(Qt.WA_TransparentForMouseEvents))
        if passive and group.pointer is None:
            group.pointer = _NoticePointer(parent)
        if group.pointer is not None:
            group.pointer.track(passive)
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
        # 主窗口的上下提示共享同一内容区，分开堆叠在窄窗口里会相互遮住。
        if position != InfoBarPosition.NONE and hasattr(parent, "notification_area"):
            position = InfoBarPosition.BOTTOM
        self.position = position
        self._notice_icon = icon
        self._detail_scroll = None
        self._horizontal = orient == Qt.Orientation.Horizontal
        self._action = None
        self._waiting = False
        self._closable = isClosable
        self._measured_hint = None
        self.duration = duration
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName("drifoxNotification")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 10, 10)
        row.setSpacing(10)
        self.iconWidget = InfoIconWidget(icon, self)
        self.refresh_theme()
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

    def refresh_theme(self):
        from ..utils.design_tokens import CardStyles, Colors, font_size_css, set_style_sheet_if_changed

        icon = self._notice_icon
        edge = {
            InfoBarIcon.ERROR: Colors.ERROR,
            InfoBarIcon.WARNING: Colors.WARNING,
            InfoBarIcon.SUCCESS: Colors.SUCCESS,
        }.get(icon, Colors.SYSTEM_ACCENT)
        set_style_sheet_if_changed(
            self,
            CardStyles.floating("#drifoxNotification", alpha=255)
            + f"""
            #drifoxNotification QLabel {{
                color: {Colors.TEXT_PRIMARY};
                background: transparent;
                {font_size_css(13)}
            }}
            #drifoxNotification QLabel#notificationDetail {{ color: {Colors.TEXT_SECONDARY}; }}
        """,
        )
        if isinstance(icon, InfoBarIcon):
            self.iconWidget.set_tone(edge)
            self.iconWidget.update()

    def _fit(self, limit, available):
        self.setMaximumWidth(limit)
        if available and not self._horizontal:
            # 窄窗把图标列让给确认按钮，避免多换一行后盖住工作台开关。
            self.iconWidget.setVisible(limit >= 320)
        if available and self._horizontal and self.widgetLayout.count() == 2:
            # 窄栏里标题与正文上下排列，避免标题被挤成逐字竖排。
            fixed = 64 + (34 if self._closable and self.duration <= 0 else 0)
            stacked = (
                self.titleLabel.text()
                and self.contentLabel.text()
                and (
                    self._action is not None
                    or limit < 460
                    or self.titleLabel.sizeHint().width() + self.contentLabel.sizeHint().width() + fixed > limit
                )
            )
            self.widgetLayout.setDirection(QBoxLayout.TopToBottom if stacked else QBoxLayout.LeftToRight)
            self.widgetLayout.setSpacing(4 if stacked else 8)
        preferred = self.sizeHint()
        width = min(limit, preferred.width())
        height = self.heightForWidth(width)
        if height <= 0:
            height = preferred.height()
        if available and self.contentLabel.text() and (self._detail_scroll or height > available):
            # 超长正文独立滚动，关闭和确认按钮始终留在外侧。
            if self._detail_scroll is None:
                scroll = self._detail_scroll = QScrollArea(self)
                scroll.setFrameShape(QFrame.NoFrame)
                scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent }")
                scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                scroll.setWidgetResizable(True)
                self.widgetLayout.removeWidget(self.contentLabel)
                scroll.setWidget(self.contentLabel)
                self.widgetLayout.insertWidget(1, scroll)
                scroll.show()
                self.contentLabel.show()
            if self._horizontal and self.widgetLayout.count() == 2:
                self.widgetLayout.setDirection(QBoxLayout.TopToBottom)
            width = limit
            # setFixedHeight 的 LayoutRequest 在下一帧才送达，测量前需同步清除缓存。
            def measure(detail_height):
                self._detail_scroll.setFixedHeight(detail_height)
                self.widgetLayout.invalidate()
                self.layout().invalidate()
                return self.heightForWidth(width)

            fixed = measure(0)
            detail = self.contentLabel.heightForWidth(max(1, width - 72 - self.closeButton.width()))
            height = measure(max(24, min(detail, available - fixed)))
        # 普通反馈不接管下方控件的点击，包括嵌入式网页。可滚动、常驻或有按钮的通知保留交互。
        passive = (
            available is not None
            and self.duration > 0
            and self._action is None
            and self.widgetLayout.count() == 2
            and self._detail_scroll is None
        )
        self.setAttribute(Qt.WA_TransparentForMouseEvents, passive)
        self.closeButton.setVisible(self._closable and not passive)
        self._measured_hint = self.sizeHint()
        self.resize(width, height)

    def eventFilter(self, watched, event):
        # 旧进程仍引用该方法，删除会整批拒绝前端热重载。新通知由窗口的 _NoticePointer 统一处理。
        return super().eventFilter(watched, event)

    def enterEvent(self, event):
        super().enterEvent(event)
        if self._detail_scroll is not None and self.duration > 0:
            self._timer.stop()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self._detail_scroll is not None and self.duration > 0 and self.isVisible():
            self._timer.start(self.duration)

    def _dismiss(self):
        self.close()

    def addWidget(self, widget):
        if self.testAttribute(Qt.WA_TransparentForMouseEvents):
            self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
            self.closeButton.setVisible(self._closable)
        if self._horizontal and hasattr(self.parentWidget(), "notification_area"):
            # 操作按钮单独占一列，正文可以在标题下方使用整行。
            self._action = widget
            row = self.layout()
            row.insertWidget(row.count() - 1, widget, 0, Qt.AlignVCenter)
        else:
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
    def new(
        cls,
        icon,
        title,
        content="",
        orient=Qt.Orientation.Horizontal,
        isClosable=True,
        position=InfoBarPosition.TOP,
        duration=2500,
        parent=None,
    ):
        # 主窗口统一在底部堆叠。先查重，避免连发时构造大量用不到的控件和样式表。
        if duration > 0 and position != InfoBarPosition.NONE and hasattr(parent, "notification_area"):
            group = InfoBarManager.make(InfoBarPosition.BOTTOM).infoBars.get(parent, ())
            for other in group:
                if (
                    not sip.isdeleted(other)
                    and other.duration == duration
                    and other._horizontal == (orient == Qt.Orientation.Horizontal)
                    and other._closable == isClosable
                    and other._action is None
                    and other.widgetLayout.count() == 2
                    and other._notice_icon == icon
                    and other.titleLabel.text() == title
                    and other.contentLabel.text() == content
                ):
                    if other._detail_scroll is None or other._timer.isActive():
                        other._timer.start()
                    return other
        bar = cls(icon, title, content, orient, isClosable, position, duration, parent)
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
