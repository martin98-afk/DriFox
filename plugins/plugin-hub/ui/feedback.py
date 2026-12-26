"""在实际预览上定位反馈。只取控件结构和按钮标签，不读取输入内容。"""

from __future__ import annotations

from PyQt5.QtCore import QEvent, QPoint, QRect, Qt
from PyQt5.QtGui import QColor, QPainter, QPen
from PyQt5.QtWidgets import QAbstractButton, QHBoxLayout, QLineEdit, QPushButton, QWidget


class Marker(QWidget):
    def __init__(self, bar, root):
        super().__init__(root)
        self.bar = bar
        self.origin = None
        self.bounds = QRect()
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        root.installEventFilter(self)
        self.setGeometry(root.rect())
        self.show()
        self.raise_()
        self.setFocus()

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())
            if not self.bounds.isNull() and event.oldSize().isValid():
                old = event.oldSize()
                def scale(p):
                    return QPoint(round(p.x()*self.width()/max(1,old.width())),round(p.y()*self.height()/max(1,old.height())))
                self.bounds = QRect(scale(self.bounds.topLeft()),scale(self.bounds.bottomRight()))
        return False

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.bar.clear()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self.bar.clear()
        elif event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.pos()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self.origin is not None:
            self.bounds = QRect(self.origin, event.pos()).normalized().intersected(self.rect())
        else:
            self.bounds = QRect(event.pos(),event.pos())
        self.update()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self.origin is None or event.button() != Qt.MouseButton.LeftButton:
            return
        box = QRect(self.origin,event.pos()).normalized().intersected(self.rect())
        self.origin = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,True)
        root = self.parentWidget()
        p = box.center()
        node = root.childAt(p) or root
        label = node.text()[:48] if isinstance(node,QAbstractButton) else ""
        name = " ".join(filter(None,[type(node).__name__,node.objectName()[:60],label]))
        area = max(box.width(),box.height()) > 6
        spot = f"({p.x()}, {p.y()})，距左 {p.x()/max(1,self.width()):.1%}，距顶 {p.y()/max(1,self.height()):.1%}"
        if area:
            spot += f"，区域 x,y,w,h={box.getRect()}"
        self.bounds = box if area else QRect(p,p)
        self.update()
        self.bar.locate(f"预览标注（左上为原点，{self.width()}×{self.height()}）{spot}，控件 {name}", label)

    def paintEvent(self, event):  # noqa: N802
        pen = QPainter(self)
        pen.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents):
            pen.fillRect(self.rect(),QColor(42,95,223,20))
        if self.bounds.isValid():
            pen.setBrush(QColor(246,76,45,38))
            pen.setPen(QPen(QColor("#ff532d"),2))
            if max(self.bounds.width(),self.bounds.height()) > 6:
                pen.drawRoundedRect(self.bounds.adjusted(1,1,-1,-1),5,5)
            else:
                p = self.bounds.center()
                pen.drawEllipse(p,12,12)
                pen.setBrush(QColor("#ff532d"))
                pen.setPen(QPen(QColor("white"),2))
                pen.drawEllipse(p,6,6)
        pen.end()


class FeedbackBar(QWidget):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.annotation = ""
        self.overlay = None
        row = QHBoxLayout(self)
        row.setContentsMargins(0,0,0,0)
        row.setSpacing(5)
        self.pin = QPushButton("标注")
        self.pin.setCheckable(True)
        self.pin.clicked.connect(self.toggle)
        self.input = QLineEdit()
        self.input.setMaxLength(2000)
        self.input.returnPressed.connect(self.submit)
        self.send = QPushButton("发送")
        self.send.clicked.connect(self.submit)
        self.send.setEnabled(False)
        self.input.textChanged.connect(lambda value: self.send.setEnabled(bool(value.strip())))
        row.addWidget(self.pin)
        row.addWidget(self.input,1)
        row.addWidget(self.send)
        self.clear()
        self.hide()

    def style_bar(self,text,accent):
        self.setStyleSheet(
            f"QLineEdit,QPushButton {{font-size:13px;border-radius:9px;padding:8px;color:{text};"
            "background:rgba(110,139,220,16);border:1px solid rgba(110,139,220,60);}"
            f"QPushButton:hover,QLineEdit:focus {{border-color:{accent};}}"
            "QPushButton:checked {background:#ca4027;color:white;}"
        )
        self.send.setStyleSheet("QPushButton:enabled{color:white;background:#295ed5;}"
                                "QPushButton:disabled{color:#8593ad;}")

    def clear(self):
        if self.overlay is not None:
            self.overlay.hide()
            self.overlay.deleteLater()
            self.overlay = None
        self.annotation = ""
        self.pin.setChecked(False)
        self.pin.setText("标注")
        self.pin.setToolTip("点一下或拖框标注问题，Esc 取消")
        self.input.setPlaceholderText("想改哪里？回车发送")

    def toggle(self,active):
        self.clear()
        if active and self.panel.widget is not None:
            self.pin.setChecked(True)
            self.pin.setText("取消")
            self.input.setPlaceholderText("点一下或框选预览区域")
            self.overlay = Marker(self,self.panel.widget)

    def locate(self,annotation,label):
        self.annotation = annotation
        self.pin.setText("标注 ×")
        self.pin.setToolTip(annotation+"，点击移除")
        self.input.setPlaceholderText(f"想怎么改「{label}」？" if label else "这里有什么问题？")
        self.input.setFocus()

    def submit(self):
        value = self.input.text().strip()
        if value and self.panel.send_feedback(value,self.annotation):
            self.input.clear()
            self.clear()
