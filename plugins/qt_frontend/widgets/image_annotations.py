#File: plugins/qt_frontend/widgets/image_annotations.py
"""普通图片预览层上的草稿标注工具。所有笔迹均使用原图像素坐标。

工具栏是贴在预览底部的浮动胶囊：左侧工具组（画笔/矩形/箭头/文字/平移），
中间色板与线宽，右侧撤销与「完成 / 取消」。深色胶囊固定使用共用图标的白色版本。
"""

import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt5.QtCore import QObject, QPointF, QRectF, QTemporaryFile, QThreadPool, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QShortcut,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
)

from ..qt.config import Theme
from ..utils.app_icon import AppIcon
from ..utils.design_tokens import ControlMetrics
from .composer_buttons import HoverMotion

if TYPE_CHECKING:
    from .image_lightbox import ImageLightbox

PALETTE = ("#ff453a", "#ffd60a", "#30d158", "#0a84ff", "#1c1c1e", "#ffffff")
PALETTE_TIPS = ("红色", "黄色", "绿色", "蓝色", "黑色", "白色")
PEN_WIDTHS = (2.5, 5.0)

_TOOLBAR_QSS = """
QFrame#imageAnnotationTools, QFrame#imageZoomTools {
    background: rgba(28, 28, 30, 0.95);
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 12px;
}
QToolButton#imageAnnotateToggle {
    color: white; background: rgba(255, 69, 58, 0.92); border: none;
    border-radius: 8px; padding: 0 16px; font-weight: 600;
}
QToolButton#imageAnnotateToggle:hover { background: #ff5c52; }
QToolButton#imageAnnotateApply {
    color: white; background: #0a84ff; border: none;
    border-radius: 8px; padding: 0 20px; font-weight: 600;
}
QToolButton#imageAnnotateApply:hover { background: #2f97ff; }
QToolButton#imageAnnotateCancel {
    color: rgba(255, 255, 255, 0.88); background: rgba(255, 255, 255, 0.10);
    border: none; border-radius: 8px; padding: 0 16px;
}
QToolButton#imageAnnotateCancel:hover { background: rgba(255, 255, 255, 0.20); }
"""


def _tool_icon(icon: AppIcon, size: int = 20):
    """胶囊始终是深色，沿用主界面图标的白色资源。"""
    image = icon.icon(Theme.DARK)

    def glyph(painter: QPainter, rect: QRectF, color: QColor, checked: bool):
        painter.setOpacity(color.alphaF())
        x, y = rect.center().x() - size / 2, rect.center().y() - size / 2
        image.paint(painter, round(x), round(y), size, size)

    return glyph


def _outline(path: QPainterPath):
    """标注专用图形沿用 Lucide 的 24 格坐标、2 格描边和圆头。"""

    def glyph(painter: QPainter, rect: QRectF, color: QColor, checked: bool):
        painter.translate(rect.center() - QPointF(10, 10))
        painter.scale(20 / 24, 20 / 24)
        painter.setPen(QPen(color, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

    return glyph


def _rectangle_icon():
    path = QPainterPath()
    path.addRoundedRect(QRectF(2.5, 4, 19, 16), 2.5, 2.5)
    return _outline(path)


def _arrow_icon():
    path = QPainterPath(QPointF(4, 20))
    path.lineTo(20, 4)
    path.moveTo(8, 4)
    path.lineTo(20, 4)
    path.lineTo(20, 16)
    return _outline(path)


def _pan_icon():
    path = QPainterPath()
    for x, y in ((1, 0), (0, 1), (-1, 0), (0, -1)):
        path.moveTo(12 + 6.5 * x - 3.5 * y, 12 + 6.5 * y + 3.5 * x)
        path.lineTo(12 + 10 * x, 12 + 10 * y)
        path.lineTo(12 + 6.5 * x + 3.5 * y, 12 + 6.5 * y - 3.5 * x)
    path.moveTo(2, 12)
    path.lineTo(22, 12)
    path.moveTo(12, 2)
    path.lineTo(12, 22)
    return _outline(path)


def _swatch_glyph(value: str):
    def glyph(painter: QPainter, rect: QRectF, color: QColor, checked: bool):
        radius = min(rect.width(), rect.height()) * 0.27
        if checked:
            painter.setPen(QPen(QColor(255, 255, 255, 232), 1.6))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(rect.center(), radius + 3.2, radius + 3.2)
        painter.setPen(QPen(QColor(255, 255, 255, 132), 1))
        painter.setBrush(QColor(value))
        painter.drawEllipse(rect.center(), radius, radius)

    return glyph


def _width_glyph(width: float):
    def glyph(painter: QPainter, rect: QRectF, color: QColor, checked: bool):
        center = rect.center()
        painter.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(center - QPointF(6, 0), center + QPointF(6, 0))

    return glyph


class _GlyphButton(QToolButton):
    """深色胶囊工具栏里的矢量图标按钮。"""

    def __init__(self, parent, glyph, *, size: int = 32, tooltip: str = "", chip: bool = True):
        super().__init__(parent)
        self._glyph = glyph
        self._chip = chip
        self._hover = HoverMotion(self)
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)

    def set_glyph(self, glyph):
        self._glyph = glyph
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        radius = ControlMetrics.RADIUS
        if self.isChecked() and self._chip:
            painter.setPen(QPen(QColor(110, 179, 255, 108), 1))
            painter.setBrush(QColor(10, 132, 255, 58))
            painter.drawRoundedRect(rect, radius, radius)
        elif (self._hover.progress or self.isDown()) and self.isEnabled():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 50 if self.isDown() else round(26 * self._hover.progress)))
            painter.drawRoundedRect(rect, radius, radius)
        color = QColor(255, 255, 255, 244 if self.isEnabled() else 88)
        self._glyph(painter, rect, color, self.isChecked())


class ImageZoomTools(QFrame):
    """固定宽度的缩放工具栏，倍率变化不引起相邻按钮位移。"""

    def __init__(self, view: "ImageLightbox"):
        super().__init__(view)
        self.setObjectName("imageZoomTools")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setAttribute(Qt.WA_NoMousePropagation)
        self.setStyleSheet(_TOOLBAR_QSS)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(4)
        self.minus = _GlyphButton(self, _tool_icon(AppIcon.ZOOM_OUT, 18), tooltip="缩小（−）")
        self.percent = _GlyphButton(self, self._paint_scale, tooltip="原始大小（1）")
        self.percent.setFixedWidth(64)
        self.plus = _GlyphButton(self, _tool_icon(AppIcon.ZOOM_IN, 18), tooltip="放大（+）")
        self.fit_button = _GlyphButton(self, _tool_icon(AppIcon.FIT_PAGE, 18), tooltip="适应窗口（0）")
        divider = QFrame(self)
        divider.setFixedSize(1, 18)
        divider.setStyleSheet("background: rgba(255, 255, 255, 0.18); border: none;")
        for control in (self.minus, self.percent, self.plus, divider, self.fit_button):
            layout.addWidget(control)
        self.minus.clicked.connect(lambda: view.zoom_step(1 / 1.25))
        self.plus.clicked.connect(lambda: view.zoom_step(1.25))
        self.percent.clicked.connect(lambda: view.zoom(1.0, QPointF(view.rect().center())))
        self.fit_button.clicked.connect(view.fit)
        self.dismiss = _GlyphButton(view, _tool_icon(AppIcon.CLOSE, 18), size=36, tooltip="关闭预览（Esc）")
        self.dismiss.clicked.connect(view.reject)
        self.adjustSize()
        self._normal_width = self.width()
        self._controls_layout = layout

    def place(self, required_status):
        view = self.parentWidget()
        width = view.width()
        self.dismiss.move(max(0, width - 48), 12)
        # 空间不足时优先显示页码或读写状态。关闭按钮和快捷键始终可用。
        left = (width - self._normal_width) // 2
        reserve = QFontMetrics(view._status_font).horizontalAdvance(required_status) if required_status else 0
        minimum = max(56, reserve + 44)
        # 仅在原居中布局放不下时借用右侧空隙。按钮和字号不变，关闭按钮至少留 4px 间隔。
        layout = self._controls_layout
        compact = left < minimum
        spacing = 2 if compact else 4
        if layout.spacing() != spacing:
            layout.setSpacing(spacing)
            self.adjustSize()
        if compact:
            left = minimum
        self.setVisible(left + self.width() <= self.dismiss.x() - 4)
        self.move(left, 10)

    def set_scale(self, scale):
        text = f"{scale * 100:.0f}%" if 0.01 <= scale < 1000 else f"{scale:.2g}×"
        if text != self.percent.text():
            self.percent.setText(text)
            self.percent.setAccessibleDescription(text)

    def _paint_scale(self, painter, rect, color, checked):
        font = painter.font()
        font.setPixelSize(13)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        painter.setPen(color)
        painter.drawText(rect, Qt.AlignCenter, self.percent.text())


@dataclass
class Mark:
    path: QPainterPath
    pen: QPen
    brush: QBrush


def _draw_marks(painter, marks):
    painter.setRenderHint(QPainter.Antialiasing)
    for mark in marks:
        painter.setPen(mark.pen)
        painter.setBrush(mark.brush)
        painter.drawPath(mark.path)


def _compose_image(image, marks, keep_pixel_ratio=False):
    # 不透明原图保留 RGB，避免在 PNG 编码时逐像素还原无用的透明通道。
    fmt = QImage.Format_ARGB32_Premultiplied if image.hasAlphaChannel() else QImage.Format_RGB32
    result = image.convertToFormat(fmt)
    if not marks:
        # 空草稿无需启动画笔，否则 Qt 会为写入分离整张原图。
        if not keep_pixel_ratio:
            result.setDevicePixelRatio(1)
        return result
    # 画笔始终使用原始像素坐标，画完再恢复剪贴板显示比例。
    ratio = result.devicePixelRatio()
    result.setDevicePixelRatio(1)
    painter = QPainter(result)
    try:
        _draw_marks(painter, marks)
    finally:
        painter.end()
    if keep_pixel_ratio:
        result.setDevicePixelRatio(ratio)
    return result


class _SaveAnnotations(QObject):
    finished = pyqtSignal(object, str)

    def __init__(self, directory, image, marks):
        super().__init__()
        self.directory = directory
        self.image = image
        self.marks = [Mark(QPainterPath(m.path), QPen(m.pen), QBrush(m.brush)) for m in marks]

    def run(self):
        try:
            image = _compose_image(self.image, self.marks)
            self.directory.mkdir(parents=True, exist_ok=True)
            file = QTemporaryFile(str(self.directory / "标注_XXXXXX.png"))
            if not file.open() or not image.save(file, "PNG") or not file.flush():
                raise OSError(file.errorString())
            file.close()
            # 接收者仍显示时才保留文件。关闭、取消或窗口销毁均由临时文件自动清理。
            file.moveToThread(self.thread())
        except Exception as exc:
            self.finished.emit(None, str(exc))
            return
        self.finished.emit(file, "")


class ImageAnnotations(QFrame):
    def __init__(self, view: "ImageLightbox", output_dir: Path, *, on_inject=None):
        """on_inject：注入回调（接收落盘后的图片路径）。为 None 表示
        「应用到输入框」语义由调用方用返回路径自行替换（输入框内预览）。"""
        super().__init__(view)
        self.view = view
        self.output_dir = output_dir
        self.on_inject = on_inject
        self.output_path = ""
        self._save_job = None
        self.tool = ""
        self.marks: list[Mark] = []
        self.stroke: Mark | None = None
        self.start = QPointF()
        self.color = QColor(PALETTE[0])
        self.pen_width = PEN_WIDTHS[0]
        self.tool_buttons: dict[str, QToolButton] = {}
        self.color_buttons: list[QToolButton] = []
        self.width_buttons: list[QToolButton] = []
        self.setObjectName("imageAnnotationTools")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(_TOOLBAR_QSS)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._build_toolbar()
        self._build_hint()
        self.toggle.toggled.connect(self._toggle_tools)
        self._toggle_tools(False)
        self._maybe_show_hint()

    # ---- 工具栏构建 -------------------------------------------------
    def _build_toolbar(self):
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 9, 12, 9)
        self._layout.setSpacing(6)
        self._lines = []

        self.toggle = QToolButton(self)
        self.toggle.setObjectName("imageAnnotateToggle")
        self.toggle.setText("标注")
        self.toggle.setCheckable(True)
        self.toggle.setCursor(Qt.PointingHandCursor)
        self.toggle.setFixedHeight(ControlMetrics.HEIGHT)
        self.toggle.setToolTip("进入圈画模式（也可直接复制或注入输入框）")

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for mode, glyph, tip in (
            ("pen", _tool_icon(AppIcon.EDIT, 18), "画笔：拖动自由绘制"),
            ("rect", _rectangle_icon(), "矩形：拖出选框"),
            ("arrow", _arrow_icon(), "箭头：从起点拖向目标"),
            ("text", _tool_icon(AppIcon.FONT), "文字：点击图片输入注释"),
            ("pan", _pan_icon(), "平移：拖动查看图片"),
        ):
            button = _GlyphButton(self, glyph, size=34, tooltip=tip)
            button.setCheckable(True)
            button.clicked.connect(
                lambda _=False, mode=mode: self.select_tool("" if mode == "pan" else mode)
            )
            self.group.addButton(button)
            self.tool_buttons[mode] = button

        self._sep_tools = self._add_separator()

        self.color_group = QButtonGroup(self)
        self.color_group.setExclusive(True)
        for value, tip in zip(PALETTE, PALETTE_TIPS):
            button = _GlyphButton(self, _swatch_glyph(value), size=30, tooltip=tip, chip=False)
            button.setCheckable(True)
            button.clicked.connect(lambda _=False, value=value: self.select_color(value))
            self.color_group.addButton(button)
            self.color_buttons.append(button)

        self._sep_colors = self._add_separator()

        self.width_group = QButtonGroup(self)
        self.width_group.setExclusive(True)
        for width in PEN_WIDTHS:
            button = _GlyphButton(
                self, _width_glyph(width), size=30, tooltip=f"线宽 {width:g}"
            )
            button.setCheckable(True)
            button.clicked.connect(lambda _=False, width=width: self.select_width(width))
            self.width_group.addButton(button)
            self.width_buttons.append(button)

        self._sep_widths = self._add_separator()

        self.undo_button = _GlyphButton(self, _tool_icon(AppIcon.RETURN), size=34, tooltip="撤销（Cmd/Ctrl+Z）")
        self.undo_button.setShortcut(QKeySequence.Undo)
        self.undo_button.clicked.connect(self.undo)

        self.copy_button = _GlyphButton(
            self, _tool_icon(AppIcon.COPY, 18), size=34, tooltip="复制图片到剪贴板（含标注；未标注则复制原图）"
        )
        self.copy_button.clicked.connect(self.copy_to_clipboard)

        self.apply_button = QToolButton(self)
        self.apply_button.setObjectName("imageAnnotateApply")
        self.apply_button.setText("注入输入框" if self.on_inject is not None else "应用到输入框")
        self.apply_button.setCursor(Qt.PointingHandCursor)
        self.apply_button.setFocusPolicy(Qt.NoFocus)
        self.apply_button.setFixedHeight(ControlMetrics.HEIGHT)
        self.apply_button.setMinimumWidth(76)
        if self.on_inject is not None:
            self.apply_button.setToolTip("把图片作为附件注入当前会话输入框")
        self.apply_button.clicked.connect(self.apply)

        self.cancel_button = QToolButton(self)
        self.cancel_button.setObjectName("imageAnnotateCancel")
        self.cancel_button.setText("取消")
        self.cancel_button.setCursor(Qt.PointingHandCursor)
        self.cancel_button.setFocusPolicy(Qt.NoFocus)
        self.cancel_button.setFixedHeight(ControlMetrics.HEIGHT)
        self.cancel_button.setToolTip("退出圈画模式，已画的笔迹保留")
        self.cancel_button.clicked.connect(lambda: self.toggle.setChecked(False))

        self._select_defaults()

    def _add_separator(self) -> QFrame:
        line = QFrame(self)
        line.setFixedSize(1, 20)
        line.setAttribute(Qt.WA_StyledBackground, True)
        line.setStyleSheet("background: rgba(255, 255, 255, 0.18); border: none;")
        return line

    def _select_defaults(self):
        self.tool_buttons["pen"].setChecked(True)
        self.color_buttons[0].setChecked(True)
        self.width_buttons[0].setChecked(True)

    def _build_hint(self):
        self.entry = QLineEdit(self.view)
        self.entry.setObjectName("imageAnnotateEntry")
        self.entry.setPlaceholderText("输入注释，按 Enter 确认")
        self.entry.setAccessibleName("图片文字注释")
        self.entry.setStyleSheet(
            "QLineEdit#imageAnnotateEntry { background: rgba(40, 41, 45, 0.98); color: white; "
            "border: 1px solid rgba(255, 255, 255, 0.45); border-radius: 6px; padding: 4px 8px; "
            "selection-background-color: #0a84ff; }"
        )
        self.entry.hide()
        cancel_text = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.entry)
        cancel_text.setContext(Qt.ShortcutContext.WidgetShortcut)
        cancel_text.activated.connect(self.cancel_text)
        self.entry.editingFinished.connect(self.finish_text)

        self.hint = QLabel(self.view)
        self.hint.setObjectName("imageAnnotateHint")
        self.hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hint.setStyleSheet(
            "QLabel#imageAnnotateHint { background: rgba(40, 40, 44, 0.96); color: white; "
            "border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 8px; padding: 6px 12px; }"
        )
        self.hint.setText("点「标注」可在图上圈画，底部工具栏可换色、调粗细")
        self.hint.setWordWrap(True)
        self.hint.adjustSize()
        self.hint.hide()
        self._hint_timer = QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.timeout.connect(self.hint.hide)

    # ---- 状态切换 ---------------------------------------------------
    def _maybe_show_hint(self):
        """首次打开预览时给一次入口引导，之后不再打扰（进程间也持久）。"""
        try:
            from ..dependencies import base_state

            if base_state.get("image_annotate_hint_shown"):
                return
            base_state.set("image_annotate_hint_shown", True)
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
        for button in self.tool_buttons.values():
            button.setVisible(editing)
        for button in (*self.color_buttons, *self.width_buttons):
            button.setVisible(editing)
        self.undo_button.setVisible(editing)
        self.cancel_button.setVisible(editing)
        self.toggle.setVisible(not editing)
        self.copy_button.setVisible(not editing)
        # 复制/注入对所有预览可用：未标注时作用于原图。
        self.apply_button.setVisible(editing or self.on_inject is not None)
        if editing:
            self.apply_button.setText("完成")
        else:
            self.apply_button.setText("注入输入框" if self.on_inject is not None else "应用到输入框")
        if editing:
            selected = next(
                (mode for mode, button in self.tool_buttons.items() if button.isChecked()), "pen"
            )
            if selected == "pan":
                selected = "pen"
            self.select_tool(selected)
        else:
            self.tool = ""
            self.view.unsetCursor()
        self._refresh()
        if self.view.annotations is self and self.view.fitted:
            self.view.fit()

    def select_tool(self, tool: str):
        self.finish_text()
        self.tool = "" if tool == "pan" else tool
        current = self.tool or "pan"
        for mode, button in self.tool_buttons.items():
            button.setChecked(mode == current)
        self.view.unsetCursor()
        self.view.update(0, 0, self.view.width(), 60)

    def select_color(self, value: str):
        self.color = QColor(value)
        for button, item in zip(self.color_buttons, PALETTE):
            button.setChecked(item == value)

    def select_width(self, width: float):
        self.pen_width = width
        for button, item in zip(self.width_buttons, PEN_WIDTHS):
            button.setChecked(item == width)

    def _wrap_tools(self):
        # 整组换行，避免窄窗口裁掉完成和取消。仅跨越换行点时移动现有控件。
        groups = (
            (None, tuple(self.tool_buttons.values())),
            (self._sep_tools, self.color_buttons),
            (self._sep_colors, self.width_buttons),
            (self._sep_widths, (self.undo_button, self.apply_button, self.cancel_button)),
        )
        spacing = self._layout.spacing()
        lines = [[]]
        if self.toggle.isChecked():
            frame = self.contentsMargins()
            padding = self._layout.contentsMargins()
            available = self.view.width() - 24 - frame.left() - frame.right() - padding.left() - padding.right()
            used = 0
            for separator, buttons in groups:
                widths = (b.sizeHint().expandedTo(b.minimumSize()).boundedTo(b.maximumSize()).width() for b in buttons)
                width = sum(widths) + spacing * (len(buttons) - 1)
                gap = separator.width() + spacing * 2 if separator is not None else 0
                if used and used + gap + width > available:
                    lines.append([])
                    used = 0
                if used:
                    lines[-1].append(separator)
                    used += gap
                lines[-1].extend(buttons)
                used += width
        else:
            lines = [[self.toggle, self.copy_button, self.apply_button]]
        if lines == self._lines:
            return
        self._lines = lines
        for separator in (self._sep_tools, self._sep_colors, self._sep_widths):
            separator.setVisible(any(separator in line for line in lines))
        while self._layout.count():
            row = self._layout.takeAt(0).layout()
            while row.count():
                row.takeAt(0)
        for buttons in lines:
            row = QHBoxLayout()
            row.setSpacing(spacing)
            row.setAlignment(Qt.AlignCenter)
            self._layout.addLayout(row)
            for button in buttons:
                row.addWidget(button)

    def place_toolbar(self):
        self._wrap_tools()
        self._layout.activate()
        self.adjustSize()
        x = max(12, (self.view.width() - self.width()) // 2)
        y = max(12, self.view.height() - self.height() - 28)
        self.move(x, y)
        # 用 isHidden 而非 isVisible：ImageAnnotations 在预览 show 之前构造，
        # 此时父窗口未显示，isVisible 恒为 False，气泡会停在 (0,0) 盖住工具栏。
        if not self.hint.isHidden():
            self.hint.setMaximumWidth(max(200, self.view.width() - 32))
            self.hint.adjustSize()
            self.hint.move(
                max(12, (self.view.width() - self.hint.width()) // 2),
                max(12, y - self.hint.height() - 10),
            )

    def _refresh(self):
        self.undo_button.setEnabled(bool(self.marks))
        self.place_toolbar()
        self.view.update()

    def reset_for_image(self):
        """切换预览图片时清空当前图片的草稿笔迹并退出圈画模式。"""
        if not self.entry.isHidden():
            self.entry.clear()
            self.entry.hide()
        self.marks.clear()
        self.stroke = None
        self.start = QPointF()
        self.output_path = ""
        if self.toggle.isChecked():
            self.toggle.setChecked(False)
        else:
            self.tool = ""
            self._refresh()

    # ---- 绘制 -------------------------------------------------------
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
            self.color,
            self.pen_width / self.view.scale,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        self.stroke = Mark(QPainterPath(self.start), pen, QBrush())

    def position_entry(self):
        pos = self.view.origin + self.start * self.view.scale
        max_y = min(self.view.height() - self.entry.height(), self.y() - self.entry.height() - 8)
        self.entry.move(
            max(0, min(round(pos.x()), self.view.width() - self.entry.width())),
            max(0, min(round(pos.y()), max_y)),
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
            cursor = Qt.CursorShape.IBeamCursor if self.tool == "text" else Qt.CursorShape.CrossCursor
            if self.view.cursor().shape() != cursor:
                self.view.setCursor(cursor)
            return
        end = self._image_point(pos)
        if self.tool == "pen":
            dirty = QRectF(mark.path.currentPosition(), end).normalized()
            mark.path.lineTo(end)
        else:
            dirty = mark.path.controlPointRect()
        if self.tool == "rect":
            mark.path = QPainterPath()
            mark.path.addRect(QRectF(self.start, end).normalized())
        elif self.tool == "arrow":
            mark.path = QPainterPath(self.start)
            mark.path.lineTo(end)
            delta = end - self.start
            angle = math.atan2(delta.y(), delta.x())
            length = min(math.hypot(delta.x(), delta.y()) / 2, mark.pen.widthF() * 4)
            for side in (-0.55, 0.55):
                mark.path.moveTo(end)
                mark.path.lineTo(end - QPointF(math.cos(angle + side), math.sin(angle + side)) * length)
        # 画笔只追加一段。可回缩的矩形和箭头须同时擦掉旧边线与箭头尖。
        if self.tool != "pen":
            dirty = dirty.united(mark.path.controlPointRect())
        scale = self.view.scale
        area = QRectF(self.view.origin + dirty.topLeft() * scale, dirty.size() * scale)
        pad = mark.pen.widthF() * scale / 2 + 3
        area.adjust(-pad, -pad, pad, pad)
        self.view.update(area.intersected(QRectF(self.view.rect())).toAlignedRect())

    def release_at(self, pos: QPointF):
        if self.stroke is not None:
            self.move_to(pos)
            if not self.stroke.path.isEmpty():
                self.marks.append(self.stroke)
            self.stroke = None
            self.undo_button.setEnabled(bool(self.marks))

    def undo(self):
        if self.marks:
            self.marks.pop()
            self._refresh()

    def draw(self, painter: QPainter, visible: QRectF | None = None):
        # painter 已缩放到原图坐标。按笔宽扩展脏区后再筛选，保留跨边界的圆头和抗锯齿。
        marks = self.marks
        if visible is not None and marks:
            area = visible.adjusted(-2 / self.view.scale, -2 / self.view.scale, 2 / self.view.scale, 2 / self.view.scale)

            def intersects(mark):
                pad = mark.pen.widthF() * 0.5
                return mark.path.controlPointRect().adjusted(-pad, -pad, pad, pad).intersects(area)

            marks = filter(intersects, marks)
        _draw_marks(painter, marks)
        if self.stroke:
            _draw_marks(painter, (self.stroke,))

    def _compose(self, keep_pixel_ratio: bool = False) -> QImage:
        marks = [*self.marks, self.stroke] if self.stroke else self.marks
        return _compose_image(self.view.image.toImage(), marks, keep_pixel_ratio)

    def copy_to_clipboard(self):
        self.finish_text()
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return
        clipboard.setPixmap(QPixmap.fromImage(self._compose(keep_pixel_ratio=True)))
        self.copy_button.set_glyph(_tool_icon(AppIcon.ACCEPT))
        QTimer.singleShot(1200, self._reset_copy_glyph)

    def _reset_copy_glyph(self):
        try:
            self.copy_button.set_glyph(_tool_icon(AppIcon.COPY, 18))
        except RuntimeError:
            pass  # 预览已关闭，控件随之销毁

    @property
    def saving(self):
        return self._save_job is not None

    def apply(self):
        if self.saving or not self.isEnabled():
            return
        self.finish_text()
        job = self._save_job = _SaveAnnotations(self.output_dir, self.view.image.toImage(), self.marks)
        self.setEnabled(False)
        self.view._update_status()
        job.finished.connect(self._saved, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(job.run)

    def hideEvent(self, event):
        if self.saving:
            self._save_job = None
            self.setEnabled(True)
        super().hideEvent(event)

    @pyqtSlot(object, str)
    def _saved(self, file, error):
        if self._save_job is None or self.sender() is not self._save_job:
            return
        self._save_job = None
        self.setEnabled(True)
        self.view._update_status()
        if file is None:
            QMessageBox.warning(self.view, "无法保存标注图片", error)
            return
        file.setAutoRemove(False)
        self.output_path = file.fileName()
        if self.on_inject is not None:
            self.on_inject(self.output_path)
        self.view.accept()
