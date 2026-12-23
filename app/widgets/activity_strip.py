# app/widgets/activity_strip.py
"""活动会话条（ActivityStrip）：把 ``ConversationService`` 的活动表投影到侧栏
TabPanel 的原生 tab 列表。

语义（替代旧「已打开的标签页」）：
  - 条上只出现活动会话：running（流式输出中）/ waiting_answer（等待回答）/ error（报错）；
  - 对话完成 / 停止（活动表移除，``row=None``）即从条上消失，默认不显示；
  - 样式沿用 TabPanel 现有 TabItem（折叠态窄条图标不变），本类只维护
    ``index ↔ session_id`` 映射与状态标记。

本类不依赖 Qt（panel 为 duck-typed 的 TabPanel），可直接单测。
"""
from __future__ import annotations

from typing import Callable, Iterable, Optional

from app.core.conversation.activity import ActivityRow, ActivityState


class ActivityStrip:
    """活动表 → TabPanel tab 列表的投影控制器。"""

    def __init__(self, panel: object, *, on_activate: Optional[Callable[[str], None]] = None) -> None:
        self._panel = panel
        self._on_activate = on_activate
        self._ids: list[str] = []  # index → session_id（与 panel 的 tab index 对齐）
        self._rows: dict[str, ActivityRow] = {}
        self._active_session = ""
        self._muted = False  # 数据投影期间（增删行 → TabPanel 自动选中/发 tabSelected）不触发会话激活

    # ── 查询 ──
    @property
    def muted(self) -> bool:
        """正在做活动表 → TabPanel 的投影（此期间的 tabSelected 不是用户点击）。"""
        return self._muted

    def session_ids(self) -> list[str]:
        return list(self._ids)

    def index_of(self, session_id: str) -> int:
        try:
            return self._ids.index(session_id)
        except ValueError:
            return -1

    def session_at(self, index: int) -> str:
        return self._ids[index] if 0 <= index < len(self._ids) else ""

    # ── 数据投影（由 ConversationService.activity_table 监听器驱动）──
    def apply(self, session_id: str, row: Optional[ActivityRow]) -> None:
        """活动表一行变化：添加 / 更新 / 移除（row None）。"""
        if not session_id:
            return
        prev_muted = self._muted
        self._muted = True
        try:
            if row is None:
                self._remove(session_id)
                return
            self._rows[session_id] = row
            idx = self.index_of(session_id)
            if idx < 0:
                # 行 ↔ session_id 随 add_tab 一起登记（add_tab 内会同步重建工作区树）
                idx = int(self._panel.add_tab(title=row.title or "对话", session_id=session_id))
                self._ids.append(session_id)
            self._render(idx, row)
        finally:
            self._muted = prev_muted

    def sync(self, rows: Iterable[ActivityRow]) -> None:
        """全量对齐（绑定活动表监听器时的初始快照 / 修正用）。"""
        rows = list(rows)
        wanted = {r.session_id for r in rows}
        for sid in list(self._ids):
            if sid not in wanted:
                self._remove(sid)
        for row in rows:
            self.apply(row.session_id, row)

    # ── 激活（用户点条上的会话）──
    def activate_index(self, index: int) -> str:
        """TabPanel tabSelected(index) → session_id（交给 on_activate 切会话）。"""
        sid = self.session_at(index)
        if sid and callable(self._on_activate):
            self._on_activate(sid)
        return sid

    def activate_session(self, session_id: str) -> bool:
        if self.index_of(session_id) < 0:
            return False
        self.set_active_session(session_id)
        if callable(self._on_activate):
            self._on_activate(session_id)
        return True

    def set_active_session(self, session_id: str) -> None:
        """当前绑定会话 → 选中对应条项（不在条上则不动）。

        set_active_index 会无条件发 tabSelected（且宿主监听把它当「用户点选会话」
        转 _bind_session）；这里是程序性同步选中，必须同 apply/_remove 一样用
        muted 包住，否则活动表/绑定更新触发的 tabSelected 会把当前会话绑回旧会话。
        """
        self._active_session = session_id or ""
        idx = self.index_of(self._active_session)
        if idx >= 0:
            prev_muted = self._muted
            self._muted = True
            try:
                self._panel.set_active_index(idx)
            finally:
                self._muted = prev_muted

    # ── 内部 ──
    def _remove(self, session_id: str) -> None:
        idx = self.index_of(session_id)
        if idx < 0:
            return
        prev_muted = self._muted
        self._muted = True
        try:
            self._panel.remove_tab(idx)
            del self._ids[idx]
            self._rows.pop(session_id, None)
        finally:
            self._muted = prev_muted

    def _render_project_icon(self, idx: int, project: str) -> None:
        """活动行绑定项目 icon：折叠态窄条只显示这个方块，缺了就是空白行。"""
        if not project:
            return
        update = getattr(self._panel, "update_tab_project", None)
        if not callable(update):
            return
        try:
            from app.utils.project_meta import extract_project_initials, get_project_color

            initials = extract_project_initials(project)
            color = get_project_color(project, alpha=255)
        except Exception:  # noqa: BLE001 - 图标计算失败不拦行渲染
            return
        if initials:
            update(idx, initials, color)

    def _render(self, idx: int, row: ActivityRow) -> None:
        panel = self._panel
        panel.update_tab_title(idx, row.title or "对话")
        self._render_project_icon(idx, row.project or "")
        if row.state == ActivityState.RUNNING:
            panel.update_tab_streaming(idx, True)
            panel.update_tab_question(idx, False)
        elif row.state == ActivityState.WAITING_ANSWER:
            panel.update_tab_streaming(idx, False)
            panel.update_tab_question(idx, True)
        else:  # ActivityState.ERROR
            panel.update_tab_streaming(idx, False, error=True)
            panel.update_tab_question(idx, False)
