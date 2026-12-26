"""桌面基础控件。业务自定义的样式优先，控件只刷新自己仍在使用的默认样式。"""

from PyQt5.QtCore import QRectF, QSize, Qt, QTimer, QUrl, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QColor, QDesktopServices, QPainter, QPen
from PyQt5.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTextEdit,
    QToolButton,
    QWidget,
)

from .config import isDarkTheme, qconfig
from .icon import ThemeIcon, as_icon


def setFont(widget, fontSize=14, weight=None):
    f = widget.font()
    f.setPixelSize(fontSize)
    if weight is not None:
        f.setWeight(weight)
    widget.setFont(f)


class _Styled:
    def _init_style(self):
        self._default_sheet = None
        self._sync_style()
        qconfig.themeChanged.connect(self._sync_style)

    def _sync_style(self):
        if self._default_sheet is not None and self.styleSheet() != self._default_sheet:
            return
        from app.utils.design_tokens import Colors

        style = self._style(Colors)
        if self.styleSheet() != style:
            self.setStyleSheet(style)
        self._default_sheet = style


class TextLabel(QLabel):
    pixels = 14
    bold = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        setFont(self, self.pixels, 63 if self.bold else None)
        self._update_color()
        qconfig.themeChanged.connect(self._update_color)

    def _update_color(self):
        from app.utils.design_tokens import Colors

        pal = self.palette()
        pal.setColor(self.foregroundRole(), QColor(Colors.TEXT_PRIMARY))
        self.setPalette(pal)


class BodyLabel(TextLabel):
    pass


class StrongBodyLabel(TextLabel):
    bold = True


class CaptionLabel(TextLabel):
    pixels = 12


class _ButtonStyle(_Styled):
    primary = False
    transparent = False

    def _style(self, c):
        dark = isDarkTheme()
        base = "transparent" if self.transparent else ("rgba(255,255,255,0.07)" if dark else "rgba(255,255,255,0.82)")
        border = "transparent" if self.transparent else c.BORDER
        bg = c.INFO if self.primary else base
        hover = c.SEND_BTN_END if self.primary else c.HOVER_BG
        fg = c.BUTTON_TEXT_ON_ACCENT if self.primary else c.TEXT_PRIMARY
        pad = "3px" if isinstance(self, QToolButton) else "5px 13px"
        return f"""QAbstractButton {{background:{bg}; color:{fg}; border:1px solid {border}; border-radius:6px; padding:{pad};}}
        QAbstractButton:hover {{background:{hover};}}
        QAbstractButton:pressed,QAbstractButton:checked {{background:{c.SELECTED_BG};color:{c.TEXT_PRIMARY};}}
        QAbstractButton:focus {{border-color:{c.BORDER_ACCENT};}}
        QAbstractButton:disabled {{color:{c.TEXT_MUTED};}}"""

    def setIcon(self, icon):
        super().setIcon(as_icon(icon))


class PushButton(_ButtonStyle, QPushButton):
    def __init__(self, *args, **kwargs):
        if args and isinstance(args[0], ThemeIcon):
            args = (args[0].qicon(), *args[1:])
        super().__init__(*args, **kwargs)
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)
        self._init_style()


class TransparentPushButton(PushButton):
    transparent = True


class PrimaryPushButton(PushButton):
    primary = True


class ToolButton(_ButtonStyle, QToolButton):
    def __init__(self, icon=None, parent=None):
        if isinstance(icon, QWidget):
            parent, icon = icon, None
        super().__init__(parent)
        if icon is not None:
            self.setIcon(icon)
        self.setIconSize(QSize(16, 16))
        self.setCursor(Qt.PointingHandCursor)
        self._init_style()


class TransparentToolButton(ToolButton):
    transparent = True


class PrimaryToolButton(ToolButton):
    primary = True


class HyperlinkButton(TransparentPushButton):
    def __init__(self, url, text, parent=None, icon=None):
        super().__init__(text, parent)
        if icon:
            self.setIcon(icon)
        self.url = QUrl(url)
        self.clicked.connect(self._open)

    def setUrl(self, url):
        self.url = QUrl(url)

    def _open(self):
        QDesktopServices.openUrl(self.url)


class _Field(_Styled):
    def _style(self, c):
        return f"""QLineEdit,QComboBox,QSpinBox,QTextEdit {{background:{c.CONTENT_BG};color:{c.TEXT_PRIMARY};
        border:1px solid {c.BORDER};border-radius:6px;padding:5px 8px;selection-background-color:{c.INFO};}}
        QLineEdit:focus,QComboBox:focus,QSpinBox:focus,QTextEdit:focus {{border-color:{c.INPUT_FOCUS_BORDER};}}
        QComboBox QAbstractItemView {{background:{c.CONTENT_BG};color:{c.TEXT_PRIMARY};selection-background-color:{c.SELECTED_BG};
        selection-color:{c.TEXT_PRIMARY};outline:none;}}"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._init_style()


class LineEdit(_Field, QLineEdit):
    pass


class PasswordLineEdit(LineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEchoMode(self.Password)
        from app.utils.app_icon import AppIcon

        action = self.addAction(AppIcon.VIEW.qicon(), self.TrailingPosition)
        action.setToolTip("显示或隐藏密码")
        action.setCheckable(True)
        action.toggled.connect(self._show_password)

    def _show_password(self, visible):
        self.setEchoMode(self.Normal if visible else self.Password)


class SearchLineEdit(LineEdit):
    searchSignal = pyqtSignal(str)
    clearSignal = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from app.utils.app_icon import AppIcon

        self.setClearButtonEnabled(True)
        self.addAction(AppIcon.SEARCH.qicon(), self.TrailingPosition).triggered.connect(self._search)
        self.returnPressed.connect(self._search)
        self.textChanged.connect(self._check_empty)

    def _search(self):
        self.searchSignal.emit(self.text())

    def _check_empty(self, text):
        if not text:
            self.clearSignal.emit()


class TextEdit(_Field, QTextEdit):
    pass


class SpinBox(_Field, QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 2**31 - 1)


class ComboBox(_Field, QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeAdjustPolicy(self.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        self.setCursor(Qt.PointingHandCursor)

    def addItem(self, text, icon=None, userData=None):
        if icon is None:
            super().addItem(text, userData)
        else:
            super().addItem(as_icon(icon), text, userData)

    def insertItem(self, index, text, icon=None, userData=None):
        if icon is None:
            super().insertItem(index, text, userData)
        else:
            super().insertItem(index, as_icon(icon), text, userData)

    def setItemEnabled(self, index, enabled):
        self.model().item(index).setEnabled(enabled)

    def text(self):
        return self.currentText()

    def setText(self, text):
        self.setCurrentText(text)


class EditableComboBox(ComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(self.NoInsert)
        self.setCursor(Qt.ArrowCursor)

    @property
    def textChanged(self):
        return self.editTextChanged

    @property
    def editingFinished(self):
        return self.lineEdit().editingFinished

    @property
    def returnPressed(self):
        return self.lineEdit().returnPressed

    def setPlaceholderText(self, text):
        self.lineEdit().setPlaceholderText(text)

    def setClearButtonEnabled(self, enabled):
        self.lineEdit().setClearButtonEnabled(enabled)


class SwitchButton(QAbstractButton):
    checkedChanged = pyqtSignal(bool)

    def __init__(self, text="", parent=None):
        if isinstance(text, QWidget):
            parent, text = text, ""
        super().__init__(parent)
        self._on = text
        self._off = text
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.label = QLabel(self)
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._position = 0.0
        self._slide = None
        self.toggled.connect(self._sync_state)
        self.toggled.connect(self.checkedChanged)
        self._updateText()

    def setChecked(self, checked):
        super().setChecked(checked)
        # 设置页回显会屏蔽 toggled 信号，标签仍需同步。
        if self.signalsBlocked():
            self._sync_state()

    def _sync_state(self):
        from app.utils.motion import Animations, retarget

        self._updateText()
        target = float(self.isChecked())
        # 批量回填时不创建动画，点击时仅更新轨道，状态和信号即时生效。
        if self.signalsBlocked() or not self.isVisible() or not Animations.motion_enabled():
            self._settle()
            return
        if self._slide is None:
            self._slide = QVariantAnimation(self)
            self._slide.valueChanged.connect(self._set_position)
        if not retarget(
            self._slide, self._position, target,
            duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER, epsilon=1 / 255,
        ):
            self._set_position(target)

    def _set_position(self, value):
        self._position = value
        self.update(0, 0, 44, self.height())

    def _settle(self):
        if self._slide is not None:
            self._slide.stop()
        self._set_position(float(self.isChecked()))

    def hideEvent(self, event):
        self._settle()
        super().hideEvent(event)

    def _updateText(self):
        text = self._on if self.isChecked() else self._off
        if self.label.text() == text and self.label.isHidden() == (not text):
            return
        self.label.setText(text)
        self.label.adjustSize()
        self.label.move(50, max(0, (self.height() - self.label.height()) // 2))
        self.label.setVisible(bool(text))
        self.updateGeometry()
        self.update()

    def setOnText(self, text):
        self._on = text
        self._updateText()

    def setOffText(self, text):
        self._off = text
        self._updateText()

    def sizeHint(self):
        return QSize(44 if self.label.isHidden() else 52 + self.label.sizeHint().width(), 24)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.label.move(50, max(0, (self.height() - self.label.height()) // 2))

    def paintEvent(self, event):
        from app.utils.design_tokens import Colors, qcolor_from_token

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.45)

        progress = self._position
        y = (self.height() - 20) / 2
        track = QRectF(1, y, 40, 20)
        accent = qcolor_from_token(Colors.INFO)
        neutral = qcolor_from_token(Colors.TEXT_SECONDARY)
        painter.setPen(QPen(neutral, 1))
        painter.setBrush(QColor(128, 128, 128, 25))
        painter.drawRoundedRect(track, 10, 10)
        if progress:
            accent.setAlphaF(progress)
            painter.setPen(QPen(accent, 1))
            painter.setBrush(accent)
            painter.drawRoundedRect(track, 10, 10)
        painter.setPen(Qt.NoPen)
        thumb = QRectF(5 + 19 * progress, y + 4, 12, 12)
        painter.setBrush(neutral)
        painter.drawEllipse(thumb)
        if progress:
            painter.setBrush(QColor(255, 255, 255, round(255 * progress)))
            painter.drawEllipse(thumb)


class ScrollArea(QScrollArea):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)


class SingleDirectionScrollArea(ScrollArea):
    def __init__(self, parent=None, orient=Qt.Vertical):
        super().__init__(parent)
        if orient == Qt.Vertical:
            # 对话区拖动滑块时要读取实际握点。PyQt 禁止在 Qt 内部创建的
            # 滚动条上调用受保护的 initStyleOption，需由 Python 创建。
            self.setVerticalScrollBar(QScrollBar(Qt.Vertical, self))
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        else:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)


class IndeterminateProgressRing(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def _tick(self):
        self._angle = (self._angle - 12) % 360
        self.update()

    def showEvent(self, event):
        self._timer.start(32)

    def hideEvent(self, event):
        self._timer.stop()

    def paintEvent(self, event):
        from app.utils.design_tokens import Colors

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(Colors.INFO), 3, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(self.rect().adjusted(3, 3, -3, -3), self._angle * 16, 265 * 16)


class IndeterminateProgressBar(QProgressBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 0)
        self.setTextVisible(False)

    def start(self):
        self.show()

    def stop(self):
        self.hide()


CheckBox = QCheckBox
RadioButton = QRadioButton
Slider = QSlider
ListWidget = QListWidget


class Pivot(QWidget):
    currentItemChanged = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = {}
        self._key = None
        self.hBoxLayout = QHBoxLayout(self)
        self.hBoxLayout.setContentsMargins(2, 2, 2, 2)
        self.hBoxLayout.setSpacing(3)

    def addItem(self, routeKey, text, onClick=None, icon=None):
        button = TransparentPushButton(text, self)
        if icon is not None:
            button.setIcon(icon)
        button.setCheckable(True)
        self.items[routeKey] = button
        self.hBoxLayout.addWidget(button)
        button.clicked.connect(lambda: self.setCurrentItem(routeKey))
        if onClick:
            button.clicked.connect(lambda: onClick())
        return button

    def setCurrentItem(self, routeKey):
        if routeKey not in self.items:
            return
        changed = routeKey != self._key
        self._key = routeKey
        for key, btn in self.items.items():
            btn.setChecked(key == routeKey)
        if changed:
            self.currentItemChanged.emit(routeKey)

    def currentRouteKey(self):
        return self._key

    def removeItem(self, routeKey):
        button = self.items.pop(routeKey)
        self.hBoxLayout.removeWidget(button)
        button.hide()
        button.deleteLater()
        if self._key == routeKey:
            self._key = None

    def clear(self):
        for key in list(self.items):
            self.removeItem(key)


class SegmentedWidget(Pivot):
    pass
