# -*- coding: utf-8 -*-
"""任务列表面板的会话投影桥（system-core 插件）

待办状态由 ``tools/task_tools.py`` 按会话写入 ``ToolResources.window_state``
（键 ``todo:<session_id>``）。本模块只负责把「当前会话」的待办投影到该会话
最新 assistant 卡片的内嵌面板上，并保证会话隔离：

- **事件入口**（运行态）：``assistant_card.tool_result``（带 ``result`` /
  ``session_id`` / 卡片），只在该结果所属会话的卡片上更新面板；同会话内迁卡
  （旧卡摘除、新卡接管）。
- **历史重建**：``assistant_card.restored`` 只给当前会话「最新一张 assistant
  卡」挂面板（该会话内存里有待办时）。
- **切会话**：``session_bound`` 延后一拍按该会话的内存待办重新投影（驻留卡
  切回、历史会话载入、团队会话切换都覆盖）。
- 迁卡桶按 ``(window_id, session_id)`` 隔离：跨会话绝不摘/挂对方的卡片。
- 待办不落盘：重启后不恢复（与迁移前的既有语义一致）。
"""

from typing import Any, Dict, Optional, Tuple
from weakref import ref

from PyQt5.QtCore import QObject, QTimer
from loguru import logger

PANEL_ID = "todo"
_PLUGIN_NAME = "system-core"


def todo_key(session_id: Optional[str]) -> str:
    """待办在窗口级 KV 容器中的键（与 tools/task_tools.py 的规则一致）"""
    sid = str(session_id or "").strip()
    return f"todo:{sid}" if sid else "todo"


def _alive(widget: Any) -> bool:
    if widget is None:
        return False
    try:
        from PyQt5 import sip

        if sip.isdeleted(widget):
            return False
    except Exception:  # noqa: BLE001 - 非 Qt 对象/已销毁都按可用处理
        pass
    return True


def _todos_of(result: Any) -> Optional[list]:
    """从 ToolResult 对象或 dict 结果中取 todos 字段（无该字段返回 None）"""
    if result is None:
        return None
    if isinstance(result, dict):
        value = result.get("todos")
    else:
        value = getattr(result, "todos", None)
    return list(value) if isinstance(value, list) else None


def read_todos(host: Any, session_id: Optional[str]) -> list:
    """读该会话当前待办（窗口内存态；失败按无待办处理）"""
    try:
        backend = getattr(host, "backend", None)
        executor = getattr(backend, "tool_resources", None)
        if executor is None:
            return []
        todos = executor.window_state_get(todo_key(session_id), []) or []
        return [dict(t) for t in todos] if isinstance(todos, (list, tuple)) else []
    except Exception:  # noqa: BLE001 - 读失败不拦渲染
        return []


def latest_card(host: Any) -> Any:
    """该窗口当前布局里的最新 assistant 卡片（回退当前流式卡引用）"""
    finder = getattr(host, "_find_latest_assistant_card", None)
    try:
        card = finder() if callable(finder) else None
    except Exception:  # noqa: BLE001
        card = None
    if _alive(card):
        return card
    card = getattr(host, "_current_assistant_card", None)
    return card if _alive(card) else None


def project_todos(host: Any, session_id: str, card: Any, todos: list, buckets: Optional[Dict] = None) -> bool:
    """把 todos 挂到 card 的内嵌面板；同 (窗口, 会话) 桶的旧卡摘除。

    Args:
        host: MainWidget（取 window_id 分桶）
        session_id: 结果/数据所属会话
        card: 目标 assistant 卡片
        todos: 非空待办列表
        buckets: 迁移桶（``TodoBridge`` 持有；命令入口可不传）
    """
    if not _alive(card):
        return False
    ensure = getattr(card, "ensure_inline_panel", None)
    if not callable(ensure):
        return False
    bucket = (str(getattr(host, "_window_id", "") or ""), str(session_id or ""))
    prev_entry = buckets.get(bucket) if buckets is not None else None
    prev_card = prev_entry() if callable(prev_entry) else None
    if _alive(prev_card) and prev_card is not card:
        try:
            prev_card.remove_inline_panel(PANEL_ID)
        except Exception:  # noqa: BLE001 - 旧卡销毁中不拦新卡接管
            pass
    panel = ensure(PANEL_ID)
    if panel is None:
        return False
    if buckets is not None:
        try:
            buckets[bucket] = ref(card)
        except TypeError:
            buckets[bucket] = card
    updater = getattr(panel, "update_todos", None)
    if callable(updater):
        try:
            updater(todos)
        except RuntimeError:
            return False
    return True


def _find_host(window_id: str) -> Any:
    """按 window_id 找活跃窗口；window_id 缺省取当前选中窗口（SDK 解析）

    window_id 明确但窗口已不在（已关闭/销毁）时返回 None，不回退到别的窗口，
    避免把某会话的事件投影到错误窗口。
    """
    wid = str(window_id or "")
    try:
        from drifox_zero.sdk import TabManagerWindow, alive_window_instances

        if wid:
            for win in alive_window_instances():
                if str(getattr(win, "_window_id", "") or "") == wid:
                    return win
            return None
        tm = TabManagerWindow.get_instance()
        cur = tm.get_current_window() if tm is not None else None
        if cur is not None:
            return cur
        wins = list(alive_window_instances() or [])
        return wins[0] if wins else None
    except Exception:  # noqa: BLE001
        return None


class TodoBridge(QObject):
    """订阅卡片事件，把待办按会话投影到对应卡片（迁卡只在本会话桶内）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = True
        self._pending_reads = {}
        # (window_id, session_id) -> weakref(card)
        self._buckets: Dict[Tuple[str, str], Any] = {}

    def stop(self) -> None:
        self._active = False
        self._buckets.clear()
        self._pending_reads.clear()

    # ── 事件入口 ──

    def on_tool_result(self, event: dict) -> None:
        """工具结果携带 todos → 更新该会话卡片；空列表 → 清掉该会话面板"""
        if not self._active or not isinstance(event, dict):
            return
        host = event.get("host")
        card = event.get("card")
        todos = _todos_of(event.get("result"))
        if todos is None or host is None:
            return
        sid = str(event.get("session_id") or getattr(host, "_current_session_id", "") or "")
        if not sid:
            return
        self._pending_reads.pop((id(host), sid), None)
        if not todos:
            removed = self._detach(host, sid)
            if _alive(card) and card is not removed:
                try:
                    card.remove_inline_panel(PANEL_ID)
                except Exception:  # noqa: BLE001
                    pass
            return
        if not _alive(card):
            card = latest_card(host)
        project_todos(host, sid, card, todos, self._buckets)

    def on_restored(self, event: dict) -> None:
        """历史卡重建：只有当前会话的最新 assistant 卡承载该会话待办"""
        if not self._active or not isinstance(event, dict):
            return
        host = event.get("host")
        card = event.get("card")
        if host is None or not _alive(card):
            return
        sid = str(event.get("session_id") or getattr(host, "_current_session_id", "") or "")
        if not sid:
            return
        if latest_card(host) is not card:
            return
        self._project_todos_for_session(host, sid)

    def on_session_bound(self, event: dict) -> None:
        """切会话：延后一拍（等同步的会话重建/驻留恢复落地）再按新会话投影"""
        if not self._active or not isinstance(event, dict):
            return
        sid = str(event.get("session_id") or "")
        wid = str(event.get("window_id") or "")
        QTimer.singleShot(0, lambda _sid=sid, _wid=wid: self.project_current(_wid, _sid))

    def project_current(self, window_id: str, session_id: str) -> None:
        """按该窗口当前会话的内存待办刷新面板（切会话/命令统一入口）"""
        if not self._active:
            return
        host = _find_host(window_id)
        if host is None or not _alive(host):
            return
        current = str(getattr(host, "_current_session_id", "") or "")
        sid = str(session_id or current)
        if not sid or (current and sid != current):
            return
        self._project_todos_for_session(host, sid)

    def _project_todos_for_session(self, host, sid):
        if latest_card(host) is None:
            return
        query = getattr(getattr(host, "backend", None), "query_session_todos", None)
        if not callable(query):
            if todos := read_todos(host, sid):
                project_todos(host, sid, latest_card(host), todos, self._buckets)
            return
        key = (id(host), sid)
        if key in self._pending_reads:
            return
        request = self._pending_reads[key] = object()

        def settled(todos, error):
            if self._pending_reads.get(key) is not request:
                return
            self._pending_reads.pop(key)
            if (self._active and error is None and todos and _alive(host)
                    and str(getattr(host, "_current_session_id", "") or "") == sid):
                project_todos(host, sid, latest_card(host), todos, self._buckets)

        try:
            query(sid, settled)
        except Exception:
            self._pending_reads.pop(key, None)

    # ── 内部 ──

    def _detach(self, host: Any, session_id: str):
        bucket = (str(getattr(host, "_window_id", "") or ""), str(session_id or ""))
        prev_entry = self._buckets.pop(bucket, None)
        prev_card = prev_entry() if callable(prev_entry) else None
        if _alive(prev_card):
            try:
                prev_card.remove_inline_panel(PANEL_ID)
            except Exception:  # noqa: BLE001
                pass
            return prev_card
        return None

    def show_for(self, host: Any, session_id: str, todos: list) -> bool:
        """命令入口：把该会话待办挂到其最新卡片"""
        if not self._active:
            return False
        card = latest_card(host)
        if card is None:
            return False
        return project_todos(host, str(session_id or ""), card, todos, self._buckets)
