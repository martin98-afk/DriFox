# plugins/conversation_engine/core/conversation/activity.py
"""活动会话表（ActivityTable）：会话运行状态的唯一权威。

定义「活动会话」= 正在流式输出（running）、等待用户回答/审批（waiting_answer）、
报错未处理（error）。对话完成（run_finished 成功）或停止（run_stopped）即移出，
默认不显示。前端活动会话条、历史页运行状态角标都只读这张表。

线程安全：所有变更走内部 RLock；监听器在锁外回调，异常不打断状态推进。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, replace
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
        self._listeners: list[ActivityListener] = []
        self._lock = threading.RLock()

    # ── 监听 ──
    def add_listener(self, listener: ActivityListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: ActivityListener) -> None:
        with self._lock:
            try:
                self._listeners.remove(listener)
            except ValueError:
                pass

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
        # 高频内容事件不改变活动状态，无需读时钟、争用表锁或分配临时对象。
        if not session_id or event_type == ev.STREAM_CHUNK or event_type == ev.REASONING:
            return False
        payload = payload or {}
        now = time() if ts is None else ts

        with self._lock:
            prev = self._rows.get(session_id)
            prev_seq = prev.seq if prev else 0
            new_row: Optional[ActivityRow] = None
            removed = False

            if event_type in (ev.RUN_STARTED, ev.STREAM_STARTED):
                new_row = ActivityRow(
                    session_id=session_id,
                    state=ActivityState.RUNNING,
                    title=str(payload.get("title") or (prev.title if prev else "")),
                    project=str(payload.get("project") or (prev.project if prev else "")),
                    request_id=str(payload.get("request_id") or (prev.request_id if prev else "")),
                    error="",
                    updated_at=now,
                    seq=max(seq, prev_seq),
                )
            elif event_type in (ev.PERMISSION_REQUESTED, ev.QUESTION_REQUESTED):
                base = prev or ActivityRow(
                    session_id=session_id, state=ActivityState.RUNNING, updated_at=now, seq=seq
                )
                new_row = replace(base, state=ActivityState.WAITING_ANSWER, updated_at=now, seq=max(seq, base.seq))
            elif event_type in (ev.PERMISSION_DECIDED, ev.QUESTION_ANSWERED):
                if prev is None or prev.state != ActivityState.WAITING_ANSWER:
                    return False
                new_row = replace(prev, state=ActivityState.RUNNING, updated_at=now, seq=max(seq, prev.seq))
            elif event_type == ev.ERROR:
                base = prev or ActivityRow(
                    session_id=session_id, state=ActivityState.RUNNING, updated_at=now, seq=seq
                )
                new_row = replace(
                    base,
                    state=ActivityState.ERROR,
                    error=str(payload.get("message") or payload.get("error") or ""),
                    updated_at=now,
                    seq=max(seq, base.seq),
                )
            elif event_type == ev.RUN_STOPPED:
                if payload.get("dropped"):
                    # 排队请求被丢弃（不是 running 的 run 结束）：活动表不动
                    return False
                if prev is None:
                    return False
                removed = True
            elif event_type == ev.RUN_FINISHED:
                if payload.get("ok", True):
                    if prev is None:
                        return False
                    removed = True
                else:
                    # 失败结束：保留在活动表（ERROR），直到用户确认 / 新 run / 删除
                    base = prev or ActivityRow(
                        session_id=session_id, state=ActivityState.RUNNING, updated_at=now, seq=seq
                    )
                    new_row = replace(
                        base,
                        state=ActivityState.ERROR,
                        error=str(payload.get("error") or base.error or "运行失败"),
                        updated_at=now,
                        seq=max(seq, base.seq),
                    )
            else:
                return False

            if removed:
                del self._rows[session_id]
            else:
                assert new_row is not None
                if prev == new_row:
                    return False
                self._rows[session_id] = new_row

        self._notify(session_id, None if removed else new_row)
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
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(session_id, row)
            except Exception:  # noqa: BLE001 - 监听器异常不能打断状态推进
                pass
