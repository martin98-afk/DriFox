"""项目切换、导入导出、工作树与临时目录管理。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger
from PyQt5.QtCore import Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QColor, QDesktopServices
from PyQt5.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout

from ... import window_registry
from ...dependencies import base_events, base_paths, base_state, event_bus
from ...qt.controls import BodyLabel, CaptionLabel, PushButton
from ...qt.dialogs import MaskDialogBase
from ...qt.info_bar import InfoBar
from ...utils.appearance import get_font_family_css, get_icon
from ...utils.design_tokens import Colors, font_size_css
from ..tab_manager_window import TabManagerWindow
from .session_support import _bottom_notice, _edit_session
from .window_host import ConversationHost


def _refresh_project_icon(window, project: str) -> None:
    from ..tab_manager_window import _update_tab_icon

    enabled = getattr(window.cfg, "enable_tab_manager", None)
    if not enabled or not enabled.value:
        return
    tabs = TabManagerWindow.get_instance()
    if tabs is None:
        return
    try:
        index = getattr(tabs, "_window_to_index", {}).get(id(window), -1)
        if not isinstance(index, int) or not 0 <= index < len(tabs._windows) or tabs._windows[index] is not window:
            index = tabs._windows.index(window)
        _update_tab_icon(index, project)
    except (ValueError, RuntimeError, AttributeError):
        return  # 切换项目时窗口已关闭或还没挂载。


def _project_history_ready(window) -> bool:
    if window.history_manager:
        return True
    InfoBar.warning(
        title="", content="历史管理器不可用", duration=2000, parent=TabManagerWindow.get_instance() or window.window()
    )
    return False


class _ProjectUrlImportThread(QThread):
    """后台线程：从 URL 下载 .drifox_project 项目压缩包，避免 UI 冻结。

    finished 信号携带 (file_path, error)，二者有且仅有一个非空。
    """

    finished = pyqtSignal(str, str)

    def __init__(self, url: str):
        super().__init__()
        self._url = url
        self.download_path = None

    def run(self):
        try:
            from ...dependencies import project_transfer

            self.download_path = project_transfer.download(self._url)
            self.finished.emit(str(self.download_path), "")
        except Exception as e:
            self.finished.emit("", str(e))


def _file_export_notice(skipped):
    if not skipped:
        return ""
    return "项目包未包含全部文件（" + "，".join(f"{reason} × {count}" for reason, count in skipped.items()) + "）"


class _ProjectExportThread(QThread):
    """后台线程：导出项目为 .drifox_project 压缩包，避免大项目 UI 冻结。

    exportDone 信号携带文件路径、错误和跳过文件的原因统计。
    """

    exportDone = pyqtSignal(str, str, object)

    def __init__(self, history_manager, project_name: str, root_dir: str, output_path: str = ""):
        super().__init__()
        self._hm = history_manager
        self._project_name = project_name
        self._root_dir = root_dir
        self._output_path = output_path

    def run(self):
        try:
            result = self._hm.export_project_archive(
                self._project_name, self._root_dir, self._output_path, with_summary=True
            )
            if result:
                self.exportDone.emit(result["path"], "", result.get("skipped_files"))
            else:
                self.exportDone.emit("", f"项目「{self._project_name}」无会话或导出异常", None)
        except Exception as e:
            self.exportDone.emit("", str(e), None)


class _ProjectImportOptionDialog(MaskDialogBase):
    """项目导入选项弹框 — 与 ImportOptionDialog 一致的 MaskDialogBase 风格

    提供：📁 从文件导入 / 🔗 从URL导入
    """

    fileImportRequested = pyqtSignal()
    urlImportRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_ui()

    def _init_ui(self):
        Colors.refresh()
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self.setClosableOnMaskClicked(True)
        self.setDraggable(True)
        self.setMaskColor(QColor(0, 0, 0, 76))

        self.widget.setObjectName("projectImportDialogWidget")
        self.widget.setStyleSheet(f"""
            #projectImportDialogWidget {{
                background-color: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
            }}
        """)

        layout = QVBoxLayout(self.widget)
        layout.setContentsMargins(24, 24, 24, 20)
        layout.setSpacing(12)

        # 标题
        title_label = BodyLabel("📦 导入项目", self.widget)
        title_label.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; {get_font_family_css()} {font_size_css(16)}"
        )
        layout.addWidget(title_label)

        # 从文件导入
        btn_style = f"""
            QPushButton {{
                background-color: {Colors.CARD_BG.format(alpha=180)};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
                padding: 8px 16px;
                text-align: left;
                {get_font_family_css()} {font_size_css(14)}
            }}
            QPushButton:hover {{
                background-color: {Colors.HOVER_BG};
                border-color: {Colors.INFO};
            }}
        """

        file_btn = QPushButton(get_icon("folder"), "从文件导入", self.widget)
        file_btn.setCursor(Qt.PointingHandCursor)
        file_btn.setFixedHeight(56)
        file_btn.setStyleSheet(btn_style)
        file_btn.clicked.connect(lambda: self._on_choose("file"))
        layout.addWidget(file_btn)

        file_hint = CaptionLabel("选择本地的 .drifox_project 项目压缩包", self.widget)
        file_hint.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(10)}; padding-left: 4px;"
        )
        layout.addWidget(file_hint)

        # 从URL导入
        url_btn = QPushButton(get_icon("link"), "从URL导入", self.widget)
        url_btn.setCursor(Qt.PointingHandCursor)
        url_btn.setFixedHeight(56)
        url_btn.setStyleSheet(btn_style)
        url_btn.clicked.connect(lambda: self._on_choose("url"))
        layout.addWidget(url_btn)

        url_hint = CaptionLabel("输入项目压缩包的分享链接", self.widget)
        url_hint.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(10)}; padding-left: 4px;"
        )
        layout.addWidget(url_hint)

        layout.addStretch()

        # 取消按钮
        cancel_btn = PushButton("取消", self.widget)
        cancel_btn.setStyleSheet(f"""
            PushButton {{
                background-color: {Colors.CARD_BG.format(alpha=180)};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 6px;
                padding: 4px 20px;
                {font_size_css(12)}
            }}
            PushButton:hover {{
                background-color: {Colors.HOVER_BG};
                border-color: {Colors.BORDER_ACCENT};
            }}
        """)
        cancel_btn.clicked.connect(self.close)
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        self.widget.setFixedSize(400, 340)
        self._center_widget()

    def _center_widget(self):
        x = max(0, (self.width() - self.widget.width()) // 2)
        y = max(0, (self.height() - self.widget.height()) // 2)
        self.widget.move(x, y)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._center_widget()

    def _on_choose(self, choice: str):
        self.close()
        if choice == "file":
            self.fileImportRequested.emit()
        else:
            self.urlImportRequested.emit()


class ProjectMixin(ConversationHost):
    def _toggle_project_menu(self):
        """标题栏项目胶囊：向下弹出项目菜单（与新建会话页同一浮层，不弹历史面板）。"""
        tray = self.__dict__.get("_project_tray")
        chip = self.__dict__.get("_project_avatar")
        if tray is None or chip is None:
            return
        tray.refresh(self._current_project, self._is_temp_scope)
        tray._open_menu_at(chip)

    def _refresh_branch_widget_style(self, *, notify_entries=True):
        """刷新分支标签的样式（兼容 _BranchChip 与传统 PushButton）。

        极简化：_branch_widget 现在是 _BranchChip（QFrame + git 分支线稿 icon + 文字），
        由其自身 _apply_style() 统一管样式；主程序只需转发调用。
        """
        bw = getattr(self, "_branch_widget", None)
        # 托盘插件条目（独立工作树开关等）跟随主题重刷：不依赖分支标签是否装配
        tray = self.__dict__.get("_composer_tray")
        if notify_entries and tray is not None:
            tray.notify_entries_refresh()
        if bw is None:
            return
        if hasattr(bw, "refresh_style"):
            bw.refresh_style()
            return
        # 兜底：传统 PushButton 路径
        Colors.refresh()
        bw.setStyleSheet(f"""
            #_branchWidget {{
                background: transparent;
                border: none;
                color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()}
                {font_size_css(12)};
                padding: 2px 6px 2px 2px;
            }}
            #_branchWidget:hover {{
                background: {Colors.HOVER_BG};
                border-radius: 4px;
                color: {Colors.TEXT_PRIMARY};
            }}
        """)

    def _refresh_project_branch_style(self):
        """刷新项目+分支组合控件的整体样式（极简：仅容器，hover 由子元素各自处理）

        极简化：移除容器级 hover 底色（避免与 avatar / branch_widget 各自的 hover 嵌套双层）。
        avatar 点击 = 切项目，branch 点击 = 打开工作树页，语义不同，必须各自独立 hover。
        """
        Colors.refresh()
        # 容器 — 仅保留透明占位（占 layout 宽度，无视觉装饰）
        # 批2：样式串缓存守卫（重复刷新链——build 期与 _build_new_window 复制后
        # 各调一次本方法，串未变时跳过 setStyleSheet）
        container_sheet = """
            QFrame#projectBranchContainer {
                background: transparent;
                border: none;
            }
        """
        if getattr(self, "_last_pb_container_sheet", None) != container_sheet:
            self._last_pb_container_sheet = container_sheet
            self._project_branch_container.setStyleSheet(container_sheet)
        # 项目标签 — 面包屑第一级（粗体 + 项目专属色）
        # 临时对话页：隐藏整个「项目 icon + 项目名 + 分支 chip」容器（tmp 目录无项目语义，
        # 后续任何刷新路径进入本函数都不得重显）
        if tray := self.__dict__.get("_project_tray"):
            tray.refresh(self._current_project, self._is_temp_scope)
        if self.__dict__.get("_is_temp_scope", False):
            container = getattr(self, "_project_branch_container", None)
            if container is not None:
                container.setVisible(False)
            return
        label_sheet = f"""
            QLabel {{
                color: {Colors.TEXT_PRIMARY};
                {get_font_family_css()}
                {font_size_css(13)}
                font-weight: 500;
                padding: 0px 2px 0px 2px;
                background: transparent;
                border: none;
                border-radius: 4px;
            }}
        """
        if getattr(self, "_last_pb_label_sheet", None) != label_sheet:
            self._last_pb_label_sheet = label_sheet
            self._project_label.setStyleSheet(label_sheet)
        # 已挂载的项目托盘在 refresh 内通知插件，独立刷新分支按钮时才需要补发。
        self._refresh_branch_widget_style(notify_entries=tray is None)

    # ── 工作树门面：实现体在 plugins/worktree-manager/ui/service.py（WorktreeService）──
    # 插件缺失时 no-op / 返回空串：无分支标签、无自动切换，会话功能不受影响。

    @staticmethod
    def _worktree_service():
        from ...ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance().get_service("service.worktree-manager:worktree")

    def _update_branch(self, *, after_turn=False, workspace_roots=None):
        """门面：刷新分支标签（实现在 WorktreeService.update_branch）

        可能在 QTimer.singleShot 回调里被调用（轮次结束校准），窗口已销毁时直接返回。
        """
        if getattr(self, "_is_destroyed", False):
            return
        svc = self._worktree_service()
        if svc is not None:
            if workspace_roots is not None:
                try:
                    svc.update_branch(self, workspace_roots=workspace_roots)
                    return
                except TypeError as exc:
                    if "workspace_roots" not in str(exc):
                        raise
            if after_turn:
                try:
                    svc.update_branch(self, after_turn=True)
                    return
                except TypeError as exc:
                    if "after_turn" not in str(exc):
                        raise
            svc.update_branch(self)

    def _copy_branch_from(self, source):
        """门面：复制窗口继承分支标签状态（实现在 WorktreeService.copy_branch_state）"""
        svc = self._worktree_service()
        if svc is not None:
            svc.copy_branch_state(self, source)

    def _get_current_worktree_path(self) -> str:
        """门面：当前 worktree 路径（空串=不在；实现在 WorktreeService）"""
        # 临时对话页无工作树关联：不短路会按 _current_workdir[project] 探测到
        # 项目的 worktree，写进会话 metadata 后后台会话 workdir 串回项目工作树
        if self.__dict__.get("_is_temp_scope", False):
            return ""
        svc = self._worktree_service()
        result = svc.get_current_worktree_path(self) if svc is not None else ""
        # [PERF-close] 回写窗口级已知值，供关窗保存免探测复用
        self._last_known_worktree = result
        return result

    def _switch_to_worktree(self, worktree_path: str):
        """门面：切换 worktree（实现在 WorktreeService.switch_to_worktree）"""
        svc = self._worktree_service()
        if svc is not None:
            svc.switch_to_worktree(self, worktree_path)

    def _restore_main_repo(self):
        """门面：回主仓库（实现在 WorktreeService.restore_main_repo）"""
        svc = self._worktree_service()
        if svc is not None:
            svc.restore_main_repo(self)

    def _display_project_workdir(self) -> str:
        """Pure window projection for rendering; authoritative callers keep their resolver."""
        state = self.__dict__
        if state.get("_is_temp_scope", False):
            return str(state.get("_projected_temp_workdir") or "")
        project = state.get("_current_project", "")
        return str((state.get("_current_workdir") or {}).get(project) or "")

    def _resolve_project_workdir(self) -> Optional[str]:
        """解析当前项目的工作目录（多窗口隔离：实例缓存 → DB → tool_resources）"""
        # 临时对话页：tmp 目录不入实例缓存/DB，三级链会在 DB 层错拿源项目目录，
        # 直接返回 tool_resources 当前工作目录（= tmp-sessions/{window_id}）
        if self.__dict__.get("_is_temp_scope", False):
            if projected := self.__dict__.get("_projected_temp_workdir"):
                return projected
            if self.backend and self.backend.tool_resources:
                wd = self.backend.tool_resources.get_workdir()
                if wd:
                    return str(wd)
            return None
        workdir = self._current_workdir.get(self._current_project)
        if not workdir and self.backend and self.backend.memory_manager:
            workdir = self.backend.memory_manager.get_working_directory(self._current_project)
        if not workdir and self.backend and self.backend.tool_resources:
            workdir = self.backend.tool_resources.get_workdir()
        return str(workdir) if workdir else None

    def _open_project_selector_panel(self):
        """打开历史会话插件卡并展开项目选择面板（命令入口）

        项目选择卡片已迁入 history-manager 插件：宿主只负责「确保卡片可见」，
        面板数据装配与展开由插件服务 ``open_project_selector`` 完成。
        """
        tm = TabManagerWindow.get_instance()
        svc = self._history_service()
        # 历史页可能同时存在两份（侧栏嵌入页 + 左侧浮动卡页），svc.page 只是
        # 首个存活页（可能恰是隐藏的嵌入页）。判断是否已显示要按「任一可见页」，
        # 否则会对已显示的浮动卡再走 open_workbench_history（toggle 语义）把它关掉。
        visible = None
        if svc is not None:
            if hasattr(svc, "visible_page"):
                visible = svc.visible_page()
            else:
                page = getattr(svc, "page", None)
                visible = page if page is not None and page.isVisible() else None
        if visible is None and tm is not None:
            # 没有可见的历史列表 → 走浮动卡显示通道打开（仅此刻才该调）
            tm.open_workbench_history()
            svc = self._history_service()
        if svc is not None and hasattr(svc, "open_project_selector"):
            svc.open_project_selector()

    def _collapse_project_selector_panel(self):
        """收起插件的项目选择面板（切项目 / 归档项目完成后调用）"""
        svc = self._history_service()
        if svc is not None and hasattr(svc, "collapse_project_selector"):
            svc.collapse_project_selector()

    def _history_page_follow_window_project(self):
        """历史页项目过滤器跟随当前窗口项目（新建项目后驱动）

        页面若仍过滤旧项目，新建项目后列表停留在旧项目会话；重置为
        「跟随活跃窗口项目」后列表即显示新项目（插件未加载时静默跳过）。
        """
        svc = self._history_service()
        page = svc.page if svc is not None else None
        if page is not None and hasattr(page, "follow_window_project"):
            page.follow_window_project()

    def _build_project_meta_map(self, projects: List[str]) -> Dict[str, Dict[str, int]]:
        """构建项目元数据映射 {项目名: {"sessions": N, "worktrees": N}}

        会话数使用 session_store.get_session_counts()（COUNT DISTINCT session_id 去重）；
        worktrees 为「该项目 workspace 下登记的 git worktree 数」（0 或 1 表示是否已设工作目录）。
        """
        meta_map: Dict[str, Dict[str, int]] = {p: {"sessions": 0, "worktrees": 0} for p in projects}
        try:
            directory = getattr(self.backend, "project_directory", None)
            if callable(directory):
                return {name: {"sessions": row["sessions"], "worktrees": row["worktrees"]}
                        for name, row in directory(projects).items()}
            # 会话数（SQL COUNT DISTINCT session_id 去重统计）
            if self.backend and self.backend.session_store:
                session_counts = self.backend.session_store.get_session_counts()
                for p, c in session_counts.items():
                    if p in meta_map:
                        meta_map[p]["sessions"] = c
            # 工作目录：有工作目录即记 1
            if self.backend and self.backend.memory_manager:
                for p in projects:
                    if self.backend.memory_manager.get_working_directory(p):
                        meta_map[p]["worktrees"] = 1
        except Exception as e:
            logger.warning(f"[MainWidget] 获取项目元数据异常: {e}")
        return meta_map

    def _build_project_root_dir_map(self, projects: List[str]) -> Dict[str, str]:
        """构建项目根目录映射 {项目名: 根目录路径}（未设置的项目不会出现）

        根目录取 project_workdir 表记录的主工作区。
        若 DB 中无根目录但实例缓存有临时工作目录，也一并返回。
        """
        root_dir_map: Dict[str, str] = {}
        try:
            directory = getattr(self.backend, "project_directory", None)
            if callable(directory):
                root_dir_map.update({name: row["root_dir"] for name, row in directory(projects).items()
                                     if row["root_dir"]})
            elif self.backend and self.backend.memory_manager:
                for p in projects:
                    wd = self.backend.memory_manager.get_working_directory(p)
                    if wd:
                        root_dir_map[p] = wd
            # 补充实例缓存中的临时工作目录（未持久化到 DB）
            if hasattr(self, "_current_workdir") and self._current_workdir:
                for p, wd in self._current_workdir.items():
                    if wd and p not in root_dir_map:
                        root_dir_map[p] = wd
        except Exception as e:
            logger.warning(f"[MainWidget] 获取项目根目录异常: {e}")
        return root_dir_map

    def _notify_shared_project_receivers(self, previous, project, group):
        for view in window_registry.alive_window_instances():
            if view is self:
                continue
            state = view.__dict__
            if (state.get("_is_destroyed") or state.get("_is_temp_scope") or not state.get("_team_agent_name")
                    or state.get("_current_project") != previous
                    or (state.get("_team_run_id") or "") != group["run"]
                    or (not group["run"] and (state.get("_team_name") or "default") != group["team"])):
                continue
            view._receive_shared_project(previous, project, group)

    def _receive_shared_project(self, previous, project, group):
        sid = self._current_session_id
        submit = getattr(self.backend, "apply_shared_project_async", None)
        if not sid or not callable(submit):
            return

        def settled(projection, error):
            if (error is not None or not projection or self.__dict__.get("_is_destroyed")
                    or self._current_session_id != sid or self._current_project != previous):
                return
            workdir = projection["workdir"]
            self._current_project = project
            self._current_workdir[project] = workdir
            self._last_synced_wd_key = (project, workdir)
            self._project_label.setText(project)
            self._rerender_welcome_card(context_only=True)
            self._update_branch(workspace_roots=projection["workspace_roots"])
            self._push_workbench_project(project, workdir)
            self._publish_project_changed(project, workdir)
            if self._history_popup_card is not None:
                self._history_popup_card.set_current_project(project)
                self._notify_history_data_changed()
            _refresh_project_icon(self, project)

        submit(sid, previous, project, group, settled)

    def _apply_team_project(self, project: str):
        """团队级项目同步接收方：应用同团队其他成员广播的项目切换

        复用 _on_project_selected 的公共段（_current_project / backend /
        tool_resources / _project_label / 分支样式 / 记忆卡片 / 历史面板 /
        Tab 图标），但跳过：
        - _create_new_session()（避免连环新建会话）
        - cfg.current_project 全局写入（全局默认项目仅由发送方写，现写 app_state）
        - 收起项目选择面板（仅针对发送方；接收方保持自己的面板状态）
        """
        if getattr(self, "_is_destroyed", False):
            return
        if self._current_project == project:
            return
        self._current_project = project
        if self.backend:
            self.backend.current_project = project
            if self.backend.tool_resources:
                self.backend.tool_resources.set_current_project(project)
        if getattr(self, "_project_label", None):
            self._project_label.setText(project)
        self._refresh_project_branch_style()
        self._update_branch()
        # 刷新记忆卡片（与 _on_project_selected 一致的 workdir 预计算）
        workdir = self._current_workdir.get(project)
        if workdir is None and self.backend and self.backend.memory_manager:
            workdir = self.backend.memory_manager.get_working_directory(project)
            if workdir:
                self._current_workdir[project] = workdir
        self._sync_working_directory()
        # 刷新历史面板（切换项目过滤）
        if getattr(self, "_history_popup_card", None):
            self._history_popup_card.set_current_project(project)
            self._notify_history_data_changed()
        # Tab 模式下同步更新 Tab 图标
        _refresh_project_icon(self, project)

    def _broadcast_team_project(self, project: str, prev_project: str = None):
        """团队内项目切换广播：写团队级 project + 同团队其他成员同步应用

        防循环（风险点 1）：仅遍历其他窗口（不含发送方），且接收方
        _apply_team_project 内部有「值相等直接跳过」防御。
        按团队过滤（风险点 3）：仅 _team_agent_name 非空、is_team_member、
        且同 _team_run_id/_team_name（同一次团队运行）的窗口才应用，
        不同团队互不影响，非团队成员不受影响。
        P2-B（Bug A）：接收方当前项目必须与发送方切换前项目一致才应用广播，
        防止 A 项目团队切项目误广播到 B 项目窗口。
        #5a-fix Plan C：写入按 run_id 粒度的 projects_by_run_id[run_id]，
        与 tab_panel 团队框分组维度对齐，避免多团队并存时互相覆盖。
        """
        if not getattr(self, "_team_agent_name", ""):
            return
        # 临时对话页：禁团队模式，工作目录不参与团队广播（避免 tmp 目录串台普通窗口）
        if self.__dict__.get("_is_temp_scope", False):
            return
        from ...dependencies import teams

        tm_mgr = teams()
        # 发送方切换前项目兜底：未显式传入时用当前 _current_project
        if prev_project is None:
            prev_project = getattr(self, "_current_project", "")
        # 写团队级统一项目：按 run_id 粒度（team.json["projects_by_run_id"][run_id]），
        # team_name 仅用于定位 team.json 路径（默认 DEFAULT_TEAM）
        run_id = getattr(self, "_team_run_id", "") or ""
        team_name = getattr(self, "_team_name", "") or tm_mgr.DEFAULT_TEAM
        if run_id:
            tm_mgr.set_project_for_run_id(project, run_id, team_name=team_name)
        else:
            # 兜底：老窗口无 run_id 时回退到 team_name 粒度接口
            tm_mgr.set_team_project(project, team_name=team_name)
        # 本窗口团队 key：run_id 优先（同一次 /team --load 共享），回退团队名
        my_key = getattr(self, "_team_run_id", "") or getattr(self, "_team_name", "") or tm_mgr.DEFAULT_TEAM
        for win in window_registry.alive_window_instances():
            if win is self or getattr(win, "_is_destroyed", False):
                continue
            if not getattr(win, "_team_agent_name", ""):
                continue
            try:
                if not tm_mgr.is_team_member(win._window_id):
                    continue
            except Exception:
                continue
            win_key = getattr(win, "_team_run_id", "") or getattr(win, "_team_name", "") or tm_mgr.DEFAULT_TEAM
            if win_key != my_key:
                continue
            # P2-B：仅当接收方当前项目与发送方切换前项目一致时才应用广播，
            # 防止 A 项目团队切项目误广播到 B 项目窗口（Bug A）
            if getattr(win, "_current_project", "") != prev_project:
                continue
            try:
                win._apply_team_project(project)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[TeamProject] 同步项目到窗口失败: {e}")

    def _apply_team_workdir(self, workdir: str):
        """团队级统一工作目录/工作树接收方：应用同团队其他成员广播的 workdir 切换

        与 _apply_team_project 同语义：只同步「实例缓存 + tool_resources +
        记忆卡片实例缓存 + 分支标签」，不写 DB（DB 由发送方负责）、不触发
        新广播（防循环）、值相等直接跳过（幂等）。
        workdir 为空 = 发送方清除了工作目录，本地回退临时工作目录兜底。
        """
        if getattr(self, "_is_destroyed", False):
            return
        # 临时对话页：不接收团队工作目录广播（tmp 目录不可被覆盖）
        if self.__dict__.get("_is_temp_scope", False):
            return
        project = self._current_project
        if workdir:
            if self._current_workdir.get(project) == workdir:
                return
            self._current_workdir[project] = workdir
            resolved = workdir
        else:
            self._current_workdir.pop(project, None)
            resolved = self._ensure_temp_workdir(project) or None
        if self.backend and self.backend.tool_resources:
            self.backend.tool_resources.set_workdir(resolved or None)
        self._update_branch()
        logger.info(f"[TeamWorkdir] 窗口 {self._window_id} 已应用团队工作目录: {resolved or 'cleared'}")

    def _broadcast_team_workdir(self, workdir: str):
        """团队内工作目录/工作树切换广播：写团队级 workdir + 同团队其他成员同步应用

        触发点：_on_working_dir_changed / _switch_to_worktree / _restore_main_repo，
        任一成员切换工作目录或 git worktree 时全员同步（统一工作树）。
        防循环：仅遍历其他窗口（不含发送方），接收方 _apply_team_workdir 不广播。
        按团队过滤：仅 _team_agent_name 非空、is_team_member、且同
        _team_run_id/_team_name（同一次团队运行）的窗口才应用。
        """
        if not getattr(self, "_team_agent_name", ""):
            return
        from ...dependencies import teams

        tm_mgr = teams()
        # 写团队级统一工作目录/工作树：按 run_id 粒度（workdirs_by_run_id），
        # 避免顶层单槽残留值串台到后续新团队的其他项目（标签页 workdir 错配根因）
        tm_mgr.set_team_workdir(workdir or "", run_id=getattr(self, "_team_run_id", ""))
        # 本窗口团队 key：run_id 优先（同一次 /team --load 共享），回退团队名
        my_key = getattr(self, "_team_run_id", "") or getattr(self, "_team_name", "") or tm_mgr.DEFAULT_TEAM
        for win in window_registry.alive_window_instances():
            if win is self or getattr(win, "_is_destroyed", False):
                continue
            # P2-B 对称校验：接收方当前项目必须与发送方一致才应用广播，
            # 防止工作目录广播串台到不同项目的窗口（_broadcast_team_project 同款防御）
            if getattr(win, "_current_project", "") != self._current_project:
                continue
            if not getattr(win, "_team_agent_name", ""):
                continue
            try:
                if not tm_mgr.is_team_member(win._window_id):
                    continue
            except Exception:
                continue
            win_key = getattr(win, "_team_run_id", "") or getattr(win, "_team_name", "") or tm_mgr.DEFAULT_TEAM
            if win_key != my_key:
                continue
            try:
                win._apply_team_workdir(workdir)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[TeamWorkdir] 同步工作目录到窗口失败: {e}")

    def _on_project_selected(self, project: str):
        """切换到选中的项目"""
        # 团队 run 随新建请求送往执行端，由原成员归属复核后写共享项目。
        if callable(getattr(self.backend, "bind_ui_session_async", None)):
            tm = TabManagerWindow.get_instance()
            if tm is not None and tm.get_current_window() is self:
                self._collapse_project_selector_panel()
                return tm.enter_new_chat(project=project, interactive=True)
        # 切项目 = 普通项目会话：先退出临时态（对齐 _select_welcome_project），
        # 否则新建会话继承临时态，项目抽屉仍显示「临时会话」。
        if getattr(self, "_is_temp_scope", False):
            self.set_temp_scope(False)
        # 🆕 流式保护：当前标签页流式输出时，选择其他项目改开新标签页
        # （新项目·新会话），不污染当前流式对话的项目归属、不强行停流。
        if self._is_streaming:
            tm = TabManagerWindow.get_instance()
            if tm is not None:
                new = tm.spawn_tab(self, new_session=True, project=project)
                if new is not None:
                    self._collapse_project_selector_panel()
                    return
            # 降级原行为
        # P2-B：捕获切换前项目，供团队广播校验接收方一致性
        prev_project = self._current_project
        self._current_project = project
        self.backend.current_project = project
        self._project_label.setText(project)
        self._refresh_project_branch_style()
        self._update_branch()
        # 保存上次状态（默认项目存 app_state.json，不入系统配置）
        base_state.set("current_project", project)
        # 更新 tool_resources 的当前项目
        if self.backend and self.backend.tool_resources:
            self.backend.tool_resources.set_current_project(project)
        # 旧同步入口会先更新项目投影再绑定新会话，暂缓欢迎插件的正文刷新。
        self._welcome_project_switch_pending = True
        try:
            self._sync_working_directory()
        finally:
            self._welcome_project_switch_pending = False
        # 刷新历史面板（切换项目过滤）
        if self._history_popup_card is not None:
            self._history_popup_card.set_current_project(project)
        # 新会话绑定后统一通知历史和欢迎页，避免用新项目、旧会话预渲染一次插件。
        self._create_new_session(close_history=True, project_switch=True)
        # 收起插件内的项目选择面板
        self._collapse_project_selector_panel()

        # 团队模式：一人改项目全员同步（写团队 project + 广播同团队其他窗口）。
        # ★ 必须在 Tab 图标更新之前执行：广播先写入团队级 project，发送方自身的
        # _update_tab_icon 团队分支才能读到新值（否则 header 显示旧团队项目——
        # review #11 问题 1：发送方 header 图标滞后）
        self._broadcast_team_project(project, prev_project)

        # Tab 模式下同步更新 Tab 图标
        _refresh_project_icon(self, project)

    def _on_header_new_project(self, name: str = ""):
        """新建/搜索项目（历史插件面板工具条输入框 + 回车 / + 按钮触发）

        行为：
        1. 如果输入内容完全匹配某个已有项目 → 切换到该项目
        2. 如果输入内容为空 → 不做任何操作
        3. 否则 → 创建新项目
        """
        name = (name or "").strip()
        if not name:
            return

        # 检查是否完全匹配某个已有项目
        projects = self.history_manager.get_projects() if self.history_manager else []
        matching = [p for p in projects if p.lower() == name.lower()]
        if matching:
            # 匹配到已有项目 → 直接切换
            self._on_project_selected(matching[0])
            return

        # 无匹配 → 创建新项目
        self._on_new_project_created(name)

    def _on_new_project_created(self, project: str, root_dir: str = ""):
        """新建项目后

        Args:
            root_dir: 指定的项目根目录（拖拽/选择文件夹建项目时传入）。
                      传入时直接绑定该目录为工作目录，不再创建默认项目文件夹
                      （~/.drifox/workspaces/<project>/），AGENTS.md 等文件
                      写入指定路径而非默认路径。
        """
        # 新建项目 = 普通项目会话：先退出临时态（对齐 _on_project_selected）
        if getattr(self, "_is_temp_scope", False):
            self.set_temp_scope(False)
        # 🆕 流式保护：当前标签页流式输出时，新建项目改开新标签页
        # （新项目·新会话），不污染当前流式对话的项目归属、不强行停流。
        # 项目上下文（_current_project / backend / tool_resources / 工作目录）
        # 只落到新窗口，当前流式窗口保持旧项目（对齐 _on_project_selected 的
        # 流式保护写法；修复前此处直接改 self 项目，新建项目会把原 tab 的
        # 项目偷偷切走，流式输出的项目归属与工具写入全部错位）。
        if self._is_streaming:
            tm = TabManagerWindow.get_instance()
            if tm is not None:
                new = tm.spawn_tab(self, new_session=True, project=project)
                if new is not None:
                    # 在新窗口上补齐「新建项目」的上下文注册（不碰当前流式窗口）：
                    # 根目录预置 → 工作目录同步（含临时目录创建 + DB 注册）→
                    # 团队广播（发送方保持旧项目，同团队同旧项目的成员窗口跟随。
                    # _broadcast_team_project 跳过发送方，接收方须在旧项目才应用）
                    try:
                        if root_dir:
                            new._current_workdir[project] = root_dir
                            if new.backend and new.backend.memory_manager:
                                new.backend.memory_manager.set_working_directory(project, root_dir)
                        new._sync_working_directory()
                        self._broadcast_team_project(project, self._current_project)
                    except Exception as e:
                        logger.warning(f"[NewProject] 流式下新标签页项目上下文注册失败: {e}")
                    self._collapse_project_selector_panel()
                    self._history_page_follow_window_project()
                    return
            # TabManagerWindow 未就绪则降级原行为（原地切项目）
        # P2-B：捕获切换前项目，供团队广播校验接收方一致性
        prev_project = self._current_project
        self._current_project = project
        self.backend.current_project = project
        self._project_label.setText(project)
        self._refresh_project_branch_style()
        self._update_branch()
        # 同步当前项目到 tool_resources
        if self.backend and self.backend.tool_resources:
            self.backend.tool_resources.set_current_project(project)
        # 保存上次状态
        base_state.set("current_project", project)
        # 🐛 修复：切换项目时无条件同步工作目录，
        # 否则 tool_resources.get_workdir() 残留旧项目 → PreUserMessage hook 的
        # 项目上下文显示旧项目根目录。
        # 指定了项目根目录：先预置实例缓存 + 写 DB，_sync_working_directory 直接
        # 使用该路径，不再走 _ensure_temp_workdir 创建默认项目文件夹；
        # 同时确保团队广播时其他窗口从 DB 也能读到正确路径（不会回退默认目录）。
        if root_dir:
            self._current_workdir[project] = root_dir
            if self.backend and self.backend.memory_manager:
                self.backend.memory_manager.set_working_directory(project, root_dir)
        self._welcome_project_switch_pending = True
        try:
            self._sync_working_directory()
        finally:
            self._welcome_project_switch_pending = False
        # 刷新历史面板（history 服务未就绪时为 None，守卫后继续后续流程）
        if (history := self._history_service()) is not None:
            history.refresh()
        # 创建项目后也会切入新项目，沿用相同的首页和历史刷新时序。
        self._create_new_session(close_history=True, project_switch=True)
        # 收起插件内的项目选择面板
        self._collapse_project_selector_panel()
        # 历史页项目过滤器跟随新项目（否则仍过滤旧项目，列表停留在旧项目会话）
        self._history_page_follow_window_project()

        # 团队模式：一人改项目全员同步（新建项目也是团队级项目切换）
        self._broadcast_team_project(project, prev_project)

        # Tab 模式下同步更新 Tab 图标（与 _on_project_selected 对齐：
        # 新建项目后必须显式刷新，否则依赖 windowTitleChanged 间接触发，
        # 标题未变化时图标停留在旧项目）
        _refresh_project_icon(self, project)

    def _on_project_renamed(self, old_name: str, new_name: str, root: str = ""):
        """同步活跃窗口中的项目上下文，避免后续保存沿用旧项目名。"""
        from ... import window_registry

        if old_name != new_name and base_state.get("current_project", "") == old_name:
            base_state.set("current_project", new_name)
        for win in window_registry.alive_window_instances():
            if getattr(win, "_is_destroyed", False):
                continue
            workdirs = getattr(win, "_current_workdir", None)
            if isinstance(workdirs, dict):
                previous = workdirs.pop(old_name, "")
                if root or previous:
                    workdirs[new_name] = root or previous

            backend = getattr(win, "backend", None)
            manager = getattr(backend, "session_manager", None)
            if manager is not None:
                # 后台会话也可能再次保存，避免它们把旧项目名写回数据库。
                for session in manager.get_all_sessions():
                    if (session.originating_project or session.metadata.get("project")) != old_name:
                        continue
                    session.originating_project = new_name
                    session.metadata["project"] = new_name
                    if root and not session.is_temp and not session.metadata.get("worktree_path"):
                        session.metadata["workdir"] = root
                    _edit_session(win, session, "location", project=new_name, workdir=session.metadata.get("workdir"))

            if getattr(win, "_current_project", None) != old_name:
                continue
            win._current_project = new_name
            if backend:
                backend.current_project = new_name
                if backend.tool_resources:
                    backend.tool_resources.set_current_project(new_name)
            label = getattr(win, "_project_label", None)
            if label is not None:
                label.setText(new_name)
            win._last_synced_wd_key = None
            win._sync_working_directory()
            win._refresh_project_branch_style()
            win._update_branch()
            win._notify_history_data_changed()

            run_id = getattr(win, "_team_run_id", "") or ""
            if run_id:
                try:
                    from ...dependencies import teams

                    team = teams()
                    team.set_project_for_run_id(new_name, run_id, team_name=win._team_name or team.DEFAULT_TEAM)
                    if root:
                        team.set_team_workdir(root, run_id=run_id)
                except Exception as e:
                    logger.warning(f"[ProjectRename] 团队项目同步失败: {e}")

            _refresh_project_icon(win, new_name)

    def _on_archive_project(self, project_name: str):
        """归档项目处理（归档写盘/删库转后台线程，完成后回主线程切项目与刷新）"""
        if not self.history_manager:
            return

        # 防重复点击：同一项目归档进行中时忽略再次触发
        archiving = getattr(self, "_archiving_projects", None)
        if archiving is None:
            archiving = self._archiving_projects = set()
        if project_name in archiving:
            return
        archiving.add(project_name)

        def _finish(archived_ids: list, completed: bool):
            archiving.discard(project_name)
            if getattr(self, "_is_destroyed", False):
                return
            count = len(archived_ids)
            self._drop_session_workspace_states(archived_ids)
            self._forget_archived_team_members(archived_ids)
            if not completed:
                if self._current_session_id in archived_ids:
                    self._reset_after_chat_removal()
                self._notify_history_data_changed()
                InfoBar.warning("项目归档未完成", "部分会话未归档，请稍后重试。", parent=self.window())
                return

            # 如果归档的是当前项目，切换到默认项目
            if project_name == self._current_project:
                default_project = "默认项目"
                self._current_project = default_project
                self.backend.current_project = default_project
                self._project_label.setText(default_project)
                self._refresh_project_branch_style()
                self._update_branch()
                base_state.set("current_project", default_project)
                # 同步当前项目到 tool_resources
                if self.backend and self.backend.tool_resources:
                    self.backend.tool_resources.set_current_project(default_project)
                # 归档后项目卡片保持展开（用户常在卡片内连续归档/切换）：只切
                # 项目+新建会话，不再隐藏历史卡（真切换让位仅限用户显式动作）。
                if self._current_session_id in archived_ids:
                    self._reset_after_chat_removal()
                else:
                    self._create_new_session(close_history=False)
                # 团队模式：归档当前项目切回默认项目，同样触发团队级同步
                # P2-B：prev_project = project_name（归档前项目），此时
                # _current_project 已切到默认项目，不能靠函数内兜底取值。
                self._broadcast_team_project(default_project, project_name)
                # Tab 模式下同步更新 Tab 项目图标（对齐 _on_project_selected /
                # _on_new_project_created：归档当前项目切回默认项目后必须显式刷新
                # 左侧 tab_panel 的项目 icon / 团队框 header icon，否则停留在被
                # 归档项目——团队模式下 _broadcast_team_project 只同步其他成员窗口，
                # 发送方自身的团队框 header icon 依赖此处刷新）
                _refresh_project_icon(self, default_project)
            else:
                self._notify_history_data_changed()

            # 🛡️ 归档项目后必须重置历史页的项目筛选（2026-10-15 修复）：
            # 若用户此前把筛选切到了被归档的项目 X，_project_filter_by_tab 里仍残留
            # "X"，而 X 的会话已全部归档、get_history_list("X") 恒空 → 列表永空白、
            # 折叠头仍显示已归档的 X，只能手动点「全部项目」恢复。
            # 面板保持展开（归档后用户可能继续归档/切换其他项目），仅让筛选
            # 跟随窗口项目（归档当前项目时窗口已切回默认项目）；列表由结尾
            # _refresh_project_selector 刷新，被归档项目即时消失。
            self._history_page_follow_window_project()

            # 刷新历史面板（history 服务未就绪时为 None）
            if (history := self._history_service()) is not None:
                history.refresh()

            if count > 0:
                _bottom_notice(
                    self, InfoBar.success, "归档成功", f"已归档项目「{project_name}」的 {count} 个会话", duration=3000
                )
            else:
                _bottom_notice(
                    self, InfoBar.success, "归档成功", f"已移除项目「{project_name}」（无会话）", duration=3000
                )

            # 刷新项目选择卡片的列表
            # 刷新历史插件内的项目选择面板（已归档项目应从列表消失）
            self._refresh_project_selector()

        try:
            accepted = self.history_manager.archive_project_async(project_name, on_done=_finish, report_status=True)
        except Exception:
            logger.exception("[Archive] 无法提交项目归档")
            accepted = False
        if not accepted:
            archiving.discard(project_name)
            InfoBar.warning("暂时无法归档", "请等待项目中的会话运行和保存结束。", parent=self.window())

    def _on_delete_project(self, project_name: str) -> bool:
        """永久删除项目（会话/工作目录/关联数据），并刷新界面。"""
        if not self.history_manager or not project_name:
            return False

        # 防重复点击：同一项目删除进行中时忽略再次触发
        deleting = getattr(self, "_deleting_projects", None)
        if deleting is None:
            deleting = self._deleting_projects = set()
        if project_name in deleting:
            return False
        deleting.add(project_name)
        try:
            project_ids = self.history_manager.remove_project(project_name)
        except Exception:
            logger.exception("[Archive] 删除项目失败")
            return False
        finally:
            deleting.discard(project_name)
        if project_ids is None:
            return False
        if getattr(self, "_is_destroyed", False):
            return True

        self._drop_session_workspace_states(project_ids)
        self._forget_archived_team_members(project_ids)
        # 清掉缓存的该项目工作目录，避免同名新项目沿用旧路径
        workdirs = getattr(self, "_current_workdir", None)
        if isinstance(workdirs, dict):
            workdirs.pop(project_name, None)
        try:
            from ... import window_registry

            for win in window_registry.alive_window_instances():
                workdirs = getattr(win, "_current_workdir", None)
                if isinstance(workdirs, dict):
                    workdirs.pop(project_name, None)
        except Exception:
            pass

        # 如果删除的是当前项目，切换到默认项目（同归档流程）
        if project_name == self._current_project:
            default_project = "默认项目"
            self._current_project = default_project
            self.backend.current_project = default_project
            self._project_label.setText(default_project)
            self._refresh_project_branch_style()
            self._update_branch()
            base_state.set("current_project", default_project)
            if self.backend and self.backend.tool_resources:
                self.backend.tool_resources.set_current_project(default_project)
            if self._current_session_id in project_ids:
                self._reset_after_chat_removal()
            else:
                self._create_new_session(close_history=False)
            self._broadcast_team_project(default_project, project_name)
            _refresh_project_icon(self, default_project)
        else:
            self._notify_history_data_changed()

        self._history_page_follow_window_project()
        if (history := self._history_service()) is not None:
            history.refresh()
        self._refresh_project_selector()
        _bottom_notice(self, InfoBar.success, "删除成功", f"已删除项目「{project_name}」", duration=3000)
        return True

    def _on_export_project(self, project_name: str):
        """导出项目为 .drifox_project 压缩包 — 先选方式再导出（后台线程避免 UI 冻结）"""
        if not _project_history_ready(self):
            return

        # 防止重复导出 — 注意 C++ 对象可能已被 deleteLater 销毁
        if hasattr(self, "_export_thread"):
            try:
                if self._export_thread is not None and self._export_thread.isRunning():
                    InfoBar.warning(
                        title="",
                        content="导出进行中，请稍候…",
                        duration=2000,
                        parent=TabManagerWindow.get_instance() or self.window(),
                    )
                    return
            except RuntimeError:
                # C++ 对象已被 deleteLater 销毁，清理 Python 引用后继续
                self._export_thread = None

        # 选择导出位置：默认下载目录 + 项目名，取消则不导出
        from PyQt5.QtWidgets import QFileDialog

        safe_name = "".join(ch for ch in project_name[:50] if ch not in '\\/:*?"<>|').strip() or "project"
        downloads = Path.home() / "Downloads"
        default_dir = downloads if downloads.is_dir() else Path.home()
        save_path, _ = QFileDialog.getSaveFileName(
            TabManagerWindow.get_instance() or self.window(),
            "导出项目包",
            str(default_dir / f"{safe_name}.drifox_project"),
            "DriFox 项目包 (*.drifox_project);;所有文件 (*)",
        )
        if not save_path:
            return
        if not save_path.lower().endswith(".drifox_project"):
            save_path += ".drifox_project"

        root_dir = ""
        if self.backend and self.backend.session_store:
            root_dir = self._build_project_root_dir_map([project_name]).get(project_name, "")
        self._export_thread = _ProjectExportThread(self.history_manager, project_name, root_dir, save_path)
        self._export_thread.exportDone.connect(
            lambda zp, err, skipped: self._on_project_export_done(zp, err, project_name, skipped)
        )
        self._export_thread.finished.connect(self._export_thread.deleteLater)
        self._export_thread.finished.connect(lambda: setattr(self, "_export_thread", None))
        self._export_thread.start()

    def _on_project_export_done(self, zip_path: str, error: str, project_name: str, skipped=None):
        """后台导出完成回调（主线程）"""

        if error:
            InfoBar.error(
                title="导出失败",
                content=error,
                duration=3000,
                parent=TabManagerWindow.get_instance() or self.window(),
            )
            return

        self._on_export_local(zip_path, project_name, skipped)

    def _on_export_local(self, zip_path: str, project_name: str, skipped=None):
        """导出到本地：保存到默认路径，自动打开文件夹"""
        try:
            path = Path(zip_path)
            notice = _file_export_notice(skipped)
            notify = InfoBar.warning if notice else InfoBar.success
            notify(
                title=notice,
                content=f"项目「{project_name}」已导出到 {path}",
                duration=6500 if notice else 3000,
                parent=TabManagerWindow.get_instance() or self.window(),
            )
            event_bus().publish(base_events.EV_PROJECT_EXPORTED, project=project_name, path=zip_path, url="")
            # 自动打开文件夹并选中文件
            try:
                if os.name == "nt":
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(str(path))])
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", "-R", str(path)])
                else:
                    folder = str(path.parent)
                    subprocess.Popen(["xdg-open", folder])
            except Exception as e:
                logger.warning(f"[MainWidget] 打开导出路径失败: {e}")
        except Exception as e:
            InfoBar.error(
                title="",
                content=f"导出本地失败: {e}",
                duration=3000,
                parent=TabManagerWindow.get_instance() or self.window(),
            )

    def _on_import_project(self):
        """从 .drifox_project 压缩包导入项目 — 与 ImportOptionDialog 一致风格"""
        if not _project_history_ready(self):
            return

        dialog = _ProjectImportOptionDialog(parent=self.window())
        dialog.fileImportRequested.connect(self._on_import_project_from_file)
        dialog.urlImportRequested.connect(self._on_import_project_from_url)
        dialog.exec_()

    def _on_import_project_from_file(self):
        """从文件导入项目压缩包"""
        from PyQt5.QtWidgets import QFileDialog

        files, _ = QFileDialog.getOpenFileNames(
            self,
            "导入项目",
            "",
            "DriFox 项目包 (*.drifox_project);;ZIP 文件 (*.zip);;所有文件 (*)",
        )
        if not files:
            return

        summaries = [] if len(files) > 1 else None
        success_count = sum(self._do_import_project_archive(path, summaries=summaries) for path in files)
        if success_count:
            self._refresh_project_selector()
            self._notify_history_data_changed()
        if summaries is not None:
            complete = success_count == len(files) and not any(line.startswith("⚠ ") for line in summaries)
            notify = InfoBar.success if complete else InfoBar.warning
            notify(
                title=f"已导入 {success_count} / {len(files)} 个项目",
                content="\n".join(summaries),
                orient=Qt.Vertical,
                duration=6500,
                parent=TabManagerWindow.get_instance() or self.window(),
            )

    def _on_import_project_from_url(self):
        """从URL导入项目压缩包"""
        from ..common_dialogs import SingleInputDialog

        dialog = SingleInputDialog(
            title="🔗 从URL导入项目",
            hint="请输入 .drifox_project 项目压缩包的分享链接",
            placeholder="https://example.com/xxx.drifox_project",
            default_text="https://",
            confirm_text="导入",
            cancel_text="取消",
            # parent 取顶层主窗口（Tab 模式下为 TabManagerWindow），而非 self 这个
            # 嵌入 QStackedWidget 的子 widget——MaskDialogBase 用 parent 尺寸铺遮罩，
            # 传子 widget 会导致遮罩只覆盖聊天区、弹窗层级/定位异常。
            parent=self.window(),
        )
        dialog.confirmed.connect(self._on_url_project_import_confirmed)
        dialog.exec_()

    def _on_url_project_import_confirmed(self, url: str):
        """URL确认后的项目导入处理（后台线程下载）"""
        url = url.strip()
        if not url:
            return

        if not (url.startswith("http://") or url.startswith("https://")):
            url = "https://" + url

        # 每次下载独立持有进度和临时文件，重复提交不能覆盖仍在运行的线程。
        jobs = self.__dict__.setdefault("_project_downloads", {})
        if any(job._url == url for job in jobs):
            return
        thread = _ProjectUrlImportThread(url)
        jobs[thread] = None
        thread.finished.connect(self._on_project_url_import_result)
        thread.finished.connect(thread.deleteLater)

        def show_progress():
            if thread in jobs and self._qt_widget_alive(self):
                jobs[thread] = InfoBar.info(
                    title="",
                    content="正在下载项目压缩包…",
                    duration=-1,
                    parent=TabManagerWindow.get_instance() or self.window(),
                )

        QTimer.singleShot(350, show_progress)
        thread.start()

    def _do_import_project_archive(self, zip_path: str, *, summaries: list[str] | None = None) -> bool:
        """执行项目压缩包导入，含项目文件的自动恢复"""

        # 批量导入只更新一条摘要，保留失败文件名与每个恢复路径。
        def feedback(show, message, duration=5000):
            if summaries is not None:
                prefix = "" if show == InfoBar.success else "⚠ "
                summaries.append(f"{prefix}{Path(zip_path).name} · {message}")
                return
            show(title="", content=message, duration=duration, parent=TabManagerWindow.get_instance() or self.window())

        try:
            result = self.history_manager.import_project_archive(zip_path)
            if result and (result.get("session_count") or result.get("total")):
                project_name = (result.get("project_name") or "导入项目")[:40]
                count = result["session_count"]
                summary = f"项目「{project_name}」已导入 {count} / {result.get('total', count)} 个会话"
                if result.get("copies"):
                    summary += f"，其中 {result['copies']} 个另存为副本，原会话已保留"
                warnings = []
                if result.get("missing"):
                    warnings.append(f"项目包缺少 {result['missing']} 个会话文件")
                if result.get("missing_files"):
                    warnings.append(f"项目包缺少 {result['missing_files']} 个项目文件")
                for key, label in (("pending", "等待重试"), ("failed", "导入失败"), ("file_errors", "文件解包失败")):
                    items = result.get(key)
                    if items:
                        names = "、".join(Path(item).name for item in items[:3])
                        warnings.append(f"{len(items)} 项{label}（{names}{'…' if len(items) > 3 else ''}）")
                if result.get("skipped_files"):
                    warnings.append(_file_export_notice(result["skipped_files"]))
                if warnings:
                    summary += "\n" + "\n".join(warnings)

                # ── 项目文件恢复 ──
                extract_dir = result.get("extract_dir")
                if extract_dir:
                    try:
                        from ...dependencies import project_transfer

                        known_root = self._build_project_root_dir_map([project_name]).get(project_name, "")
                        restored = project_transfer.restore_files(result, self._default_workspaces_dir(), known_root)
                        if restored:
                            restore_path = restored["path"]
                            if restored["original"]:
                                self._update_project_root_dir(project_name, restore_path)
                            summary += (
                                f"\n已保留原文件，导入副本位于 {restore_path}"
                                if restored["conflict"]
                                else f"\n项目文件已恢复到 {restore_path}"
                            )
                    except Exception as e:
                        logger.error(f"[MainWidget] 恢复项目文件失败: {e}", exc_info=True)
                        feedback(InfoBar.warning, f"{summary}\n文件恢复失败，暂存位置为 {extract_dir}")
                        return True

                feedback(
                    InfoBar.warning if warnings else InfoBar.success, summary, 6500 if warnings or extract_dir else 3000
                )
                return bool(count)
            feedback(InfoBar.warning, "导入失败，压缩包中没有有效的会话数据", 3000)
            return False
        except Exception as e:
            logger.error(f"[MainWidget] 导入项目异常: {e}", exc_info=True)
            feedback(InfoBar.error, f"导入失败，{e}")
            return False

    def _resolve_restore_path(self, project_name, original_root):
        """兼容已打开的旧导入对话框。"""
        from ...dependencies import project_transfer

        root = self._build_project_root_dir_map([project_name]).get(project_name, "")
        target, _ = project_transfer.restore_target(project_name, original_root, self._default_workspaces_dir(), root)
        return str(target)

    def _update_project_root_dir(self, project_name: str, restore_path: str):
        """导入后更新项目的根目录指向恢复路径"""
        try:
            if self.backend and self.backend.memory_manager:
                self.backend.memory_manager.set_working_directory(project_name, restore_path)
                # 同时更新实例缓存
                if not hasattr(self, "_current_workdir"):
                    self._current_workdir = {}
                self._current_workdir[project_name] = restore_path
                logger.info(f"[MainWidget] 已更新项目「{project_name}」根目录为: {restore_path}")
        except Exception as e:
            logger.warning(f"[MainWidget] 更新项目根目录失败: {e}")

    def _on_project_file_dropped(self, file_path: str):
        """拖拽 .drifox_project 文件到项目选择卡片的处理"""
        if not _project_history_ready(self):
            return
        if self._do_import_project_archive(file_path):
            self._refresh_project_selector()
            self._notify_history_data_changed()

    def _refresh_project_selector(self):
        """通知历史插件刷新项目选择面板数据（项目卡片已迁入 history-manager）"""
        svc = self._history_service()
        if svc is not None and hasattr(svc, "refresh_project_selector_data"):
            svc.refresh_project_selector_data()

    def _on_open_project_folder(self, project_name: str, root_dir: str):
        """打开项目根目录（在文件管理器中打开）"""
        # 历史会话 Web 菜单只传项目名，所选项目可能与当前标签页不同。
        if not root_dir:
            root_dir = self._build_project_root_dir_map([project_name]).get(project_name, "")
        if not root_dir:
            title = "未设置项目目录"
            content = f"项目「{project_name}」尚未设置工作目录"
        elif not Path(root_dir).is_dir():
            logger.warning(f"[MainWidget] 项目根目录不可用: {root_dir}")
            title = "路径不存在"
            content = f"项目「{project_name}」的根目录已被移动或删除"
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(root_dir))):
            title = "无法打开项目目录"
            content = f"请检查目录是否可访问：{root_dir}"
        else:
            return

        InfoBar.warning(
            title=title,
            content=content,
            orient=Qt.Horizontal,
            isClosable=True,
            duration=3000,
            parent=TabManagerWindow.get_instance() or self.window(),
        )

    def _on_project_folder_dropped(self, folder_path: str):
        """拖入文件夹时也可继续添加其他工作区。"""
        self._on_project_open_folder_btn(folder_path)

    def _create_project_from_search(self, name: str):
        self._on_project_open_folder_btn(suggested_name=name)

    def _on_project_open_folder_btn(self, folder_path: str | list[str] = "", *, suggested_name: str = ""):
        """新建项目入口，遮罩覆盖顶层窗口。"""
        from ..new_project_dialog import NewProjectDialog

        dialog = NewProjectDialog(
            parent=self.window(),
            existing_projects=self.history_manager.get_projects() if self.history_manager else [],
        )
        if suggested_name:
            dialog.suggest_name(suggested_name)
        if folder_path:
            dialog.add_workspaces([folder_path] if isinstance(folder_path, str) else folder_path)
        dialog.created.connect(self._on_project_created_from_dialog)
        dialog.exec_()
        dialog.deleteLater()

    def _on_project_created_from_dialog(self, project_name: str, workspaces: list[str]):
        """先保存完整绑定，再切换项目。流式期间由新标签页接管工作目录。"""
        if not workspaces:
            self._on_new_project_created(project_name)
            return
        if self.backend.memory_manager is None:
            self.backend.prepare_memory()
        memory = self.backend.memory_manager
        if not memory or not memory.set_project_workspaces(project_name, workspaces):
            InfoBar.error(title="创建失败", content="无法保存项目工作区", parent=self.window())
            return
        self._on_new_project_created(project_name, root_dir=workspaces[0])
        self._refresh_project_selector()
        InfoBar.success(
            title="项目已创建",
            content=f"项目「{project_name}」已绑定 {len(workspaces)} 个工作区",
            parent=self.window(),
        )

    def _on_edit_project(self, project: str, *, workspaces_only: bool = False) -> str | None:
        """返回保存后的名称，取消返回原名，失败返回 None。"""
        from ..new_project_dialog import NewProjectDialog

        try:
            if self.backend.memory_manager is None:
                self.backend.prepare_memory()
            memory = self.backend.memory_manager
            if memory is None:
                raise RuntimeError("工作区存储暂不可用，请稍后重试")
            original = memory.get_project_workspaces(project)
            dialog = NewProjectDialog(
                parent=self.window(),
                existing_projects=self.history_manager.get_projects(),
                project_name=project,
                workspaces=original,
            )
            if workspaces_only:
                dialog.edit_workspaces_only()
            accepted = dialog.exec_()
            name = project if workspaces_only else dialog.project_name
            paths = dialog.workspaces
            dialog.deleteLater()
            if not accepted or (name == project and paths == original):
                return project

            changed = paths != original
            if changed and not paths:
                base = self._default_workspaces_dir()
                default = base / name
                if default.parent != base or name in {".", ".."}:
                    raise ValueError("请使用有效的目录名，或选择工作区")
                default.mkdir(parents=True, exist_ok=True)
                paths = [str(default)]
            if name == project:
                saved = memory.set_project_workspaces(project, paths)
            else:
                saved = self.history_manager.rename_project(project, name, workspaces=paths if changed else None)
            if not saved:
                raise RuntimeError("项目名称已被占用或无法写入项目设置")
        except Exception as e:
            logger.warning(f"[MainWidget] 编辑项目失败: {e}")
            InfoBar.error(title="编辑项目失败", content=str(e), parent=self.window())
            return None

        # 仅改变附加目录时无需重置各窗口的独立工作树。
        root = paths[0] if paths[:1] != original[:1] else ""
        if name != project or root:
            self._on_project_renamed(project, name, root)
        elif changed:
            self._notify_project_workspaces_changed(project)
        self._refresh_project_selector()
        self._notify_history_data_changed()
        return name

    def _notify_project_workspaces_changed(self, project: str) -> None:
        """仅附加绑定变化时刷新视图，不重置窗口或独立会话的工作目录。"""
        from ... import window_registry

        for win in window_registry.alive_window_instances():
            if getattr(win, "_is_destroyed", False) or getattr(win, "_current_project", None) != project:
                continue
            win._last_project_ctx = None
            win._publish_project_changed(project, win._resolve_project_workdir() or "")
            win._update_branch()

    def _replace_additional_workspace(self, project: str, source: str, target: str) -> bool:
        """按原路径更新一项。异步建树期间绑定可能被删除或排序，不按旧索引写回。"""

        try:
            memory = self.backend.memory_manager
            roots = memory.get_project_workspaces(project)
            key = os.path.normcase(os.path.normpath(source))
            index = next((i for i, p in enumerate(roots) if os.path.normcase(os.path.normpath(p)) == key), None)
            if not index or not os.path.isdir(target):
                raise ValueError("原工作区已变更或目标目录不存在")
            roots[index] = target
            if len(base_paths.normalize_workspace_paths(roots)) != len(roots):
                raise ValueError("目标目录已绑定到其他工作区")
            if not memory.set_project_workspaces(project, roots):
                raise RuntimeError("无法保存工作区")
        except Exception as e:
            logger.warning(f"[MainWidget] 更换附加工作区失败: {e}")
            InfoBar.error(title="更换附加工作区失败", content=str(e), parent=self.window())
            return False
        self._notify_project_workspaces_changed(project)
        return True

    def _on_working_dir_changed(self, file_path: str):
        """工作目录变更 → 更新实例缓存 + 同步到工具执行器 + 刷新分支标签

        多窗口隔离：更新实例缓存（关键！），DB 写入在 memory_card 层已完成。
        """
        # 更新实例缓存（多窗口隔离：每个窗口独立持有自己的 workdir）
        if file_path:
            self._current_workdir[self._current_project] = file_path
            resolved_path = file_path
        else:
            self._current_workdir.pop(self._current_project, None)
            # 清除根目录时自动创建临时工作目录兜底
            resolved_path = self._ensure_temp_workdir(self._current_project) or None
        # 同步到工具执行器
        if self.backend and self.backend.tool_resources:
            self.backend.tool_resources.set_workdir(resolved_path or None)
            logger.info(f"[MainWidget] Working directory synced to tool executor: {resolved_path or 'cleared'}")
        # 工作目录变更后刷新分支标签
        self._update_branch()
        # 工作目录变更后重扫文件列表（预缓存，下次 @ 即时显示）
        if hasattr(self, "_file_mention_card") and resolved_path:
            self._file_mention_card.ensure_cache(resolved_path)
        # 团队模式：一人改工作目录全员同步（统一工作树）
        if resolved_path:
            self._broadcast_team_workdir(resolved_path)
        self._publish_project_changed(self._current_project, resolved_path or "")

    def _sync_artifact_panel(self, artifacts) -> None:
        """把成果条目挂到 assistant 卡片的成果栏

        ★ **不迁卡**：成果属于产生它的那一轮，之后的新卡不继承旧卡的成果。所以这里
        **不卸载旧卡**，只把条目追加到目标卡（面板内同路径去重）。
        （任务列表是「当前状态」型，由 system-core 插件的会话投影桥做迁卡；
        后续维护者不要照抄那套迁移语义——那会让旧图串到新对话轮次里。）

        目标卡优先 ``call_id`` 定位（异步任务晚于轮次结束回填原卡），否则最新卡。
        面板实现由 artifacts-manager 插件提供（``panel_id="artifacts"``）；
        插件未加载时静默丢弃。

        Args:
            artifacts: 成果条目列表（ToolResult.artifacts / 能力 ui.artifacts.show）
        """
        if getattr(self, "_is_destroyed", False):
            return
        if not artifacts:
            return
        card = self._current_assistant_card or self._find_latest_assistant_card()
        if card is None or not self._is_widget_alive(card):
            return
        pusher = getattr(card, "push_inline_items", None)
        if not callable(pusher):
            return
        try:
            pusher("artifacts", list(artifacts))
        except RuntimeError:
            pass

    # ── 右侧工作台浮层联动 ──

    def _push_workbench_updates(self) -> None:
        """刷新右侧工作台浮层（面板隐藏/无宿主时零开销跳过）

        ★ 标签页隔离：工作台是宿主级单例，数据投影自「当前活跃对话窗口」。
        非活跃窗口的工具回调（如后台正在跑的另一个标签页）不写工作台 UI，
        切回时 refresh_workbench 会拉取。
        各页数据由页面自拉（文件树/工作树等），宿主只触发刷新。
        """
        if getattr(self, "_is_destroyed", False):
            return
        try:
            tm = TabManagerWindow.get_instance()
            panel = getattr(tm, "workbench_panel", None) if tm is not None else None
            if panel is None:
                return
            # 标签页隔离：仅活跃窗口可推送 UI 更新
            if tm.get_current_window() is not self:
                return
            if pending := self.__dict__.get("_pending_file_undo"):
                pending.sync_owner()
            for view in tuple(self.__dict__.get("_diff_review_tabs", {}).values()):
                view.sync_owner()
            tm.refresh_workbench()
        except Exception:
            pass

    def _push_workbench_project(self, project: str, workdir: Optional[str] = None) -> None:
        """向右侧工作台浮层同步当前项目（记忆页跟随当前窗口项目）

        ★ 与 _push_workbench_updates 同一隔离语义：非活跃窗口不推送。
        """
        if getattr(self, "_is_destroyed", False):
            return
        try:
            tm = TabManagerWindow.get_instance()
            panel = getattr(tm, "workbench_panel", None) if tm is not None else None
            if panel is None:
                return
            if tm.get_current_window() is not self:
                return
            if panel.isVisible():
                # 页面自拉数据（工作树页 refresh_data 会向活跃窗口取 project/workdir）
                panel.refresh_current_page_data()
        except Exception:
            pass

    def _recover_dead_workdir(self, project: str, workdir: Optional[str]) -> Optional[str]:
        """工作目录已失效时回落到主仓库根并写回缓存/DB（返回修正后的路径）

        场景：会话曾在 ``<主仓库>/.worktrees/<名>`` 下工作，该工作树被删
        （本程序删/外部 git worktree remove/手动删目录）。此时缓存与
        project_workdir 表里仍是死路径，工作树页会显示「工作目录不存在」，
        文件工具也指向一个不存在的目录。主仓库本身还在，直接回主树最省事。

        非 ``.worktrees`` 形态的死路径（如另一台机器的 ``C:/Users/xxx``）无法
        推断归属，原样返回，由调用方走「无根目录 → 建临时工作目录」的既有路径。
        但如果死路径就在默认工作区根目录内（``workspaces/<项目>``，常见于换机
        同步或用户手动删了项目文件夹），则就地补建该目录：路径不变、项目定义
        不被打断，文件树也不再报「项目目录不存在」。
        """
        if not workdir:
            return workdir
        try:
            from ...dependencies import git_worktree

            recovered = git_worktree.GitWorktreeDetector.resolve_workdir_or_main(workdir)
        except Exception as e:
            logger.warning(f"[MainWidget] 工作目录有效性检查失败，保持原值: {e}")
            return workdir

        if recovered == workdir:
            return workdir
        if not recovered:
            # 默认工作区内的死路径（项目目录被外部删除/换机同步）→ 就地补建：
            # 路径保持原值，用户的项目定义不被打断（文件树不再报「目录不存在」）。
            # 其余形态（他机路径/未挂载盘）不猜，保持用户设置。
            if self._is_under_default_workspaces(workdir):
                try:
                    os.makedirs(workdir, exist_ok=True)
                    logger.info(f"[MainWidget] 项目目录已被外部删除，已自动重建: {workdir}")
                    return workdir
                except OSError as e:
                    logger.warning(f"[MainWidget] 自动重建项目目录失败: {workdir}: {e}")
            return workdir

        # 回落到主树：同步实例缓存与持久层，避免下次启动又读到死路径
        self._current_workdir[project] = recovered
        try:
            if self.backend and self.backend.memory_manager:
                self.backend.memory_manager.set_working_directory(project, recovered)
        except Exception as e:
            logger.warning(f"[MainWidget] 回落主树后写回工作目录失败: {e}")

        logger.info(f"[MainWidget] 工作目录已失效，回落到主仓库: project={project} {workdir} → {recovered}")
        return recovered

    def _sync_startup_working_directory(self):
        """启动时只提交执行端工作，不阻塞 Qt；旧回执不能覆盖切换后的视图。"""
        if self.__dict__.get("_is_destroyed") or self.__dict__.get("_is_temp_scope"):
            return
        if self.__dict__.get("_history_activation_pending"):
            return  # 会话激活回执自带目录。
        submit = getattr(self.backend, "sync_startup_workdir_async", None)
        if not callable(submit):
            return self._sync_working_directory()
        from weakref import ref

        project = self._current_project or "默认项目"
        sid = str(self.__dict__.get("_current_session_id") or "")
        hint = self._current_workdir.get(project)
        if hint and self.__dict__.get("_last_synced_wd_key") == (project, hint):
            return
        key = (project, sid, hint)
        current = self.__dict__.get("_startup_workdir_pending")
        if current is not None and current[0] == key:
            return
        ticket = (key, object())
        self._startup_workdir_pending = ticket
        owner = ref(self)

        def settled(receipt, error):
            view = owner()
            if view is None or view.__dict__.get("_startup_workdir_pending") is not ticket:
                return
            view._startup_workdir_pending = None
            if error is not None:
                logger.warning(f"启动工作目录同步失败: {error}")
                return
            if (not receipt or view.__dict__.get("_is_destroyed") or view.__dict__.get("_is_temp_scope")
                    or view.__dict__.get("_history_activation_pending")
                    or (view._current_project or "默认项目") != project
                    or str(view.__dict__.get("_current_session_id") or "") != sid
                    or view._current_workdir.get(project) != hint):
                return
            workdir = receipt["workdir"]
            view._current_workdir[project] = workdir
            view._last_synced_wd_key = (project, workdir)
            if receipt["changed"] or workdir != hint:
                view._rerender_welcome_card(context_only=True)
            view._update_branch(workspace_roots=receipt["workspace_roots"])
            view._push_workbench_project(project, workdir)
            view._publish_project_changed(project, workdir)

        try:
            submit(project, sid, hint, settled)
        except Exception as exc:
            settled(None, exc)

    def _sync_working_directory(self):
        """切换项目时自动加载并同步工作目录

        多窗口隔离：实例缓存优先；首次启动时从 DB 读取（新窗口默认值回退）。
        无根目录时自动在当前路径创建临时工作目录。
        """
        if getattr(self, "_is_destroyed", False):
            return
        self._startup_workdir_pending = None
        if not self.backend or not self.backend.tool_resources:
            return
        project = self._current_project
        # 临时对话页：工作目录固定指向整页临时目录（不入 DB、不进实例缓存），
        # 之后走公共尾部（set_workdir + 欢迎卡/分支标签/插件联动刷新）
        if self.__dict__.get("_is_temp_scope", False):
            workdir = self._ensure_temp_page_workdir()
            self._projected_temp_workdir = workdir or ""
        else:
            # 实例缓存优先（多窗口隔离的关键：保持自身选择，不受其他窗口 DB 写入影响）
            workdir = self._current_workdir.get(project)
            if workdir is None:
                # 首次启动或项目首次切换，从 DB 读取默认值（新窗口恢复用）
                if self.backend.memory_manager:
                    workdir = self.backend.memory_manager.get_working_directory(project)
                if workdir:
                    self._current_workdir[project] = workdir

            # 失效路径回落：缓存的 worktree 目录被删后不再把死路径当工作目录
            workdir = self._recover_dead_workdir(project, workdir)

            # 无根目录时自动创建临时工作目录
            if not workdir:
                workdir = self._ensure_temp_workdir(project)

        # workdir 变化时强制重渲染欢迎卡片（project-dashboard 看板等依赖 project_root）：
        # 启动时 workdir 延迟 2s 才同步，同步前渲染会拿到空/兜底路径（显示
        # "未检测到 git 项目"或旧项目信息）；同步完成后重渲染自动恢复为正确项目。
        # 仅重渲染 body（markdown），不重建 QWebEngineView（省 100-500ms 主线程）。
        # 同值短路：启动期本方法被多个时机调用（实测 350ms 内两次同值），重跑
        # _update_branch（git 探测）+ _publish_project_changed（插件联动刷新）
        # 纯属重复；项目+workdir 均未变时直接返回。
        target_wd = workdir or None
        sync_key = (project, target_wd)
        if getattr(self, "_last_synced_wd_key", None) == sync_key:
            return
        self._last_synced_wd_key = sync_key

        prev_wd = self.backend.tool_resources.get_workdir()
        self.backend.tool_resources.set_workdir(target_wd)
        new_wd = self.backend.tool_resources.get_workdir()
        if new_wd != prev_wd:
            self._rerender_welcome_card(context_only=True)

        # 工作目录变化后刷新分支标签
        self._update_branch()
        # 工作台浮层记忆页跟随当前项目
        self._push_workbench_project(project, workdir)
        # UI 插件项目联动：项目 / 工作目录定稿后广播（可选协议 on_project_changed）
        self._publish_project_changed(project, workdir)

        from loguru import logger

        logger.info(f"[MainWidget] Synced working directory for project '{project}': {workdir or 'default'}")

    def _publish_project_changed(self, project: str, workdir: str) -> None:
        """广播项目 / 工作目录变更（UI 插件可选协议 on_project_changed 的触发源）

        去重：同 (project, workdir) 重复同步不重复发布 —— showEvent 首帧、
        切会话、分支恢复、切项目共 6 条路径都会走 _sync_working_directory。
        首次同步也发一次（_last_project_ctx 初值 None），供插件做首次初始化。
        """
        signature = (project, workdir or "")
        if signature == getattr(self, "_last_project_ctx", None):
            return
        self._last_project_ctx = signature
        try:
            from ...dependencies import base_events, event_bus

            event_bus().publish(
                base_events.EV_PROJECT_CHANGED,
                project=project,
                workdir=workdir or "",
                window_id=getattr(self, "_window_id", "") or "",
            )
        except Exception as e:
            logger.warning(f"[MainWidget] 项目变更广播失败: {e}")

    def _default_workspaces_dir(self) -> Path:
        """默认工作区根目录（含「设置 → 通用 → 默认项目目录」的用户覆盖）"""
        override = ""
        # QObject 未初始化（__new__ 桩）时 getattr 会抛 RuntimeError 而非
        # AttributeError，必须走 __dict__ 取值
        cfg = self.__dict__.get("cfg")
        if cfg is not None:
            try:
                override = str(cfg.default_workspaces_dir.value or "")
            except Exception:
                override = ""
        return base_paths.get_default_workspaces_dir(override)

    def _is_under_default_workspaces(self, path: str) -> bool:
        """路径是否位于默认工作区根目录下

        判两处：当前生效根（可能是用户自定义）与内置默认根。后者覆盖「用户先
        改了默认目录、旧项目还指在内置 workspaces 下」的场景。
        """
        if not path:
            return False
        try:
            target = Path(os.path.expanduser(str(path))).absolute()
            roots = {self._default_workspaces_dir(), base_paths.get_default_workspaces_dir("")}
            return any(target == root or root in target.parents for root in roots)
        except OSError, ValueError:
            return False
