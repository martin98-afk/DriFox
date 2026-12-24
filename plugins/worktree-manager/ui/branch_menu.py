# -*- coding: utf-8 -*-
"""WorktreeMenu — 点击分支标签弹出的工作树切换浮层。

外观对齐输入框上沿的项目选择器（``app/widgets/project_tray.py`` 的
``_ProjectMenu``）：独立 Qt.Tool 浮层（Qt.Popup 在 macOS 拿不到 IME 的
key window，搜索框组词会失效）、搜索框 + 「分支」分组 + 列表，底部
「管理工作树」入口。

列表是当前仓库已有的工作树（主仓库在前，显示其检出分支），点击一项即
切换到该工作树；只有点击「管理工作树」才打开左侧工作树插件页。
"""
from __future__ import annotations

import os

from loguru import logger
from PyQt5.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from app.plugins.sdk import (
    Colors,
    GitWorktreeDetector,
    font_size_css,
    get_font_family_css,
    get_icon,
    get_unified_scrollbar_style,
    scale_font_size,
)

_MENU_WIDTH = 284
_MAX_ROWS = 7
_CHECK_ROLE = Qt.UserRole + 1
_DETACHED = "(detached)"


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _collect_worktrees(host) -> tuple:
    """收集当前项目的工作树条目（主仓库在前）。

    返回 ``(entries, workdir)``；entries 每项 ``{"path", "label", "current", "main"}``。
    数据取自 ``GitWorktreeDetector.get_repo_info(..., with_counts=False)``
    （纯文件快路径，不算 ahead/behind），不可用/非 git 目录返回空列表。
    """
    workdir = ""
    if host is not None:
        resolver = getattr(host, "_resolve_project_workdir", None)
        if callable(resolver):
            try:
                workdir = str(resolver() or "")
            except Exception:  # noqa: BLE001 - 取目录失败按无工作树处理
                workdir = ""
    if not workdir or not os.path.isdir(workdir):
        return [], workdir
    try:
        info = GitWorktreeDetector.get_repo_info(workdir, with_counts=False)
    except Exception:  # noqa: BLE001 - 探测失败按空列表降级
        info = None
    if info is None:
        return [], workdir
    cur = _norm(workdir)
    entries = []
    for wt in getattr(info, "worktrees", None) or []:
        path = str(getattr(wt, "path", "") or "")
        if not path or not os.path.isdir(path):
            continue
        if getattr(wt, "is_bare", False):  # 复用 is_bare 表示 prunable
            continue
        p = _norm(path)
        branch = str(getattr(wt, "branch", "") or "")
        label = branch if branch and branch != _DETACHED else ""
        if not label:
            label = os.path.basename(path.rstrip("/\\")) or path
        entries.append(
            {
                "path": path,
                "label": label,
                "current": cur == p or cur.startswith(p + os.sep),
                "main": bool(getattr(wt, "is_main", False)),
            }
        )
    entries.sort(key=lambda entry: 0 if entry["main"] else 1)
    return entries, workdir


class _WorktreeRowDelegate(QStyledItemDelegate):
    """当前所在工作树在行右侧画勾（与项目菜单的已选勾一致）。"""

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.State_HasFocus
        super().paint(painter, opt, index)
        if index.data(_CHECK_ROLE):
            rect = opt.rect
            get_icon("check").paint(painter, QRect(rect.right() - 26, rect.center().y() - 7, 14, 14))


class WorktreeMenu(QWidget):
    """工作树切换浮层（锚定在分支标签上，优先向上弹出）。"""

    def __init__(self, anchor: QWidget, host=None, *, on_manage=None):
        super().__init__(anchor, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self._anchor = anchor
        self._host = host
        self._on_manage = on_manage
        self._entries, self._workdir = _collect_worktrees(host)
        self._row_height = max(34, scale_font_size(13) + 18)
        self.setObjectName("branchMenuPopup")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        Colors.refresh()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = QFrame(self)
        panel.setObjectName("branchMenuSurface")
        self._panel = panel
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(7, 7, 7, 7)
        layout.setSpacing(3)

        search_row = QHBoxLayout()
        search_row.setContentsMargins(8, 0, 0, 0)
        search_icon = QLabel(panel)
        search_icon.setPixmap(get_icon("Search").pixmap(14, 14))
        search_row.addWidget(search_icon)
        self.search = QLineEdit(panel)
        project = str(getattr(host, "_current_project", "") or "") if host is not None else ""
        placeholder = f"搜索{project}分支" if project else "搜索分支"
        self.search.setPlaceholderText(placeholder)
        self.search.setAccessibleName(placeholder)
        search_row.addWidget(self.search)
        layout.addLayout(search_row)
        layout.addWidget(self._divider(panel))

        self._group = QLabel("分支", panel)
        self._group.setObjectName("branchMenuGroup")
        self._group.setContentsMargins(8, 2, 0, 0)
        layout.addWidget(self._group)

        self.list = QListWidget(panel)
        self.list.setAccessibleName("已有工作树")
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setItemDelegate(_WorktreeRowDelegate(self.list))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setMouseTracking(True)
        self.list.setIconSize(QSize(15, 15))
        self.list.setFocusPolicy(Qt.NoFocus)
        layout.addWidget(self.list)

        self._empty = QLabel("", panel)
        self._empty.setObjectName("branchMenuEmpty")
        self._empty.setAlignment(Qt.AlignCenter)
        self._empty.setMinimumHeight(self._row_height)
        layout.addWidget(self._empty)

        layout.addWidget(self._divider(panel))
        self.manage = QPushButton(get_icon("根目录"), "管理工作树", panel)
        self.manage.setObjectName("branchMenuManage")
        self.manage.setIconSize(QSize(15, 15))
        self.manage.setCursor(Qt.PointingHandCursor)
        self.manage.setAccessibleName("管理工作树")
        self.manage.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.manage.clicked.connect(self._manage_worktrees)
        layout.addWidget(self.manage)

        self.setStyleSheet(f"""
            QWidget#branchMenuPopup {{ background: transparent; border: none; }}
            QFrame#branchMenuSurface {{ background: {Colors.CARD_BG.format(alpha=255)};
                border: 1px solid {Colors.BORDER}; border-radius: 12px; }}
            QLabel, QLineEdit, QListWidget, QPushButton {{ {get_font_family_css()} {font_size_css(13)}
                color: {Colors.TEXT_PRIMARY}; background: transparent; border: none; }}
            QLineEdit {{ padding: 5px 4px; }}
            QListWidget {{ outline: none; }}
            QLabel#branchMenuGroup, QLabel#branchMenuEmpty {{
                color: {Colors.TEXT_SECONDARY}; {get_font_family_css()} {font_size_css(12)} }}
            QListWidget::item {{ padding: 5px 30px 5px 8px; border-radius: 7px; }}
            QListWidget::item:selected, QListWidget::item:hover, QPushButton:hover, QPushButton:focus {{
                background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}
            QPushButton {{ text-align: left; border-radius: 7px; padding: 5px 8px; }}
        """)
        self.list.verticalScrollBar().setStyleSheet(get_unified_scrollbar_style(4))

        for entry in self._entries:
            item = QListWidgetItem(get_icon("分支"), entry["label"], self.list)
            item.setData(Qt.UserRole, entry["path"])
            item.setData(_CHECK_ROLE, entry["current"])
            item.setToolTip(entry["path"])
            item.setSizeHint(QSize(0, self._row_height))
            self.list.addItem(item)

        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._choose_current)
        self.search.installEventFilter(self)
        self.list.itemClicked.connect(self._choose)
        self.list.itemActivated.connect(self._choose)
        self._filter("")

    # ── 生命周期 ──

    def open(self) -> None:
        self.show()
        # macOS 第一次 show 会移动 Tool 窗口，重新对齐锚点后再激活输入法。
        self._position()
        self.activateWindow()
        self.search.setFocus(Qt.OtherFocusReason)

    @staticmethod
    def _divider(parent: QWidget) -> QFrame:
        line = QFrame(parent)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background-color: {Colors.BORDER}; border: none;")
        return line

    def _position(self) -> None:
        anchor = self._anchor
        screen = None
        if anchor is not None:
            screen = QApplication.screenAt(anchor.mapToGlobal(QPoint(0, 0)))
        screen = screen or QApplication.primaryScreen()
        bounds = screen.availableGeometry() if screen is not None else None
        width = min(_MENU_WIDTH, bounds.width()) if bounds is not None else _MENU_WIDTH
        panel = self._panel
        panel.setFixedWidth(width)
        if panel.layout() is not None:
            panel.layout().invalidate()
        self.layout().invalidate()
        height = panel.sizeHint().height()
        self.setFixedSize(width, height)
        if anchor is None:
            return
        top_left = anchor.mapToGlobal(QPoint(0, 0))
        x = top_left.x()
        y = top_left.y() - height - 4
        if bounds is not None:
            if y < bounds.top():
                # 标题栏分支标签贴着屏幕顶端：上方放不下改向下弹
                y = top_left.y() + anchor.height() + 5
            x = min(max(x, bounds.left()), bounds.right() - width + 1)
            y = min(max(y, bounds.top()), bounds.bottom() - height + 1)
        self.move(x, y)

    # ── 过滤与选择 ──

    def _filter(self, query: str) -> None:
        q = (query or "").strip().casefold()
        current_item = self.list.currentItem()
        current_ok = False
        first = None
        matches = 0
        for i in range(self.list.count()):
            item = self.list.item(i)
            ok = not q or q in item.text().casefold()
            item.setHidden(not ok)
            if ok:
                matches += 1
                if first is None:
                    first = item
                if item is current_item:
                    current_ok = True
        if not current_ok:
            self.list.setCurrentItem(first)
        if self.list.count() == 0:
            self._empty.setText("当前目录没有可切换的工作树")
        else:
            self._empty.setText("没有匹配的分支")
        self.list.setVisible(matches > 0)
        self._empty.setVisible(matches == 0)
        rows = max(1, min(matches, _MAX_ROWS))
        self.list.setFixedHeight(self._row_height * rows + 2)
        if self.isVisible():
            self._position()

    def _first_visible(self):
        for i in range(self.list.count()):
            item = self.list.item(i)
            if not item.isHidden():
                return item
        return None

    def _choose_current(self) -> None:
        item = self.list.currentItem()
        if item is None or item.isHidden():
            item = self._first_visible()
        if item is not None:
            self._choose(item)

    def _choose(self, item) -> None:
        if item is None or item.isHidden() or not self.isVisible():
            return
        self.close()
        path = str(item.data(Qt.UserRole) or "")
        if not path or self._host is None:
            return
        switcher = getattr(self._host, "_switch_to_worktree", None)
        if callable(switcher):
            try:
                switcher(path)
            except Exception:  # noqa: BLE001 - 切换失败不把菜单事件循环带崩
                logger.exception("[WorktreeMenu] 切换工作树失败")

    def _manage_worktrees(self) -> None:
        self.close()
        cb = self._on_manage
        if callable(cb):
            try:
                cb()
            except Exception:  # noqa: BLE001 - 入口回调失败只记日志
                logger.exception("[WorktreeMenu] 打开工作树管理失败")

    # ── 键盘 / 外部点击 ──

    def showEvent(self, event):
        super().showEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def hideEvent(self, event):
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Down, Qt.Key_Up):
                QApplication.sendEvent(self.list, event)
                return True
            if key == Qt.Key_Escape:
                self.close()
                return True
        kind = event.type()
        if kind == QEvent.MouseButtonPress:
            if not self.frameGeometry().contains(event.globalPos()):
                self.close()
                # 吞掉关闭菜单的这次按下，避免下层控件接力响应
                return True
        elif kind == QEvent.ApplicationDeactivate:
            self.close()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)
