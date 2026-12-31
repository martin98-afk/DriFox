# -*- coding: utf-8 -*-
"""工作树页 —— git 工作树管理（主仓库卡片 + 子工作树列表）

左侧边栏卡片，显示时从活跃对话窗口拉取项目与工作目录。

历史：本页原先还承载「关键文档列表」（拖拽文件/文件夹/URL，设为工作目录）。
该功能已下线，工作目录改由 project_workdir 表记录，页面只做工作树管理。

宿主契约：
- set_project(project, workdir=None)：接收当前项目与工作目录并刷新
- show_card()：打开卡片并刷新数据
- refresh_style()：主题刷新
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import os
from typing import Callable, Dict, Optional

from loguru import logger

from PyQt5.QtCore import QObject, QRunnable, QThreadPool, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget
from drifox_zero.sdk import BodyLabel, AppIcon, IconWidget, TransparentPushButton, TransparentToolButton, isDarkTheme

from drifox_zero.sdk import Colors, WorkspaceSelector, font_size_css
from drifox_zero.sdk import GitWorktreeDetector
from drifox_zero.sdk import get_font_family_css, get_icon
from .worktree_section import (
    WorktreeSectionWidget,
    _DELETE_DONE,
    _show_infobar,
    list_local_branches,
    read_all_worktree_meta,
)


def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。"""
    from drifox_zero.sdk import caps_for

    return caps_for(cap_id)


class _PageLoadSignals(QObject):
    """页面后台探测完成信号（后台线程 → 主线程）"""

    finished = pyqtSignal(object)  # dict: {"ok": bool, "reason": str, "git_root": str, "info": obj}


class _PageLoadJob(QRunnable):
    """后台线程：探测 git 仓库并拉取 worktree 信息。

    这一串操作（detect_git / get_repo_info）内部全是 git 子进程，Windows 下
    单个 100~300ms，串起来必然卡主线程（实测切换页签阻塞 500ms+）。
    全部搬到后台，主线程只做 UI 落地。
    """

    def __init__(self, workdir: str, signals: _PageLoadSignals):
        super().__init__()
        self._workdir = workdir
        self._signals = signals

    def run(self):
        payload = {"ok": False, "reason": "", "git_root": "", "info": None, "main_root": "", "branches": []}
        try:
            # 两路并行（互不依赖的只读 git 子进程）：Windows 下每条子进程
            # 300~600ms，串行会把首屏拖到数秒；并行使关键路径 = 最慢一路。
            # 行内说明/创建者（read_all_worktree_meta）不属首屏必需，由页面
            # 渲染后再起后台任务回填（见 _schedule_meta_load），首屏只等两路。
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                f_info = ex.submit(GitWorktreeDetector.get_repo_info, self._workdir)
                f_branches = ex.submit(list_local_branches, self._workdir)
                info = f_info.result()
                branches = f_branches.result()

            if info is None:
                payload["reason"] = "not_git"
            elif not info.worktrees:
                payload["reason"] = "no_info"
            else:
                # 当前目录落在某个 worktree 里时，info.root/current_branch 是
                # 子工作树视角；页面（主仓库卡片、分支切换）必须永远渲染主仓库，
                # 否则主仓库卡片会显示成子工作树、下拉还能选到已被其他 worktree
                # 检出的分支（git 必拒）。这里统一替换为主仓库视角。
                main_wt = next((w for w in info.worktrees if w.is_main), None)
                if main_wt and info.root != main_wt.path:
                    info = dataclasses.replace(info, root=main_wt.path, current_branch=main_wt.branch)
                payload["ok"] = True
                payload["info"] = info
                payload["main_root"] = info.root
                payload["branches"] = branches
        except Exception as e:  # noqa: BLE001 - 后台探测兜底
            payload["reason"] = f"error: {e}"
        self._signals.finished.emit(payload)


class _MetaLoadSignals(QObject):
    """工作树说明/创建者后台补齐完成信号（后台线程 → 主线程）"""

    finished = pyqtSignal(object)  # (descriptions, creators)


class _MetaLoadJob(QRunnable):
    """后台线程：读 worktree 说明/创建者（页面首屏渲染后延迟执行，不占首屏关键路径）"""

    def __init__(self, repo_root: str, signals: _MetaLoadSignals):
        super().__init__()
        self._repo_root = repo_root
        self._signals = signals

    def run(self):
        try:
            payload = read_all_worktree_meta(self._repo_root)
        except Exception:  # noqa: BLE001 - 辅助标注失败不影响列表
            payload = ({}, {})
        self._signals.finished.emit(payload)


# 页面探测专用线程池（单线程：避免多次切页签并发起 git 进程）
_PAGE_POOL = QThreadPool()
_PAGE_POOL.setMaxThreadCount(1)


class WorkdirCard(QWidget):
    """工作目录卡片：显示当前目录 + 更换 / 打开目录。

    无 git 的机器上这是本页唯一可操作项；有 git 时它排在主仓库卡片上方，
    随时可以把工作目录换到任意文件夹（不必是 git 仓库）。
    """

    changed = pyqtSignal(str)  # 新的工作目录（空串=未选择）
    turnsRequested = pyqtSignal(str)

    def __init__(self, workdir: str, is_git: bool | None, parent=None):
        super().__init__(parent)
        self._workdir = workdir or ""
        self._is_git = is_git
        self.setObjectName("workdirCard")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._setup_ui()

    def _setup_ui(self):
        Colors.refresh()
        self.setStyleSheet(
            f"""
            QWidget#workdirCard {{
                background-color: {Colors.CARD_BG.format(alpha=200)};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
            }}
            """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(6)
        title = self._workdir_title = QLabel("工作目录", self)
        title.setTextFormat(Qt.PlainText)
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        title.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; font-weight: 600;"
            f" {get_font_family_css()} {font_size_css(13)}"
        )
        head.addWidget(title, 1)
        self._git_tag = QLabel("非 Git", self)
        self._git_tag.setToolTip("该目录不是 git 仓库，因此不提供工作树管理")
        self._git_tag.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: {Colors.HOVER_BG};"
            f" {font_size_css(10)} padding: 1px 6px; border-radius: 3px;"
        )
        head.addWidget(self._git_tag)

        change = TransparentPushButton("更换", self)
        change.setMinimumHeight(28)
        change.setToolTip("选择其它文件夹作为工作目录")
        change.clicked.connect(self._on_change)
        self._turns = TransparentPushButton(AppIcon.HISTORY, "回合改动", self)
        self._turns.setFixedHeight(28)
        self._turns.clicked.connect(lambda: self.turnsRequested.emit(self._workdir))
        head.addWidget(self._turns)
        head.addWidget(change)
        layout.addLayout(head)

        self._path_label = QLabel(self)
        self._path_label.setTextFormat(Qt.PlainText)
        self._path_label.setWordWrap(True)
        self._path_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._path_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY};"
            f" {get_font_family_css()} {font_size_css(11)}"
        )
        layout.addWidget(self._path_label)
        actions = QHBoxLayout()
        actions.setSpacing(4)
        self._open_dir = TransparentPushButton(AppIcon.FOLDER, "打开目录", self)
        self._copy_dir = TransparentPushButton(AppIcon.COPY, "复制路径", self)
        for button in (self._open_dir, self._copy_dir):
            button.setFixedHeight(28)
            button.setAccessibleName(button.text())
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self._open_dir.clicked.connect(self._open_workdir)
        self._copy_dir.clicked.connect(self._copy_workdir)
        self.set_workdir(self._workdir)
        self.set_is_git(self._is_git)

    def _open_workdir(self):
        if not os.path.isdir(self._workdir):
            _show_infobar(self, "工作目录不存在，请更换文件夹", success=False)
            return
        opener = _caps("file.open")
        if not opener or not opener["open"](self._workdir):
            _show_infobar(self, "无法打开工作目录，可复制路径后手动打开", success=False)

    def _copy_workdir(self):
        copy = _caps("ui.clipboard.write")
        if copy and copy(self._workdir):
            _show_infobar(self, "已复制工作目录路径", duration=1400)
        else:
            _show_infobar(self, "复制失败，请选中路径后复制", success=False)

    def _on_change(self):
        from PyQt5.QtWidgets import QFileDialog

        start = self._workdir if self._workdir and os.path.isdir(self._workdir) else ""
        folder = QFileDialog.getExistingDirectory(self, "选择工作目录", start, QFileDialog.ShowDirsOnly)
        if folder:
            self.changed.emit(folder)

    def set_workdir(self, workdir: str):
        if self._workdir != workdir:
            self.set_is_git(None)
        self._workdir = workdir or ""
        self._path_label.setText(self._workdir or "（未设置）")
        self._path_label.setToolTip(self._workdir)
        for button in (self._open_dir, self._copy_dir):
            button.setVisible(bool(self._workdir))
            button.setToolTip(f"{button.text()}\n{self._workdir}")
        self._workdir_title.setToolTip(self._workdir or "工作目录")
        self._workdir_title.setAccessibleName("工作目录")
        self._update_title()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_title()

    def _update_title(self):
        title = self._workdir_title
        name = os.path.basename(os.path.normpath(self._workdir)) if self._workdir else ""
        title.setText(title.fontMetrics().elidedText(name or "工作目录", Qt.ElideMiddle, title.width()))

    def set_is_git(self, is_git: bool | None):
        """尚未得出探测结果时，不显示回合改动或非 Git 标记。"""
        self._is_git = is_git
        self._turns.setVisible(is_git is True and bool(self._workdir))
        self._git_tag.setVisible(is_git is False and bool(self._workdir))
        self._update_title()


class SystemWorktreePage(QWidget):
    """工作树页：主仓库卡片 + 子工作树列表"""

    workingDirChanged = pyqtSignal(str)  # 工作目录路径，空字符串=清除
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._context_provider: Callable[[], dict] = dict
        self._current_project = "默认项目"
        self._saving_workspace = False
        # 多窗口隔离：实例级工作目录缓存（{project: workdir_path}）
        self._instance_workdir: Dict[str, str] = {}
        self._section: WorktreeSectionWidget = None
        self._workdir_card: WorkdirCard = None
        self._body: QWidget = None
        self._empty_hint: QLabel = None
        self._repo_info = None
        # 后台探测去重：每次重建自增，回来时对不上就丢弃（防切项目串数据）
        self._request_id = 0
        self._load_signals = None
        self._load_job = None
        self._pending_meta: tuple[int, str] | None = None
        self._meta_signals = None
        self._connect_change_bridge()
        self._init_ui()
        events = _caps("ui.events")
        if events is not None:
            events()["subscribe"]("tab_switched", self._on_tab_switched)

    # ── 宿主/插件的连接 ──

    def _connect_change_bridge(self) -> None:
        """连接工具变更信号桥（emit 在后台线程，本槽在主线程执行）"""
        try:
            from .change_bridge import get_bridge

            get_bridge().changed.connect(self._on_tool_worktree_changed)
        except Exception as e:
            logger.warning(f"[worktree-manager] 工具变更信号桥连接失败（工具操作后不自动刷新）: {e}")

    def _on_tool_worktree_changed(self, summary: str) -> None:
        logger.info(f"[worktree-manager] 工具操作工作树，刷新页面: {summary}")
        self.refresh_data()

    def set_context_provider(self, provider: Callable[[], dict]) -> None:
        self._context_provider = provider

    # ── 头部（标题 + 插件图标）──

    @staticmethod
    def _title_qss() -> str:
        return (
            f"color: {Colors.TEXT_PRIMARY}; background: transparent;"
            f" {get_font_family_css()} {font_size_css(16)} font-weight: 600;"
        )

    def _apply_plugin_icon(self) -> None:
        """用插件目录自带的 icon.svg / icon_dark.svg（按当前主题）"""
        try:
            from PyQt5.QtGui import QIcon

            path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "icon_dark.svg" if isDarkTheme() else "icon.svg",
            )
            self._header_icon.setIcon(QIcon(path) if os.path.exists(path) else QIcon())
        except Exception as e:
            logger.debug(f"[worktree-manager] 头部图标应用失败: {e}")

    def _get_memory_manager(self):
        return getattr(self._context_provider().get("backend"), "memory_manager", None)

    def _emit_working_dir(self, path: str) -> None:
        """复用原工作目录变更入口，同步到当前对话、分支标签与团队。"""
        self.workingDirChanged.emit(path)
        host = self._context_provider().get("main_widget")
        if host is not None:
            host._on_working_dir_changed(path)

    # ── 数据 ──

    def set_project(self, project: str, workdir: Optional[str] = None):
        """设置当前项目与工作目录并刷新"""
        if workdir is not None:
            self._instance_workdir[project] = workdir or ""
        if self._current_project != (project or "默认项目"):
            self._leave_turns()
        self._current_project = project or "默认项目"
        self._sync_workspaces()
        self._rebuild()

    def _sync_workspaces(self, preferred: str = ""):
        ctx = self._context_provider()
        root = self._get_effective_workdir(self._current_project)
        paths = WorkspaceSelector.roots(self._current_project, root, ctx.get("backend"), ctx.get("main_widget"))
        chip = getattr(ctx.get("main_widget"), "_branch_widget", None)
        pending = getattr(chip, "pending_workspace", None)
        if isinstance(pending, tuple) and pending[0] == self._current_project:
            preferred = pending[1]
            chip.pending_workspace = None
        self._workspace.set_paths(self._current_project, paths, preferred)

    def refresh_data(self) -> None:
        ctx = self._context_provider()
        self.set_project(ctx.get("project_name") or "", ctx.get("project_root") or "")

    def show_card(self) -> None:
        self.refresh_data()
        self.setVisible(True)

    def on_project_changed(self, project: str, workdir: str, window_id: str = "") -> None:
        if self._saving_workspace:
            return  # 本页写入触发的同步广播，返回后按新路径更新，避免中途跳回主目录。
        if project != self._current_project or workdir != self._instance_workdir.get(project):
            self.set_project(project, workdir)
        else:
            previous = self._workspace.currentData()
            self._sync_workspaces()
            if self._workspace.currentData() != previous:
                self._rebuild()

    def _on_tab_switched(self, _payload: dict) -> None:
        if self.isVisible():
            ctx = self._context_provider()
            self.on_project_changed(ctx.get("project_name") or "", ctx.get("project_root") or "")

    def _get_effective_workdir(self, project: str) -> Optional[str]:
        """有效工作目录（实例缓存优先，回退 DB）"""
        workdir = self._instance_workdir.get(project)
        if workdir is not None:
            return workdir or None
        memory_mgr = self._get_memory_manager()
        if memory_mgr:
            db_workdir = memory_mgr.get_working_directory(project)
            if db_workdir:
                self._instance_workdir[project] = db_workdir
            return db_workdir
        return None

    # ── UI ──

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        Colors.refresh()

        header = QHBoxLayout()
        header.setContentsMargins(12, 8, 8, 0)
        header.setSpacing(8)
        # 头部图标：插件目录自带的 icon.svg / icon_dark.svg
        self._header_icon = IconWidget(self)
        self._header_icon.setFixedSize(22, 22)
        self._back = TransparentToolButton(AppIcon.RETURN, self)
        self._back.setToolTip("返回工作树")
        self._back.setAccessibleName("返回工作树")
        self._back.clicked.connect(self._leave_turns)
        self._back.hide()
        header.addWidget(self._back)
        header.addWidget(self._header_icon)
        self._title = QLabel("工作树", self)
        self._title.setStyleSheet(self._title_qss())
        header.addWidget(self._title)
        header.addStretch(1)
        self._close_btn = TransparentToolButton(get_icon("关闭"), self)
        self._close_btn.setFixedSize(30, 30)
        self._close_btn.setToolTip("关闭工作树")
        self._close_btn.setAccessibleName("关闭工作树")
        self._close_btn.clicked.connect(self.closed.emit)
        header.addWidget(self._close_btn)
        from drifox_zero.sdk import install_title_drag

        install_title_drag(self, excluded=(self._back, self._close_btn), region=header)
        root.addLayout(header)

        self._workspace = WorkspaceSelector(self)
        self._workspace.currentIndexChanged.connect(self._rebuild)
        workspace_row = QHBoxLayout()
        workspace_row.setContentsMargins(12, 0, 12, 0)
        workspace_row.addWidget(self._workspace)
        root.addLayout(workspace_row)

        # 侧栏可用高度有限，工作树较多时允许滚动。
        scroll = QScrollArea(self)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        self._pages = QStackedWidget()
        self._pages.addWidget(scroll)
        self._turn_page = None
        root.addWidget(self._pages, 1)
        self._apply_plugin_icon()
        self._body = QWidget(scroll)
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(12, 12, 12, 12)
        self._body_layout.setSpacing(8)
        self._body_layout.addStretch(1)
        scroll.setWidget(self._body)
        # setWidget 会开启内容的背景填充；透出侧栏主题底色。
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setAutoFillBackground(False)
        self._body.setAutoFillBackground(False)

        # 空态提示（非 git 仓库 / 无工作目录）
        self._empty_hint = BodyLabel("", self)
        self._empty_hint.setAlignment(Qt.AlignCenter)
        self._empty_hint.setWordWrap(True)
        self._empty_hint.setStyleSheet(
            f"background: transparent; color: {Colors.TEXT_MUTED};"
            f" {get_font_family_css()} {font_size_css(13)} padding: 24px;"
        )
        self._empty_hint.setVisible(False)
        self._body_layout.insertWidget(0, self._empty_hint, 0)

        self._section = None
        self._branches: list = []
        # 删除进行中行/section 可能被重建销毁（其完成回调发不出信号），兜底刷新
        _DELETE_DONE.done.connect(lambda _p: self.refresh_data())

    def _open_turns(self, workdir):
        from .turn_changes import TurnChangesPage

        self._leave_turns()
        self._turn_page = TurnChangesPage(workdir, self._pages)
        self._turn_page.reviewRequested.connect(self._review_turn_patch)
        self._pages.addWidget(self._turn_page)
        self._pages.setCurrentWidget(self._turn_page)
        self._header_icon.hide()
        self._title.setText("回合改动")
        self._back.show()
        self._back.setFocus()

    def _review_turn_patch(self, patch, project_root):
        host = self._context_provider().get("main_widget")
        if host is not None:
            host.open_worktree_diff(patch, project_root)

    def _leave_turns(self):
        if self._turn_page is None:
            return
        self._pages.setCurrentIndex(0)
        self._turn_page.cancel_pending()
        self._pages.removeWidget(self._turn_page)
        self._turn_page.deleteLater()
        self._turn_page = None
        self._title.setText("工作树")
        self._header_icon.show()
        self._back.hide()
        if self._workdir_card is not None:
            self._workdir_card._turns.setFocus()

    def _clear_body(self):
        for attr in ("_section", "_workdir_card"):
            w = getattr(self, attr, None)
            if w is not None:
                w.hide()
                w.deleteLater()
                setattr(self, attr, None)
        self._empty_hint.setVisible(False)

    def _rebuild(self):
        """按当前项目/工作目录重建内容（git 探测走后台线程，主线程不阻塞）"""
        self._request_id += 1
        self._pending_meta = None
        self._clear_body()
        self._repo_info = None

        project = self._current_project
        workdir = self._workspace.currentData()
        if self._turn_page is not None and self._turn_page.workdir != workdir:
            self._leave_turns()

        if not workdir:
            self._mount_workdir_card("", is_git=False)
            self._show_empty("还没有设置工作目录。\n点击上方「更换」选择任意文件夹即可开始。")
            return

        if not os.path.isdir(workdir):
            self._mount_workdir_card(workdir, is_git=None)
            self._show_empty(f"工作目录不存在：\n{workdir}\n\n点击上方「更换」另选一个文件夹。")
            return

        # 探测返回前不把未知目录标为「非 Git」。
        self._mount_workdir_card(workdir, is_git=None)

        # 探测中：占位提示（避免空白页误以为没数据）
        self._show_empty("正在读取仓库信息…")

        # 后台任务可能比页面活得久。用页面自己的槽接收，Qt 在销毁时自动断开。
        self._probe_context = (self._request_id, workdir, project)
        signals = _PageLoadSignals()
        signals.finished.connect(self._receive_probe)
        job = _PageLoadJob(workdir, signals)
        self._load_signals = signals
        self._load_job = job
        _PAGE_POOL.start(job)

    @pyqtSlot(object)
    def _receive_probe(self, payload):
        if self.sender() is self._load_signals:
            request_id, workdir, project = self._probe_context
            self._on_repo_probed(request_id, payload, workdir, project)

    def _on_repo_probed(self, request_id: int, payload: dict, workdir: str, project: str):
        """后台探测完成（主线程）：落地 UI 或空态"""
        if request_id != self._request_id:
            return  # 过期结果：用户已切到别的项目/工作目录
        if not payload.get("ok"):
            reason = payload.get("reason", "")
            is_git = {"not_git": False, "no_info": True}.get(reason)
            self._remount_workdir_card(workdir, is_git=is_git)
            if reason == "not_git":
                self._show_empty(
                    "工作目录已生效。要管理工作树，请更换到 Git 仓库目录。"
                )
            elif reason == "no_info":
                self._show_empty(f"读取仓库信息失败：\n{payload.get('git_root', workdir)}")
            else:
                self._show_empty(f"读取仓库信息失败：\n{reason}")
            return

        repo_info = payload["info"]
        # original_folder 必须是主仓库根（worktree 缓存失效/刷新都按它做 key）
        main_root = payload.get("main_root") or repo_info.root
        branches = payload.get("branches") or []
        self._empty_hint.setVisible(False)
        self._remount_workdir_card(workdir, is_git=True)
        self._repo_info = repo_info
        self._branches = list(branches)
        self._mount_section(repo_info, main_root, workdir, project, branches)
        # 先渲染行，下一拍再后台读行内说明/创建者（首次打开少一路 git 子进程）
        self._pending_meta = (request_id, main_root)
        QTimer.singleShot(0, self._schedule_meta_load)

    @pyqtSlot()
    def _schedule_meta_load(self):
        if self._pending_meta is None or self._section is None:
            return
        self._meta_request_id, main_root = self._pending_meta
        self._pending_meta = None
        signals = _MetaLoadSignals()
        signals.finished.connect(self._receive_meta)
        job = _MetaLoadJob(main_root, signals)
        self._meta_signals = signals
        self._meta_job = job
        _PAGE_POOL.start(job)

    @pyqtSlot(object)
    def _receive_meta(self, meta):
        if self.sender() is self._meta_signals:
            self._on_meta_loaded(self._meta_request_id, meta)

    def _on_meta_loaded(self, request_id: int, meta):
        if request_id != self._request_id or self._section is None:
            return
        descriptions, creators = meta or ({}, {})
        self._section.apply_worktree_meta(descriptions, creators)

    def _mount_section(self, repo_info, main_root: str, workdir: str, project: str, branches: list):
        """挂载工作树 section（旧实例同帧替换：新先插入、旧再 deleteLater，无空白帧）"""
        old = self._section
        section = WorktreeSectionWidget(
            repo_info,
            original_folder=main_root,
            parent=self._body,
            current_workdir=workdir,
            project=project,
            branches=branches,
        )
        section.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        section.setFixedHeight(section.content_height())
        section.sizeChanged.connect(section.setFixedHeight)
        section.worktreeSwitched.connect(self._on_worktree_switched)
        section.workingDirRestored.connect(self._on_workdir_restored)
        section.worktreeDeleted.connect(self._on_worktree_deleted)
        section.repoInfoRefreshed.connect(self._on_section_info_refreshed)
        # 拉伸因子 0：多余高度留给尾部弹性，不能被均摊到行间距上
        self._body_layout.insertWidget(1, section, 0)
        self._section = section
        if old is not None and old is not section:
            old.hide()
            old.deleteLater()

    def _mount_workdir_card(self, workdir: str, is_git: bool | None):
        """在 body 顶部挂工作目录卡片（索引 0，始终最上）"""
        card = WorkdirCard(workdir, is_git, parent=self._body)
        card.changed.connect(self._on_workdir_changed)
        card.turnsRequested.connect(self._open_turns)
        self._body_layout.insertWidget(0, card)
        self._workdir_card = card

    def _remount_workdir_card(self, workdir: str, is_git: bool | None):
        """探测结果回来后更新卡片的 git 标记（原地更新，不重建：
        重建会打乱 body 内控件顺序，且 deleteLater 期间新旧控件会重叠一帧）"""
        if self._workdir_card is None:
            self._mount_workdir_card(workdir, is_git)
            return
        self._workdir_card.set_workdir(workdir)
        self._workdir_card.set_is_git(is_git)

    def _show_empty(self, text: str):
        self._empty_hint.setText(text)
        self._empty_hint.setVisible(True)

    def _save_workdir(self, path: str) -> bool:
        """附加目录只替换本项，主目录沿用原会话和团队同步入口。"""
        if not path or not os.path.isdir(path):
            return False
        project = self._current_project
        ctx = self._context_provider()
        host = ctx.get("main_widget")
        if ctx.get("project_name") and ctx["project_name"] != project:
            return False
        if self._workspace.currentIndex() > 0:
            source = self._workspace.currentData()
            self._saving_workspace = True
            try:
                if not host or not host._replace_additional_workspace(project, source, path):
                    return False
            finally:
                self._saving_workspace = False
            self._sync_workspaces(path)
            return True
        if self._workspace.index_of(path) > 0:
            _show_infobar(self, "目标目录已绑定为附加工作区", success=False)
            return False
        memory_mgr = self._get_memory_manager()
        if memory_mgr is not None and not memory_mgr.set_working_directory(project, path):
            self._show_empty("保存工作目录失败")
            return False
        self._instance_workdir[project] = path
        self._sync_workspaces(path)
        self._emit_working_dir(path)
        return True

    def _on_workdir_changed(self, path: str):
        if self._save_workdir(path):
            self._rebuild()

    # ── 交互 ──

    def _on_section_info_refreshed(self, repo_info, branches):
        """section 后台刷新完成：同步页面缓存（切换即时重建的数据源）

        不触发重建：section 已自行渲染；这里只同步数据，否则新建工作树后
        自动切换会用旧缓存把新列表覆盖回去（表现为建完不刷新）。
        """
        self._repo_info = repo_info
        self._branches = list(branches or [])

    def _on_worktree_deleted(self, worktree_path: str):
        """删除工作树后刷新；删的是当前工作目录所在子树则先回退主仓库根

        否则 _rebuild 会甩出「工作目录不存在」空态（workdir 仍指向已删目录）。
        """
        current = self._workspace.currentData()
        if current and self._repo_info is not None:
            cur_n = os.path.normcase(os.path.normpath(current))
            del_n = os.path.normcase(os.path.normpath(worktree_path))
            if cur_n == del_n or cur_n.startswith(del_n + os.sep):
                self._save_workdir(self._repo_info.root)
        self.refresh_data()

    def _on_worktree_switched(self, original_folder: str, worktree_path: str):
        """切到指定工作树/主仓库：持久化 + 上抛宿主 + 缓存信息即时重建

        同仓库内切换只有「谁是当前」变化（worktree 列表/分支/说明/领先落后
        均不变），复用已探测的 repo_info 即时重建：零 git 探测、不清空页面、
        无「正在读取仓库信息…」占位闪烁。
        """
        if self._repo_info is None or self._repo_info.root != original_folder:
            return
        if not self._save_workdir(worktree_path):
            return
        project = self._current_project
        if self._repo_info is None or self._workdir_card is None:
            self.refresh_data()
            return
        self._leave_turns()
        self._workdir_card.set_workdir(worktree_path)
        self._workdir_card.set_is_git(True)
        self._empty_hint.setVisible(False)
        self._mount_section(self._repo_info, self._repo_info.root, worktree_path, project, self._branches)

    def _on_workdir_restored(self, path: str):
        """工作目录被外部删除后回退（不重建工作树）"""
        self._leave_turns()
        if self._save_workdir(path) and self._workdir_card is not None:
            self._workdir_card.set_workdir(path)

    def refresh_style(self):
        """主题刷新：重建整页（内联样式在构造时写死）"""
        Colors.refresh()
        self._title.setStyleSheet(self._title_qss())
        self._sync_workspaces()
        self._apply_plugin_icon()
        self._empty_hint.setStyleSheet(
            f"background: transparent; color: {Colors.TEXT_MUTED};"
            f" {get_font_family_css()} {font_size_css(13)} padding: 24px;"
        )
        self._rebuild()

    def refresh(self):
        """外部刷新入口（与 refresh_data 同义）"""
        self.refresh_data()

    def refresh_from_db(self):
        """强制从 DB 重读工作目录后刷新"""
        self._instance_workdir.pop(self._current_project, None)
        self.refresh_data()
