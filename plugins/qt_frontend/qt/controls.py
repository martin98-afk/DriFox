"""桌面基础控件。业务自定义的样式优先，控件只刷新自己仍在使用的默认样式。"""

from functools import lru_cache
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, QUrl, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionComboBox,
    QStyleOptionFrame,
    QStyleOptionSpinBox,
    QStylePainter,
    QTextEdit,
    QToolButton,
    QWidget,
)

from .config import isDarkTheme, qconfig
from .icon import ThemeIcon, as_icon
from .selection import CheckBox as CheckBox, IndicatorHover, RadioButton as RadioButton

if TYPE_CHECKING:
    from ..utils.motion import HoverMotion

    # 按钮样式混入 QPushButton 和 QToolButton，两者都提供 QAbstractButton 的接口。
    _ButtonBase = QAbstractButton
else:
    _ButtonBase = object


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
        self._apply_default_style()

    def _apply_default_style(self, sheets=None):
        # 设置卡热更新会销毁旧控件，主题通知可能已排队，取色期间也可能完成销毁。
        if sip.isdeleted(self):
            return
        current = self.styleSheet()
        if self._default_sheet is not None and current != self._default_sheet:
            return
        style = sheets.get(type(self)) if sheets is not None else None
        if style is None:
            from ..utils.design_tokens import Colors

            style = self._style(Colors)
            if sheets is not None:
                sheets[type(self)] = style
        if sip.isdeleted(self):
            return
        if current != style:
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
        from ..utils.design_tokens import Colors

        pal = self.palette()
        pal.setColor(self.foregroundRole(), QColor(Colors.TEXT_PRIMARY))
        self.setPalette(pal)


class BodyLabel(TextLabel):
    pass


class StrongBodyLabel(TextLabel):
    bold = True


class CaptionLabel(TextLabel):
    pixels = 12


@lru_cache(maxsize=32)
def _button_ink(bg, hover, preferred):
    from ..utils.design_tokens import readable_text_on

    fg = readable_text_on(bg, preferred)
    return fg, readable_text_on(hover, fg)


class _ReleaseTint(QVariantAnimation):
    """只为实际点击过的按钮保留一条短过渡，隐藏或禁用时立即收尾。"""

    def __init__(self, button):
        super().__init__(button)
        self.valueChanged.connect(button.update)
        button.installEventFilter(self)

    def eventFilter(self, a0, a1):
        if a1 is not None and a1.type() in (QEvent.Type.Hide, QEvent.Type.EnabledChange):
            self.stop()
        return False


class _ButtonStyle(_Styled, _ButtonBase):
    primary = False
    transparent = False
    _tint_motion: "HoverMotion | None" = None
    _release_motion: _ReleaseTint | None = None

    def _style(self, c):
        from ..utils.design_tokens import ControlMetrics

        dark = isDarkTheme()
        base = "transparent" if self.transparent else ("rgba(255,255,255,0.07)" if dark else "rgba(255,255,255,0.82)")
        border = "transparent" if self.transparent else c.BORDER
        bg = c.TEXT_ACCENT if self.primary else base
        pressed = c.SEND_BTN_END if self.primary else c.SELECTED_BG
        fg = pressed_fg = c.TEXT_PRIMARY
        if self.primary:
            fg, pressed_fg = _button_ink(bg, pressed, c.BUTTON_TEXT_ON_ACCENT)
        pad = "3px" if isinstance(self, QToolButton) else "5px 13px"
        return f"""
        QAbstractButton {{background:{bg}; color:{fg}; border:1px solid {border};
                         border-radius:{ControlMetrics.RADIUS}px; padding:{pad};}}
        QAbstractButton:checked {{background:{c.SELECTED_BG};color:{c.TEXT_PRIMARY};}}
        QAbstractButton:pressed {{background:{pressed};color:{pressed_fg};}}
        QAbstractButton:focus {{border-color:{c.BORDER_ACCENT};}}
        QAbstractButton:disabled {{color:{c.TEXT_MUTED};}}"""

    def setIcon(self, icon):
        super().setIcon(as_icon(icon))

    def enterEvent(self, a0):
        # 只为真正经过的默认按钮创建动效。插件自定义样式仍由 Qt 处理。
        if self._tint_motion is None and self.isEnabled() and self.styleSheet() == self._default_sheet:
            from ..utils.motion import HoverMotion

            self._tint_motion = HoverMotion(self)
            self._tint_motion.set_hovered(True)
        super().enterEvent(a0)

    def nextCheckState(self):
        # 鼠标、空格和快捷键确认后才有反馈，拖出取消不闪烁。切换按钮由选中态接管。
        if not self.isCheckable() and self.isVisible() and self.styleSheet() == self._default_sheet:
            from ..utils.motion import Animations, retarget

            if Animations.motion_enabled():
                if self._release_motion is None:
                    self._release_motion = _ReleaseTint(self)
                retarget(self._release_motion, 1.0, 0.0, duration=Animations.PRESS_MS, epsilon=1 / 255)
        super().nextCheckState()

    def paintEvent(self, e):
        progress = self._tint_motion.progress if self._tint_motion is not None else 0
        motion = self._release_motion
        release = motion.currentValue() if motion is not None and motion.state() else 0
        if self.transparent and (progress or release):
            self._paint_tint(progress, release)
        super().paintEvent(e)
        if not self.transparent and (progress or release or (self.primary and self.hasFocus())):
            self._paint_tint(progress, release)

    def _paint_tint(self, progress, release):
        if not self.isEnabled() or self.isDown() or self.isChecked() or self.styleSheet() != self._default_sheet:
            return
        from ..utils.design_tokens import Colors, ControlMetrics, qcolor_from_token

        # 透明按钮先画底色。实心按钮只在原生绘制后补一层细边，不改文字和图标的对比度。
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect())
        radius = min(ControlMetrics.RADIUS, rect.height() / 2, rect.width() / 2)
        if self.transparent:
            painter.setOpacity(progress * (1 - release))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor_from_token(Colors.HOVER_BG))
            painter.drawRoundedRect(rect, radius, radius)
            if release:
                painter.setOpacity(release)
                painter.setBrush(qcolor_from_token(Colors.SELECTED_BG))
                painter.drawRoundedRect(rect, radius, radius)
        else:
            if self.primary:
                color = self.palette().buttonText().color()
                baseline = 190 if self.hasFocus() else 104 * progress
                color.setAlpha(round(baseline + (255 - baseline) * release))
                inset = 2.5
            else:
                color = qcolor_from_token(Colors.BORDER_ACCENT)
                color.setAlpha(round(160 * progress * (1 - release) + 255 * release))
                inset = 0.5
            painter.setPen(QPen(color, 1))
            radius = max(0, radius - inset)
            painter.drawRoundedRect(rect.adjusted(inset, inset, -inset, -inset), radius, radius)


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
        from ..links import open_link

        open_link(self.url)


@lru_cache(maxsize=32)
def _field_colors(base, text, focus):
    """同一主题的表单共用合成色。仅缓存不可变色值，同名主题热更新也能失效。"""
    from ..utils.design_tokens import opaque_surface_color, qcolor_from_token, readable_text_on

    if qcolor_from_token(base).lightness() > 127:
        base = opaque_surface_color("#ffffff", 185, base).name()
    hover = opaque_surface_color(text, 10, base).name()
    edge = opaque_surface_color(text, 64, base).name()
    return base, hover, edge, readable_text_on(focus)


# 只登记表单控件，避免主题切换时为下拉框内部的视图、滚动条等逐一构造 Python 包装。
_fields = WeakValueDictionary()


class _Field(_Styled):
    _selector = "QLineEdit"

    def _style(self, c):
        from ..utils.design_tokens import ControlMetrics

        selector = self._selector
        base, hover, edge, selection = _field_colors(c.CONTENT_BG, c.TEXT_PRIMARY, c.INPUT_FOCUS_BORDER)
        # 底边始终占两像素，聚焦时只换色，光标与文字不会上下移动。
        return f"""
        {selector} {{
            background: {base}; color: {c.TEXT_PRIMARY};
            border: 1px solid {c.BORDER}; border-bottom: 2px solid {edge};
            border-radius: {ControlMetrics.RADIUS}px; padding: 5px 9px 4px;
            selection-background-color: {c.INPUT_FOCUS_BORDER};
            selection-color: {selection};
        }}
        {selector}:hover {{ background: {hover}; border-color: {edge}; }}
        {selector}:focus {{
            background: {base}; border-color: {c.BORDER}; border-bottom-color: {c.INPUT_FOCUS_BORDER};
        }}
        {selector}:disabled {{ background: {c.TOOLBAR_BG}; color: {c.TEXT_MUTED}; border-color: {c.DIVIDER_COLOR}; }}
        """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._init_style()
        _fields[id(self)] = self


def refresh_field_styles(root):
    """同为深色或浅色的主题互切时，Qt 的 themeChanged 不会发射。"""
    # 仅本轮共享内置控件的样式。插件子类可能按实例生成，换肤后也必须重新取色。
    sheets = {}
    builtins = (LineEdit, PasswordLineEdit, SearchLineEdit, TextEdit, SpinBox, ComboBox, EditableComboBox)
    # 换肤回调可能重建表单。只遍历快照，按当前父子关系判定，避免访问已删除的 Qt 对象。
    for field in list(_fields.values()):
        if sip.isdeleted(field) or field is root or not root.isAncestorOf(field):
            continue
        if type(field) in builtins:
            field._apply_default_style(sheets)
        else:
            field._sync_style()


def _draw_chevron(painter, rect, *, up, color, size=4):
    x, y = rect.x() + rect.width() / 2, rect.y() + rect.height() / 2
    dy = (1 - 2 * up) * size / 2
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(color, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawPolyline(QPolygonF([QPointF(x - size, y - dy), QPointF(x, y + dy), QPointF(x + size, y - dy)]))


class LineEdit(_Field, QLineEdit):
    """默认输入框的焦点线从中间展开。只补画过渡帧，常态交还原生样式。"""

    _focus_motion = None
    _focus_level = 0.0

    def _focus_to(self, target):
        from ..utils.motion import Animations, retarget

        motion = self._focus_motion
        distance = abs(self._focus_level - target)
        if distance and self.isVisible() and Animations.motion_enabled() and self.styleSheet() == self._default_sheet:
            if motion is None:
                motion = self._focus_motion = QVariantAnimation(self)
                motion.valueChanged.connect(self._set_focus_level)
            if retarget(
                motion,
                self._focus_level,
                target,
                duration=round(Animations.HOVER_MS * distance),
                curve=Animations.EASE_HOVER,
                epsilon=1 / 255,
            ):
                return
        if motion is not None:
            motion.stop()
        self._set_focus_level(target)

    def _set_focus_level(self, value):
        self._focus_level = value
        self.update(0, self.height() - 2, self.width(), 2)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._focus_to(1.0)

    def focusOutEvent(self, event):
        # editingFinished 可同步关闭行内编辑器，先安排反馈再转交 Qt。
        self._focus_to(0.0)
        super().focusOutEvent(event)

    def hideEvent(self, event):
        if self._focus_motion is not None:
            self._focus_motion.stop()
        self._focus_level = 0.0
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._focus_motion is None or not self._focus_motion.state() or not self.isEnabled():
            return
        if self.styleSheet() != self._default_sheet or event.rect().bottom() < self.height() - 2:
            return
        from ..utils.design_tokens import Colors, ControlMetrics, qcolor_from_token

        inset = ControlMetrics.RADIUS
        width = self.width() - 2 * inset
        if width <= 0:
            return
        length = round(width * self._focus_level)
        painter = QPainter(self)
        if self.hasFocus():
            # 用同一主题的未聚焦边缘遮住两侧圆角，避免强调色提前在两端露出。
            option = QStyleOptionFrame()
            self.initStyleOption(option)
            option.state &= ~QStyle.State_HasFocus
            painter.setClipRect(0, self.height() - 4, self.width(), 4)
            self.style().drawPrimitive(QStyle.PE_PanelLineEdit, option, painter, self)
        accent = qcolor_from_token(Colors.INPUT_FOCUS_BORDER)
        painter.fillRect((self.width() - length) // 2, self.height() - 2, length, 2, accent)
        painter.end()


class PasswordLineEdit(LineEdit):
    def _style(self, c):
        # U+2022 比系统默认的实心圆更适合连续显示。
        return super()._style(c) + "QLineEdit { lineedit-password-character: 8226; }"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEchoMode(self.Password)
        from ..utils.app_icon import AppIcon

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
        from ..utils.app_icon import AppIcon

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
    _selector = "QTextEdit"


class SpinBox(_Field, QSpinBox):
    _selector = "QSpinBox"

    def _style(self, c):
        return f"""{super()._style(c)}
        QSpinBox {{ padding-right: 2px; }}
        QSpinBox::up-button, QSpinBox::down-button {{
            subcontrol-origin: padding; width: 28px; border: none; background: transparent;
        }}
        QSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 6px; }}
        QSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 6px; }}
        QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {c.HOVER_BG_STRONG}; }}
        QSpinBox::up-arrow, QSpinBox::down-arrow {{ image: none; }}
        """

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.styleSheet() != self._default_sheet or self.buttonSymbols() == self.NoButtons:
            return
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        painter = QPainter(self)
        for up, part, step in (
            (True, QStyle.SC_SpinBoxUp, self.StepUpEnabled),
            (False, QStyle.SC_SpinBoxDown, self.StepDownEnabled),
        ):
            rect = self.style().subControlRect(QStyle.CC_SpinBox, option, part, self)
            painter.setOpacity(0.8 if option.stepEnabled & step else 0.3)
            color = option.palette.text().color()
            if self.buttonSymbols() == self.PlusMinus:
                painter.setPen(color)
                painter.drawText(rect, Qt.AlignCenter, "+" if up else "−")
            else:
                _draw_chevron(painter, rect, up=up, color=color, size=3.5)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 2**31 - 1)


class ComboBox(_Field, QComboBox):
    _selector = "QComboBox"

    def _style(self, c):
        return f"""{super()._style(c)}
        QComboBox {{ combobox-popup: 0; padding: 5px 1px 4px 11px; }}
        QComboBox:on {{ border-bottom-color: {c.INPUT_FOCUS_BORDER}; }}
        QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
            width: 30px; border: none; background: transparent; }}
        QComboBox::down-arrow {{ image: none; }}
        QComboBox QLineEdit {{ background: transparent; color: {c.TEXT_PRIMARY}; border: none; padding: 0; }}
        QComboBox QLineEdit:disabled {{ color: {c.TEXT_MUTED}; }}
        QFrame {{ border: none; background: transparent; }}
        {self._popup_style(c)}
        """

    @staticmethod
    def _popup_style(c):
        from ..utils.design_tokens import BorderRadius

        return f"""
        QAbstractItemView {{
            background: {c.CONTENT_BG}; color: {c.TEXT_PRIMARY}; outline: none;
            border: 1px solid {c.BORDER}; border-radius: {BorderRadius.MD}; padding: 4px;
            selection-background-color: {c.SELECTED_BG}; selection-color: {c.TEXT_PRIMARY};
        }}
        QAbstractItemView::item {{ padding: 6px 10px; border-radius: 5px; }}
        QAbstractItemView::item:hover {{ background: {c.HOVER_BG_STRONG}; }}
        QAbstractItemView::item:selected {{ background: {c.SELECTED_BG}; color: {c.TEXT_PRIMARY}; }}
        QAbstractItemView::item:disabled {{ color: {c.TEXT_MUTED}; }}
        QScrollBar:vertical {{ background: transparent; border: none; width: 7px; }}
        QScrollBar::handle:vertical {{ background: {c.SCROLLBAR_HANDLE_BG}; border-radius: 3px; min-height: 20px; }}
        QScrollBar::handle:vertical:hover {{ background: {c.SCROLLBAR_HANDLE_HOVER_BG}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
        """

    def _elided_text(self, option):
        rect = self.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, self)
        icon_width = 0 if option.currentIcon.isNull() else option.iconSize.width() + 4
        text = self.placeholderText() if self.currentIndex() < 0 else option.currentText
        return option.fontMetrics.elidedText(text, Qt.ElideRight, max(0, rect.width() - icon_width))

    def paintEvent(self, event):
        if self.styleSheet() != self._default_sheet:
            return super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        if not self.isEditable():
            option.currentText = self._elided_text(option)
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.CC_ComboBox, option)
        painter.drawControl(QStyle.CE_ComboBoxLabel, option)
        rect = self.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxArrow, self)
        painter.setOpacity(0.85 if self.isEnabled() else 0.5)
        _draw_chevron(painter, rect, up=self._open_progress, color=option.palette.buttonText().color())

    def _set_open_progress(self, progress):
        self._open_progress = progress
        # 按钮列固定宽 30，箭头只在这一列内翻转。
        self.update(0 if self.isRightToLeft() else self.width() - 34, 0, 34, self.height())

    def _popup_feedback(self, opened):
        from ..utils.motion import Animations, retarget

        target = float(opened)
        if self._arrow_motion is not None:
            self._arrow_motion.stop()
        if (
            not self.isVisible()
            or self.styleSheet() != self._default_sheet
            or not Animations.motion_enabled()
            or self._open_progress == target
        ):
            self._set_open_progress(target)
            return
        if self._arrow_motion is None:
            self._arrow_motion = QVariantAnimation(self)
            self._arrow_motion.valueChanged.connect(self._set_open_progress)
        if not retarget(
            self._arrow_motion,
            self._open_progress,
            target,
            duration=round(Animations.HOVER_MS * abs(target - self._open_progress)),
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
        ):
            self._set_open_progress(target)

    def eventFilter(self, a0, a1):
        if a1 is not None and a1.type() in (QEvent.Type.Show, QEvent.Type.Hide) and a0 is self.view():
            self._popup_feedback(a1.type() == QEvent.Type.Show)
        return super().eventFilter(a0, a1)

    def hideEvent(self, e):
        super().hideEvent(e)
        if self._arrow_motion is not None:
            self._arrow_motion.stop()
        self._open_progress = 0.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._open_progress = 0.0
        self._arrow_motion = None
        self.setSizeAdjustPolicy(self.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        # 原生菜单代理会绕过列表的行距、圆角和选中色。
        self.setItemDelegate(QStyledItemDelegate(self))
        # 原生等高单行列表只量一行。自定义 setView 的控件仍由自己的代理决定高度。
        view = self.view()
        if view is None:
            return
        if isinstance(view, QListView):
            view.setUniformItemSizes(True)
        view.setTextElideMode(Qt.TextElideMode.ElideRight)
        view.installEventFilter(self)
        popup = view.window()
        if popup is not None and popup.windowType() == Qt.WindowType.Popup:
            popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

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

    def setItemData(self, index, value, role=Qt.ItemDataRole.UserRole):
        # 明确给行设置字体或尺寸时，不能再用末行的高度测量整张菜单。
        if role in (Qt.ItemDataRole.SizeHintRole, Qt.ItemDataRole.FontRole) and 0 <= index < self.count():
            view = self.view()
            if isinstance(view, QListView):
                view.setUniformItemSizes(False)
        super().setItemData(index, value, role)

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
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.label = QLabel(self)
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._position = 0.0
        self._slide = None
        self._hover_motion = None
        # 鼠标点出来的焦点不画键盘焦点环；Tab 等键盘导航照常显示（见 click_focus_guard）。
        self._keyboard_focus = False
        self.toggled.connect(self._sync_state)
        self.toggled.connect(self.checkedChanged)
        self._updateText()

    def setChecked(self, checked):
        super().setChecked(checked)
        # 设置页回显会屏蔽 toggled 信号，标签仍需同步。
        if self.signalsBlocked():
            self._sync_state()

    def _sync_state(self):
        from ..utils.motion import Animations, retarget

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
            self._slide,
            self._position,
            target,
            duration=round(Animations.HOVER_MS * abs(target - self._position)),
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
        ):
            self._set_position(target)

    def enterEvent(self, a0):
        if self._hover_motion is None and self.isEnabled():
            self._hover_motion = IndicatorHover(self)
            self._hover_motion.set_hovered(True)
        super().enterEvent(a0)

    def _set_position(self, value):
        if value == self._position:
            return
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
        self.update()

    def setOnText(self, text):
        self._on = text
        self._updateText()
        self.updateGeometry()

    def setOffText(self, text):
        self._off = text
        self._updateText()
        self.updateGeometry()

    def sizeHint(self):
        # 两态文字共用宽度，开关切换时不推动相邻表单项。
        if not (self._on or self._off):
            return QSize(44, 24)
        metrics = self.label.fontMetrics()
        width = max(metrics.horizontalAdvance(self._on), metrics.horizontalAdvance(self._off))
        return QSize(52 + width, max(24, metrics.height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.label.move(50, max(0, (self.height() - self.label.height()) // 2))

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._keyboard_focus = event.reason() not in (Qt.MouseFocusReason, Qt.PopupFocusReason)
        self.update()

    def focusOutEvent(self, event):
        self._keyboard_focus = False
        self.update()
        super().focusOutEvent(event)

    def paintEvent(self, event):
        from ..utils.design_tokens import Colors, ControlMetrics, qcolor_from_token, readable_text_on

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.45)

        progress = self._position
        width, height = ControlMetrics.SWITCH_W, ControlMetrics.SWITCH_H
        y = (self.height() - height) / 2
        track = QRectF(2, y, width, height)
        painter.setPen(Qt.NoPen)
        hover = self._hover_motion.progress if self._hover_motion is not None else 0.0
        base = qcolor_from_token(Colors.TEXT_MUTED)
        base.setAlpha(round(144 + 40 * hover))
        painter.setBrush(base)
        painter.drawRoundedRect(track, height / 2, height / 2)
        if progress:
            accent = qcolor_from_token(Colors.TEXT_ACCENT)
            accent.setAlphaF(progress)
            painter.setBrush(accent)
            painter.drawRoundedRect(track, height / 2, height / 2)
        # 按下时向轨道中间延伸，滑块外侧保持原位，松开才随业务状态滑动。
        stretch = 3 if self.isDown() else 1.5 * hover
        thumb = QRectF(5 + (width - height - stretch) * progress, y + 3, height - 6 + stretch, height - 6)
        radius = thumb.height() / 2
        painter.setBrush(Qt.white)
        painter.drawRoundedRect(thumb, radius, radius)
        if progress:
            ink = qcolor_from_token(readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT))
            ink.setAlphaF(progress)
            painter.setBrush(ink)
            painter.drawRoundedRect(thumb, radius, radius)
        if self._keyboard_focus and self.hasFocus() and self.isEnabled():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(qcolor_from_token(Colors.TEXT_PRIMARY), 1, Qt.PenStyle.DotLine, Qt.PenCapStyle.RoundCap)
            )
            painter.drawRoundedRect(track.adjusted(-1, -0.5, 1, 0.5), height / 2, height / 2)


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
        from ..utils.design_tokens import Animations

        if Animations.motion_enabled():
            self._timer.start(32)

    def hideEvent(self, event):
        self._timer.stop()

    def paintEvent(self, event):
        from ..utils.design_tokens import Colors, qcolor_from_token

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(3, 3, -3, -3)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        p.setPen(QPen(accent, 3, Qt.SolidLine, Qt.RoundCap))
        p.setOpacity(0.15)
        p.drawEllipse(rect)
        p.setOpacity(1)
        p.drawArc(rect, self._angle * 16, 240 * 16)


class IndeterminateProgressBar(QProgressBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 0)
        self.setTextVisible(False)

    def start(self):
        self.show()

    def stop(self):
        self.hide()


Slider = QSlider
ListWidget = QListWidget


class _PivotButton(TransparentPushButton):
    def _style(self, c):
        from ..utils.design_tokens import opaque_surface_color, readable_text_on

        # 滑块还在移动时，前景色已能标明当前项。选中底色与标题栏相同。
        surface = opaque_surface_color(c.TEXT_ACCENT, 36, c.CONTENT_BG).name()
        active = readable_text_on(surface, c.TEXT_ACCENT, min_ratio=4.5)
        idle = opaque_surface_color(c.TEXT_PRIMARY, 194, c.CONTENT_BG).name()
        return super()._style(c) + f"""
        QAbstractButton:!checked:!hover:!pressed:enabled {{color:{idle};}}
        QAbstractButton:checked:!pressed {{background:transparent;}}
        QAbstractButton:checked:enabled {{color:{active};}}"""

    def nextCheckState(self):
        # 再点选中项仍发送 clicked，但不来回触发两次 toggled。
        if not self.isChecked():
            super().nextCheckState()

    def showEvent(self, a0):
        super().showEvent(a0)
        nav = self.parentWidget()
        if self.isChecked() and isinstance(nav, Pivot):
            nav._selection.snap_to_active()

    def hideEvent(self, a0):
        nav = self.parentWidget()
        if self.isChecked() and isinstance(nav, Pivot):
            nav._selection.reset()
        super().hideEvent(a0)

    def keyPressEvent(self, a0):
        event = a0
        if event is None:
            return
        key = event.key()
        nav = self.parentWidget()
        if (
            isinstance(nav, Pivot)
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_End)
        ):
            nav._navigate(self, key)
            event.accept()
            return
        super().keyPressEvent(event)


class Pivot(QWidget):
    currentItemChanged = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = {}
        self._key = None
        self.hBoxLayout = QHBoxLayout(self)
        self.hBoxLayout.setContentsMargins(2, 2, 2, 2)
        self.hBoxLayout.setSpacing(3)

        from ..utils.design_tokens import ControlMetrics
        from ..widgets.custom_title_bar import TabIndicatorController

        self._selection = TabIndicatorController(self, self, self._active_geometry)
        self._selection.indicator.set_accent_tint(True)
        self._selection.indicator.set_radius(ControlMetrics.RADIUS)
        self._selection.reset()

    def _active_geometry(self):
        button = self.items.get(self._key)
        if button is not None and button.isVisible():
            return button.geometry()
        return None

    def _navigate(self, source, key):
        buttons = [button for button in self.items.values() if button.isVisible() and button.isEnabled()]
        if source not in buttons:
            return
        if key in (Qt.Key.Key_Home, Qt.Key.Key_End):
            target = buttons[0 if key == Qt.Key.Key_Home else -1]
        else:
            forward = (key == Qt.Key.Key_Right) != (self.layoutDirection() == Qt.LayoutDirection.RightToLeft)
            target = buttons[(buttons.index(source) + (1 if forward else -1)) % len(buttons)]
        target.setFocus(Qt.FocusReason.TabFocusReason)
        if target is not source or not target.isChecked():
            target.click()  # 同时支持依赖 onClick 的助手页和依赖 currentItemChanged 的停靠卡。

    def addItem(self, routeKey, text, onClick=None, icon=None):
        button = _PivotButton(text, self)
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
        previous = self.items.get(self._key)
        button = self.items[routeKey]
        self._key = routeKey
        if previous is not None and previous is not button:
            previous.setChecked(False)
        button.setChecked(True)
        if previous is not button:
            if button.isVisible():
                self._selection.move_to(button.geometry(), animate=previous is not None)
            else:
                self._selection.reset()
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
            self._selection.reset()

    def clear(self):
        for key in list(self.items):
            self.removeItem(key)


class SegmentedWidget(Pivot):
    def paintEvent(self, a0):
        from ..utils.design_tokens import Colors, ControlMetrics, qcolor_from_token

        super().paintEvent(a0)
        tint = qcolor_from_token(Colors.TEXT_PRIMARY)
        tint.setAlpha(12)
        radius = ControlMetrics.RADIUS + self.hBoxLayout.contentsMargins().left()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRoundedRect(self.rect(), radius, radius)
