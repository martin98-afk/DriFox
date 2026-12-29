"""对话区接收附件，历史列表接收新项目的工作区目录。"""

import os
from collections.abc import Callable

from PyQt5.QtCore import QDir, QEvent, QMimeData, QRectF, Qt
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen
from PyQt5.QtWidgets import QWidget

from ..utils.app_icon import AppIcon
from ..utils.design_tokens import Colors, qcolor_from_token, scale_font_size
from .composer_buttons import draw_paperclip


FILE_DRAG_EVENTS = frozenset({QEvent.DragEnter, QEvent.DragMove, QEvent.DragLeave, QEvent.Drop})


def local_file_paths(source: QMimeData, *, folders_only: bool = False) -> list[str]:
    """拖放、粘贴和文件选择使用相同的本机路径，按首次出现顺序去重。"""
    if not source.hasUrls():
        return []
    paths = dict.fromkeys(QDir.toNativeSeparators(url.toLocalFile()) for url in source.urls() if url.isLocalFile())
    valid = os.path.isdir if folders_only else os.path.exists
    return [path for path in paths if path and valid(path)]


def handle_file_drag(area: QWidget, event, on_drop: Callable[[list[str]], None], *, project: bool = False) -> bool:
    """按实际接收区显示提示。拖动过程中不重复读磁盘，释放时重新检查文件。"""
    kind = event.type()
    overlay = area.__dict__.get("_file_drop_overlay")
    active = overlay is not None and overlay.isVisible()
    if kind == QEvent.DragLeave:
        if active:
            overlay.hide()
            event.accept()
        return active

    if kind == QEvent.DragMove:
        if not active:
            return False
    else:
        if active:
            overlay.hide()
        if not event.possibleActions() & Qt.CopyAction:
            return False
        paths = local_file_paths(event.mimeData(), folders_only=project)
        if not paths:
            # 文件在拖动期间被删除时，不让编辑器把已失效的 URL 当正文插入。
            if active and kind == QEvent.Drop:
                event.ignore()
                return True
            return False
        if kind == QEvent.DragEnter:
            if overlay is None:
                overlay = area.__dict__["_file_drop_overlay"] = FileDropOverlay(area, project)
            overlay.show_paths(paths)
        else:
            on_drop(paths)
    # 附件和工作区都只引用原路径，不能向文件管理器报告移动成功。
    event.setDropAction(Qt.CopyAction)
    event.accept()
    return True


class FileDropOverlay(QWidget):
    """提示层与投放区等大，指针仍命中下方真实控件。"""

    def __init__(self, area, project):
        super().__init__(area)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self._project = project
        self.setAccessibleName("松开新建项目" if project else "松开即可添加附件")

    def show_paths(self, paths):
        name = os.path.basename(os.path.normpath(paths[0])) or paths[0]
        unit = "文件夹" if self._project else "文件"
        self.setAccessibleDescription(name if len(paths) == 1 else f"{len(paths)} 个{unit}")
        area = self.parentWidget()
        self.setGeometry(area.rect())
        area.installEventFilter(self)
        self.raise_()
        self.show()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
        elif event.type() == QEvent.Hide:
            self.hide()
        return False

    def hideEvent(self, event):
        self.parentWidget().removeEventFilter(self)
        super().hideEvent(event)

    def paintEvent(self, event):
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        surface = qcolor_from_token(Colors.CONTENT_BG)
        ink = qcolor_from_token(Colors.TEXT_PRIMARY)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            # 保留底下的布局轮廓，强调色虚线沿接收区内沿绘制。
            area = QRectF(self.rect())
            surface.setAlpha(190)
            painter.setPen(Qt.NoPen)
            painter.setBrush(surface)
            painter.drawRoundedRect(area, 12, 12)
            tint = QColor(accent)
            tint.setAlpha(18)
            painter.setBrush(tint)
            outline = QPen(accent, 2, Qt.DashLine, Qt.RoundCap)
            outline.setDashPattern([5, 4])
            painter.setPen(outline)
            inset = 10 if self._project else 5
            painter.drawRoundedRect(area.adjusted(inset, inset, -inset, -inset), 12, 12)

            self._draw_hint(painter, area, ink, accent, tint)

    def _draw_hint(self, painter, area, ink, accent, tint):
        title = QFont(self.font())
        title.setPixelSize(scale_font_size(19))
        title.setWeight(QFont.DemiBold)
        detail = QFont(self.font())
        detail.setPixelSize(scale_font_size(14))
        heading, caption = QFontMetrics(title), QFontMetrics(detail)
        text = self.accessibleName()
        description = self.accessibleDescription()
        width = max(heading.horizontalAdvance(text), min(320, caption.horizontalAdvance(description)))
        width = min(width, max(1, self.width() - 80))
        if heading.horizontalAdvance(text) > width:
            text = "新建项目" if self._project else "添加附件"
        if heading.horizontalAdvance(text) > width or self.height() < 150 + heading.height() + caption.height():
            self._draw_icon(painter, area.center(), accent, tint)
            return
        label = caption.elidedText(description, Qt.ElideMiddle, width)
        panel = QRectF(0, 0, width + 40, 108 + heading.height() + caption.height())
        panel.moveCenter(area.center())
        painter.setBrush(qcolor_from_token(Colors.CARD_BG.format(alpha=255)))
        painter.setPen(QPen(qcolor_from_token(Colors.BORDER), 1))
        painter.drawRoundedRect(panel, 18, 18)

        painter.translate(panel.left(), panel.top())
        self._draw_icon(painter, QRectF(0, 20, panel.width(), 46).center(), accent, tint)
        painter.setFont(title)
        painter.setPen(ink)
        painter.drawText(QRectF(0, 76, panel.width(), heading.height()), Qt.AlignCenter, text)
        painter.setFont(detail)
        ink.setAlpha(185)
        painter.setPen(ink)
        painter.drawText(QRectF(0, 82 + heading.height(), panel.width(), caption.height()), Qt.AlignCenter, label)

    def _draw_icon(self, painter, center, accent, tint):
        painter.setBrush(tint)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, 23, 23)
        if self._project:
            icon = QRectF(0, 0, 24, 24)
            icon.moveCenter(center)
            AppIcon.FOLDER_ADD.icon(color=accent).paint(painter, icon.toRect(), Qt.AlignCenter, QIcon.Normal)
        else:
            draw_paperclip(painter, center, 27, accent)
