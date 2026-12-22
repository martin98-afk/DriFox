"""聊天图片的窗口内看图画布，保留原图，仅绘制视口内的源矩形。"""

import math

from PyQt5.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QApplication, QDialog, QToolButton

from app.utils.utils import get_unified_font


class _NavButton(QToolButton):
    """预览图左右的上一张 / 下一张圆形箭头按钮（矢量自绘）。"""

    def __init__(self, parent, direction: int, tooltip: str):
        super().__init__(parent)
        self._direction = direction
        self._hovered = False
        self.setFixedSize(44, 44)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setStyleSheet("QToolButton { background: transparent; border: none; }")

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        return super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        return super().leaveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 196 if self._hovered else 132))
        p.drawEllipse(rect)
        cx, cy = rect.center().x(), rect.center().y()
        half_w, half_h = 5.5, 9.5
        if self._direction < 0:
            points = (
                QPointF(cx + half_w, cy - half_h),
                QPointF(cx - half_w, cy),
                QPointF(cx + half_w, cy + half_h),
            )
        else:
            points = (
                QPointF(cx - half_w, cy - half_h),
                QPointF(cx + half_w, cy),
                QPointF(cx - half_w, cy + half_h),
            )
        path = QPainterPath(points[0])
        path.lineTo(points[1])
        path.lineTo(points[2])
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 240), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)


class ImageLightbox(QDialog):
    def __init__(self, pixmap, parent=None, *, annotation_dir=None, on_inject=None, gallery=None, index=0):
        owner = parent.window() if parent is not None else QApplication.activeWindow()
        super().__init__(owner, Qt.Dialog | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.annotations = None
        self.owner = owner
        self.image = pixmap
        items = [item for item in (gallery or []) if item is not None]
        self.gallery = items if len(items) > 1 else None
        self.index = max(0, min(int(index or 0), len(items) - 1)) if self.gallery is not None else 0
        self._nav_prev = self._nav_next = None
        self.setWindowModality(Qt.WindowModal)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAccessibleName('图片预览')
        self.setFont(get_unified_font(10))
        self.setMouseTracking(True)
        self.origin = QPointF()
        self.scale = 1.
        self.fitted = True
        self.press = self.last = None
        self.dragged = False
        if owner:
            owner.installEventFilter(self)
        self._sync_window()
        self.fit()
        if self.gallery is not None:
            self._nav_prev = _NavButton(self, -1, "上一张图片（←）")
            self._nav_next = _NavButton(self, 1, "下一张图片（→）")
            self._nav_prev.clicked.connect(lambda: self.step(-1))
            self._nav_next.clicked.connect(lambda: self.step(1))
            self._place_nav_buttons()
        if annotation_dir is not None:
            from app.widgets.image_annotations import ImageAnnotations

            self.annotations = ImageAnnotations(self, annotation_dir, on_inject=on_inject)

    def _sync_window(self):
        if self.owner:
            rect = self.owner.rect()
            rect.moveTopLeft(self.owner.mapToGlobal(rect.topLeft()))
        else:
            rect = QApplication.primaryScreen().availableGeometry()
        self.setGeometry(rect)

    def eventFilter(self, obj, event):
        if obj is self.owner:
            if event.type() in (QEvent.Move, QEvent.Resize):
                self._sync_window()
            elif event.type() in (QEvent.Hide, QEvent.Close):
                self.reject()
        return False

    def fit(self):
        # 顶部让出状态提示胶囊、底部让出标注工具栏；左右固定 24 边距，切换按钮悬在窗口两侧。
        left = right = 24
        top, bottom = 60, 96
        avail_w = max(1, self.width() - left - right)
        avail_h = max(1, self.height() - top - bottom)
        self.scale = min(avail_w / self.image.width(), avail_h / self.image.height(), 1.)
        self.origin = QPointF(
            left + (avail_w - self.image.width() * self.scale) / 2,
            top + (avail_h - self.image.height() * self.scale) / 2,
        )
        self.fitted = True
        self.update()
        self._place_nav_buttons()

    def showEvent(self, event):
        super().showEvent(event)
        self._place_nav_buttons()
        if self._nav_prev is not None:
            self._nav_prev.raise_()
            self._nav_next.raise_()

    def _place_nav_buttons(self):
        if self._nav_prev is None or self._nav_next is None:
            return
        btn_w, btn_h = self._nav_prev.width(), self._nav_prev.height()
        max_x = max(12, self.width() - btn_w - 12)
        left_x = max(12, min(20, max_x))
        right_x = max(12, self.width() - btn_w - left_x)
        y = round((self.height() - btn_h) / 2)
        self._nav_prev.move(left_x, y)
        self._nav_next.move(right_x, y)

    def step(self, delta: int) -> bool:
        if self.gallery is None:
            return False
        total = len(self.gallery)
        for offset in range(1, total + 1):
            index = (self.index + delta * offset) % total
            pixmap = self.gallery[index].load_pixmap()
            if pixmap is not None and not pixmap.isNull():
                self.index = index
                self.image = pixmap
                if self.annotations is not None:
                    self.annotations.reset_for_image()
                self.fit()
                return True
        return False

    def resizeEvent(self, event):
        if self.fitted:
            self.fit()
        else:
            self._place_nav_buttons()
        if self.annotations is not None:
            self.annotations.place_toolbar()
        super().resizeEvent(event)

    def zoom(self, scale, anchor):
        # 最小保持至少一个源方向可见；上限仅防浮点失真，不再按屏幕或 5 倍截断。
        scale = min(2. ** 20, max(1. / max(self.image.width(), self.image.height()), scale))
        self.origin = anchor - (anchor - self.origin) * (scale / self.scale)
        self.scale = scale
        self.fitted = False
        self.update()
        self._place_nav_buttons()

    def image_rect(self):
        return QRectF(self.origin.x(), self.origin.y(), self.image.width() * self.scale, self.image.height() * self.scale)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 214))
        dst = self.image_rect().intersected(QRectF(self.rect()))
        if not dst.isEmpty():
            src = QRectF((dst.x() - self.origin.x()) / self.scale, (dst.y() - self.origin.y()) / self.scale, dst.width() / self.scale, dst.height() / self.scale)
            p.setRenderHint(QPainter.SmoothPixmapTransform, self.scale < 1.)
            p.drawPixmap(dst, self.image, src)
            if self.annotations is not None:
                p.save()
                p.setClipRect(dst)
                p.translate(self.origin)
                p.scale(self.scale, self.scale)
                self.annotations.draw(p)
                p.restore()
                if self.annotations.entry.isVisible():
                    self.annotations.position_entry()
        p.setFont(self.font())
        position = f"{self.index + 1}/{len(self.gallery)}   ·   " if self.gallery is not None else ""
        text = f'{position}{self.scale * 100:.0f}%   ·   点「标注」可圈画   ·   滚轮缩放   ·   拖动平移   ·   双击适应 / 原图   ·   Esc 关闭'
        if self.annotations is not None and self.annotations.tool:
            gesture = "点击图片输入文字" if self.annotations.tool == "text" else "在图片上拖动标记"
            text = f"{position}{self.scale * 100:.0f}%   ·   {gesture}   ·   滚轮缩放   ·   Esc 关闭"
        metrics = p.fontMetrics()
        pill_w = min(metrics.boundingRect(text).width() + 34, max(1, self.width() - 32))
        pill_h = metrics.height() + 12
        hint = QRectF((self.width() - pill_w) / 2, 16, pill_w, pill_h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 132))
        p.drawRoundedRect(hint, pill_h / 2, pill_h / 2)
        p.setPen(QColor(255, 255, 255, 216))
        p.drawText(hint, Qt.AlignCenter, text)

    def wheelEvent(self, event):
        delta = event.pixelDelta().y() or event.angleDelta().y()
        self.zoom(self.scale * math.exp(max(-3., min(3., delta / 600))), event.posF())
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.annotations is not None and self.annotations.tool:
                self.annotations.press_at(event.localPos())
                return
            self.press = self.last = event.localPos()
            self.dragged = False
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        p = event.localPos()
        if self.annotations is not None and self.annotations.tool:
            self.annotations.move_to(p)
            return
        if self.press is not None and event.buttons() & Qt.LeftButton:
            if self.dragged or (p - self.press).manhattanLength() >= QApplication.startDragDistance():
                self.origin += p - self.last
                self.last = p
                self.dragged = True
                self.fitted = False
                self.update()
                self._place_nav_buttons()
        else:
            self.setCursor(Qt.OpenHandCursor if self.image_rect().contains(p) else Qt.ArrowCursor)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.annotations is not None and self.annotations.tool:
                self.annotations.release_at(event.localPos())
                return
            if self.press is not None and not self.dragged and not self.image_rect().contains(self.press):
                self.reject()
            self.press = self.last = None
            self.unsetCursor()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.annotations is not None and self.annotations.tool:
                return
            if self.fitted:
                self.zoom(1., event.localPos())
            else:
                self.fit()

    def keyPressEvent(self, event):
        key = event.key()
        center = QPointF(self.rect().center())
        shift_arrow = key in (Qt.Key_Left, Qt.Key_Right) and bool(event.modifiers() & Qt.ShiftModifier)
        if key in (Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus):
            self.zoom(self.scale * (1 / 1.25 if key == Qt.Key_Minus else 1.25), center)
        elif key == Qt.Key_0:
            self.fit()
        elif key == Qt.Key_1:
            self.zoom(1., center)
        elif (
            key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_PageUp, Qt.Key_PageDown)
            and not shift_arrow
            and self.gallery is not None
            and not (self.annotations is not None and self.annotations.tool)
        ):
            self.step(-1 if key in (Qt.Key_Left, Qt.Key_PageUp) else 1)
        elif key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            dx, dy = {Qt.Key_Left: (40, 0), Qt.Key_Right: (-40, 0), Qt.Key_Up: (0, 40), Qt.Key_Down: (0, -40)}[key]
            self.origin += QPointF(dx, dy)
            self.fitted = False
            self.update()
        else:
            super().keyPressEvent(event)
