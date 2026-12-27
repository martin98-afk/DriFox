"""文件树与 Git 工作树共用的工作区选择器，选择只影响当前视图。"""

import os

from PyQt5 import sip
from PyQt5.QtCore import QPoint, QRect, QSize, QSignalBlocker, Qt
from PyQt5.QtGui import QFontMetrics, QPainter
from PyQt5.QtWidgets import QApplication, QComboBox, QListWidgetItem, QSizePolicy, QStyle, QStyledItemDelegate

from ..dependencies import base_paths
from ..utils.design_tokens import Colors, font_size_css, qcolor_from_token, scale_font_size
from ..utils.appearance import get_font_family_css, get_icon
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


class _WorkspaceMenu(TrayMenu):
    def _populate(self, panel, layout):
        self.projects.setItemDelegate(_WorkspaceRow(self.projects))
        for index, path in enumerate(self.tray.paths):
            name = self.tray.itemText(index)
            branch = _workspace_branch(path)
            title = f"{name} · {branch}" if branch else name
            item = QListWidgetItem(f"{title}\n{path}", self.projects)
            item.setToolTip(path)
            item.setSizeHint(QSize(0, max(48, scale_font_size(13) * 2 + 18)))
            item.setData(Qt.ItemDataRole.UserRole, index == self.tray.currentIndex())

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
        self.paths = list(paths)
        self.project = project
        with QSignalBlocker(self):
            self.clear()
            for index, (name, path) in enumerate(base_paths.workspace_labels(paths)):
                self.addItem(f"{name}（主）" if index == 0 else name, path)
                self.setItemData(index, path, Qt.ItemDataRole.ToolTipRole)
            self.setCurrentIndex(max(0, self.index_of(preferred or previous)))
        self._update_tooltip()
        self.setVisible(len(paths) > 1)
        self.setStyleSheet(f"QComboBox {{ {get_font_family_css()} {font_size_css(13)} }}")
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

    def paintEvent(self, e):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.underMouse() or self.hasFocus() or self.popup_visible():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor_from_token(Colors.HOVER_BG))
            painter.drawRoundedRect(self.rect(), 7, 7)
        mid = self.height() // 2
        get_icon("folder").paint(painter, QRect(7, mid - 8, 16, 16))
        area = self.rect().adjusted(30, 0, -24, 0)
        text = self.fontMetrics().elidedText(self.currentText(), Qt.TextElideMode.ElideMiddle, area.width())
        painter.setPen(qcolor_from_token(Colors.TEXT_PRIMARY))
        painter.drawText(area, Qt.AlignmentFlag.AlignVCenter, text)
        get_icon("展开").paint(painter, QRect(self.width() - 19, mid - 6, 12, 12))
