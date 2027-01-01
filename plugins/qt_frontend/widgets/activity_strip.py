# plugins/qt_frontend/widgets/activity_strip.py
"""活动会话条（ActivityStrip）：把 ``ConversationService`` 的活动表投影到侧栏
TabPanel 的原生 tab 列表。

语义（替代旧「已打开的标签页」）：
  - 条上只出现活动会话：running（流式输出中）/ waiting_answer（等待回答）/ error（报错）；
  - 当前会话完成 / 停止（活动表移除，``row=None``）即从条上消失；
  - 后台会话运行结束（run_finished / run_stopped）不自动消失：行留在条上转
    「未读」，窄栏显示未读，切到该会话（已读）才消失；
  - 其它移出（error dismiss / 会话删除，forget_session → remove）直接消失，
    不转未读；
  - 样式沿用 TabPanel 现有 TabItem（折叠态窄条图标不变），本类只维护
    ``index ↔ session_id`` 映射与状态标记。

本类不依赖 Qt（panel 为 duck-typed 的 TabPanel），可直接单测。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Iterable, Optional

from ..dependencies import conversation_activity


class ActivityStrip:
    """活动表 → TabPanel tab 列表的投影控制器。"""

    def __init__(self, panel: object, *, on_activate: Optional[Callable[[str], None]] = None) -> None:
        self._panel = panel
        self._on_activate = on_activate
        self._ids: list[str] = []  # index → session_id（与 panel 的 tab index 对齐）
        self._rows: dict[str, conversation_activity.ActivityRow] = {}
        self._positions: dict[str, int] = {}
        self._active_session = ""
        self._unread: set[str] = set()  # 后台运行结束、未读滞留的会话（保留至已读）
        self._muted = False  # 数据投影期间（增删行 → TabPanel 自动选中/发 tabSelected）不触发会话激活

    # ── 查询 ──
    @property
    def muted(self) -> bool:
        """正在做活动表 → TabPanel 的投影（此期间的 tabSelected 不是用户点击）。"""
        return self._muted

    def session_ids(self) -> list[str]:
        return list(self._ids)

    def index_of(self, session_id: str) -> int:
        idx = self._positions.get(session_id, -1)
        if idx < 0 or (idx < len(self._ids) and self._ids[idx] == session_id):
            return idx
        # 中间删行后按需重建。批量倒序移除不会反复移动后缀索引。
        self._positions = {sid: i for i, sid in enumerate(self._ids)}
        return self._positions.get(session_id, -1)

    def session_at(self, index: int) -> str:
        return self._ids[index] if 0 <= index < len(self._ids) else ""

    def state_for(self, session_id: str) -> str:
        row = self._rows.get(session_id)
        return row.state if row is not None else ""

    def is_unread(self, session_id: str) -> bool:
        return session_id in self._unread

    # ── 数据投影（由 ConversationService.activity_table 监听器驱动）──
    def apply(self, session_id: str, row: Optional[conversation_activity.ActivityRow]) -> None:
        """活动表一行变化：添加 / 更新 / 移除（row None）。"""
        if not session_id:
            return
        prev_muted = self._muted
        self._muted = True
        try:
            if row is None:
                self._on_removed(session_id)
                return
            previous = self._rows.get(session_id)
            if previous is not None and (previous.state, previous.title, previous.project) == (
                row.state,
                row.title,
                row.project,
            ):
                # 不让请求序号和时间戳变化触发整行的图标和排版更新。
                self._rows[session_id] = row
                return
            self._unread.discard(session_id)
            idx = self.index_of(session_id)
            if idx < 0:
                # 行 ↔ session_id 随 add_tab 一起登记（add_tab 内会同步重建工作区树）
                idx = int(self._panel.add_tab(title=row.title or "对话", session_id=session_id))
                self._positions[session_id] = len(self._ids)
                self._ids.append(session_id)
                # TabPanel 自动选中首行。后台任务出现不能冒充当前正在看的会话。
                if idx == 0 or session_id == self._active_session:
                    self._sync_selection()
            self._render(idx, row)
            self._rows[session_id] = row
        finally:
            self._muted = prev_muted

    @contextmanager
    def _batch(self, action: str, count: int):
        """真实面板支持合并布局，轻量宿主仍可只提供逐项接口。"""
        begin = getattr(self._panel, f"begin_batch_{action}", None)
        end = getattr(self._panel, f"end_batch_{action}", None)
        if count < 2 or not callable(begin) or not callable(end):
            yield
            return
        prev_muted = self._muted
        self._muted = True
        try:
            begin()
            try:
                yield
            finally:
                end()
        finally:
            self._muted = prev_muted

    def sync(self, rows: Iterable[conversation_activity.ActivityRow]) -> None:
        """全量对齐（绑定活动表监听器时的初始快照 / 修正用）。"""
        rows = list(rows)
        wanted = {r.session_id for r in rows}
        removed = [sid for sid in reversed(self._ids) if sid not in wanted and sid not in self._unread]
        with self._batch("remove", len(removed)):
            for sid in removed:
                self._remove(sid)
        with self._batch("add", len(wanted.difference(self._ids))):
            for row in rows:
                self.apply(row.session_id, row)
        for sid in list(self._unread):
            if sid == self._active_session or self.index_of(sid) < 0:
                self._mark_read(sid)

    def discard(self, session_id: str) -> None:
        """会话关闭 / 删除 / 归档：清掉滞留行（未读不复活）。"""
        if not session_id:
            return
        prev_muted = self._muted
        self._muted = True
        try:
            self._unread.discard(session_id)
            self._rows.pop(session_id, None)
            self._remove(session_id)
        finally:
            self._muted = prev_muted

    # ── 激活（用户点条上的会话）──
    def activate_index(self, index: int) -> str:
        """TabPanel tabSelected(index) → session_id（交给 on_activate 切会话）。"""
        sid = self.session_at(index)
        if sid:
            # 用户点击 = 已读：未读行点击即清（不依赖宿主回调顺序）
            self._mark_read(sid)
            if callable(self._on_activate):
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
        """当前绑定会话 → 选中对应条项，不在条上时清除旧高亮。

        set_active_index 会无条件发 tabSelected（且宿主监听把它当「用户点选会话」
        转 _bind_session）；这里是程序性同步选中，必须同 apply/_remove 一样用
        muted 包住，否则活动表/绑定更新触发的 tabSelected 会把当前会话绑回旧会话。

        绑定 = 已读：该会话若为未读滞留行，立即清标记并移出条。
        """
        self._active_session = session_id or ""
        if self._active_session:
            self._mark_read(self._active_session)
        self._sync_selection()

    def _sync_selection(self) -> None:
        idx = self.index_of(self._active_session)
        if getattr(self._panel, "active_index", None) == idx:
            return
        prev_muted = self._muted
        self._muted = True
        try:
            self._panel.set_active_index(idx)
        finally:
            self._muted = prev_muted

    # ── 内部 ──
    def _mark_read(self, session_id: str) -> None:
        """已读：未读滞留行清标记并移出条（不在未读里则无动作）。"""
        if session_id not in self._unread:
            return
        self._unread.discard(session_id)
        self._remove(session_id)

    def _on_removed(self, session_id: str) -> None:
        """活动表行移除（row None）：后台运行结束转未读滞留，其余直接消失。

        只有 running / waiting_answer 被移出才是「运行结束」（run_finished /
        run_stopped）；error 被 dismiss 或会话删除直接移除，不转未读。
        """
        prev = self._rows.pop(session_id, None)
        idx = self.index_of(session_id)
        if (
            prev is not None
            and prev.state in (conversation_activity.ActivityState.RUNNING, conversation_activity.ActivityState.WAITING_ANSWER)
            and idx >= 0
            and session_id != self._active_session
        ):
            self._unread.add(session_id)
            self._render_unread(idx)
            return
        self._unread.discard(session_id)
        self._remove(session_id)

    def _remove(self, session_id: str) -> None:
        idx = self.index_of(session_id)
        self._unread.discard(session_id)
        self._rows.pop(session_id, None)
        if idx < 0:
            return
        prev_muted = self._muted
        self._muted = True
        try:
            self._panel.remove_tab(idx)
            del self._ids[idx]
            del self._positions[session_id]
            # 移除选中行时，面板默认选中相邻行，实际对话并没有切换。
            if session_id == self._active_session or self._active_session not in self._positions:
                self._sync_selection()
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
            from ..dependencies import project_meta

            initials = project_meta.extract_project_initials(project)
            color = project_meta.get_project_color(project, alpha=255)
        except Exception:  # noqa: BLE001 - 图标计算失败不拦行渲染
            return
        if initials:
            update(idx, initials, color)

    def _render(self, idx: int, row: conversation_activity.ActivityRow) -> None:
        panel = self._panel
        panel.update_tab_title(idx, row.title or "对话")
        self._render_project_icon(idx, row.project or "")
        if row.state == conversation_activity.ActivityState.RUNNING:
            panel.update_tab_streaming(idx, True)
            panel.update_tab_question(idx, False)
        elif row.state == conversation_activity.ActivityState.WAITING_ANSWER:
            panel.update_tab_streaming(idx, False)
            panel.update_tab_question(idx, True)
        else:  # ActivityState.ERROR
            panel.update_tab_streaming(idx, False, error=True)
            panel.update_tab_question(idx, False)
        # 活动行（重新运行 / 状态迁移）压过未读滞留：清未读标记
        panel.update_tab_unread(idx, False)

    def _render_unread(self, idx: int) -> None:
        """后台运行结束滞留：清运行态、显示未读（已读才消失）。"""
        panel = self._panel
        panel.update_tab_streaming(idx, False)
        panel.update_tab_question(idx, False)
        panel.update_tab_unread(idx, True)
