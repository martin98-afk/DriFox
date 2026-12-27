"""文件树与 Git 工作树共用的工作区选择器，选择只影响当前视图。"""

import os
from threading import Event

from PyQt5 import sip
from PyQt5.QtCore import (
    QObject,
    QPoint,
    QRect,
    QRectF,
    QSize,
    QSignalBlocker,
    Qt,
    QThreadPool,
    QVariantAnimation,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import QFontMetrics, QPainter, QPen
from PyQt5.QtWidgets import QApplication, QComboBox, QListWidgetItem, QSizePolicy, QStyle, QStyledItemDelegate

from ..dependencies import base_paths
from ..utils.design_tokens import Animations, Colors, ControlMetrics, font_size_css, qcolor_from_token, scale_font_size
from ..utils.appearance import get_font_family_css, get_icon
from ..utils.motion import retarget
from .composer_buttons import HoverMotion
from .project_tray import TrayMenu


class _WorkspaceRow(QStyledItemDelegate):
    """名称和路径分行，路径中间省略，保留盘符与末级目录。"""

    def paint(self, painter, option, index):
        if painter is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(0, 1, 0, -1)
        if option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected):
            painter.setPen(Qt.PenStyle.NoPen)
            selected = option.state & QStyle.StateFlag.State_Selected
            painter.setBrush(qcolor_from_token(Colors.SELECTED_BG if selected else Colors.HOVER_BG))
            painter.drawRoundedRect(rect, 7, 7)
        mid = rect.center().y()
        get_icon("folder").paint(painter, QRect(10, mid - 8, 16, 16))
        if index.data(Qt.ItemDataRole.UserRole):
            get_icon("check").paint(painter, QRect(rect.right() - 24, mid - 7, 14, 14))
        name, path = index.data().split("\n", 1)
        font = option.font
        for text, size, color, top in (
            (name, 13, Colors.TEXT_PRIMARY, rect.top() + 3),
            (path, 11, Colors.TEXT_SECONDARY, mid),
        ):
            font.setPixelSize(scale_font_size(size))
            painter.setFont(font)
            painter.setPen(qcolor_from_token(color))
            area = QRect(35, top, rect.width() - 65, rect.height() // 2 - 2)
            shown = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideMiddle, area.width())
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter, shown)
        painter.restore()


def _workspace_branch(path: str) -> str:
    """工作区当前检出分支（非 git 目录返回空串，不附带）。"""
    try:
        from ..dependencies import git_worktree

        if not git_worktree.GitWorktreeDetector.detect_git(path):
            return ""
        return str(git_worktree.GitWorktreeDetector.get_current_branch(path) or "")
    except Exception:  # noqa: BLE001 - 探测失败按无分支处理
        return ""


class _BranchLookup(QObject):
    """后台只读路径快照。弹层关闭后停止后续目录探测，已销毁的接收者由 Qt 断开。"""

    ready = pyqtSignal(object)

    def __init__(self, paths):
        super().__init__()
        self.paths = tuple(paths)
        self.cancelled = Event()

    def run(self):
        branches = []
        for path in self.paths:
            if self.cancelled.is_set():
                return
            branches.append(_workspace_branch(path))
        if not self.cancelled.is_set():
            self.ready.emit(branches)


class _WorkspaceMenu(TrayMenu):
    def _populate(self, panel, layout):
        self.projects.setItemDelegate(_WorkspaceRow(self.projects))
        for index, path in enumerate(self.tray.paths):
            name = self.tray.itemText(index)
            item = QListWidgetItem(f"{name}\n{path}", self.projects)
            item.setToolTip(path)
            item.setSizeHint(QSize(0, max(48, scale_font_size(13) * 2 + 18)))
            item.setData(Qt.ItemDataRole.UserRole, index == self.tray.currentIndex())

    def open_above(self):
        super().open_above()
        self.tray._set_open(True)
        self._empty_text = self.empty.text()
        self.empty.setText("正在读取分支…")
        self._lookup = _BranchLookup(self.tray.paths)
        self._lookup.ready.connect(self._apply_branches, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(self._lookup.run)

    def hideEvent(self, event):
        if lookup := getattr(self, "_lookup", None):
            lookup.cancelled.set()
        if not sip.isdeleted(self.tray) and self.tray._menu is self:
            self.tray._set_open(False)
        super().hideEvent(event)

    @pyqtSlot(object)
    def _apply_branches(self, branches):
        if not self.isVisible() or self.tray._menu is not self:
            return
        self.empty.setText(self._empty_text)
        for index, branch in enumerate(branches):
            if branch:
                path = self._lookup.paths[index]
                item = self.projects.item(index)
                item.setText(f"{self.tray.itemText(index)} · {branch}\n{path}")
                item.setToolTip(f"{branch}\n{path}")
        # 搜索可能先于分支返回，保留仍命中的键盘选择。
        if self.search.text() and any(branches):
            self._filter(self.search.text(), keep_current=True)

    def _select(self, item):
        self.tray.setCurrentIndex(self.projects.row(item))

    def _position(self):
        anchor = self.tray.mapToGlobal(QPoint())
        bounds = (QApplication.screenAt(anchor) or self.tray.screen()).availableGeometry()
        self.setFixedWidth(min(self._menu_width, bounds.width()))
        self.panel_layout.invalidate()
        self.setFixedHeight(self.panel_layout.totalSizeHint().height())
        x = min(max(anchor.x(), bounds.left()), bounds.right() - self.width() + 1)
        y = anchor.y() + self.tray.height() + 4
        if y + self.height() > bounds.bottom():
            y = max(bounds.top(), anchor.y() - self.height() - 4)
        self.move(x, y)


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path)) if path else ""


class WorkspaceSelector(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.project = ""
        self.paths: list[str] = []
        self._menu = None
        self._hover = HoverMotion(self)
        self._open_level = 0.0
        self._arrow = QVariantAnimation(self)
        self._arrow.valueChanged.connect(self._set_level)
        self.setAccessibleName("选择工作区")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(36)
        self.setFixedHeight(max(28, scale_font_size(13) + 14))
        self.currentIndexChanged.connect(self._update_tooltip)
        self.hide()

    @staticmethod
    def roots(project: str, root: str, backend, host=None) -> list[str]:
        """沿用会话的隔离规则，临时对话和独立工作树不带入其他目录。"""
        if not root:
            return []
        memory = getattr(backend, "memory_manager", None)
        extra = getattr(memory, "additional_workspaces", None)
        if not project or not callable(extra) or getattr(host, "_is_temp_scope", False):
            return [root]
        paths = extra(project, root)
        return [root, *paths] if isinstance(paths, list) else [root]

    def set_paths(self, project: str, paths: list[str], preferred: str = "") -> str:
        """刷新时按路径保留选择。项目变更或目录解绑时回到主工作区。"""
        previous = self.currentData() if project == self.project else ""
        if self.popup_visible() and (paths != self.paths or project != self.project):
            self.hidePopup()
        self.project = project
        with QSignalBlocker(self):
            if self.paths != paths:
                self.paths = list(paths)
                self.clear()
                for index, (name, path) in enumerate(base_paths.workspace_labels(paths)):
                    self.addItem(f"{name}（主）" if index == 0 else name, path)
                    self.setItemData(index, path, Qt.ItemDataRole.ToolTipRole)
            self.setCurrentIndex(max(0, self.index_of(preferred or previous)))
        self._update_tooltip()
        self.setVisible(len(paths) > 1)
        style = f"QComboBox {{ {get_font_family_css()} {font_size_css(13)} }}"
        if self.styleSheet() != style:
            self.setStyleSheet(style)
        return self.currentData() or ""

    def index_of(self, path: str) -> int:
        key = _key(path)
        return next((i for i, root in enumerate(self.paths) if _key(root) == key), -1)

    def _update_tooltip(self):
        self.setToolTip(self.currentData() or "")

    def popup_visible(self):
        return self._menu is not None and not sip.isdeleted(self._menu) and self._menu.isVisible()

    def showPopup(self):
        if self.popup_visible() or self.count() < 2:
            return
        self._menu = _WorkspaceMenu(self, noun="工作区", width=max(344, min(self.width(), 420)))
        self._menu.open_above()

    def hidePopup(self):
        if self._menu is not None and self.popup_visible():
            self._menu.close()
        super().hidePopup()

    def wheelEvent(self, e):
        if e is not None:
            e.ignore()

    def _set_level(self, level):
        self._open_level = level
        self.update()

    def _set_open(self, opened):
        target = float(opened)
        if not retarget(
            self._arrow,
            self._open_level,
            target,
            epsilon=1 / 255,
            duration=round(Animations.HOVER_MS * abs(target - self._open_level)) if self.isVisible() else 0,
            curve=Animations.EASE_HOVER,
        ):
            self._set_level(target)

    def hideEvent(self, event):
        self.hidePopup()
        self._arrow.stop()
        self._open_level = 0.0
        super().hideEvent(event)

    def paintEvent(self, e):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        hover = self._hover.progress
        if hover or self.hasFocus() or self._open_level:
            accent = qcolor_from_token(Colors.TEXT_ACCENT)
            accent.setAlpha(150 if self.hasFocus() else round(70 * self._open_level))
            painter.setPen(QPen(accent))
            accent.setAlpha(round(18 * hover + 22 * self._open_level))
            painter.setBrush(accent)
            radius = ControlMetrics.RADIUS
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        mid = self.height() // 2
        get_icon("folder").paint(painter, QRect(7, mid - 8, 16, 16))
        area = self.rect().adjusted(30, 0, -24, 0)
        text = self.fontMetrics().elidedText(self.currentText(), Qt.TextElideMode.ElideMiddle, area.width())
        painter.setPen(qcolor_from_token(Colors.TEXT_PRIMARY))
        painter.drawText(area, Qt.AlignmentFlag.AlignVCenter, text)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.translate(self.width() - 13, mid)
        painter.rotate(180 * self._open_level)
        get_icon("展开").paint(painter, QRect(-6, -6, 12, 12))
