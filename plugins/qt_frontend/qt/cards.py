"""设置与列表卡片，使用原生布局和宿主的高度动画。"""

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QPainter, QPalette
from PyQt5.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .config import qconfig
from .controls import BodyLabel, CaptionLabel, PushButton, SwitchButton, TransparentToolButton, _draw_chevron, _Styled
from .icon import IconWidget
from .selection import RadioButton


class SimpleCardWidget(QFrame):
    clicked = pyqtSignal()

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()


class CardWidget(_Styled, SimpleCardWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._radius = 8
        self._init_style()

    def setBorderRadius(self, radius):
        self._radius = max(0, int(radius))
        self._sync_style()

    def _style(self, c):
        return f"CardWidget {{background:{c.CARD_BG.format(alpha=155)};border:1px solid {c.BORDER};border-radius:{self._radius}px;}}"


class CardSeparator(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(1)
        self.setStyleSheet("background:rgba(127,127,127,45);border:none;")


class SettingCard(CardWidget):
    def __init__(self, icon, title, content=None, parent=None):
        super().__init__(parent)
        self.hBoxLayout = QHBoxLayout(self)
        self.hBoxLayout.setContentsMargins(16, 8, 16, 8)
        self.hBoxLayout.setSpacing(12)
        self.iconLabel = IconWidget(icon, self)
        self.iconLabel.setVisible(icon is not None)
        self.hBoxLayout.addWidget(self.iconLabel)
        self.vBoxLayout = QVBoxLayout()
        self.vBoxLayout.setSpacing(2)
        self.titleLabel = BodyLabel(title, self)
        self.titleLabel.setObjectName("titleLabel")
        self.contentLabel = CaptionLabel(self)
        self.contentLabel.setObjectName("contentLabel")
        self.vBoxLayout.addWidget(self.titleLabel)
        self.vBoxLayout.addWidget(self.contentLabel)
        self.hBoxLayout.addLayout(self.vBoxLayout, 1)
        self.setContent(content)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(64 if content else 52)

    def setTitle(self, text):
        self.titleLabel.setText(text)

    def setContent(self, text):
        self.contentLabel.setText(text or "")
        self.contentLabel.setVisible(bool(text))

    def setIconSize(self, *size):
        self.iconLabel.setFixedSize(*size)

    def setIcon(self, icon):
        self.iconLabel.setIcon(icon)


class PushSettingCard(SettingCard):
    def __init__(self, text, icon, title, content=None, parent=None):
        super().__init__(icon, title, content, parent)
        self.button = PushButton(text, self)
        self.hBoxLayout.addWidget(self.button)
        self.button.clicked.connect(self.clicked)


class SwitchSettingCard(SettingCard):
    checkedChanged = pyqtSignal(bool)

    def __init__(self, icon, title, content=None, configItem=None, parent=None):
        super().__init__(icon, title, content, parent)
        self.switchButton = SwitchButton(self)
        self.hBoxLayout.addWidget(self.switchButton)
        self.configItem = configItem
        if configItem is not None:
            self.setChecked(configItem.value)
            configItem.valueChanged.connect(self.setChecked)
        self.switchButton.checkedChanged.connect(self._changed)

    def _changed(self, checked):
        if self.configItem is not None:
            qconfig.set(self.configItem, checked)
        self.checkedChanged.emit(checked)

    def isChecked(self):
        return self.switchButton.isChecked()

    def setChecked(self, checked):
        self.switchButton.setChecked(checked)


class _ExpandButton(TransparentToolButton):
    _progress = 0.0

    @property
    def progress(self):
        return self._progress

    def setExpand(self, expanded):
        self.setAccessibleName("收起" if expanded else "展开")

    def keyPressEvent(self, event):
        if event.modifiers() == Qt.NoModifier and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def setProgress(self, progress):
        if self.progress != progress:
            self._progress = progress
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(-180 * self.progress)
        painter.translate(-self.width() / 2, -self.height() / 2)
        _draw_chevron(painter, self.rect(), up=False, color=self.palette().color(QPalette.ButtonText))


class ExpandSettingCard(QScrollArea):
    def __init__(self, icon, title, content=None, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setStyleSheet("ExpandSettingCard {background:transparent;border:none;}")
        self.viewport().setAutoFillBackground(False)
        container = QWidget()
        self.setWidget(container)
        container.setAutoFillBackground(False)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignTop)
        self.card = SettingCard(icon, title, content, container)
        self.card.setFixedHeight(max(self.card.minimumHeight(), self.card.sizeHint().height()))
        self.card.expandButton = _ExpandButton(self.card)
        self.card.expandButton.setFixedSize(28, 28)
        self.card.expandButton.setExpand(False)
        self.card.hBoxLayout.addWidget(self.card.expandButton)
        self.card.clicked.connect(self.toggleExpand)
        self.card.expandButton.clicked.connect(self.toggleExpand)
        self.card.setCursor(Qt.PointingHandCursor)
        layout.addWidget(self.card)
        self.view = QWidget(container)
        self.viewLayout = QVBoxLayout(self.view)
        self.viewLayout.setContentsMargins(16, 8, 16, 8)
        self.viewLayout.setSpacing(6)
        layout.addWidget(self.view)
        self.view.hide()
        self.isExpand = False
        self.setFixedHeight(self.card.height())

    def addWidget(self, widget):
        row = self.card.hBoxLayout
        row.insertWidget(row.indexOf(self.card.expandButton), widget)

    def setContent(self, text):
        self.card.setContent(text)

    def setTitle(self, text):
        self.card.setTitle(text)

    def toggleExpand(self):
        self.setExpand(not self.isExpand)

    def setExpand(self, isExpand):
        if self.isExpand == isExpand:
            return
        from ..widgets.cards.settings.expand_height_mixin import animate_expand_height

        self.isExpand = isExpand
        self.card.expandButton.setExpand(isExpand)
        self.view.show()
        height = self._target_height(isExpand)
        if not animate_expand_height(self, height, self._finish_expand):
            self._finish_expand()

    def _target_height(self, is_expand):
        return self.card.height() + (self.viewLayout.sizeHint().height() if is_expand else 0)

    def hideEvent(self, event):
        animation = getattr(self, "_expand_height_ani", None)
        if animation is not None and animation.state() == animation.Running:
            animation.setCurrentTime(animation.duration())
        super().hideEvent(event)

    def _finish_expand(self):
        self.card.expandButton.setProgress(float(self.isExpand))
        self.view.setVisible(self.isExpand)
        self.setFixedHeight(self._target_height(self.isExpand))

    def _adjustViewSize(self):
        self.viewLayout.invalidate()
        self.viewLayout.activate()
        if self.isExpand:
            # 旧动画仍会写入旧高度，不能让下一帧再次裁掉新添加的行。
            animation = getattr(self, "_expand_height_ani", None)
            if animation is not None:
                animation.stop()
            self._finish_expand()


class ExpandGroupSettingCard(ExpandSettingCard):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.widgets = []

    def addGroupWidget(self, widget):
        self.widgets.append(widget)
        self.viewLayout.addWidget(widget)


class OptionsSettingCard(ExpandSettingCard):
    optionChanged = pyqtSignal(object)

    def __init__(self, configItem, icon, title, content=None, texts=None, parent=None):
        super().__init__(icon, title, content, parent)
        self.configItem = configItem
        self.configName = configItem.key
        self.buttonGroup = QButtonGroup(self)
        self.choiceLabel = BodyLabel(self.card)
        self.addWidget(self.choiceLabel)
        for option, text in zip(configItem.options, texts or configItem.options):
            button = RadioButton(str(text), self.view)
            button.setProperty(self.configName, option)
            self.buttonGroup.addButton(button)
            self.viewLayout.addWidget(button)
        self.buttonGroup.buttonClicked.connect(self._select)
        configItem.valueChanged.connect(self.setValue)
        self.setValue(configItem.value)

    def _select(self, button):
        value = button.property(self.configName)
        if value != self.configItem.value:
            qconfig.set(self.configItem, value)
            self.optionChanged.emit(self.configItem)

    def setValue(self, value):
        for button in self.buttonGroup.buttons():
            if button.property(self.configName) == value:
                button.setChecked(True)
                self.choiceLabel.setText(button.text())
                break
