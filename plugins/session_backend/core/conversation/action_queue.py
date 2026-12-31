# -*- coding: utf-8 -*-
"""会话动作队列：插件调用会话控制能力只入队，本轮结束后由主线程按序执行。

为什么需要排队：插件工具在 worker 线程里执行，调用「中断会话」停的
正是跑着这个工具的 worker，同步执行必然死锁（等自己返回）。入队 + 本轮结束
drain 是唯一安全时序。

窗口标识用于找到宿主。去重、失败回滚和停止按 expected_session_id 隔离。
"""

from __future__ import annotations

import threading
from collections import defaultdict, deque
from typing import Callable, Deque, Dict, List, Optional
from weakref import WeakValueDictionary

try:  # 项目日志统一走 loguru；标准 logging 无 InterceptHandler，输出会进黑洞
    from loguru import logger
except Exception:  # pragma: no cover - loguru 缺失时退回标准 logging
    import logging

    logger = logging.getLogger(__name__)

# 同一队列中最多保留一次的动作（重复登记无意义且会重复停流/重复建会话）
_DEDUP = frozenset({"interrupt", "new", "handoff"})

# 清除同源临时提示或未定向的旧式 send，保留明确发给该会话的普通消息。
# 典型场景：auto_compact 先入队补写提示 send(ephemeral)，模型随后入队
# interrupt/new/send(继续指令)。两条 send 都执行时，第一条的 worker 先启动，
# 第二条撞上 "Already streaming" 回滚 UI（_is_streaming=False + 按钮切回发送态），
# 而真实 worker 仍在跑 → 按钮中止不了对话。
_DISCARD_SEND = frozenset({"interrupt", "new", "handoff"})


# 入队观察者：enqueue 成功后回调 observer(window_id)。回调在入队线程同步执行
# （通常是 worker 线程，也可能是主线程），只允许做线程安全的调度动作
# （如 pyqtSignal.emit），严禁直接触碰 UI 对象；注册方用弱引用自防生命周期。
_enqueue_observers: List[Callable[[str], None]] = []


def add_enqueue_observer(observer: Callable[[str], None]) -> None:
    """注册入队观察者（去重）。"""
    if observer not in _enqueue_observers:
        _enqueue_observers.append(observer)


def remove_enqueue_observer(observer: Callable[[str], None]) -> None:
    """注销入队观察者（窗口销毁时调用，防泄漏）。"""
    try:
        _enqueue_observers.remove(observer)
    except ValueError:
        pass


# 实时动作处理器：不入队、由注册方（主线程）在收到回调后立即执行。
# 与 enqueue 的区别是绕开「本轮对话结束才 drain」的时序约束——用于
# team_spawn 这类必须实时生效的 UI 动作。回调同样在调用线程同步执行，
# 只允许做线程安全调度（pyqtSignal.emit），严禁直接触碰 UI。
# 多窗口各自注册一个处理器：处理器自己比对 window_id，命中返回 True。
_immediate_handlers: Dict[str, List[Callable[[str, dict], bool]]] = {}


def register_immediate_handler(action: str, handler: Callable[[str, dict], bool]) -> None:
    """注册实时动作处理器（多窗口并存时按 window_id 命中）。"""
    handlers = _immediate_handlers.setdefault(str(action), [])
    if handler not in handlers:
        handlers.append(handler)


def unregister_immediate_handler(action: str, handler: Callable[[str, dict], bool]) -> None:
    handlers = _immediate_handlers.get(str(action))
    if not handlers:
        return
    try:
        handlers.remove(handler)
    except ValueError:
        pass
    if not handlers:
        _immediate_handlers.pop(str(action), None)


def submit_immediate(window_id: str, action: str, payload: Optional[dict] = None) -> bool:
    """交给实时处理器执行；无处理器命中时返回 False（调用方回退入队）。"""
    handlers = _immediate_handlers.get(str(action))
    if not handlers:
        return False
    for handler in tuple(handlers):
        try:
            if handler(str(window_id or ""), dict(payload or {})):
                return True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 实时动作 {action} 提交失败: {e}")
    return False


class _HandoffGuard:
    """由尚未结算的交接持有；没有交接时不保留窗口历史。"""


class WindowActionQueue:
    """窗口定位宿主，会话决定动作的归属。锁外执行观察者和处理器。"""

    def __init__(self):
        self._queues: Dict[str, Deque[dict]] = defaultdict(deque)
        self._draining: dict[str, str] = {}
        self._lock = threading.RLock()
        self._handoff_guards = WeakValueDictionary()

    @staticmethod
    def _owner(item: dict) -> str:
        return str(item["payload"].get("expected_session_id") or "")

    def reserve_handoff(self, window_id: str, session_id: str) -> _HandoffGuard:
        """记录交接所属窗口/会话的当前代际，clear 会撤销这份尚未结算的交接。"""
        key = (str(window_id or "").strip(), str(session_id or ""))
        with self._lock:
            guard = self._handoff_guards.get(key)
            if guard is None:
                guard = _HandoffGuard()
                self._handoff_guards[key] = guard
            return guard

    def enqueue(
        self, window_id: str, action: str, payload: Optional[dict] = None, *, _handoff_guard: _HandoffGuard | None = None
    ) -> bool:
        wid = str(window_id or "").strip()
        if not wid:
            return False
        if action == "handoff" and (payload or {}).get("source_request_id"):
            # 拒绝旧执行端发来的未结算动作，不能在 UI 猜测是否成功。
            return False
        item = {"action": action, "payload": dict(payload or {})}
        sid = self._owner(item)
        with self._lock:
            if _handoff_guard is not None and (
                action != "handoff" or self._handoff_guards.get((wid, sid)) is not _handoff_guard
            ):
                return False
            if self._draining.get(wid) == sid:
                return False
            queue = self._queues[wid]
            if action in _DEDUP and any(
                self._owner(old) == sid
                and old["action"] in _DEDUP
                and (old["action"] == action or "handoff" in (old["action"], action))
                for old in queue
            ):
                return False
            if action in _DISCARD_SEND:
                self._queues[wid] = queue = deque(
                    old
                    for old in queue
                    if old["action"] != "send"
                    or self._owner(old) != sid
                    or (sid and not old["payload"].get("ephemeral"))
                )
            queue.append(item)
        # 通知观察者：空闲期入队的动作（如定时器 session.send）没有
        # _on_stream_finished 末尾的 drain 时机可等，必须由观察方立即调度消费；
        # busy 期入队由观察方自行判忙跳过，维持「本轮结束 drain」原契约。
        for observer in tuple(_enqueue_observers):
            try:
                observer(wid)
            except Exception as e:  # noqa: BLE001 - 单个观察者异常不影响入队结果
                logger.debug(f"[ActionQueue] 入队观察者异常: {e}")
        return True

    def take_pending(self, window_id: str) -> List[dict]:
        """只移交已由会话服务确认的动作。"""
        with self._lock:
            return list(self._queues.pop(window_id, ()))

    def peek(self, window_id: str) -> List[dict]:
        """只读插件也能查看队列，交接文档只允许执行处理器读取。"""
        result = []
        with self._lock:
            for item in self._queues.get(window_id, ()):
                payload = dict(item["payload"])
                if item["action"] == "handoff":
                    payload = {"expected_session_id": self._owner(item)}
                result.append({"action": item["action"], "payload": payload})
        return result

    def clear(self, window_id: str) -> None:
        with self._lock:
            self._queues.pop(window_id, None)
            for key in tuple(self._handoff_guards):
                if key[0] == window_id:
                    self._handoff_guards.pop(key, None)

    def discard_handoffs(self, session_id: str) -> None:
        """来源会话被删除，撤销所有尚未执行的交接（包括还未结算的代际）。"""
        sid = str(session_id or "")
        with self._lock:
            for key in tuple(self._handoff_guards):
                if key[1] == sid:
                    self._handoff_guards.pop(key, None)
            for wid, queue in tuple(self._queues.items()):
                kept = deque(item for item in queue if item["action"] != "handoff" or self._owner(item) != sid)
                if kept:
                    self._queues[wid] = kept
                else:
                    self._queues.pop(wid, None)

    def _discard(self, wid: str, owners: set[str]) -> None:
        for sid in owners:
            self._handoff_guards.pop((wid, sid), None)
        kept = deque(item for item in self._queues.get(wid, ()) if self._owner(item) not in owners)
        if kept:
            self._queues[wid] = kept
        else:
            self._queues.pop(wid, None)

    def clear_for_session(self, window_id: str, session_id: str, *, include_unbound: bool = True) -> None:
        with self._lock:
            owners = {str(session_id or "")}
            if include_unbound:
                owners.add("")
            self._discard(window_id, owners)

    def rebase_expected_session(self, window_id: str, old_session_id: str, new_session_id: str) -> int:
        """旧式 new + send 仅改写同批次中的第一条继续指令。"""
        if not (window_id and old_session_id and new_session_id) or old_session_id == new_session_id:
            return 0
        with self._lock:
            for item in self._queues.get(window_id, ()):
                if self._owner(item) == old_session_id and item["action"] == "send":
                    item["payload"]["expected_session_id"] = new_session_id
                    return 1
        return 0

    def drain(
        self, window_id: str, handlers: Dict[str, Callable[[dict], None]], *, blocked: set[str] | None = None
    ) -> int:
        """按序执行就绪动作。一个会话失败只撤销本会话的后续动作。"""
        wid = str(window_id or "").strip()
        blocked = blocked or set()
        done = 0
        while True:
            with self._lock:
                if wid in self._draining:
                    return done
                queue = self._queues.get(wid)
                if not queue:
                    return done
                item = next(
                    (x for x in queue if self._owner(x) not in blocked),
                    None,
                )
                if item is None:
                    return done
                queue.remove(item)
                if not queue:
                    self._queues.pop(wid, None)
                sid = self._owner(item)
                self._draining[wid] = sid
            try:
                handlers[item["action"]](item["payload"])
                done += 1
            except Exception:
                logger.exception(f"[ActionQueue] {item['action']} 失败，取消该会话后续动作")
                with self._lock:
                    self._discard(wid, {sid})
            finally:
                with self._lock:
                    self._draining.pop(wid, None)


_QUEUE = WindowActionQueue()


def get_action_queue() -> WindowActionQueue:
    """进程内单例（队列自身按 window_id 隔离）"""
    return _QUEUE
