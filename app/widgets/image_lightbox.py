"""聊天图片的窗口内看图画布，保留原图，仅绘制视口内的源矩形。"""

import math

from PyQt5.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, pyqtSlot
from PyQt5.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import QApplication, QDialog, QToolButton

from app.utils.utils import get_unified_font
from app.widgets.composer_buttons import HoverMotion
from app.widgets.image_gallery import PreviewRead


class _NavButton(QToolButton):
    """预览图左右的上一张 / 下一张圆形箭头按钮（矢量自绘）。"""

    def __init__(self, parent, direction: int, tooltip: str):
        super().__init__(parent)
        self._direction = direction
        self._hover = HoverMotion(self)
        self.setFixedSize(44, 44)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setStyleSheet("QToolButton { background: transparent; border: none; }")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        hover = self._hover.progress
        inset = 3 if self.isDown() else 2
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 132 + round(64 * hover)))
        p.drawEllipse(rect)
        cx, cy = rect.center().x() + self._direction * 2 * hover, rect.center().y()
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
        self._loading: PreviewRead | None = None
        self._load_hint = QTimer(self)
        self._load_hint.setSingleShot(True)
        self._load_hint.timeout.connect(self._update_status)
        self._target = self.index
        self._direction = 1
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
        if self.annotations is not None:
            bottom = max(bottom, self.annotations.height() + 40)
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
        if self.gallery is None or not delta or (self.annotations is not None and self.annotations.saving):
            return False
        # 连按从目标位置累加。仅一个解码在途，后续请求覆盖目标，不排队解码整本画廊。
        self._direction = 1 if delta > 0 else -1
        self._target = (self._target + delta) % len(self.gallery)
        self._load_target()
        return True

    def _load_target(self):
        if self._target != self.index:
            item = self.gallery[self._target]
            if item.pixmap is not None and not item.pixmap.isNull():
                self._display(QPixmap(item.pixmap))
            elif self._loading is None:
                self._loading = PreviewRead(item.path, item.data_uri, index=self._target)
                self._loading.start(self._loaded)
                # 短暂解码不闪提示，读取慢文件才覆盖原图状态。
                self._load_hint.start(120)
        if self.annotations is not None:
            self.annotations.setEnabled(self._target == self.index)
        if self._target == self.index:
            self._load_hint.stop()
            self._update_status()

    def _update_status(self):
        self.update(0, 0, self.width(), 60)

    @pyqtSlot(QImage)
    def _loaded(self, image):
        job = self._loading
        self._loading = None
        if self._target == self.index:
            return
        if job.index == self._target:
            if not image.isNull():
                self._display(QPixmap.fromImage(image))
                return
            # 跳过坏图，回到原图时保留缩放、草稿和输入状态。
            self._target = (self._target + self._direction) % len(self.gallery)
        self._load_target()

    def _display(self, pixmap):
        self._load_hint.stop()
        self.index = self._target
        self.image = pixmap
        self.press = self.last = None
        if self.annotations is not None:
            self.annotations.setEnabled(True)
            self.annotations.reset_for_image()
        self.fit()

    def hideEvent(self, event):
        self._load_hint.stop()
        self._target = self.index
        if self.annotations is not None:
            self.annotations.setEnabled(True)
        super().hideEvent(event)

    def resizeEvent(self, event):
        if self.annotations is not None:
            self.annotations.place_toolbar()
        if self.fitted:
            self.fit()
        else:
            self._place_nav_buttons()
        super().resizeEvent(event)

    def zoom(self, scale, anchor):
        # 最小保持至少一个源方向可见；上限仅防浮点失真，不再按屏幕或 5 倍截断。
        scale = min(2. ** 20, max(1. / max(self.image.width(), self.image.height()), scale))
        self.origin = anchor - (anchor - self.origin) * (scale / self.scale)
        self.scale = scale
        self.fitted = False
        self.update()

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
        if event.rect().top() >= 60:
            return
        p.setFont(self.font())
        metrics = p.fontMetrics()
        available = max(1, self.width() - 66)
        text = self._status_text(metrics, available)
        pill_w = metrics.horizontalAdvance(text) + 34
        pill_h = metrics.height() + 12
        hint = QRectF((self.width() - pill_w) / 2, 16, pill_w, pill_h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 132))
        p.drawRoundedRect(hint, pill_h / 2, pill_h / 2)
        p.setPen(QColor(255, 255, 255, 216))
        p.drawText(hint, Qt.AlignCenter, text)

    def _status_text(self, metrics, available):
        if self.annotations is not None and self.annotations.saving:
            return metrics.elidedText("正在保存标注…   ·   Esc 取消", Qt.ElideRight, available)
        if self._target != self.index and not self._load_hint.isActive():
            return metrics.elidedText(f"正在打开第 {self._target + 1} 张…", Qt.ElideRight, available)
        parts = [f"{self.scale * 100:.0f}%"]
        if self.gallery:
            parts.insert(0, f"{self.index + 1}/{len(self.gallery)}")
        hints = ["滚轮缩放", "拖动平移", "双击适应 / 原图"]
        if self.annotations is not None:
            if self.annotations.tool:
                gesture = "点击输入文字" if self.annotations.tool == "text" else "拖动标记"
                hints = [gesture, "滚轮缩放"]
            elif not self.annotations.toggle.isChecked():
                hints.insert(0, "点「标注」可圈画")
        while True:
            text = "   ·   ".join([*parts, *hints, "Esc 关闭"])
            if metrics.horizontalAdvance(text) <= available:
                return text
            if not hints:
                return metrics.elidedText(text, Qt.ElideRight, available)
            hints.pop()

    def wheelEvent(self, event):
        delta = event.pixelDelta().y() or event.angleDelta().y()
        self.zoom(self.scale * math.exp(max(-3., min(3., delta / 600))), event.posF())
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.annotations is not None and self.annotations.saving:
                return
            if self._target != self.index:
                self._target = self.index
                self._load_target()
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
