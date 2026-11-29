"""普通图片预览层上的草稿标注工具。所有笔迹均使用原图像素坐标。"""

import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt5.QtCore import QPointF, QRectF, QTemporaryFile, Qt, QTimer
from PyQt5.QtGui import QBrush, QColor, QFont, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QShortcut, QToolButton

if TYPE_CHECKING:
    from app.widgets.image_lightbox import ImageLightbox


@dataclass
class Mark:
    path: QPainterPath
    pen: QPen
    brush: QBrush


class ImageAnnotations(QFrame):
    def __init__(self, view: "ImageLightbox", output_dir: Path, *, on_inject=None):
        """on_inject：注入回调（接收落盘后的图片路径）。为 None 表示
        「应用到输入框」语义由调用方用返回路径自行替换（输入框内预览）。"""
        super().__init__(view)
        self.view = view
        self.output_dir = output_dir
        self.on_inject = on_inject
        self.output_path = ""
        self.tool = ""
        self.marks: list[Mark] = []
        self.stroke: Mark | None = None
        self.start = QPointF()
        self.color = QColor("#ff453a")
        self.setObjectName("imageAnnotationTools")
        # 「标注」入口做成主色描边胶囊：原先未进入标注态时工具栏只剩一个同底色
        # 窄按钮，视觉上等于一行小字，用户注意不到。
        self.setStyleSheet("""
            QFrame#imageAnnotationTools {
                background: #292a2d; border-radius: 6px;
                border: 1px solid rgba(255, 255, 255, 0.16);
            }
            QToolButton { color: white; background: transparent; border: none; border-radius: 4px; padding: 4px 7px; }
            QToolButton:hover { background: #494b50; }
            QToolButton:checked { background: #565960; }
            QToolButton:disabled { color: #95969a; }
            QToolButton#imageAnnotateToggle {
                color: #ff8a80; background: rgba(255, 69, 58, 0.18);
                border: 1px solid #ff453a; border-radius: 5px;
                padding: 5px 13px; font-weight: 600;
            }
            QToolButton#imageAnnotateToggle:hover { background: rgba(255, 69, 58, 0.34); }
            QToolButton#imageAnnotateToggle:checked { color: white; background: #ff453a; }
            QToolButton#imageAnnotateToggle:checked:hover { background: #ff5c52; }
        """)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 3, 4, 3)
        row.setSpacing(2)
        self.toggle = QToolButton(self)
        self.toggle.setObjectName("imageAnnotateToggle")
        self.toggle.setText("标注")
        self.toggle.setCheckable(True)
        self.toggle.setToolTip("在图片上圈画、写注释（也可直接复制或注入输入框）")
        row.addWidget(self.toggle)
        self.group = QButtonGroup(self)
        for mode, label in (("pen", "画笔"), ("rect", "矩形"), ("arrow", "箭头"), ("text", "文字")):
            button = QToolButton(self)
            button.setText(label)
            button.setCheckable(True)
            button.clicked.connect(lambda _, mode=mode: self.select_tool(mode))
            self.group.addButton(button)
            button.setChecked(mode == "pen")
            row.addWidget(button)
        self.undo_button = QToolButton(self)
        self.undo_button.setText("撤销")
        self.undo_button.setShortcut(QKeySequence.Undo)
        self.undo_button.clicked.connect(self.undo)
        row.addWidget(self.undo_button)
        self.copy_button = QToolButton(self)
        self.copy_button.setText("复制")
        self.copy_button.setToolTip("复制图片到剪贴板（含标注；未标注则复制原图）")
        self.copy_button.clicked.connect(self.copy_to_clipboard)
        row.addWidget(self.copy_button)
        self.apply_button = QToolButton(self)
        self.apply_button.setText("注入输入框" if on_inject is not None else "应用到输入框")
        if on_inject is not None:
            self.apply_button.setToolTip("把图片作为附件注入当前会话输入框")
        self.apply_button.clicked.connect(self.apply)
        row.addWidget(self.apply_button)

        self.entry = QLineEdit(view)
        self.entry.setPlaceholderText("输入注释，按 Enter 确认")
        self.entry.setAccessibleName("图片文字注释")
        self.entry.setStyleSheet("background: #292a2d; color: white; border: 1px solid #aaa; padding: 3px;")
        self.entry.hide()
        cancel_text = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.entry)
        cancel_text.setContext(Qt.ShortcutContext.WidgetShortcut)
        cancel_text.activated.connect(self.cancel_text)
        self.entry.editingFinished.connect(self.finish_text)
        self.toggle.toggled.connect(self._toggle_tools)
        self.hint = QLabel(view)
        self.hint.setObjectName("imageAnnotateHint")
        self.hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hint.setStyleSheet(
            "QLabel#imageAnnotateHint { background: #3a3c42; color: white; "
            "border: 1px solid #ff453a; border-radius: 6px; padding: 5px 10px; }"
        )
        self.hint.setText("点「标注」可在图上圈画，完成后可复制或注入输入框")
        self.hint.setWordWrap(True)
        self.hint.adjustSize()
        self.hint.hide()
        self._hint_timer = QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.timeout.connect(self.hint.hide)
        self._toggle_tools(False)
        self._maybe_show_hint()

    def _maybe_show_hint(self):
        """首次打开预览时给一次入口引导，之后不再打扰（进程间也持久）。"""
        try:
            from app.utils import app_state

            if app_state.get("image_annotate_hint_shown"):
                return
            app_state.set("image_annotate_hint_shown", True)
        except Exception:
            return
        self.hint.show()
        self.hint.raise_()
        self.place_toolbar()
        self._hint_timer.start(6000)

    def _toggle_tools(self, editing):
        self.finish_text()
        self.hint.hide()
        self._hint_timer.stop()
        for button in self.group.buttons():
            button.setVisible(editing)
        self.undo_button.setVisible(editing)
        # 复制/注入对所有预览可用：未标注时作用于原图。
        self.apply_button.setVisible(editing or self.on_inject is not None)
        self.toggle.setText("平移" if editing else "标注")
        if editing:
            selected = self.group.checkedButton()
            if selected is not None:
                selected.click()
        else:
            self.select_tool("")
        self._refresh()

    def select_tool(self, tool: str):
        self.finish_text()
        self.tool = tool
        self.view.unsetCursor()
        self.view.update()

    def place_toolbar(self):
        self.adjustSize()
        self.move(max(0, (self.view.width() - self.width()) // 2), 6)
        # 用 isHidden 而非 isVisible：ImageAnnotations 在预览 show 之前构造，
        # 此时父窗口未显示，isVisible 恒为 False，气泡会停在 (0,0) 盖住工具栏。
        if not self.hint.isHidden():
            self.hint.setMaximumWidth(max(160, self.view.width() - 32))
            self.hint.adjustSize()
            self.hint.move(
                max(0, (self.view.width() - self.hint.width()) // 2),
                min(self.view.height() - self.hint.height(), self.y() + self.height() + 6),
            )

    def _refresh(self):
        self.undo_button.setEnabled(bool(self.marks))
        self.apply_button.setEnabled(bool(self.marks) or self.on_inject is not None)
        self.place_toolbar()
        self.view.update()

    def _image_point(self, pos: QPointF):
        point = (pos - self.view.origin) / self.view.scale
        size = self.view.image.size()
        return QPointF(max(0.0, min(point.x(), size.width())), max(0.0, min(point.y(), size.height())))

    def press_at(self, pos: QPointF):
        self.finish_text()
        if not self.view.image_rect().contains(pos):
            return
        self.start = self._image_point(pos)
        if self.tool == "text":
            self.entry.setFixedWidth(min(220, max(1, self.view.width() - 8)))
            self.entry.clear()
            self.position_entry()
            self.entry.show()
            self.entry.setFocus()
            return
        pen = QPen(
            self.color, 3 / self.view.scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
        )
        self.stroke = Mark(QPainterPath(self.start), pen, QBrush())

    def position_entry(self):
        pos = self.view.origin + self.start * self.view.scale
        self.entry.move(
            max(0, min(round(pos.x()), self.view.width() - self.entry.width())),
            max(0, min(round(pos.y()), self.view.height() - self.entry.height())),
        )

    def cancel_text(self):
        self.entry.clear()
        self.finish_text()

    def finish_text(self):
        if self.entry.isHidden():
            return
        text = self.entry.text().strip()
        self.entry.hide()
        if not text:
            return
        scale = self.view.scale
        font = QFont(self.view.font())
        font.setPixelSize(max(1, round(18 / scale)))
        font.setBold(True)
        path = QPainterPath()
        path.addText(QPointF(), font, text)
        bounds = path.boundingRect()
        x = max(0.0, min(self.start.x(), self.view.image.width() - bounds.width()))
        y = max(0.0, min(self.start.y(), self.view.image.height() - bounds.height()))
        path.translate(x - bounds.left(), y - bounds.top())
        self.marks.append(Mark(path, QPen(QColor("#221a1a"), 1 / scale), QBrush(self.color)))
        self._refresh()

    def move_to(self, pos: QPointF):
        mark = self.stroke
        if mark is None:
            self.view.setCursor(Qt.CursorShape.IBeamCursor if self.tool == "text" else Qt.CursorShape.CrossCursor)
            return
        end = self._image_point(pos)
        if self.tool == "pen":
            mark.path.lineTo(end)
        elif self.tool == "rect":
            mark.path = QPainterPath()
            mark.path.addRect(QRectF(self.start, end).normalized())
        else:
            mark.path = QPainterPath(self.start)
            mark.path.lineTo(end)
            delta = end - self.start
            angle = math.atan2(delta.y(), delta.x())
            length = min(math.hypot(delta.x(), delta.y()) / 2, mark.pen.widthF() * 4)
            for side in (-0.55, 0.55):
                mark.path.moveTo(end)
                mark.path.lineTo(end - QPointF(math.cos(angle + side), math.sin(angle + side)) * length)
        self.view.update()

    def release_at(self, pos: QPointF):
        if self.stroke is not None:
            self.move_to(pos)
            if not self.stroke.path.isEmpty():
                self.marks.append(self.stroke)
            self.stroke = None
            self._refresh()

    def undo(self):
        if self.marks:
            self.marks.pop()
            self._refresh()

    def draw(self, painter: QPainter):
        painter.setRenderHint(QPainter.Antialiasing)
        for mark in self.marks:
            painter.setPen(mark.pen)
            painter.setBrush(mark.brush)
            painter.drawPath(mark.path)
        if self.stroke:
            painter.setPen(self.stroke.pen)
            painter.setBrush(self.stroke.brush)
            painter.drawPath(self.stroke.path)

    def _compose(self, keep_pixel_ratio: bool = False) -> QImage:
        """原图 + 笔迹合成。保存 PNG 时把 DPR 归 1，复制到剪贴板时保留，
        否则高分屏粘贴出来的图会缩成一半。"""
        result = self.view.image.toImage().convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if not keep_pixel_ratio:
            result.setDevicePixelRatio(1)
        painter = QPainter(result)
        try:
            self.draw(painter)
        finally:
            painter.end()
        return result

    def _write_png(self, image: QImage) -> str | None:
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            file = QTemporaryFile(str(self.output_dir / "标注_XXXXXX.png"))
            if not file.open() or not image.save(file, "PNG") or not file.flush():
                raise OSError(file.errorString())
            file.close()
            file.setAutoRemove(False)
            return file.fileName()
        except OSError as exc:
            QMessageBox.warning(self.view, "无法保存标注图片", str(exc))
            return None

    def copy_to_clipboard(self):
        self.finish_text()
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return
        clipboard.setPixmap(QPixmap.fromImage(self._compose(keep_pixel_ratio=True)))
        self.copy_button.setText("已复制")
        QTimer.singleShot(1200, self._reset_copy_label)

    def _reset_copy_label(self):
        try:
            self.copy_button.setText("复制")
        except RuntimeError:
            pass  # 预览已关闭，控件随之销毁

    def apply(self):
        self.finish_text()
        path = self._write_png(self._compose())
        if not path:
            return
        self.output_path = path
        if self.on_inject is not None:
            self.on_inject(path)
        self.view.accept()
