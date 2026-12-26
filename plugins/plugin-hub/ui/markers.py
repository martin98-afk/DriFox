"""实时预览上的元素拾取、编号及就地编辑。"""

from __future__ import annotations

from dataclasses import dataclass
from weakref import WeakSet

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt, QTimer, pyqtBoundSignal
from PyQt5.QtGui import QColor, QFont, QKeyEvent, QPainter, QPen, QWheelEvent
from PyQt5.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .targets import Target, node_at_path, pick, resolve, web_bounds, web_view
from .trial_icons import icon


@dataclass(frozen=True)
class Note:
    target: Target
    text: str


class Comment(QFrame):
    def __init__(self, layer):
        super().__init__(layer)
        self.setObjectName("comment")
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 7, 10, 10)
        box.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.title = QLabel()
        self.title.setMinimumWidth(0)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.delete = QPushButton()
        self.cancel = QPushButton()
        row.addWidget(self.title, 1)
        row.addWidget(self.delete)
        row.addWidget(self.cancel)
        box.addLayout(row)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.input = QLineEdit()
        self.input.setMaxLength(500)
        self.input.setPlaceholderText("这里想怎么改？")
        self.input.setAccessibleName("标注意见")
        self.input.returnPressed.connect(layer.save)
        self.input.textChanged.connect(layer.bar.sync)
        self.save = QPushButton()
        self.save.setObjectName("save")
        self.save.clicked.connect(layer.save)
        self.delete.clicked.connect(layer.remove)
        self.cancel.clicked.connect(layer.cancel)
        self.input.installEventFilter(self)
        row.addWidget(self.input, 1)
        row.addWidget(self.save)
        box.addLayout(row)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setColor(QColor(13, 36, 86, 52))
        shadow.setOffset(0, 4)
        shadow.setBlurRadius(16)
        self.setGraphicsEffect(shadow)
        self.hide()

    def style_editor(self, dark):
        text, muted, bg, line = (
            ("#edf2ff", "#bac5de", "#282e3a", "#536079") if dark else ("#1b2942", "#596984", "#ffffff", "#d6dfea")
        )
        self.setStyleSheet(
            f"QFrame#comment {{background:{bg}; border:1px solid {line};border-radius:13px;}}"
            f"QLabel {{background:transparent;color:{text};font-size:13px;font-weight:600;}}"
            "QPushButton {border:none;background:transparent;border-radius:6px;min-width:22px;min-height:22px;}"
            "QPushButton:hover {background:rgba(127,149,187,42);}"
            f"QLineEdit {{color:{text};background:transparent;border:1px solid {line};border-radius:8px;"
            "font-size:13px; padding:6px 8px;}"
            "QLineEdit:focus {border:1px solid #5389ff;}"
            "QPushButton#save {background:#2563eb; min-width:30px; min-height:30px; border-radius:8px;}"
            "QPushButton#save:hover {background:#194fcc;}"
            "QPushButton#save:disabled {background:#95b4ef;}"
        )
        icon(self.delete, "delete", "删除这条标注", muted, 15)
        icon(self.cancel, "close", "取消编辑 · Esc", muted, 16)
        icon(self.save, "check", "保存并继续标注 · 回车", "white")

    def eventFilter(self, a0, a1):  # noqa: N802
        if isinstance(a1, QKeyEvent) and a1.type() == QEvent.Type.KeyPress and a1.key() == Qt.Key.Key_Escape:
            self.cancel.click()
            return True
        return False


class Marker(QWidget):
    """覆盖层与插件是同级控件，命中测试从插件根节点开始，不会选到批注框。"""

    def __init__(self, bar, root):
        super().__init__(root.parentWidget())
        self.root = root
        self.bar = bar
        self.origin = None
        self.area = QRect()
        self.hover = None
        self.hover_index = -1
        self.editing = -1
        self.pending = False
        self._request = 0
        self._layout_id = 0
        self._watched = WeakSet()
        self._rects = {}
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._hover)
        self._refresh = QTimer(self)
        self._refresh.setSingleShot(True)
        self._refresh.timeout.connect(self.reposition)
        self.editor = Comment(self)
        self.editor.style_editor(bar.dark)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        root.installEventFilter(self)
        self.setGeometry(root.geometry())
        self.show()
        self.raise_()
        self.setFocus()

    def eventFilter(self, a0, a1):  # noqa: N802
        if (
            a1
            and a1.type()
            in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.LayoutRequest, QEvent.Type.Hide, QEvent.Type.Show)
            and self._active()
        ):
            if a0 is self.root:
                self.setGeometry(self.root.geometry())
            self._refresh.start(0)
        return False

    def _active(self):
        return not sip.isdeleted(self) and self.bar.overlay is self

    def reposition(self):
        if not self._active():
            return
        self._layout_id += 1
        serial = self._layout_id
        groups = {}
        previous, self._rects = self._rects, {}
        for note in self.bar.notes:
            target = note.target
            if target.selector:
                groups.setdefault(target.path, []).append(target)
                if id(target) in previous:
                    self._rects[id(target)] = previous[id(target)]
            elif target.path:
                self._rects[id(target)] = resolve(self.root, target)
        self._place_editor()
        self.update()
        # 每个 WebView 有独立的文档，同名的 CSS 选择器不能混在一次查询里。
        for path, targets in groups.items():
            web = node_at_path(self.root, path)
            self._watch_web(web)

            def moved(rects, batch=targets):
                if self._active() and serial == self._layout_id:
                    self._rects.update((id(target), rect) for target, rect in zip(batch, rects))
                    self._place_editor()
                    self.update()

            web_bounds(self.root, web, [t.selector for t in targets], moved)

    def _watch_web(self, node):
        # 同一视图内重载文档不会触发 Qt 布局事件。
        if node is not None and node not in self._watched:
            loaded = getattr(node, "loadFinished", None)
            if isinstance(loaded, pyqtBoundSignal):
                loaded.connect(self.reposition)
        # 分栏和滚动容器可以在预览区尺寸不变时独立移动。
        while node is not None and node not in self._watched:
            self._watched.add(node)
            if node is self.root:
                break
            node.installEventFilter(self)
            node = node.parentWidget()

    def bounds(self, target):
        return self._rects.get(id(target), target.scaled(self.size()))

    def badges(self):
        badges = []
        for i, note in enumerate(self.bar.notes):
            rect = self.bounds(note.target)
            p = rect.topRight() if rect.isValid() else QPoint(16, 16 + i * 26)
            x, y = min(max(p.x() - 4, 13), self.width() - 13), min(max(p.y() + 3, 13), self.height() - 13)
            for _ in badges:
                if all((QPoint(x, y) - other).manhattanLength() > 28 for other in badges):
                    break
                x -= 26
                if x < 13:
                    x, y = self.width() - 13, y + 26 if y + 26 < self.height() - 13 else y - 26
            badges.append(QPoint(x, y))
        return badges

    def _badge_at(self, p):
        return next((i for i, b in enumerate(self.badges()) if (p - b).manhattanLength() <= 15), -1)

    def _place_editor(self):
        if self.editing < 0:
            return
        note = self.bar.notes[self.editing]
        r = self.bounds(note.target)
        card = self.editor
        w, h = min(296, self.width() - 12), card.sizeHint().height()
        anchor = r.center() if r.isValid() else self.badges()[self.editing]
        if r.height() > self.height() / 2:
            anchor = note.target.point
            r = QRect(anchor, anchor)
        x = max(6, min(anchor.x() - w // 2, self.width() - w - 6))

        def clamp(y):
            return QRect(x, max(6, min(y, self.height() - h - 6)), w, h)

        # 优先靠近当前元素，能放下时避开已有编号和高亮范围。
        choices = [clamp(r.bottom() + 10), clamp(r.top() - h - 14)]
        badges = self.badges()

        def cost(box):
            pad = box.adjusted(-11, -11, 11, 11)
            return (
                box.intersects(r),
                sum(pad.contains(p) for p in badges),
                sum(box.intersects(self.bounds(n.target)) for n in self.bar.notes),
            )

        card.setGeometry(min(choices, key=cost))
        name = f"{self.editing + 1}   {note.target.name}"
        card.title.setText(card.title.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, w - 80))
        card.title.setToolTip(note.target.describe())

    def edit(self, index):
        self.editing = index
        note = self.bar.notes[index]
        self.editor.delete.setVisible(bool(note.text))
        self.editor.input.setText(note.text)
        self.editor.show()
        self._place_editor()
        self.editor.input.setFocus()
        self.editor.input.setCursorPosition(len(note.text))
        self.bar.sync()
        self.update()

    def finish(self, *, cancel=False):
        if self.editing < 0:
            return
        index, self.editing = self.editing, -1
        note = self.bar.notes[index]
        text = self.editor.input.text().strip()
        if not cancel and text:
            self.bar.notes[index] = Note(note.target, text)
        elif not note.text:
            self.bar.notes.pop(index)
        self.editor.hide()
        self.setFocus()
        self.bar.sync()
        self.update()

    def cancel(self):
        self.finish(cancel=True)

    def save(self):
        if self.editor.input.text().strip():
            self.finish()

    def remove(self):
        self.bar.notes.pop(self.editing)
        self.editing = -1
        self.editor.hide()
        self.setFocus()
        self.bar.sync()
        self.update()

    def keyPressEvent(self, a0):  # noqa: N802
        if a0 and a0.key() == Qt.Key.Key_Escape:
            if self.editing >= 0:
                self.cancel()
            else:
                self.bar.toggle(False)
        else:
            super().keyPressEvent(a0)

    def wheelEvent(self, a0):  # noqa: N802
        if a0 is None:
            return
        node = self.root.childAt(a0.pos()) or self.root
        web = web_view(self.root, a0.pos())
        while node is not None:
            parent = node.parentWidget()
            if (isinstance(parent, QAbstractScrollArea) and parent.viewport() is node) or node is web:
                receiver = (node.focusProxy() or node) if node is web else node
                pos = QPointF(receiver.mapFromGlobal(self.root.mapToGlobal(a0.pos())))
                event = QWheelEvent(
                    pos,
                    a0.globalPosF(),
                    a0.pixelDelta(),
                    a0.angleDelta(),
                    a0.buttons(),
                    a0.modifiers(),
                    a0.phase(),
                    a0.inverted(),
                )
                QApplication.sendEvent(receiver, event)
                self._invalidate()
                self.reposition()
                self._refresh.start(100)
                a0.accept()
                return
            if node is self.root:
                break
            node = parent

    def _invalidate(self):
        self._request += 1
        if self.pending:
            self.pending = False
            self.bar.sync()
        self._hover_timer.stop()
        self.hover = None
        self.hover_index = -1
        self.update()

    def leaveEvent(self, a0):  # noqa: N802
        if not self.pending:
            self._invalidate()

    def _hover(self):
        self._request += 1
        request = self._request

        def found(target):
            if self._active() and self._request == request:
                self.hover = target
                self.update()

        pick(self.root, self._point, found)

    def mouseMoveEvent(self, a0):  # noqa: N802
        if a0 is None or self.pending:
            return
        self._point = a0.pos()
        if self.origin is not None:
            self.area = QRect(self.origin, self._point).normalized().intersected(self.rect())
        else:
            self.hover_index = self._badge_at(self._point)
            self.setCursor(Qt.CursorShape.PointingHandCursor if self.hover_index >= 0 else Qt.CursorShape.CrossCursor)
            if self.hover_index < 0:
                if web_view(self.root, self._point) is None:
                    self._hover_timer.stop()
                    self._hover()
                elif not self._hover_timer.isActive():
                    self._hover_timer.start(24)
            else:
                self._invalidate()
                self.hover_index = self._badge_at(self._point)
        self.update()

    def mousePressEvent(self, a0):  # noqa: N802
        if not a0:
            return
        if a0.button() == Qt.MouseButton.RightButton:
            if self.editing >= 0:
                self.cancel()
            else:
                self.bar.toggle(False)
        elif a0.button() == Qt.MouseButton.LeftButton:
            self._invalidate()
            self.origin = a0.pos()

    def mouseReleaseEvent(self, a0):  # noqa: N802
        if a0 is None or self.origin is None or a0.button() != Qt.MouseButton.LeftButton:
            return
        box = QRect(self.origin, a0.pos()).normalized().intersected(self.rect())
        self.origin = None
        self.area = QRect()
        p = box.center()
        index = self._badge_at(p)
        if index >= 0 and self.editing == index:
            self.editor.input.setFocus()
            return
        self.finish()
        if index >= 0 and index < len(self.bar.notes):
            self.edit(index)
            return
        if len(self.bar.notes) >= 16:
            self.bar.input.setPlaceholderText("已标 16 处，请先发送")
            return
        request = self._request

        def found(target):
            if self._active() and request == self._request:
                self._request += 1
                self.pending = False
                self._rects.pop(id(target), None)
                if target.selector:
                    self._watch_web(node_at_path(self.root, target.path))
                self.bar.notes.append(Note(target, ""))
                self.edit(len(self.bar.notes) - 1)

        if max(box.width(), box.height()) > 6 or bool(a0.modifiers() & Qt.KeyboardModifier.AltModifier):
            found(Target("框选区域" if max(box.width(), box.height()) > 6 else "位置", box, p, self.size()))
        else:
            self.pending = True
            self.bar.sync()
            pick(self.root, p, found)
            if self.pending:
                # 宿主挂起或页面正在导航时，不能让发送按钮一直锁住。
                QTimer.singleShot(
                    800, lambda: found(Target("位置", box, p, self.size())) if self._active() and self.pending else None
                )

    def paintEvent(self, a0):  # noqa: N802
        pen = QPainter(self)
        pen.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        pen.setFont(font)
        blue = QColor("#2463eb")

        def outline(r, active):
            if not r.isValid():
                return
            pen.setBrush(QColor(43, 111, 255, 28 if active else 12))
            pen.setPen(QPen(blue if active else QColor("#779df6"), 2 if active else 1))
            if max(r.width(), r.height()) <= 6:
                pen.drawEllipse(r.center(), 9, 9)
            else:
                pen.drawRoundedRect(r.adjusted(1, 1, -1, -1), 6, 6)

        def hint(text, p):
            text = pen.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width() - 32)
            w = pen.fontMetrics().horizontalAdvance(text) + 16
            x = max(4, min(p.x(), self.width() - w - 4))
            r = QRect(x, p.y() - 29 if p.y() >= 32 else p.y() + 16, w, 23)
            pen.setBrush(QColor("#1c3459"))
            pen.setPen(Qt.PenStyle.NoPen)
            pen.drawRoundedRect(r, 6, 6)
            pen.setPen(QColor("white"))
            pen.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

        if self.hover:
            outline(self.hover.rect, True)
            hint(self.hover.name, self.hover.rect.topLeft() if self.hover.rect.top() > 32 else self._point)
        outline(self.area, True)
        badges = self.badges()
        for i, p in enumerate(badges):
            outline(self.bounds(self.bar.notes[i].target), i in (self.editing, self.hover_index))
            pen.setBrush(blue)
            pen.setPen(QPen(QColor("white"), 2))
            pen.drawEllipse(p, 11, 11)
            pen.drawText(QRect(p - QPoint(11, 11), QSize(23, 23)), Qt.AlignmentFlag.AlignCenter, str(i + 1))
        if 0 <= self.hover_index < len(badges):
            note = self.bar.notes[self.hover_index]
            hint(note.text or note.target.name, badges[self.hover_index])
        pen.end()
