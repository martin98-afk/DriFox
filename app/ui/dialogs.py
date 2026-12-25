"""窗口内模态卡片，遮罩铺满宿主，只有卡片投影参与模糊。"""

from PyQt5.QtCore import QEasingCurve, QEvent, Qt, QTimer, QVariantAnimation
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QDialog, QFrame, QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QHBoxLayout, QVBoxLayout

FALLBACK_MS = 400


class MaskDialogBase(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.FramelessWindowHint)
        if parent is not None:
            self.setWindowFlags(Qt.Widget | Qt.FramelessWindowHint)
            self.setGeometry(parent.rect())
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)
        self._shade = QColor(0, 0, 0, 76)
        self._dismiss = self._draggable = False
        self._drag_offset = None
        self._closing_result = None
        self._hBoxLayout = QHBoxLayout(self)
        self._hBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.widget = QFrame(self)
        self.widget.setObjectName("dialogPanel")
        from app.utils.design_tokens import Colors

        self.widget.setStyleSheet(
            f"#dialogPanel {{background:{Colors.CONTENT_BG};border:1px solid {Colors.BORDER};border-radius:8px;}}"
        )
        self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignCenter)
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self._fade = QVariantAnimation(self)
        self._fade.setEasingCurve(QEasingCurve.OutCubic)
        self._fade.valueChanged.connect(self._set_opacity)
        self._fade.finished.connect(self._finish_fade)
        self._deadline = QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.timeout.connect(self._finish_fade)

    def setMaskColor(self, color):
        self._shade = QColor(color)
        self.update()

    def setShadowEffect(self, blurRadius=60, offset=(0, 10), color=QColor(0, 0, 0, 100)):
        shadow = QGraphicsDropShadowEffect(self.widget)
        shadow.setBlurRadius(blurRadius)
        shadow.setOffset(*offset)
        shadow.setColor(color)
        self.widget.setGraphicsEffect(shadow)

    def setClosableOnMaskClicked(self, enabled):
        self._dismiss = enabled

    def setDraggable(self, enabled):
        self._draggable = enabled

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
        return super().eventFilter(obj, event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), self._shade)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.widget.geometry().contains(event.pos()):
                if self._draggable:
                    self._drag_offset = event.pos() - self.widget.pos()
            elif self._dismiss:
                self.reject()
        event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            p = event.pos() - self._drag_offset
            self.widget.move(
                max(0, min(p.x(), self.width() - self.widget.width())),
                max(0, min(p.y(), self.height() - self.widget.height())),
            )
        event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        event.accept()

    def _set_opacity(self, value):
        effect = self.graphicsEffect()
        if isinstance(effect, QGraphicsOpacityEffect):
            effect.setOpacity(value)

    def _animate(self, start, end, duration):
        self._fade.stop()
        # Qt5 嵌套绘制透明度和投影效果时会对同一个绘图设备重复 begin。
        shadow = self.widget.graphicsEffect()
        if shadow is not None:
            shadow.setEnabled(False)
        effect = QGraphicsOpacityEffect(self)
        effect.setOpacity(start)
        self.setGraphicsEffect(effect)
        self._fade.setStartValue(start)
        self._fade.setEndValue(end)
        self._fade.setDuration(duration)
        self._fade.start()

    def showEvent(self, event):
        self._deadline.stop()
        self._closing_result = None
        self._drag_offset = None
        # QDialog 默认以屏幕坐标给弹窗定位。遮罩是子控件，必须显式指定宿主局部原点。
        if self.parentWidget() is not None:
            self.parentWidget().installEventFilter(self)
            self.move(0, 0)
        super().showEvent(event)
        if self.parentWidget() is not None:
            self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self._animate(0.0, 1.0, 160)

    def hideEvent(self, event):
        if self.parentWidget() is not None:
            self.parentWidget().removeEventFilter(self)
        super().hideEvent(event)

    def done(self, result):
        if self._closing_result is not None:
            return
        if not self.isVisible():
            super().done(result)
            return
        self._closing_result = result
        # 独立于图形效果的定时器保证动画被取消时仍能退出 exec_。
        self._deadline.start(FALLBACK_MS)
        effect = self.graphicsEffect()
        self._animate(effect.opacity() if isinstance(effect, QGraphicsOpacityEffect) else 1.0, 0.0, 100)

    def _finish_fade(self):
        self._deadline.stop()
        self._fade.stop()
        self.setGraphicsEffect(None)
        shadow = self.widget.graphicsEffect()
        if shadow is not None:
            shadow.setEnabled(True)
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
        self._body.setTextInteractionFlags(Qt.TextSelectableByMouse if enabled else Qt.NoTextInteraction)
