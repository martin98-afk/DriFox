# plugins/session_backend/core/conversation/runtime.py
"""会话运行时（SessionRuntime）：一个被激活会话的引擎侧状态。

不变量：
  - 一个会话同一时刻最多一个活跃 run（``run_active``）。
  - ``pinned``（有订阅者、排队或 run 活跃）的运行时不可释放；无引用进入冷却
    （``idle_since``），由 ConversationService 按 TTL 释放。
  - 重对象（worker / 引擎实例 / 消息体）的创建与释放由 Service 通过
    release 钩子处理，本模块只做状态记账。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from drifox_zero.live import LiveObject
from drifox_zero.turns import Version


@dataclass
class RuntimePolicy:
    """统一后端的资源上限与冷却策略。"""

    max_parallel_runs: int = 32  # 全局并行 run 上限（最大 32 并发对话）；超额 send 排队
    idle_ttl_s: float = 60.0  # 无引用 runtime 冷却 TTL（到期释放）
    max_runtimes: int = 32  # 运行时驻留上限（超额驱逐最久未用的无引用 runtime）


class SessionSubscription:
    """会话事件订阅句柄（幂等释放）。"""

    __slots__ = ("_service", "_sink", "_active", "session_id")

    def __init__(self, service: object, session_id: str, sink: Callable[[str, dict], None]) -> None:
        self._service = service
        self.session_id = session_id
        self._sink = sink
        self._active = True

    @property
    def active(self) -> bool:
        return self._active

    @property
    def sink(self) -> Callable[[str, dict], None]:
        return self._sink

    def unsubscribe(self) -> None:
        if not self._active:
            return
        self._active = False
        self._service._unsubscribe(self)  # noqa: SLF001 - 同一包内协作

    def __enter__(self) -> "SessionSubscription":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.unsubscribe()


class SessionStream:
    """不同前端和会话代码代共用唯一的流缓冲。导出不暴露正在追加的列表。"""

    LIVE_SCHEMA = 1

    def __init__(self):
        self._chunks = {}
        self._packed = {}

    def append(self, key, text):
        parts = self._chunks.get(key)
        if parts is None:
            self._chunks[key] = [text]
            return
        parts.append(text)
        # 只合并新到的一批短片段，不反复复制前缀。大块沿用原引用，避免单个表情拓宽整批长正文。
        if len(parts) >= 128:
            packed = self._packed.setdefault(key, [])
            if sum(map(len, parts)) <= 2048:
                packed.append("".join(parts))
            else:
                packed.extend(parts)
            parts.clear()

    def clear(self):
        self._chunks.clear()
        self._packed.clear()

    def snapshot(self):
        return {
            key: "".join(prefix + parts if (prefix := self._packed.get(key)) else parts)
            for key, parts in self._chunks.items()
        }

    def dump_live(self):
        return self.snapshot()

    @classmethod
    def restore_live(cls, version, data):
        if version != 1 or not isinstance(data, dict):
            raise ValueError("不能恢复当前流缓冲")
        stream = cls()
        for key, text in data.items():
            stream.append(key, text)
        return stream

    def validate_live(self):
        return all(
            key in ("text", "reasoning") and all(isinstance(part, str) for part in parts)
            for group in (self._packed, self._chunks)
            for key, parts in group.items()
        )


class SessionRuntime:
    """会话运行时记账对象（轻量，不依赖 Qt）。"""

    __slots__ = (
        "session_id",
        "subscriptions",
        "run_active",
        "queued",
        "current_request_id",
        "stream",
        "created_at",
        "last_active_at",
        "idle_since",
        "runner",
        "version",
    )

    def __init__(self, session_id: str, now: float) -> None:
        self.session_id = session_id
        self.subscriptions: list[SessionSubscription] = []
        self.run_active: bool = False
        self.queued = False
        self.current_request_id: str = ""
        self.stream = LiveObject(SessionStream(), shared=True)
        self.created_at = now
        self.last_active_at = now
        self.idle_since: Optional[float] = now
        # 引擎绑定（P2：ChatEngine / RuntimeSession 等）；P1 阶段可为 None
        self.runner: object | None = None
        self.version: Version | None = None

    @property
    def pinned(self) -> bool:
        """有订阅者、排队或 run 活跃 → 不可释放。"""
        return bool(self.subscriptions) or self.run_active or self.queued

    def refresh_idle(self, now: float) -> None:
        """按引用状态刷新冷却起点。"""
        if self.pinned:
            self.idle_since = None
            self.last_active_at = now
        elif self.idle_since is None:
            self.idle_since = now
