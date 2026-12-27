"""消息底部面板共用的高度过渡与键盘折叠按钮。"""

from PyQt5.QtCore import QAbstractAnimation, QObject, QPointF, QRectF, Qt, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout

from ..utils.design_tokens import Animations, BorderRadius, Colors, font_size_css, qcolor_from_token
from ..utils.motion import retarget
from ..utils.appearance import get_font_family_css, get_icon
from .composer_buttons import HoverMotion


class PanelActionButton(QToolButton):
    """铺平与折叠共用悬停、按压和键盘焦点反馈。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(24, 24)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoRaise(True)
        self._hover = HoverMotion(self)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def paint_background(self, painter):
        painter.setRenderHint(QPainter.Antialiasing)
        hover = self._hover.progress
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        if hover or self.hasFocus() or self.isDown() or self.isChecked():
            painter.setPen(accent if self.hasFocus() else Qt.NoPen)
            accent.setAlpha(round(18 * hover) + 22 * self.isChecked() + 16 * self.isDown())
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        if self.isChecked():
            return qcolor_from_token(Colors.TEXT_ACCENT)
        return qcolor_from_token(Colors.TEXT_PRIMARY if hover or self.hasFocus() else Colors.TEXT_SECONDARY)


class DisclosureButton(PanelActionButton):
    """箭头与内容共用进度，按钮始终可用 Tab 聚焦。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._progress = 0.0
        self.setAccessibleName("展开或折叠列表")

    def set_progress(self, progress):
        if self._progress != progress:
            self._progress = progress
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        color = self.paint_background(painter)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(90 * self._progress)
        painter.setPen(QPen(color, 1.65, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolyline(QPolygonF([QPointF(-2, -4), QPointF(2, 0), QPointF(-2, 4)]))


class InlinePanelHeader(QFrame):
    """回复底部面板共用的标题、摘要与键盘折叠入口。"""

    clicked = pyqtSignal()

    def __init__(self, title, icon, parent=None, *, summary_beside_title=True):
        super().__init__(parent)
        self.setObjectName("inlinePanelHeader")
        self.setCursor(Qt.PointingHandCursor)
        self._icon = icon
        self._title = title
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 4)
        layout.setSpacing(8)
        self._icon_label = QLabel(self)
        self._icon_label.setFixedSize(24, 24)
        self._icon_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._icon_label)
        self._title_label = QLabel(title, self)
        self._title_label.setObjectName("sectionTitle")
        layout.addWidget(self._title_label)
        if not summary_beside_title:
            layout.addStretch(1)
        self._extra_label = QLabel(self)
        self._extra_label.setObjectName("sectionSummary")
        layout.addWidget(self._extra_label)
        # QLabel 默认 LinksAccessibleByMouse 会为富文本摘要建文本控制，
        # 点击摘要文字被它接管而不再冒泡到 header 的 mouseReleaseEvent。
        for label in (self._icon_label, self._title_label, self._extra_label):
            label.setTextInteractionFlags(Qt.NoTextInteraction)
        if summary_beside_title:
            self._extra_label.setMinimumWidth(1)
            layout.addStretch(1)
        self.disclosure = DisclosureButton(self)
        self.disclosure.clicked.connect(self.clicked)
        layout.addWidget(self.disclosure)
        self.set_expanded(False)
        self.refresh_style()

    def add_accessory(self, widget):
        """附加操作或进度放在摘要之前，保留摘要与箭头的对齐。"""
        self.layout().insertWidget(self.layout().indexOf(self._extra_label), widget)

    def set_extra(self, text, *, description=None):
        self._extra_label.setText(text)
        summary = text if description is None else description
        self._extra_label.setToolTip(summary)
        self._extra_label.setAccessibleName(summary)
        self.disclosure.setAccessibleDescription(summary)

    def set_expanded(self, expanded):
        tip = ("折叠" if expanded else "展开") + self._title
        self.setToolTip(tip)
        self.disclosure.setAccessibleName(tip)
        self.disclosure.setToolTip(tip)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def refresh_style(self):
        Colors.refresh()
        self._icon_label.setVisible(bool(self._icon))
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        if self._icon:
            pixmap = get_icon(self._icon).pixmap(16, 16)
            if not pixmap.isNull():
                painter = QPainter(pixmap)
                painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
                painter.fillRect(pixmap.rect(), accent)
                painter.end()
            self._icon_label.setPixmap(pixmap)
            self._icon_label.setStyleSheet(
                f"background: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 18);"
                f" border: none; border-radius: {BorderRadius.SM};"
            )
        self.setStyleSheet(f"""
            QFrame#inlinePanelHeader {{ background: transparent; border: none; }}
            QFrame#inlinePanelHeader:hover {{ background: {Colors.HOVER_BG}; border-radius: {BorderRadius.MD}; }}
            QLabel {{ border: none; background: transparent; {get_font_family_css()} }}
            QLabel#sectionTitle {{ color: {Colors.TEXT_PRIMARY}; {font_size_css(12)}; font-weight: 500; }}
            QLabel#sectionSummary {{ color: {Colors.TEXT_SECONDARY}; {font_size_css(11)}; }}
            QPushButton {{ color: {Colors.TEXT_SECONDARY}; {font_size_css(11)};
                background: transparent; border: 1px solid transparent; border-radius: {BorderRadius.SM}; padding: 2px 6px; }}
            QPushButton:hover {{ background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}
            QPushButton:focus {{ border-color: {Colors.TEXT_ACCENT}; }}
        """)


class DisclosureMotion(QObject):
    """只在过渡期间限制内容高度；数据重建或反向时从当前帧继续。"""

    toggleRequested = pyqtSignal()
    progressChanged = pyqtSignal(float)

    def __init__(self, body, changed, settled=None):
        super().__init__(body)
        self._body = body
        self._changed = changed
        self._settled = settled
        self.toggling = False
        self._expanded = not body.isHidden()
        self._progress = float(self._expanded)
        self._natural_max = body.maximumHeight()
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._frame)

    def _natural_height(self):
        return min(self._natural_max, max(0, self._body.sizeHint().height()))

    def set_expanded(self, expanded, animate=True):
        body = self._body
        running = self._anim.state() == QAbstractAnimation.Running
        start = body.maximumHeight() if running else (0 if body.isHidden() else body.height())
        self._anim.stop()
        self._expanded = expanded
        host = body.parentWidget()
        # 手动开合（含减少动效）先记录阅读位置，数据恢复不改变跟底意图。
        self.toggling = bool(host and host.isVisible())
        if animate and self.toggling:
            self.toggleRequested.emit()
        if not animate or not self.toggling or not Animations.motion_enabled():
            self._finish()
            return
        self._from_h = start
        natural = self._natural_height()
        self._to_h = natural if expanded else 0
        self._from_p = self._progress
        if start == self._to_h and self._progress == float(expanded):
            self._finish()
            return
        body.setMaximumHeight(start)
        body.show()
        self._changed()
        duration = Animations.ENTER_MS if expanded else Animations.EXIT_MS
        fraction = max(abs(float(expanded) - self._from_p), abs(start - self._to_h) / max(1, natural, start))
        # 从当前实测高度重新插值。参数设置阶段不能把上一段的时间进度送入新曲线。
        if not retarget(
            self._anim,
            0.0,
            1.0,
            duration=round(duration * min(1.0, fraction)),
            curve=Animations.EASE_ENTER if expanded else Animations.EASE_EXIT,
            on_finished=self._finish,
        ):
            self._finish()

    def _frame(self, value):
        self._progress = self._from_p + (float(self._expanded) - self._from_p) * value
        self.progressChanged.emit(self._progress)
        height = round(self._from_h + (self._to_h - self._from_h) * value)
        if self._body.maximumHeight() != height:
            self._body.setMaximumHeight(height)
            self._changed()

    def refresh_target(self):
        if self._expanded and self._anim.state() == QAbstractAnimation.Running and self._natural_height() != self._to_h:
            self.set_expanded(True)

    def _finish(self):
        self._body.setVisible(self._expanded)
        self._body.setMaximumHeight(self._natural_max)
        self._progress = float(self._expanded)
        self.progressChanged.emit(self._progress)
        if self._settled is not None:
            self._settled(self._expanded)
        self._changed()
        self.toggling = False


class InlinePanelSection(QFrame):
    """宿主管理标题与折叠，插件通过内容控件提供数据。"""

    heightChanged = pyqtSignal()

    def __init__(self, content, title, icon, *, collapsed, parent):
        super().__init__(parent)
        self.content = content
        if hasattr(content, "inline_tab"):
            self.inline_tab = content.inline_tab
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.header = InlinePanelHeader(title, icon, self)
        layout.addWidget(self.header)
        layout.addWidget(content)
        self.collapsed = collapsed
        self.motion = DisclosureMotion(content, self._notify_height)
        self.motion.progressChanged.connect(self.header.disclosure.set_progress)
        self.header.clicked.connect(self._toggle)
        self.header.set_expanded(not collapsed)
        self.motion.set_expanded(not collapsed, animate=False)
        if hasattr(content, "heightChanged"):
            content.heightChanged.connect(self._content_resized)
        if hasattr(content, "summaryChanged"):
            content.summaryChanged.connect(self._refresh_summary)
        self._refresh_summary()

    def set_tabbed(self, tabbed):
        self.header.setVisible(not tabbed)
        self.motion.set_expanded(tabbed or not self.collapsed, animate=False)

    def _refresh_summary(self):
        getter = getattr(self.content, "panel_summary", None)
        if getter is None:
            return
        summary = getter()
        if isinstance(summary, dict):
            self.header._extra_label.setTextFormat(Qt.RichText)
            self.header.set_extra(summary["html"], description=summary["description"])
        else:
            self.header._extra_label.setTextFormat(Qt.PlainText)
            self.header.set_extra(summary, description=summary)

    def _notify_height(self):
        self.layout().invalidate()
        self.updateGeometry()
        self.heightChanged.emit()

    def _content_resized(self):
        self.motion.refresh_target()
        self._notify_height()

    def _toggle(self):
        self.collapsed = not self.collapsed
        self.header.set_expanded(not self.collapsed)
        self.motion.set_expanded(not self.collapsed)

    def refresh_style(self):
        self.header.refresh_style()
        refresh = getattr(self.content, "refresh_style", None)
        if callable(refresh):
            refresh()
        self._refresh_summary()
