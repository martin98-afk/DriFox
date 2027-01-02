# plugins/session_backend/core/conversation/service.py
"""统一对话后端服务（ConversationService）：进程内唯一的会话门面。

不变量（见 docs/architecture/unified-conversation.md）：
  - 所有 API 以 ``session_id`` 寻址，不接受隐式的「当前窗口/当前会话」。
  - 会话运行状态的权威只在 ``ActivityTable``；前端只读投影。
  - 一个会话同一时刻最多一个活跃 run；全局并行 run 上限内调度，超额排队。
  - 订阅者 / 活跃 run 是运行时引用；无引用进入冷却，TTL 到期释放。
  - 事件带单调 ``seq``：先 ``snapshot()`` 后订阅增量。

本模块不依赖 Qt（纯逻辑可单测）；UI 桥接由宿主的回调/信号完成。
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from loguru import logger

from drifox_zero import turns

from ...dependencies import event_types as ev
from ...dependencies import activity_table
ActivityListener = activity_table.ActivityListener
ActivityRow = activity_table.ActivityRow
ActivityTable = activity_table.ActivityTable
from .runtime import RuntimePolicy, SessionRuntime, SessionSubscription

Dispatcher = Callable[[str, "PendingRequest"], None]  # (session_id, request) → 宿主启动 run
Stopper = Callable[[str, str], None]  # (session_id, request_id) → 宿主中止 run
ReleaseHook = Callable[[str], None]  # (session_id) → 释放该会话的重对象（消息体/引擎/worker）
EventSink = Callable[[str, dict], None]  # (session_id, event)


Delivery = tuple[tuple[SessionSubscription, ...], EventSink | None, dict, turns.Version | None]


_TEXT_FIELDS = frozenset({"text", "session_id", "request_id", "type", "seq", "ts"})


def _event_copy(data: dict) -> dict:
    """事件的字典和列表交给每个观察者独立持有，插件对象仍由原插件管理。"""
    if type(data) is not dict:
        data = dict(data)
    if "text" in data and data.keys() <= _TEXT_FIELDS and isinstance(data["text"], str):
        return dict(data)
    return _copy_fields(data, {})


def _copy_fields(value: Any, memo: dict[int, Any]) -> Any:
    # 快照可能在会话锁内生成。只复制数据容器，避免在锁内调用插件的复制钩子。
    kind = type(value)
    if kind is not dict and kind is not list and kind is not tuple:
        return value
    key = id(value)
    if key in memo:
        return memo[key]
    if kind is dict:
        fields = {}
        memo[key] = fields
        for name, item in value.items():
            fields[name] = _copy_fields(item, memo)
        return fields
    if kind is list:
        items = []
        memo[key] = items
        for item in value:
            items.append(_copy_fields(item, memo))
        return items
    # 元组可经内部列表引用自身，递归过程中可能已生成对应副本。
    return memo.setdefault(key, tuple(_copy_fields(item, memo) for item in value))


@dataclass
class PendingRequest:
    """一条待派发/在跑的用户请求。"""

    request_id: str
    session_id: str
    content: str
    title: str = ""
    project: str = ""
    enqueued_at: float = 0.0
    extra: dict = field(default_factory=dict)
    requires_runner: bool = False
    followup: bool = False
    # 交接正文仅属于本轮，不进入活动表、快照或前端队列。
    handoff: tuple[str, dict, Any] | None = field(default=None, repr=False)
    preview_units: int = field(default=0, repr=False)
    phase_chars: dict[str, int] = field(default_factory=dict, repr=False)
    stopping: bool = field(default=False, repr=False)
    preserve_followups: bool = field(default=False, repr=False)

    def begin_stop(self, *, preserve_followups: bool = False) -> None:
        # runner.stop 可能同步发回 stream_finished。调用外部代码前先确定取消归属。
        # 全会话停止优先于定向取消，后续定向请求不能恢复已被撤销的续发。
        if not self.stopping or not preserve_followups:
            self.preserve_followups = preserve_followups
        self.stopping = True
        self.handoff = None


class ConversationService:
    """进程内唯一的会话服务（单例）。"""

    _instance: Optional["ConversationService"] = None
    _instance_lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> "ConversationService":
        inst = cls._instance
        if inst is None:
            with cls._instance_lock:
                inst = cls._instance
                if inst is None:
                    inst = cls()
                    cls._instance = inst
        return inst

    @classmethod
    def reset_instance(cls) -> None:
        """丢弃单例（测试用）。"""
        with cls._instance_lock:
            cls._instance = None

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        policy: Optional[RuntimePolicy] = None,
        dispatcher: Optional[Dispatcher] = None,
        stopper: Optional[Stopper] = None,
    ) -> None:
        self._clock = clock
        self._wall = wall
        self.policy = policy or RuntimePolicy()
        self.dispatcher = dispatcher
        self.stopper = stopper
        self.activity_table = ActivityTable()
        self._lock = threading.RLock()
        self._dispatch_local = threading.local()
        self._runtimes: dict[str, SessionRuntime] = {}
        self._seq: dict[str, int] = {}
        self._deliveries: dict[str, deque[Delivery]] = {}
        self._queues: dict[str, deque[PendingRequest]] = {}
        self._running: dict[str, PendingRequest] = {}
        # 仅保留轮次标识、成功标记和是否续发，不持有正文、附件或执行器。
        self._completed: OrderedDict[str, deque[tuple[str, bool | None, bool]]] = OrderedDict()
        self._release_hooks: list[ReleaseHook] = []
        self._deferred_hooks: list[tuple[ReleaseHook, str, turns.Version | None]] = []
        # 等待用户交互的挂起载荷（permission_requested / question_requested）
        self._pending: dict[str, dict] = {}
        # 提问生命周期监听者（跨会话：asked / closed）与待锁外投递队列
        self._question_listeners: list = []
        self._interaction_notes: list[tuple[str, str, dict, turns.Version | None]] = []

    # ───────────── 活动表（活动会话条 / 历史页角标读这里）─────────────
    def list_active(self) -> list[ActivityRow]:
        return self.activity_table.active()

    def activity(self, session_id: str) -> Optional[ActivityRow]:
        return self.activity_table.get(session_id)

    def add_activity_listener(self, listener: ActivityListener) -> None:
        self.activity_table.add_listener(listener)

    def remove_activity_listener(self, listener: ActivityListener) -> None:
        self.activity_table.remove_listener(listener)

    def add_question_listener(self, listener) -> None:
        """订阅任意会话的提问生命周期（asked / closed）。

        后台会话也会通知（不经 UI 提问卡），用于会话级超时策略。
        """
        with self._lock:
            if listener not in self._question_listeners:
                self._question_listeners.append(listener)

    def remove_question_listener(self, listener) -> None:
        with self._lock:
            try:
                self._question_listeners.remove(listener)
            except ValueError:
                pass

    def dismiss_error(self, session_id: str) -> bool:
        """用户已确认该会话的报错 → 移出活动表。"""
        return self.activity_table.dismiss_error(session_id)

    def forget_session(self, session_id: str) -> None:
        """会话被删除/归档：移出活动表、清队列与 seq、停 run 并释放运行时。"""
        dispatches: list[tuple[str, PendingRequest]] = []
        deliveries: list[str] = []
        with self._lock:
            from .action_queue import get_action_queue

            get_action_queue().discard_handoffs(session_id)
            run = self._running.pop(session_id, None)
            if run is not None:
                run.handoff = None
            self.activity_table.remove(session_id)
            self._clear_queue_locked(session_id, forget=True)
            self._seq.pop(session_id, None)
            self._recent_locked().pop(session_id, None)
            pending = self._pending.pop(session_id, None)
            if isinstance(pending, dict) and pending.get("type") == ev.QUESTION_REQUESTED:
                self._note_locked(
                    session_id,
                    "closed",
                    {
                        "session_id": session_id,
                        "call_id": str(pending.get("call_id") or ""),
                        "reason": "forgotten",
                    },
                )
            rt = self._runtimes.get(session_id)
            runner = rt.runner if rt is not None else None
            if rt is not None:
                for subscription in tuple(rt.subscriptions):
                    subscription.unsubscribe()
                rt.run_active = False
                rt.current_request_id = ""
                rt.refresh_idle(self._clock())
            dispatches, deliveries = self._pump_locked()
        if run is not None:
            try:
                turns.run_as(rt.version if rt else None, self._stop_run, session_id, run.request_id, runner)
            finally:
                turns.release(self, (session_id, run.request_id))
        with self._lock:
            self._release_runtime_locked(session_id)
        self._flush_deferred_hooks()
        self._deliver_all(deliveries)
        self._dispatch_all(dispatches, continuation=True)

    # ───────────── 快照与订阅（前端视图绑定一个会话）─────────────
    def snapshot(self, session_id: str) -> dict:
        """绑定前取一次基线（seq 之后的增量由订阅补齐）。"""
        with self._lock:
            row = self.activity_table.get(session_id)
            running = self._running.get(session_id)
            pending = self._pending.get(session_id)
            return {
                "session_id": session_id,
                "seq": self._seq.get(session_id, 0),
                "activity": row.to_dict() if row is not None else None,
                "running": running is not None,
                "request_id": running.request_id if running is not None else "",
                "queued": len(self._queues.get(session_id) or ()),
                "followup": bool(running and running.followup),
                "pending_turn_ids": [r.request_id for r in self._queues.get(session_id, ()) if r.followup],
                "pending": _event_copy(pending) if pending is not None else None,
            }

    def pending_preview_units(self, session_id, produced):
        with self._lock:
            run = self._running.get(session_id)
            return max(0, produced - run.preview_units) if run and hasattr(run, "preview_units") else 0

    def output_phase_tail(self, session_id, request_id):
        """仅在重试时读取当前调用的原文，供持久化层核对待替换的尾段。"""
        with self._lock:
            run = self._running.get(session_id)
            if run is None or run.request_id != request_id or not getattr(run, "phase_chars", None):
                return {}
            stream = self._runtimes[session_id].stream.invoke("snapshot")
            return {key: stream.get(key, "")[-size:] for key, size in run.phase_chars.items() if size}

    def frontend_snapshot(self, session_id: str) -> dict:
        """同一序号下的快照和未结束的增量内容，允许新前端在生成中接管。"""
        with self._lock:
            snapshot = self.snapshot(session_id)
            runtime = self._runtimes.get(session_id)
            activity = getattr(self, "_context_activities", {}).get(session_id)
            snapshot["context_activity"] = _event_copy(activity) if activity else None
            snapshot["stream"] = runtime.stream.invoke("snapshot") if runtime else {}
            return snapshot

    def subscribe(self, session_id: str, sink: EventSink) -> SessionSubscription:
        """订阅某个会话的事件流；返回句柄，unsubscribe 幂等。"""
        now = self._clock()
        with self._lock:
            rt = self._ensure_runtime_locked(session_id, now)
            sub = SessionSubscription(self, session_id, sink)
            rt.subscriptions.append(sub)
            rt.refresh_idle(now)
        self._flush_deferred_hooks()
        return sub

    def _unsubscribe(self, sub: SessionSubscription) -> None:
        now = self._clock()
        with self._lock:
            rt = self._runtimes.get(sub.session_id)
            if rt is not None:
                try:
                    rt.subscriptions.remove(sub)
                except ValueError:
                    pass
                rt.refresh_idle(now)
        self._flush_deferred_hooks()

    # ───────────── 命令（全部 session_id 寻址）─────────────
    def send(
        self,
        session_id: str,
        content: str,
        *,
        title: str = "",
        project: str = "",
        request_id: Optional[str] = None,
        allow_blank: bool = False,
        require_runner: bool = False,
        followup: bool = False,
        parent_request_id: str = "",
        expected_runner: Any = None,
        **extra: Any,
    ) -> str:
        """提交消息。运行中、排队中和近期已结束的 request_id 幂等。过期续发返回空串。

        ``allow_blank=True`` 放行空文本（纯附件 / 图片 / 内部会话消息等
        以 extra 携带实质内容的发送）。
        """
        if not session_id:
            raise ValueError("session_id 不能为空")
        if not allow_blank and (not isinstance(content, str) or not content.strip()):
            raise ValueError("消息内容不能为空")
        if not isinstance(content, str):
            content = str(content or "")
        rid = request_id or uuid.uuid4().hex
        with self._lock:
            rt = self._runtimes.get(session_id)
            runner = rt.runner if rt is not None else None
            exclusive = getattr(runner, "exclusive_request_id", "")
            if exclusive and (runner is not expected_runner or exclusive != rid):
                raise RuntimeError("本地 API 正在独占执行该会话")
            if expected_runner is not None and runner is not expected_runner:
                # 本轮终态解除独占后，调用者持有的旧 runner 仍不能借新 owner 提交消息。
                raise RuntimeError("会话执行归属已变化，请重新连接")
            current = self._running.get(session_id)
            if current is not None and current.request_id == rid:
                return rid
            pending = self._queues.get(session_id, ())
            if any(r.request_id == rid for r in pending):
                return rid
            completed = self._recent_locked().get(session_id, ())
            for previous, ok, _ in reversed(completed):
                if previous == rid:
                    return rid if ok is not None else ""
            if followup and parent_request_id and not self._can_follow_locked(session_id, parent_request_id):
                return ""
            rt = self._ensure_runtime_locked(session_id, self._clock())
            queue = self._queues.setdefault(session_id, deque())
            queue.append(
                PendingRequest(
                    request_id=rid,
                    session_id=session_id,
                    content=content,
                    title=title,
                    project=project,
                    enqueued_at=self._clock(),
                    extra=extra,
                    requires_runner=require_runner or rt.runner is not None,
                    followup=followup,
                )
            )
            rt.queued = True
            rt.refresh_idle(self._clock())
            dispatches, deliveries = self._pump_locked()
        self._flush_deferred_hooks()
        self._deliver_all(deliveries)
        self._dispatch_all(dispatches)
        return rid

    def _recent_locked(self) -> OrderedDict[str, deque[tuple[str, bool | None, bool]]]:
        # 热重载前已存在的服务实例不再经过 __init__。
        if not hasattr(self, "_completed"):
            self._completed = OrderedDict()
        return self._completed

    def _remember_locked(self, request: PendingRequest, succeeded: bool | None) -> None:
        """None 表示运行前已撤回，阻止同 ID 重放，但不改变实际执行过的轮次顺序。"""
        completed = self._recent_locked()
        sid = request.session_id
        recent = completed.setdefault(sid, deque(maxlen=128))
        recent.append((request.request_id, succeeded, request.followup))
        completed.move_to_end(sid)
        if len(completed) > 256:
            completed.popitem(last=False)

    def _can_follow_locked(self, sid: str, parent: str) -> bool:
        """允许跟随原请求及其连续成功的续发。遇到独立新轮、失败或停止即断开。"""
        for request in reversed(self._queues.get(sid, ())):
            if request.request_id == parent:
                return True
            if not request.followup:
                return False
        if current := self._running.get(sid):
            if current.stopping:
                return False
            if current.request_id == parent:
                return True
            if not current.followup:
                return False
        for rid, ok, followup in reversed(self._recent_locked().get(sid, ())):
            if ok is None:
                if rid == parent:
                    return False
                continue
            if not ok:
                return False
            if rid == parent:
                return True
            if not followup:
                return False
        return False

    def edit_followup(self, sid, request_id, content=None, **extra):
        """仅编辑尚未开始的续发。撤回和出队竞争时，绝不能中断已开始的请求。"""
        with self._lock:
            queue = self._queues.get(sid, ())
            request = next((r for r in queue if r.followup and r.request_id == request_id), None)
            if request is None:
                return False
            if content is not None:
                if not content.strip() and not extra.get("_user_content"):
                    return False
                request.content = content
                request.extra = dict(extra, _turn_id=request_id)
                return True
            self._remove_queued_locked(sid, request)
        self._notify_dropped([request])
        return True

    def stage_handoff(self, sid: str, request_id: str, window_id: str, *, title: str, content: str, text: str) -> bool:
        """与停止、删除和终态结算共用一把锁。每轮最多接受一份交接。"""
        with self._lock:
            run = self._running.get(sid)
            if not window_id or run is None or run.stopping or run.request_id != request_id or run.handoff is not None:
                return False
            from .action_queue import get_action_queue

            guard = get_action_queue().reserve_handoff(window_id, sid)
            run.handoff = (window_id, dict(expected_session_id=sid, title=title, content=content, text=text), guard)
            return True

    @staticmethod
    def _release_exclusive(runner: Any, requests: Iterable[PendingRequest]) -> None:
        exclusive = getattr(runner, "exclusive_request_id", "")
        if exclusive and any(request.request_id == exclusive for request in requests):
            runner.exclusive_request_id = ""

    def _remove_queued_locked(self, session_id: str, request: PendingRequest) -> None:
        """单条撤回与取消走同一路径。只释放该请求持有的独占状态。"""
        queue = self._queues[session_id]
        queue.remove(request)
        self._remember_locked(request, None)
        rt = self._runtimes.get(session_id)
        if rt is not None:
            self._release_exclusive(rt.runner, (request,))
        if not queue:
            self._clear_queue_locked(session_id)

    def _clear_queue_locked(self, session_id: str, *, forget: bool = False) -> list[PendingRequest]:
        dropped = self._queues.pop(session_id, ())
        if not forget:
            for request in dropped:
                self._remember_locked(request, None)
        rt = self._runtimes.get(session_id)
        if rt is not None:
            self._release_exclusive(rt.runner, dropped)
            rt.queued = False
            rt.refresh_idle(self._clock())
        return list(dropped)

    def _begin_stop_locked(self, session_id):
        req = self._running.get(session_id)
        if req is not None:
            req.begin_stop()
        return req, self._clear_queue_locked(session_id)

    @contextmanager
    def stopping_runner(self, session_id, runner):
        """引擎可能同步发回终态。先锁定原请求并摘下旧队列，锁外完成停止。"""
        with self._lock:
            rt = self._runtimes.get(session_id)
            owned = rt is not None and rt.runner is runner
            req, dropped = self._begin_stop_locked(session_id) if owned else (None, [])
        if not owned:
            yield None
            return
        try:
            yield req.request_id if req else ""
        finally:
            self._notify_dropped(dropped)
            if req is not None:
                self.publish(session_id, ev.RUN_STOPPED, {"request_id": req.request_id})

    def stop(self, session_id: str) -> bool:
        """停止当前请求，分别通知被取消的排队请求。"""
        with self._lock:
            req, dropped = self._begin_stop_locked(session_id)
            rt = self._runtimes.get(session_id)
            runner = rt.runner if rt is not None else None
        self._notify_dropped(dropped)
        if req is not None:
            turns.run_as(rt.version if rt else None, self._stop_run, session_id, req.request_id, runner)
            self.publish(session_id, ev.RUN_STOPPED, {"request_id": req.request_id})
        return req is not None or bool(dropped)

    def cancel_request(self, session_id: str, request_id: str) -> bool:
        """只取消指定请求。订阅方退出时保留同会话其他来源的消息。"""
        with self._lock:
            current = self._running.get(session_id)
            rt = self._runtimes.get(session_id)
            runner = rt.runner if rt is not None else None
            request = None
            if current is not None and current.request_id == request_id:
                current.begin_stop(preserve_followups=True)
            else:
                queue = self._queues.get(session_id, ())
                request = next((r for r in queue if r.request_id == request_id), None)
                if request is None:
                    return False
                self._remove_queued_locked(session_id, request)
        if request is not None:
            self._notify_dropped([request])
        else:
            turns.run_as(rt.version if rt else None, self._stop_run, session_id, request_id, runner)
            self.publish(session_id, ev.RUN_STOPPED, {"request_id": request_id})
        return True

    def pending_count(self, session_id: str) -> int:
        with self._lock:
            return len(self._queues.get(session_id) or ())

    def is_pending(self, session_id: str, request_id: str) -> bool:
        """请求是否仍在运行或排队（已被接受、尚未收尾）。"""
        rid = str(request_id or "")
        if not rid:
            return False
        with self._lock:
            run = self._running.get(session_id)
            if run is not None and run.request_id == rid:
                return True
            queue = self._queues.get(session_id)
            return bool(queue and any(r.request_id == rid for r in queue))

    def drop_pending(self, session_id: str) -> int:
        """丢弃该会话未派发的排队请求（用户停止/取消），逐条发 RUN_STOPPED 终态。

        终态事件带 request_id 且标 dropped：订阅端能收口排队卡片，activity 不动
        （不误删同会话 running 的活动行），也不清 running 的并行槽。
        """
        with self._lock:
            dropped = self._clear_queue_locked(session_id)
        self._notify_dropped(dropped)
        return len(dropped)

    def _notify_dropped(self, dropped: list[PendingRequest]) -> None:
        for req in dropped:
            try:
                self.publish(req.session_id, ev.RUN_STOPPED, {"request_id": req.request_id, "dropped": True})
            except Exception:  # noqa: BLE001 - 单条终态发布失败不拦其余
                logger.exception("[ConversationService] 丢弃排队请求终态发布失败")

    def runtime_alive(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._runtimes

    # ───────────── 会话运行时：每会话引擎绑定（P2b）─────────────
    def attach_runner(self, session_id: str, runner: Any) -> bool:
        """挂接会话引擎；本地 API 单轮独占时拒绝替换，终态恢复普通前端语义。"""
        if not session_id:
            return False
        now = self._clock()
        with self._lock:
            rt = self._ensure_runtime_locked(session_id, now)
            if rt.runner is not runner:
                if getattr(rt.runner, "exclusive_request_id", ""):
                    return False
                if getattr(runner, "exclusive_request_id", "") and (
                    rt.runner is not None or session_id in self._running or self._queues.get(session_id)
                ):
                    return False
            rt.runner = runner
            rt.last_active_at = now
        self._flush_deferred_hooks()
        return True

    def runner_of(self, session_id: str) -> Optional[Any]:
        with self._lock:
            rt = self._runtimes.get(session_id)
            return rt.runner if rt is not None else None

    def detach_runner(self, session_id: str, *, release: bool = True) -> Optional[Any]:
        """摘下会话级引擎句柄；release=True 时若运行时无引用则顺带释放。"""
        with self._lock:
            rt = self._runtimes.get(session_id)
            if rt is None:
                return None
            runner = rt.runner
            rt.runner = None
            if release:
                self._release_runtime_locked(session_id)
        self._flush_deferred_hooks()
        return runner

    # ───────────── 事件入口（引擎 / worker 上报）─────────────
    def publish(self, session_id: str, event_type: str, payload: Optional[dict] = None) -> dict:
        """发布一个会话事件：分配 seq、推进活动表、投递给该会话订阅者。

        ``run_finished`` / ``run_stopped`` 会结束该会话的 run 槽并触发下一轮调度。
        """
        payload = _event_copy(payload or {})
        handoff = None
        closing_gate = None
        dropped = []
        deliveries: list[str] = []
        dispatches: list[tuple[str, PendingRequest]] = []
        with self._lock:
            is_dropped = bool(payload.get("dropped"))
            # 带轮次身份的事件必须在分配序号、写快照前验证。队列退回通知属于未运行的请求。
            want_rid = str(payload.get("request_id") or "")
            run = self._running.get(session_id)
            # 引擎处理答复时可能同步发出下一次交互，甚至复用同一个 call_id。
            # 在分配事件序号前核对发起交互时的序号；中间的流式事件不影响匹配。
            stale_reply = False
            if event_type in (ev.QUESTION_ANSWERED, ev.PERMISSION_DECIDED):
                pending = self._pending.get(session_id) or {}
                expected = ev.QUESTION_REQUESTED if event_type == ev.QUESTION_ANSWERED else ev.PERMISSION_REQUESTED
                stale_reply = (
                    pending.get("type") != expected
                    or (payload.get("call_id") and pending.get("call_id") != payload["call_id"])
                    or (payload.get("interaction_seq") is not None and pending.get("seq") != payload["interaction_seq"])
                )
            if stale_reply or (not is_dropped and want_rid and (run is None or run.request_id != want_rid)):
                return {
                    **payload,
                    "session_id": session_id,
                    "type": event_type,
                    "seq": self._seq.get(session_id, 0),
                    "ts": self._wall(),
                    "stale": True,
                }
            if not is_dropped and run is not None and run.stopping and event_type == ev.RUN_FINISHED:
                event_type = ev.RUN_STOPPED
                payload = {"request_id": run.request_id, "ok": False}
            event = self._emit_locked(session_id, event_type, payload, deliveries)
            runtime = self._runtimes.get(session_id)
            terminal = event_type in (ev.RUN_FINISHED, ev.RUN_STOPPED) and not is_dropped
            if terminal:
                current = run
                if current is not None:
                    # 预处理也可能在创建推理连接之前失败。只关闭本次运行的投递许可。
                    gate = getattr(runtime.runner, "interjections", None) if runtime else None
                    if gate is not None and gate.request_id == current.request_id:
                        closing_gate = gate
                    if event_type == ev.RUN_FINISHED and want_rid == current.request_id and payload.get("ok", True):
                        handoff = current.handoff
                    current.handoff = None
                preserve_followups = bool(
                    event_type == ev.RUN_STOPPED and current is not None and getattr(current, "preserve_followups", False)
                )
                if not preserve_followups and (event_type == ev.RUN_STOPPED or not payload.get("ok", True)):
                    queue = self._queues.get(session_id)
                    if queue:
                        dropped = [r for r in queue if r.followup]
                        if dropped:
                            for request in dropped:
                                self._remember_locked(request, None)
                            self._queues[session_id] = deque(r for r in queue if not r.followup)
                            if not self._queues[session_id]:
                                self._clear_queue_locked(session_id)
                self._finish_run_locked(session_id, event_type == ev.RUN_FINISHED and bool(payload.get("ok", True)))
            # 活动表会同步调用监听者。先将本轮彻底收口，避免重入取消清掉下一轮的执行槽。
            self.activity_table.apply_event(session_id, event_type, payload, seq=event["seq"], ts=event["ts"])
            if terminal:
                dispatches, more = self._pump_locked()
                deliveries.extend(more)
        if closing_gate is not None:
            closing_gate.close()
        self._flush_deferred_hooks()
        if event_type in (ev.RUN_FINISHED, ev.RUN_STOPPED) and not is_dropped and not event.get("stale"):
            try:
                from ...dependencies import base_events, event_bus

                ok = bool(payload.get("ok", event_type == ev.RUN_FINISHED))
                turns.run_as(
                    runtime.version if runtime else None,
                    event_bus().publish,
                    base_events.EV_TURN_ENDED,
                    session_id=session_id,
                    turn_id=str(payload.get("request_id") or event.get("request_id") or ""),
                    reason=(
                        "completed"
                        if event_type == ev.RUN_FINISHED and ok
                        else "failed"
                        if event_type == ev.RUN_FINISHED
                        else "cancelled"
                    ),
                    ok=ok,
                    error=str(payload.get("error") or ""),
                )
            except Exception as exc:  # noqa: BLE001 - 插件观察者不能改变回合收尾
                logger.debug(f"[ConversationService] 发布 turn_ended 失败: {exc}")
        self._deliver_all(deliveries)
        self._notify_dropped(dropped)
        # 先交付终态，再发出就绪动作。观察者可以同步消费，不能在会话锁中调用。
        if handoff and len(handoff) == 3:
            from .action_queue import get_action_queue

            window_id, body, guard = handoff
            if not get_action_queue().enqueue(window_id, "handoff", body, _handoff_guard=guard):
                logger.warning("[ConversationService] 目标窗口或会话已撤销，或已有冲突动作，交接未执行")
        self._dispatch_all(dispatches, continuation=True)
        # 重入投递时，订阅者可能尚未收到这一条。返回值不能与队列或快照共用。
        return _event_copy(event)

    # ───────────── 资源管控 ─────────────
    def add_release_hook(self, hook: ReleaseHook) -> None:
        with self._lock:
            if hook not in self._release_hooks:
                self._release_hooks.append(hook)

    def remove_release_hook(self, hook: ReleaseHook) -> None:
        with self._lock:
            try:
                self._release_hooks.remove(hook)
            except ValueError:
                pass

    def release_runtime(self, session_id: str) -> bool:
        """显式释放无引用的运行时（有订阅者或 run 活跃时拒绝）。"""
        with self._lock:
            ok = self._release_runtime_locked(session_id)
        self._flush_deferred_hooks()
        return ok

    def sweep(self, now: Optional[float] = None) -> list[str]:
        """冷却回收：释放超过 idle_ttl 的无引用运行时；仍超驻留上限再驱逐最久未用。"""
        now = self._clock() if now is None else now
        freed: list[str] = []
        with self._lock:
            for sid, rt in list(self._runtimes.items()):
                if rt.pinned:
                    continue
                since = rt.idle_since if rt.idle_since is not None else rt.last_active_at
                if now - since >= self.policy.idle_ttl_s and self._release_runtime_locked(sid):
                    freed.append(sid)
            while len(self._runtimes) > self.policy.max_runtimes:
                victims = [r for r in self._runtimes.values() if not r.pinned]
                if not victims:
                    break
                victim = min(victims, key=lambda r: r.last_active_at)
                if not self._release_runtime_locked(victim.session_id):
                    break
                freed.append(victim.session_id)
        self._flush_deferred_hooks()
        return freed

    # ───────────── 内部（调用方必须持锁）─────────────
    def _ensure_runtime_locked(self, session_id: str, now: float) -> SessionRuntime:
        rt = self._runtimes.get(session_id)
        if rt is not None:
            rt.last_active_at = now
            return rt
        if len(self._runtimes) >= self.policy.max_runtimes:
            victims = sorted(
                (r for r in self._runtimes.values() if not r.pinned),
                key=lambda r: r.last_active_at,
            )
            overflow = len(self._runtimes) - self.policy.max_runtimes + 1
            for victim in victims[:overflow]:
                self._release_runtime_locked(victim.session_id)
        rt = SessionRuntime(session_id, now)
        self._runtimes[session_id] = rt
        return rt

    def _release_runtime_locked(self, session_id: str) -> bool:
        rt = self._runtimes.get(session_id)
        if rt is None or rt.pinned:
            return False
        del self._runtimes[session_id]
        getattr(self, "_context_activities", {}).pop(session_id, None)
        for hook in self._release_hooks:
            self._deferred_hooks.append((hook, session_id, rt.version))
        return True

    def _note_locked(self, session_id, event, data):
        rt = self._runtimes.get(session_id)
        self._interaction_notes.append((session_id, event, data, rt.version if rt else None))

    def _emit_locked(self, session_id: str, event_type: str, payload: dict, deliveries: list[str]) -> dict:
        seq = self._seq.get(session_id, 0) + 1
        self._seq[session_id] = seq
        event = {**payload, "session_id": session_id, "type": event_type, "seq": seq, "ts": self._wall()}
        running = self._running.get(session_id)
        if running is not None:
            event.setdefault("request_id", running.request_id)
        if event_type in (ev.PERMISSION_REQUESTED, ev.QUESTION_REQUESTED):
            previous = self._pending.get(session_id)
            if (
                isinstance(previous, dict)
                and previous.get("type") == ev.QUESTION_REQUESTED
                and (event_type != ev.QUESTION_REQUESTED or previous.get("call_id") != payload.get("call_id"))
            ):
                self._note_locked(
                    session_id,
                    "closed",
                    {
                        "session_id": session_id,
                        "call_id": str(previous.get("call_id") or ""),
                        "reason": "replaced",
                    },
                )
            # since 用单调时钟：会话级提问超时以「提问发生时刻」为起点（非切回前台时刻）
            self._pending[session_id] = {**payload, "type": event_type, "seq": seq, "since": self._clock()}
            if event_type == ev.QUESTION_REQUESTED:
                self._note_locked(session_id, "asked", dict(self._pending[session_id]))
        elif not payload.get("dropped") and event_type in (
            ev.PERMISSION_DECIDED,
            ev.QUESTION_ANSWERED,
            ev.RUN_STARTED,
            ev.RUN_FINISHED,
            ev.RUN_STOPPED,
            ev.ERROR,
        ):
            removed = self._pending.pop(session_id, None)
            if isinstance(removed, dict) and removed.get("type") == ev.QUESTION_REQUESTED:
                reason = {
                    ev.QUESTION_ANSWERED: "answered",
                    ev.RUN_STARTED: "started",
                    ev.RUN_FINISHED: "finished",
                    ev.RUN_STOPPED: "stopped",
                    ev.ERROR: "error",
                }.get(event_type, "closed")
                self._note_locked(
                    session_id,
                    "closed",
                    {
                        "session_id": session_id,
                        "call_id": str(removed.get("call_id") or ""),
                        "reason": reason,
                    },
                )
        rt = self._runtimes.get(session_id)
        if rt is not None and not event.get("dropped"):
            if running is not None and event_type in (ev.STREAM_CHUNK, ev.REASONING, ev.OUTPUT_PHASE_FINISHED):
                units = 1 if event_type == ev.OUTPUT_PHASE_FINISHED else len(str(payload.get("text") or ""))
                running.preview_units = getattr(running, "preview_units", 0) + units
            if event_type in (ev.RUN_STARTED, ev.RUN_FINISHED, ev.RUN_STOPPED):
                rt.stream.invoke("clear")
                getattr(self, "_context_activities", {}).pop(session_id, None)
            elif rt.run_active and event_type == ev.CONTEXT_ACTIVITY:
                # 旧 SessionRuntime 的槽位不可热替换；跟随会话生命周期在服务锁下维护。
                activity = dict(payload)
                activity.pop("request_id", None)
                self.__dict__.setdefault("_context_activities", {})[session_id] = activity
            elif rt.run_active and event_type in (ev.STREAM_CHUNK, ev.REASONING):
                key = "text" if event_type == ev.STREAM_CHUNK else "reasoning"
                text = str(payload.get("text") or "")
                rt.stream.invoke("append", key, text)
                if running is not None:
                    if not hasattr(running, "phase_chars"):
                        running.phase_chars = {}
                    running.phase_chars[key] = running.phase_chars.get(key, 0) + len(text)
            elif rt.run_active and event_type == ev.OUTPUT_PHASE_FINISHED and running is not None:
                sizes = getattr(running, "phase_chars", {})
                if payload.get("phase") == "retry" and sizes:
                    # 仅重试路径合并快照。已确认的工具轮保留在同一个回复里。
                    stream = rt.stream.invoke("snapshot")
                    rt.stream.invoke("clear")
                    for key, text in stream.items():
                        if size := sizes.get(key):
                            text = text[:-size]
                        if text:
                            rt.stream.invoke("append", key, text)
                sizes.clear()
        subscriptions = tuple(rt.subscriptions) if rt is not None else ()
        # RUN_STARTED 仅表示占槽。确认引擎启动后才移除队列卡，预处理失败时保留尚未写入的提问。
        if (
            running is not None
            and running.followup
            and not event.get("dropped")
            and event_type in (ev.STREAM_STARTED, ev.RUN_FINISHED, ev.RUN_STOPPED)
        ):
            accepted = event_type == ev.STREAM_STARTED or (event_type == ev.RUN_FINISHED and payload.get("ok", True))
            if not accepted:
                from .message_content import user_turn_id

                session = getattr(rt.runner, "session", None) if rt else None
                messages = getattr(session, "messages", None) or ()
                accepted = any(user_turn_id(m) == running.request_id for m in reversed(messages))
            event["followup_accepted"] = accepted
        # 窗口切走会取消视图订阅，排队卡仍由原窗口持有。
        queue_event = event.get("dropped") or "followup_accepted" in event
        owner = getattr(rt.runner, "queue_drop_sink", None) if rt is not None and queue_event else None
        # 与 seq 一起入队，先占用本会话的投递权，再通知可能同步触发 stop 的活动监听者。
        if subscriptions or owner is not None:
            if not hasattr(self, "_deliveries"):  # 热更新前创建的服务
                self._deliveries = {}
            queue = self._deliveries.get(session_id)
            if queue is None:
                self._deliveries[session_id] = queue = deque()
                deliveries.append(session_id)
            queue.append((subscriptions, owner, event, rt.version if rt else None))
        return event

    def _pump_locked(self) -> tuple[list[tuple[str, PendingRequest]], list[str]]:
        """在并行上限内按入队顺序派发；返回 (待派发, 待投递)。"""
        dispatches: list[tuple[str, PendingRequest]] = []
        deliveries: list[str] = []
        limit = max(1, int(self.policy.max_parallel_runs))
        while len(self._running) < limit:
            # 空队列及时删除。旧会话再次排队时按本次请求时间排序。
            sid = min(
                (key for key in self._queues if key not in self._running),
                key=lambda key: self._queues[key][0].enqueued_at,
                default=None,
            )
            if sid is None:
                break
            queue = self._queues[sid]
            req = queue.popleft()
            if not queue:
                del self._queues[sid]
            now = self._clock()
            rt = self._ensure_runtime_locked(sid, now)
            rt.queued = bool(queue)
            rt.run_active = True
            rt.current_request_id = req.request_id
            rt.refresh_idle(now)
            if rt.version is None:
                rt.version = turns.begin_dispatch()
            turns.pin(self, (sid, req.request_id))
            self._running[sid] = req
            payload: dict[str, Any] = {"request_id": req.request_id, "title": req.title, "project": req.project}
            if req.followup:
                payload["followup"] = True
            if req.extra.get("_hook_injected") and req.extra.get("_delivery_id"):
                # 由内部投递唤醒时，前端需要为新回复准备独立视图。正文仍只存在于模型上下文。
                payload["delivery_id"] = str(req.extra["_delivery_id"])
                payload["source"] = str(req.extra.get("_hook_event") or "SessionSend")
            if req.extra.get("_hook_event") == "TeamMail" and (mail := req.extra.get("_team_mail")):
                payload["team_mail"] = dict(mail)
                payload["team_text"] = req.content
            event = self._emit_locked(sid, ev.RUN_STARTED, payload, deliveries)
            self.activity_table.apply_event(sid, ev.RUN_STARTED, payload, seq=event["seq"], ts=event["ts"])
            dispatches.append((sid, req))
        return dispatches, deliveries

    def _finish_run_locked(self, session_id: str, succeeded: bool) -> None:
        if run := self._running.pop(session_id, None):
            # 与派发共用锁，先登记完成再允许监听者重入。冷却释放后仍能去重。
            self._remember_locked(run, succeeded)
            turns.release(self, (session_id, run.request_id))
        rt = self._runtimes.get(session_id)
        if rt is not None:
            if run is not None:
                self._release_exclusive(rt.runner, (run,))
            rt.run_active = False
            rt.current_request_id = ""
            rt.refresh_idle(self._clock())

    # ───────────── 锁外执行（回调 / 钩子）─────────────
    def _flush_deferred_hooks(self) -> None:
        with self._lock:
            if not self._deferred_hooks and not self._interaction_notes:
                return
            hooks, self._deferred_hooks = self._deferred_hooks, []
            notes, self._interaction_notes = self._interaction_notes, []
            listeners = tuple(self._question_listeners) if notes else ()
        if notes and listeners:
            for session_id, event, data, version in notes:
                for listener in listeners:
                    try:
                        turns.run_as(version, listener, session_id, event, _event_copy(data))
                    except Exception:  # noqa: BLE001 - 提问监听者异常不得打断服务主流程
                        logger.exception("[ConversationService] 提问监听者调用失败")
        for hook, session_id, version in hooks:
            turns.run_as(version, self._call_hook, hook, session_id)

    @staticmethod
    def _call_hook(fn: Callable[..., Any], *args: Any) -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - 钩子异常不得打断服务主流程
            logger.exception("[ConversationService] 钩子调用失败")

    def _deliver_all(self, deliveries: list[str]) -> None:
        """每个会话仅由首个发布者锁外排空。重入或并发发布只追加，其他会话可独立投递。"""
        for sid in deliveries:
            while True:
                with self._lock:
                    queue = self._deliveries[sid]
                    if not queue:
                        del self._deliveries[sid]
                        break
                    subscriptions, owner, event, version = queue.popleft()
                for sub in subscriptions:
                    if not sub.active:
                        continue
                    if owner is not None and sub.sink == owner:
                        owner = None
                    self._deliver_one(version, sub.sink, sid, event)
                if owner is not None:
                    self._deliver_one(version, owner, sid, event)

    @staticmethod
    def _deliver_one(version, sink, sid, event):
        try:
            turns.run_as(version, sink, sid, _event_copy(event))
        except Exception:  # noqa: BLE001 - 订阅者异常隔离
            logger.exception("[ConversationService] 订阅者回调失败")

    def is_current_request(self, session_id: str, request_id: str) -> bool:
        with self._lock:
            run = self._running.get(session_id)
            return run is not None and run.request_id == request_id

    def refresh_idle_session_version(self, session_id):
        """用户确认刷新才换代；在途 run、排队、审批不会被抢占。"""
        with self._lock:
            runtime = self._runtimes.get(session_id)
            if runtime is None or runtime.run_active or runtime.queued:
                return False
            if session_id in self._running or self._queues.get(session_id) or session_id in self._pending:
                return False
            # 旧 Version 仍由延迟回调/执行分支持有；下一轮才绑定新版本。
            runtime.version = None
            return True

    def session_version(self, session_id):
        """在首次派发时确定版本。空白页和仅查看历史的订阅不提前绑定。"""
        with self._lock:
            runtime = self._runtimes.get(session_id)
            if runtime is None:
                return None
            if runtime.version is None:
                runtime.version = turns.Version()
            return runtime.version

    def _dispatch_all(self, dispatches: list[tuple[str, PendingRequest]], *, continuation: bool = False) -> None:
        if not dispatches:
            return
        # start 可以同步结束或拒绝请求。把腾出空位后的派发交给当前线程迭代执行，
        # 避免递归耗尽调用栈。主动 send 仍能立即启动另一个独立会话。
        local = getattr(self, "_dispatch_local", None)
        if local is None:  # 热更新前创建的实例
            local = self.__dict__.setdefault("_dispatch_local", threading.local())
        previous = getattr(local, "pending", None)
        if continuation and previous is not None:
            previous.append(dispatches)
            return
        local.pending = pending = deque([dispatches])
        try:
            while pending:
                batch = pending.popleft()
                if not turns.defer_start(self._dispatch_all, batch):
                    self._dispatch_batch(batch)
        finally:
            local.pending = previous

    def _dispatch_batch(self, dispatches: list[tuple[str, PendingRequest]]) -> None:
        for session_id, req in dispatches:
            with self._lock:
                rt = self._runtimes.get(session_id)
                runner = rt.runner if rt is not None else None
                # 锁外派发前复核：期间被 stop/forget 收掉的请求不得再打到（可能已清理的）runner
                # 删除再恢复的会话可以复用两个 ID，必须核对仍是原来的请求对象。
                still_current = rt is not None and rt.run_active and self._running.get(session_id) is req
                version = self.session_version(session_id) if still_current else None
            if version is None:
                continue
            start = getattr(runner, "start", None)
            if callable(start):
                try:
                    ok = version.run(start, req)
                except Exception:  # noqa: BLE001 - 会话 runner 异常要收口状态、释放并行槽
                    logger.exception("[ConversationService] 会话 runner 启动 run 失败")
                    ok = False
                if ok is False:
                    self.publish(
                        session_id,
                        ev.ERROR,
                        {"message": "派发失败", "request_id": req.request_id},
                    )
                    self.publish(
                        session_id,
                        ev.RUN_FINISHED,
                        {"ok": False, "error": "派发失败", "request_id": req.request_id},
                    )
                continue
            dispatcher = self.dispatcher
            if not callable(dispatcher):
                # 纯事件服务允许外部驱动。已经接受的引擎请求不能静默占用并行槽。
                if req.requires_runner:
                    self.publish(
                        session_id,
                        ev.RUN_FINISHED,
                        {"ok": False, "error": "会话引擎已释放", "request_id": req.request_id},
                    )
                continue
            try:
                version.run(dispatcher, session_id, req)
            except Exception:  # noqa: BLE001 - 派发失败要收口状态、释放并行槽
                logger.exception("[ConversationService] 派发 run 失败")
                self.publish(
                    session_id,
                    ev.ERROR,
                    {"message": "派发失败", "request_id": req.request_id},
                )
                self.publish(
                    session_id,
                    ev.RUN_FINISHED,
                    {"ok": False, "error": "派发失败", "request_id": req.request_id},
                )

    def _stop_run(self, session_id: str, request_id: str, runner: Any = None) -> None:
        """停止一个 run：优先会话 runner.stop，其次宿主 stopper 兼容回调。"""
        stop = getattr(runner, "stop", None)
        if callable(stop):
            self._call_hook(stop, request_id)
            return
        if callable(self.stopper):
            self._call_hook(self.stopper, session_id, request_id)
