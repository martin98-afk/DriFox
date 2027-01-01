"""桌面连接的事件循环投递和同步等待审计。执行端不依赖 Qt。"""

import sys
import time
from collections import deque
from threading import RLock

from drifox_zero import turns


class DesktopInbox:
    """按接收顺序投递。只有队首占用一个 Qt 事件，给输入和绘制留出调度机会。"""

    def __init__(self, post):
        self._post = post
        self._lock = RLock()
        self._pending = deque()
        self._closed = False

    def post(self, callback):
        with self._lock:
            if self._closed:
                return
            self._pending.append((turns.current(), callback))
            if len(self._pending) > 1:
                return
        turns.run_as(None, self._post, self._deliver)

    def _deliver(self):
        with self._lock:
            if not self._pending:
                return
            version, callback = self._pending.popleft()
            more = bool(self._pending)
        # 先安排下一次唤醒。回调可能打开模态对话框，内部事件循环仍需收到执行端应答。
        if more:
            turns.run_as(None, self._post, self._deliver)
        turns.run_as(version, callback)

    def close(self):
        with self._lock:
            self._closed = True
            self._pending.clear()


class DesktopCallAudit:
    """只记录调用位置和时长。每秒统计一次突发，告警总频率不超过每五秒一次。"""

    def __init__(self):
        self.start = time.monotonic()
        self.last_warning = float("-inf")
        self.count = self.slow = 0
        self.peak_ms = 0.0

    def __call__(self, operation, elapsed):
        now = time.monotonic()
        if now - self.start >= 1:
            self.count = 0
            self.start = now
        self.count += 1
        self.peak_ms = max(self.peak_ms, elapsed * 1000)
        if elapsed >= 0.016:
            self.slow += 1
        elif self.count < 16:
            return
        if now - self.last_warning < 5:
            return
        self.last_warning = now
        from loguru import logger

        # 不采集实参、项目路径、会话标识或源代码行，也不持有调用栈。
        frame = sys._getframe(1)
        while frame.f_back and "drifox_zero" in frame.f_globals.get("__name__", ""):
            frame = frame.f_back
        code = frame.f_code
        site = f"{code.co_filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{frame.f_lineno}/{code.co_name}"
        del frame
        kind = operation if operation in ("invoke", "bind", "start") else "other"
        logger.warning(
            "[Qt IPC] 同步等待 {} {:.2f}ms，本秒 {} 次，累计慢调用 {} 次，峰值 {:.2f}ms，位置 {}",
            kind,
            elapsed * 1000,
            self.count,
            self.slow,
            self.peak_ms,
            site,
        )
