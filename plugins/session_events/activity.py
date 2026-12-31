# plugins/session_events/activity.py
"""活动会话表（ActivityTable）：会话运行状态的唯一权威。

定义「活动会话」= 正在流式输出（running）、等待用户回答/审批（waiting_answer）、
报错未处理（error）。对话完成（run_finished 成功）或停止（run_stopped）即移出，
默认不显示。前端活动会话条、历史页运行状态角标都只读这张表。

线程安全：所有变更走内部 RLock；监听器在锁外回调，异常不打断状态推进。
"""

from __future__ import annotations

import threading
from collections import deque
from contextvars import copy_context
from dataclasses import dataclass
from enum import StrEnum
from time import time
from typing import Callable, Optional

from . import events as ev

ActivityListener = Callable[[str, Optional["ActivityRow"]], None]


class ActivityState(StrEnum):
    RUNNING = "running"
    WAITING_ANSWER = "waiting_answer"
    ERROR = "error"


@dataclass(frozen=True)
class ActivityRow:
    """活动表的一行（front-end 只读视图）。"""

    session_id: str
    state: ActivityState
    title: str = ""
    project: str = ""
    request_id: str = ""
    error: str = ""
    updated_at: float = 0.0
    seq: int = 0

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "state": str(self.state),
            "title": self.title,
            "project": self.project,
            "request_id": self.request_id,
            "error": self.error,
            "updated_at": self.updated_at,
            "seq": self.seq,
        }


# 只为改变活动行的事件取锁。成功结束和停止时移除，失败结束在投递时转为 ERROR。
_TRANSITIONS = {
    ev.RUN_STARTED: ActivityState.RUNNING,
    ev.STREAM_STARTED: ActivityState.RUNNING,
    ev.PERMISSION_REQUESTED: ActivityState.WAITING_ANSWER,
    ev.QUESTION_REQUESTED: ActivityState.WAITING_ANSWER,
    ev.PERMISSION_DECIDED: ActivityState.RUNNING,
    ev.QUESTION_ANSWERED: ActivityState.RUNNING,
    ev.ERROR: ActivityState.ERROR,
    ev.RUN_FINISHED: None,
    ev.RUN_STOPPED: None,
}
_EMPTY_ROW = ActivityRow("", ActivityState.RUNNING)


class ActivityTable:
    """活跃会话表。

    事件 → 状态迁移（见 ``apply_event``）：
      - run_started / stream_started        → RUNNING（upsert）
      - permission_requested / question_requested → WAITING_ANSWER
      - permission_decided / question_answered    → WAITING_ANSWER → RUNNING
      - error                               → ERROR（保留，直到 dismiss / 新 run）
      - run_finished / run_stopped          → 移出
    其它事件（stream_chunk / tool_* 等）不影响状态，直接返回 False（零通知）。
    """

    def __init__(self) -> None:
        self._rows: dict[str, ActivityRow] = {}
        self._listeners: tuple[ActivityListener, ...] = ()
        self._delivery = threading.local()
        self._lock = threading.RLock()

    # ── 监听 ──
    def add_listener(self, listener: ActivityListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners += (listener,)

    def remove_listener(self, listener: ActivityListener) -> None:
        with self._lock:
            try:
                index = self._listeners.index(listener)
            except ValueError:
                return
            self._listeners = self._listeners[:index] + self._listeners[index + 1 :]

    # ── 读取 ──
    def get(self, session_id: str) -> Optional[ActivityRow]:
        with self._lock:
            return self._rows.get(session_id)

    def active(self) -> list[ActivityRow]:
        """当前活动会话，按 updated_at 降序（最近活跃在前）。"""
        with self._lock:
            rows = list(self._rows.values())
        rows.sort(key=lambda r: (r.updated_at, r.seq), reverse=True)
        return rows

    def __len__(self) -> int:
        with self._lock:
            return len(self._rows)

    def __contains__(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._rows

    # ── 状态迁移 ──
    def apply_event(
        self,
        session_id: str,
        event_type: str,
        payload: Optional[dict] = None,
        *,
        seq: int = 0,
        ts: Optional[float] = None,
    ) -> bool:
        """按事件推进状态；返回是否产生了对 UI 可见的变化。"""
        if not session_id or event_type not in _TRANSITIONS:
            return False
        state = _TRANSITIONS[event_type]
        payload = payload or {}
        if payload.get("dropped") and event_type in (ev.RUN_STOPPED, ev.RUN_FINISHED, ev.ERROR):
            # 排队请求的终态只通知该请求的订阅者，不覆盖正在运行或等候回答的会话。
            return False
        if event_type == ev.RUN_FINISHED and not payload.get("ok", True):
            state = ActivityState.ERROR
        if state is None:
            return self.remove(session_id)

        now = time() if ts is None else ts
        with self._lock:
            prev = self._rows.get(session_id, _EMPTY_ROW)
            if (
                event_type in (ev.PERMISSION_DECIDED, ev.QUESTION_ANSWERED)
                and prev.state != ActivityState.WAITING_ANSWER
            ):
                return False
            title, project, request_id, error = prev.title, prev.project, prev.request_id, prev.error
            if event_type in (ev.RUN_STARTED, ev.STREAM_STARTED):
                title = str(payload.get("title") or title)
                project = str(payload.get("project") or project)
                request_id = str(payload.get("request_id") or request_id)
                error = ""
            elif event_type == ev.ERROR:
                error = str(payload.get("message") or payload.get("error") or "")
            elif event_type == ev.RUN_FINISHED:
                error = str(payload.get("error") or error or "运行失败")

            row = ActivityRow(session_id, state, title, project, request_id, error, now, max(seq, prev.seq))
            if row == prev:
                return False
            self._rows[session_id] = row

        self._notify(session_id, row)
        return True

    def dismiss_error(self, session_id: str) -> bool:
        """用户已查看并确认该会话的报错 → 移出活动表。"""
        with self._lock:
            row = self._rows.get(session_id)
            if row is None or row.state != ActivityState.ERROR:
                return False
            del self._rows[session_id]
        self._notify(session_id, None)
        return True

    def remove(self, session_id: str) -> bool:
        """会话删除 / 归档等外部原因移出活动表。"""
        with self._lock:
            if session_id not in self._rows:
                return False
            del self._rows[session_id]
        self._notify(session_id, None)
        return True

    # ── 通知 ──
    def _notify(self, session_id: str, row: Optional[ActivityRow]) -> None:
        listeners = self._listeners
        if not listeners:
            return
        # 监听器可能同步确认错误。排在当前通知之后，避免后续监听器先看到移除再看到旧错误。
        # 只排本线程的嵌套通知，保留各自的会话版本和订阅快照。
        pending = getattr(self._delivery, "pending", None)
        if pending is not None:
            pending.append((copy_context(), listeners, session_id, row))
            return
        self._delivery.pending = pending = deque()
        try:
            self._deliver(listeners, session_id, row)
            while pending:
                context, targets, sid, update = pending.popleft()
                context.run(self._deliver, targets, sid, update)
        finally:
            del self._delivery.pending

    @staticmethod
    def _deliver(listeners: tuple[ActivityListener, ...], session_id: str, row: Optional[ActivityRow]) -> None:
        for listener in listeners:
            try:
                listener(session_id, row)
            except Exception:  # noqa: BLE001 - 监听器异常不能打断状态推进
                pass
