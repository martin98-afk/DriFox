"""只缓存远程设备正在查看的在途正文，已完成消息仍由会话快照负责。"""

from __future__ import annotations

import secrets
import threading
import time


class LiveOutput:
    def __init__(self):
        self._changed = threading.Condition()
        self._rows = {}
        self._until = {}
        self._scopes = {}
        self._closed = False

    def track(self, sid, window_id=""):
        """会话标识只能由已鉴权的状态查询在选择存活会话后登记。"""
        with self._changed:
            if not self._closed and sid:
                self._scopes[sid] = window_id
                self._until[sid] = time.monotonic() + 30

    def targets(self):
        with self._changed:
            now = time.monotonic()
            for sid, deadline in list(self._until.items()):
                if deadline < now:
                    self._until.pop(sid, None)
                    self._scopes.pop(sid, None)
                    self._rows.pop(sid, None)
            return {sid: self._scopes[sid] for sid in self._until if sid not in self._rows or self._rows[sid][0]}

    def update(self, sid, request_id, text, pending_chars=0):
        with self._changed:
            if sid not in self._until or self._closed:
                return
            previous = self._rows.get(sid)
            if previous and previous[:2] == (request_id, text) and previous[3] == pending_chars:
                return
            if not request_id and previous is None:
                return
            extends = previous and previous[0] == request_id and text.startswith(previous[1])
            cursor = previous[2] if extends else secrets.token_hex(12)
            self._rows[sid] = (request_id, text, cursor, pending_chars)
            self._changed.notify_all()

    def read(self, sid, cursor, offset, valid, timeout=12, *, pending_chars=None):
        """同一轮只发新文字。换轮、改写、重连时重新对齐，不拼接不同回复。"""
        deadline = time.monotonic() + timeout
        with self._changed:
            while not self._closed and sid in self._until:
                if not valid():
                    return None
                run, text, key, count = self._rows.get(sid, ("", "", "", 0))
                start = offset if cursor == key and 0 <= offset <= len(text) else 0
                remaining = deadline - time.monotonic()
                # 旧页面未发送字数，仍然只在正文变化时唤醒，避免空转。
                progress = pending_chars is not None and pending_chars != count
                if cursor != key or offset != len(text) or progress or remaining <= 0:
                    return {
                        "ok": True,
                        "cursor": key,
                        "offset": len(text),
                        "append": start > 0,
                        "text": text[start:],
                        "running": bool(run),
                        "pending_chars": count,
                    }
                self._changed.wait(min(remaining, 1))
            return None

    def close(self):
        with self._changed:
            self._closed = True
            self._rows.clear()
            self._until.clear()
            self._scopes.clear()
            self._changed.notify_all()
