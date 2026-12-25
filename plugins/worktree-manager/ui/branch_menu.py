# -*- coding: utf-8 -*-
"""WorktreeMenu — 点击分支标签弹出的分支与工作树菜单。

外观对齐输入框上沿的项目选择器（``app/widgets/project_tray.py`` 的
``_ProjectMenu``）：独立 Qt.Tool 浮层（Qt.Popup 在 macOS 拿不到 IME 的
key window，搜索框组词会失效）、搜索框 + 「分支」分组 + 列表，底部依次是
「新建子工作树」「管理工作树」两个入口。

先显示已有工作树（主仓库在前），再异步补齐未检出的本地分支。
选择已检出分支会进入对应工作树，其他分支只能在主仓库原地切换。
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
    WorkspaceSelector,
    font_size_css,
    get_font_family_css,
    get_icon,
    get_unified_scrollbar_style,
    scale_font_size,
)

_MENU_WIDTH = 284
_MAX_ROWS = 7
_CHECK_ROLE = Qt.ItemDataRole.UserRole + 1
_LOCAL_BRANCH_ROLE = Qt.ItemDataRole.UserRole + 2
_DETACHED = "(detached)"
_PENDING_CREATES: list = []
_PENDING_SWITCHES: set = set()


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _collect_worktrees(workdir: str) -> tuple:
    """收集当前项目的工作树条目（主仓库在前）。

    返回 ``(entries, workdir, repo_root)``；entries 每项
    ``{"path", "branch", "label", "current", "main"}``。数据取自
    ``GitWorktreeDetector.get_repo_info(..., with_counts=False)``
    （纯文件快路径，不算 ahead/behind），不可用/非 git 目录返回空列表。
    """
    if not workdir or not os.path.isdir(workdir):
        return [], workdir, ""
    try:
        info = GitWorktreeDetector.get_repo_info(workdir, with_counts=False)
    except Exception:  # noqa: BLE001 - 探测失败按空列表降级
        info = None
    if info is None:
        return [], workdir, ""
    cur = _norm(workdir)
    entries = []
    repo_root = ""
    for wt in getattr(info, "worktrees", None) or []:
        path = str(getattr(wt, "path", "") or "")
        if not path or not os.path.isdir(path):
            continue
        if getattr(wt, "is_bare", False):  # 复用 is_bare 表示 prunable
            continue
        p = _norm(path)
        branch = str(getattr(wt, "branch", "") or "")
        if branch == _DETACHED:
            branch = ""
        label = branch or os.path.basename(path.rstrip("/\\")) or path
        is_main = bool(getattr(wt, "is_main", False))
        if is_main and not repo_root:
            repo_root = path
        entries.append(
            {
                "path": path,
                "branch": branch,
                "label": label,
                "current": cur == p or cur.startswith(p + os.sep),
                "main": is_main,
            }
        )
    # 内嵌 .worktrees 也在主仓库目录下，只勾选最近的工作树。
    current = max((e for e in entries if e["current"]), key=lambda e: len(_norm(e["path"])), default=None)
    for entry in entries:
        entry["current"] = entry is current
    entries.sort(key=lambda entry: 0 if entry["main"] else 1)
    return entries, workdir, repo_root


def _drop_worker(worker) -> None:
    try:
        _PENDING_CREATES.remove(worker)
    except ValueError:
        pass


def _load_worktree_section():
    try:
        from . import worktree_section
    except ImportError:
        import worktree_section

    return worktree_section


def _invalidate_branch_cache() -> None:
    try:
        from .service import WorktreeService
    except ImportError:
        from service import WorktreeService

    WorktreeService.invalidate_branch_cache()


def _notify_worktree_changed(summary: str) -> None:
    """通知工作树页和各窗口的分支标签刷新。"""
    try:
        try:
            from .change_bridge import get_bridge
        except ImportError:
            from change_bridge import get_bridge

        get_bridge().changed.emit(summary)
    except Exception:  # noqa: BLE001 - 通知失败不影响已完成的 Git 操作
        pass


def _switch_local_branch(host, repo_root: str, branch: str) -> None:
    """菜单关闭后在后台切换主仓库分支，保留原工作目录和工作区绑定。"""
    section = _load_worktree_section()
    worker = section._WorktreeTaskWorker(section._switch_branch_job, repo_root, branch)

    def _on_ok(_result):
        _PENDING_SWITCHES.discard(worker)
        section._invalidate_repo_cache(repo_root)
        _notify_worktree_changed(f"switched {repo_root} to {branch}")
        section._show_infobar(host, f"已切换到分支 {branch}", success=True)

    def _on_fail(msg: str):
        _PENDING_SWITCHES.discard(worker)
        section._show_infobar(host, f"切换到「{branch}」失败：{section._brief(msg)}", success=False)

    worker.signals.finished.connect(_on_ok)
    worker.signals.failed.connect(_on_fail)
    _PENDING_SWITCHES.add(worker)
    section._WORKTREE_POOL.start(worker)


def _prompt_new_worktree(host, repo_root: str, main_branch: str = "", *, additional: str = "") -> None:
    """输入分支名 → 后台新建子工作树 → 成功后切到新工作树。"""
    from app.plugins.sdk import SingleInputDialog

    if not repo_root or not os.path.isdir(repo_root):
        return
    try:
        section = _load_worktree_section()
    except Exception:  # noqa: BLE001 - 插件内模块加载失败只记日志
        logger.exception("[WorktreeMenu] 工作树创建模块不可用")
        return
    project = getattr(host, "_current_project", "")
    resolver = getattr(host, "_resolve_project_workdir", None)
    initial_root = resolver() if callable(resolver) else None
    parent = host if isinstance(host, QWidget) else None
    dialog = SingleInputDialog(
        title="新建子工作树",
        hint=f"从 <b>{main_branch or '当前分支'}</b> 创建新分支：",
        default_text=f"{os.path.basename(repo_root.rstrip('/\\\\'))}/",
        confirm_text="创建",
        cancel_text="取消",
        parent=parent,
    )
    if not dialog.exec_():
        return
    branch = str(dialog.input.text() or "").strip()
    if not branch:
        return
    worktree_dir = os.path.join(repo_root, ".worktrees", branch.replace("/", "-"))

    def _create_job():
        result = section._create_worktree_job(repo_root, branch, worktree_dir, "HEAD")
        try:
            section.write_worktree_creator(worktree_dir, "human")
        except Exception:  # noqa: BLE001 - 创建者标记失败不影响建树结果
            pass
        return result

    def _on_ok(_result):
        _drop_worker(worker)
        try:
            section._invalidate_repo_cache(repo_root)
        except Exception:  # noqa: BLE001 - 清缓存失败不拦切换
            pass
        try:
            _invalidate_branch_cache()
        except Exception:  # noqa: BLE001
            pass
        _notify_worktree_changed(f"created {worktree_dir}")
        switcher = getattr(host, "_switch_to_worktree", None)
        if callable(switcher) and os.path.isdir(worktree_dir):
            try:
                if additional:
                    host._replace_additional_workspace(project, additional, worktree_dir)
                elif project == getattr(host, "_current_project", "") and (
                    not initial_root or (callable(resolver) and resolver() == initial_root)
                ):
                    switcher(worktree_dir)
            except Exception:  # noqa: BLE001 - 切换失败只记日志
                logger.exception("[WorktreeMenu] 切换到新建工作树失败")
        try:
            section._show_infobar(host, f"已新建子工作树 {branch}", success=True)
        except Exception:  # noqa: BLE001
            pass

    def _on_fail(msg: str):
        _drop_worker(worker)
        try:
            section._show_infobar(
                host,
                f"新建子工作树「{branch}」失败：{section._brief(str(msg))}",
                success=False,
                tip="如果分支已存在，可先删除旧工作树再创建",
            )
        except Exception:  # noqa: BLE001
            logger.warning(f"[WorktreeMenu] 新建子工作树失败: {msg}")

    worker = section._WorktreeTaskWorker(_create_job)
    worker.signals.finished.connect(_on_ok)
    worker.signals.failed.connect(_on_fail)
    _PENDING_CREATES.append(worker)
    section._WORKTREE_POOL.start(worker)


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

        self._workspace = WorkspaceSelector(panel)
        project = str(getattr(host, "_current_project", "") or "")
        resolver = getattr(host, "_resolve_project_workdir", None)
        root = resolver() if callable(resolver) else ""
        paths = WorkspaceSelector.roots(project, root, getattr(host, "backend", None), host)
        self._workspace.set_paths(project, paths, str(getattr(anchor, "_branch_menu_workspace", "") or ""))
        layout.addWidget(self._workspace)
        self._workspace.currentIndexChanged.connect(self._load_workspace)
        search_row = QHBoxLayout()
        search_row.setContentsMargins(8, 0, 0, 0)
        search_icon = QLabel(panel)
        search_icon.setPixmap(get_icon("Search").pixmap(14, 14))
        search_row.addWidget(search_icon)
        self.search = QLineEdit(panel)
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
        self.list.setAccessibleName("工作树和本地分支")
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
        self.new_worktree = QPushButton(get_icon("新建"), "新建子工作树", panel)
        self.new_worktree.setObjectName("branchMenuNew")
        self.new_worktree.setIconSize(QSize(15, 15))
        self.new_worktree.setCursor(Qt.PointingHandCursor)
        self.new_worktree.setAccessibleName("新建子工作树")
        self.new_worktree.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.new_worktree.clicked.connect(self._new_worktree)
        layout.addWidget(self.new_worktree)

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
            QToolTip {{ color: {Colors.TEXT_PRIMARY}; background-color: {Colors.CARD_BG.format(alpha=255)};
                border: 1px solid {Colors.BORDER}; padding: 4px 8px;
                {get_font_family_css()} {font_size_css(11)} }}
        """)
        self.list.verticalScrollBar().setStyleSheet(get_unified_scrollbar_style(4))

        self._load_workspace()
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._choose_current)
        self.search.installEventFilter(self)
        self.list.itemClicked.connect(self._choose)
        self.list.itemActivated.connect(self._choose)

    def _load_workspace(self):
        current = self._workspace.currentData() or ""
        if self._anchor is not None:
            try:
                self._anchor._branch_menu_workspace = current
            except Exception:  # noqa: BLE001 - 锚点不可写属性时放弃记忆
                pass
        self._entries, self._workdir, self._repo_root = _collect_worktrees(current)
        self._branch_loader = None
        main = next((entry for entry in self._entries if entry["main"]), None)
        self._main_branch = main["branch"] if main else ""
        self._can_switch_branch = bool(main and main["current"])
        self.new_worktree.setEnabled(bool(self._repo_root))
        self._group.setText("分支")
        self.list.clear()
        for entry in self._entries:
            item = QListWidgetItem(get_icon("folder"), entry["label"], self.list)
            item.setData(Qt.ItemDataRole.UserRole, entry["path"])
            item.setData(_CHECK_ROLE, entry["current"])
            kind = "主仓库" if entry["main"] else "工作树"
            item.setToolTip(f"{kind} · {entry['label']}\n{entry['path']}")
            item.setSizeHint(QSize(0, self._row_height))

        if self._entries:
            # 首屏仍走文件快路径，枚举分支的 Git 子进程不阻塞菜单打开。
            section = _load_worktree_section()
            worker = section._WorktreeTaskWorker(section.list_local_branches, current)
            self._branch_loader = worker
            worker.signals.finished.connect(self._append_local_branches)
            section._WORKTREE_POOL.start(worker)
        self._filter(self.search.text())

    def _append_local_branches(self, branches: list[str]) -> None:
        # 切换工作区后忽略旧任务。直接连接菜单的槽，菜单销毁时 Qt 自动断连。
        if self._branch_loader is None or self.sender() is not self._branch_loader.signals:
            return
        self._branch_loader = None
        checked_out = {entry["branch"] for entry in self._entries}
        icon = get_icon("分支")
        for branch in branches:
            if branch in checked_out:
                continue
            item = QListWidgetItem(icon, branch, self.list)
            item.setData(_LOCAL_BRANCH_ROLE, branch)
            item.setSizeHint(QSize(0, self._row_height))
            if self._can_switch_branch:
                item.setToolTip(f"切换到本地分支 {branch}\n{self._repo_root}")
            else:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                item.setToolTip(f"请先回到主仓库，再切换到 {branch}")
        if self.list.count() > len(self._entries) and not self._can_switch_branch:
            self._group.setText("分支 · 仅主仓库可切换分支")
        self._filter(self.search.text())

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
        preferred = None
        matches = 0
        for i in range(self.list.count()):
            item = self.list.item(i)
            ok = not q or q in item.text().casefold()
            item.setHidden(not ok)
            if ok:
                matches += 1
                if first is None:
                    first = item
                if item.data(_CHECK_ROLE):
                    preferred = item
                if item is current_item:
                    current_ok = True
        if not current_ok:
            # 初始/过滤后优先选中当前工作树（带勾项），否则列表选中的蓝底停在首项、与勾不一致。
            self.list.setCurrentItem(preferred or first)
        if self._branch_loader is not None:
            self._empty.setText("正在加载本地分支…")
        elif self.list.count() == 0:
            self._empty.setText("当前目录没有可用的分支或工作树")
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
        if not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        self.close()
        branch = item.data(_LOCAL_BRANCH_ROLE)
        if branch:
            _switch_local_branch(self._host, self._repo_root, branch)
            return
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not path or self._host is None:
            return
        switcher = getattr(self._host, "_switch_to_worktree", None)
        if callable(switcher):
            try:
                if self._workspace.currentIndex() > 0:
                    if self._host._replace_additional_workspace(self._workspace.project, self._workdir, path):
                        if self._anchor is not None:
                            self._anchor._branch_menu_workspace = path
                elif self._workspace.index_of(path) > 0:
                    _load_worktree_section()._show_infobar(self._host, "目标目录已绑定为附加工作区", success=False)
                else:
                    switcher(path)
            except Exception:  # noqa: BLE001 - 切换失败不把菜单事件循环带崩
                logger.exception("[WorktreeMenu] 切换工作树失败")

    def _new_worktree(self) -> None:
        """关闭菜单后弹输入框新建子工作树（避免嵌套事件循环里访问已销毁的菜单）。"""
        host = self._host
        repo_root = self._repo_root
        main_branch = self._main_branch
        self.close()
        if host is None:
            return
        if self._workspace.currentIndex() > 0:
            _prompt_new_worktree(host, repo_root, main_branch, additional=self._workdir)
        else:
            _prompt_new_worktree(host, repo_root, main_branch)

    def _manage_worktrees(self) -> None:
        self.close()
        if len(self._workspace.paths) > 1 and self._anchor is not None:
            self._anchor.pending_workspace = (self._workspace.project, self._workdir)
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
            if self._workspace.popup_visible():
                return False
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
