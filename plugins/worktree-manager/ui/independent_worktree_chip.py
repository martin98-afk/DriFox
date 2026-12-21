# -*- coding: utf-8 -*-
"""IndependentWorktreeChip — 欢迎页托盘里的「独立工作树」复选框

勾选后把本次会话标记为独立工作树模式（状态见 ``independent_worktree.py``），
由 ``hooks/hooks.json`` 注册的 UserPromptSubmit hook 读标记并向模型注入指令：
先 ``manage_worktree(create)`` 建树并切过去，改完 ``merge`` 回当前分支。

UI 只负责意图收集，不直接跑 git：建树参数（分支名/说明）由模型按注入规则生成，
既有的 create/switch/merge 链路一行不改。
"""
from __future__ import annotations

from loguru import logger
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QCheckBox

from app.plugins.sdk import Colors, font_size_css, get_font_family_css

from .independent_worktree import is_enabled, set_enabled

_TOOLTIP = (
    "独立工作树\n"
    "勾选后模型先建一棵工作树并在其中改动，"
    "完成后再合并回当前分支"
)


class IndependentWorktreeChip(QCheckBox):
    """会话级「独立工作树」开关（仅欢迎页托盘可见）"""

    def __init__(self, host, parent=None):
        super().__init__("独立工作树", parent)
        self._host = host
        self._syncing = False
        self._last_sheet = ""
        self.setObjectName("independentWorktreeChip")
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(_TOOLTIP)
        self.setAccessibleName("独立工作树模式")
        self.toggled.connect(self._on_toggled)
        self.on_tray_refresh()

    # ── 会话绑定 ──

    def _session_id(self) -> str:
        """当前窗口会话 id；无会话（极端兜底）返回空串，开关不可用。"""
        try:
            sm = getattr(self._host, "session_manager", None)
            session = sm.get_current_session() if sm is not None else None
            return str(getattr(session, "session_id", "") or "")
        except Exception:
            return ""

    def _temp_scope(self) -> bool:
        """当前窗口是否临时会话（临时对话页 / 唯一新建页草稿临时态）。"""
        try:
            return bool(getattr(self._host, "_is_temp_scope", False))
        except Exception:
            return False

    def _workdir(self) -> str:
        """当前窗口生效工作目录（优先宿主解析，缺失退回实例缓存）。"""
        try:
            resolver = getattr(self._host, "_resolve_project_workdir", None)
            if callable(resolver):
                wd = resolver()
                if wd:
                    return str(wd)
            project = getattr(self._host, "_current_project", "") or ""
            wd_map = getattr(self._host, "_current_workdir", {}) or {}
            return str(wd_map.get(project, "") or "")
        except Exception:
            return ""

    def _git_initialized(self) -> bool:
        """工作目录是否在 git 仓库内（含 worktree / 仓库子目录）。"""
        workdir = self._workdir()
        if not workdir:
            return False
        try:
            from app.plugins.sdk import GitWorktreeDetector

            return bool(GitWorktreeDetector.detect_git(workdir))
        except Exception:
            return False

    def on_tray_refresh(self) -> None:
        """托盘刷新钩子：同步勾选态 + 显隐（切会话/切项目/临时态切换时重读）。

        无 git 初始化（没有可建树的目标）或临时会话（不落盘、无项目语义）时
        自动隐藏；恢复 git 项目 / 退出临时态后自动重新显示。
        """
        visible = (not self._temp_scope()) and self._git_initialized()
        if not visible:
            self.setVisible(False)
        elif self.parentWidget() is not None:
            # 无 parent 时（托盘 sync 前的构造期）不调 setVisible(True)：
            # 顶层 QWidget 会被当窗口 show，交给 TrayPluginStrip.sync 挂载后显示
            self.setVisible(True)
        enabled = is_enabled(self._session_id())
        self._syncing = True
        try:
            self.setChecked(enabled)
        finally:
            self._syncing = False
        self._apply_style()

    def showEvent(self, event) -> None:
        """每次现身都重读状态：空会话→空会话 时 _set_welcome_layout 提前 return，
        不会触发 tray.refresh()；只靠刷新钩子会把上一会话的勾选态留在界面上。"""
        super().showEvent(event)
        self.on_tray_refresh()

    def _on_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        sid = self._session_id()
        if not sid:
            # 无会话可绑定：回退勾选，避免写出一条谁也读不到的标记
            self._syncing = True
            try:
                self.setChecked(False)
            finally:
                self._syncing = False
            return
        if not set_enabled(sid, bool(checked)):
            logger.warning("[worktree-manager] 独立工作树状态写入失败，开关已回退")
            self._syncing = True
            try:
                self.setChecked(False)
            finally:
                self._syncing = False
            return
        logger.info(f"[worktree-manager] 独立工作树模式 {'开启' if checked else '关闭'}（会话 {sid[:8]}）")
        self._apply_style()

    # ── 外观 ──

    def _apply_style(self) -> None:
        Colors.refresh()
        checked_color = Colors.TEXT_PRIMARY
        color = Colors.TEXT_PRIMARY if self.isChecked() else Colors.TEXT_SECONDARY
        sheet = f"""
            QCheckBox#independentWorktreeChip {{
                {get_font_family_css()}
                {font_size_css(12)};
                color: {color};
                background: transparent;
                border: none;
                padding: 2px 4px;
                spacing: 5px;
            }}
            QCheckBox#independentWorktreeChip:hover {{
                color: {checked_color};
            }}
            QCheckBox#independentWorktreeChip::indicator {{
                width: 13px;
                height: 13px;
                border-radius: 3px;
                border: 1px solid {Colors.INPUT_BORDER};
                background: transparent;
            }}
            QCheckBox#independentWorktreeChip::indicator:checked {{
                background: {Colors.BORDER_ACCENT};
                border-color: {Colors.BORDER_ACCENT};
            }}
        """
        if sheet == self._last_sheet:
            return
        self._last_sheet = sheet
        self.setStyleSheet(sheet)
