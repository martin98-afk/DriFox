"""窗口内模态卡片，遮罩铺满宿主，只有卡片投影参与模糊。"""

from PyQt5.QtCore import QEvent, Qt, QTimer, QVariantAnimation, pyqtSlot
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QDialog, QFrame, QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QHBoxLayout, QVBoxLayout

FALLBACK_MS = 400


class MaskDialogBase(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint)
        if parent is not None:
            self.setWindowFlags(Qt.WindowFlags(Qt.WindowType.Widget) | Qt.WindowType.FramelessWindowHint)
            self.setGeometry(parent.rect())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._shade = QColor(0, 0, 0, 76)
        self._dismiss = self._draggable = False
        self._drag_offset = None
        self._closing_result = None
        self._hBoxLayout = QHBoxLayout(self)
        self._hBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.widget = QFrame(self)
        self.widget.setObjectName("dialogPanel")
        from ..utils.design_tokens import BorderRadius, Colors

        self.widget.setStyleSheet(
            f"#dialogPanel {{background:{Colors.CONTENT_BG};border:1px solid {Colors.BORDER};"
            f"border-radius:{BorderRadius.LG};}}"
        )
        self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignmentFlag.AlignCenter)
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self._fade = QVariantAnimation(self)
        self._opacity = 1.0
        self._fade.valueChanged.connect(self._set_opacity)
        self._deadline = QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.timeout.connect(self._finish_fade)

    def setMaskColor(self, color):
        self._shade = QColor(color)
        self.update()

    def setShadowEffect(self, blurRadius=60, offset=(0, 10), color=QColor(0, 0, 0, 100)):
        self._shadow_style = blurRadius, tuple(offset), QColor(color)
        if isinstance(self.widget.graphicsEffect(), QGraphicsOpacityEffect):
            return
        shadow = QGraphicsDropShadowEffect(self.widget)
        shadow.setBlurRadius(blurRadius)
        shadow.setOffset(*offset)
        shadow.setColor(color)
        self.widget.setGraphicsEffect(shadow)

    def setClosableOnMaskClicked(self, enabled):
        self._dismiss = enabled

    def setDraggable(self, enabled):
        self._draggable = enabled

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if event is not None and event.type() == QEvent.Type.Resize:
            parent = self.parentWidget()
            if parent is not None and obj is parent:
                self.setGeometry(parent.rect())
        return super().eventFilter(obj, event)

    def paintEvent(self, a0):
        painter = QPainter(self)
        shade = QColor(self._shade)
        shade.setAlpha(round(shade.alpha() * self._opacity))
        painter.fillRect(a0.rect() if a0 is not None else self.rect(), shade)

    def mousePressEvent(self, a0):
        event = a0
        if event is None:
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self.widget.geometry().contains(event.pos()):
                if self._draggable:
                    self._drag_offset = event.pos() - self.widget.pos()
            elif self._dismiss:
                self.reject()
        event.accept()

    def mouseMoveEvent(self, a0):
        event = a0
        if event is None:
            return
        if self._drag_offset is not None and int(event.buttons()) & int(Qt.MouseButton.LeftButton):
            p = event.pos() - self._drag_offset
            self.widget.move(
                max(0, min(p.x(), self.width() - self.widget.width())),
                max(0, min(p.y(), self.height() - self.widget.height())),
            )
        event.accept()

    def mouseReleaseEvent(self, a0):
        self._drag_offset = None
        if a0 is not None:
            a0.accept()

    def _set_opacity(self, value):
        self._opacity = value
        effect = self.widget.graphicsEffect()
        if isinstance(effect, QGraphicsOpacityEffect):
            effect.setOpacity(value)
        self.update()

    def _animate(self, start, end):
        from ..utils.motion import Animations, retarget

        # 遮罩只改填充色的 alpha，避免每一帧分配整窗大小的透明位图。
        # Qt5 不能嵌套绘制透明度和投影，过渡时仅为卡片挂透明度效果。
        if not retarget(
            self._fade,
            start,
            end,
            duration=Animations.HOVER_MS if end else Animations.PRESS_MS,
            curve=Animations.EASE_ENTER if end else Animations.EASE_EXIT,
            epsilon=1 / 255,
            on_finished=self._finish_fade,
        ):
            self._finish_fade()
            return
        if not isinstance(self.widget.graphicsEffect(), QGraphicsOpacityEffect):
            self.widget.setGraphicsEffect(QGraphicsOpacityEffect(self.widget))
        self._set_opacity(start)

    def showEvent(self, a0):
        # exec_ / open 会在显示前设置窗口模态。原生兄弟控件会让遮罩也获得 QWindow，
        # 此时 Qt 会阻断宿主和遮罩内的点击。内嵌弹窗由整窗遮罩拦截背景，仍由 exec_ 等待结果。
        if not self.isWindow() and self.isModal():
            self.setWindowModality(Qt.WindowModality.NonModal)
            # 保留表单指定的输入焦点。纯确认框也要接收 Esc，不能把按键发给遮罩后的编辑器。
            if self.focusWidget() is None:
                self.setFocus(Qt.FocusReason.PopupFocusReason)
        self._deadline.stop()
        self._closing_result = None
        self._drag_offset = None
        # QDialog 默认以屏幕坐标给弹窗定位。遮罩是子控件，必须显式指定宿主局部原点。
        if (parent := self.parentWidget()) is not None:
            parent.installEventFilter(self)
            self.move(0, 0)
        super().showEvent(a0)
        if (parent := self.parentWidget()) is not None:
            self.setGeometry(parent.rect())
        self.raise_()
        self._animate(0.0, 1.0)

    def hideEvent(self, a0):
        self._fade.stop()
        if self._closing_result is None:
            self._restore_card()
        if (parent := self.parentWidget()) is not None:
            parent.removeEventFilter(self)
        super().hideEvent(a0)

    def done(self, a0: int | None = None, *, result: int | None = None):
        # 同时兼容 Qt 的位置参数和旧调用方的 done(result=...)。
        if result is None:
            result = a0
        if result is None:
            raise TypeError("done() requires a dialog result")
        if self._closing_result is not None:
            return
        if not self.isVisible():
            super().done(result)
            return
        self._closing_result = result
        # 独立于图形效果的定时器保证动画被取消时仍能退出 exec_。
        self._deadline.start(FALLBACK_MS)
        self._animate(self._opacity, 0.0)

    def _restore_card(self):
        self._opacity = 1.0
        if isinstance(self.widget.graphicsEffect(), QGraphicsOpacityEffect):
            self.widget.setGraphicsEffect(None)
            self.setShadowEffect(*self._shadow_style)
        self.update()

    @pyqtSlot()
    def _finish_fade(self):
        self._deadline.stop()
        self._fade.stop()
        self._restore_card()
        if self._closing_result is not None:
            super().done(self._closing_result)


class FormDialog(MaskDialogBase):
    """带确认和取消按钮的遮罩表单，插件向 viewLayout 添加内容。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        from .controls import PrimaryPushButton, PushButton

        self.widget.setMinimumWidth(400)
        layout = QVBoxLayout(self.widget)
        layout.setContentsMargins(26, 24, 26, 22)
        layout.setSpacing(16)
        self.viewLayout = QVBoxLayout()
        self.viewLayout.setSpacing(16)
        layout.addLayout(self.viewLayout)
        row = QHBoxLayout()
        self.cancelButton = PushButton("取消", self.widget)
        self.yesButton = PrimaryPushButton("确认", self.widget)
        self.cancelButton.clicked.connect(self.reject)
        self.yesButton.clicked.connect(self.accept)
        row.addStretch()
        row.addWidget(self.cancelButton)
        row.addWidget(self.yesButton)
        layout.addLayout(row)


class Dialog(FormDialog):
    def __init__(self, title, content, parent=None):
        super().__init__(parent)
        from .controls import BodyLabel, StrongBodyLabel

        self.widget.setFixedWidth(460)
        self.viewLayout.addWidget(StrongBodyLabel(title, self.widget))
        self._body = BodyLabel(content, self.widget)
        self._body.setWordWrap(True)
        self.viewLayout.addWidget(self._body)

    def setContentCopyable(self, enabled):
        self._body.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse if enabled else Qt.TextInteractionFlag.NoTextInteraction
        )
