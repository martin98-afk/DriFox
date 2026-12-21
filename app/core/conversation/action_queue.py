# -*- coding: utf-8 -*-
"""窗口级动作队列：插件调用会话控制能力只入队，本轮结束后由主线程按序执行。

为什么需要排队：插件工具在 worker 线程里执行，调用「中断会话」停的
正是跑着这个工具的 worker，同步执行必然死锁（等自己返回）。入队 + 本轮结束
drain 是唯一安全时序。

窗口隔离：队列按 window_id 分开。拿不到 window_id 一律拒绝入队——写操作
回退到「活跃窗口」会在多窗口同时触发时串窗（A 的动作切走 B 的会话）。
"""

from __future__ import annotations

import logging
from collections import defaultdict, deque
from typing import Callable, Deque, Dict, List, Optional

try:  # 项目日志统一走 loguru；标准 logging 无 InterceptHandler，输出会进黑洞
    from loguru import logger
except Exception:  # pragma: no cover - loguru 缺失时退回标准 logging
    import logging

    logger = logging.getLogger(__name__)

# 同一队列中最多保留一次的动作（重复登记无意义且会重复停流/重复建会话）
_DEDUP = frozenset({"interrupt", "new"})

# 入队这两个动作时丢弃队列中尚未执行的 send：它们属于旧会话。
# 典型场景：auto_compact 先入队补写提示 send(ephemeral)，模型随后入队
# interrupt/new/send(继续指令)。两条 send 都执行时，第一条的 worker 先启动，
# 第二条撞上 "Already streaming" 回滚 UI（_is_streaming=False + 按钮切回发送态），
# 而真实 worker 仍在跑 → 按钮中止不了对话。
_DISCARD_SEND = frozenset({"interrupt", "new"})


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


class WindowActionQueue:
    """按 window_id 隔离的动作队列"""

    def __init__(self):
        self._queues: Dict[str, Deque[dict]] = defaultdict(deque)
        self._draining: Dict[str, bool] = {}

    def enqueue(self, window_id: str, action: str, payload: Optional[dict] = None) -> bool:
        """入队，返回是否被接受

        线程安全：deque.append 在 GIL 下原子；不触碰任何 UI 对象。
        """
        wid = str(window_id or "").strip()
        if not wid:
            logger.warning("[ActionQueue] 拒绝入队：window_id 为空")
            return False
        if self._draining.get(wid):
            logger.info(f"[ActionQueue] 拒绝入队：窗口 {wid} 正在执行动作")
            return False
        queue = self._queues[wid]
        if action in _DEDUP and any(item["action"] == action for item in queue):
            return False
        if action in _DISCARD_SEND and any(item["action"] == "send" for item in queue):
            self._queues[wid] = queue = deque(item for item in queue if item["action"] != "send")
            logger.info(f"[ActionQueue] {action} 入队：丢弃旧会话排队的 send")
        queue.append({"action": action, "payload": dict(payload or {})})
        # 通知观察者：空闲期入队的动作（如定时器 session.send）没有
        # _on_stream_finished 末尾的 drain 时机可等，必须由观察方立即调度消费；
        # busy 期入队由观察方自行判忙跳过，维持「本轮结束 drain」原契约。
        for observer in tuple(_enqueue_observers):
            try:
                observer(wid)
            except Exception as e:  # noqa: BLE001 - 单个观察者异常不影响入队结果
                logger.debug(f"[ActionQueue] 入队观察者异常: {e}")
        return True

    def peek(self, window_id: str) -> List[dict]:
        """查看待执行动作（只读副本）"""
        return list(self._queues.get(str(window_id or ""), ()))

    def clear(self, window_id: str) -> None:
        wid = str(window_id or "")
        self._queues.pop(wid, None)
        self._draining.pop(wid, None)

    def clear_for_session(self, window_id: str, session_id: str) -> None:
        """清除队列中属于指定会话（或无 expected_session_id 的窗口级）的动作。

        统一会话下同一窗口可并行多个会话：停止当前会话不得误清后台会话
        已登记的动作（其 expected_session_id 指向别的会话）。
        """
        wid = str(window_id or "")
        sid = str(session_id or "")
        if self._draining.get(wid):
            return
        queue = self._queues.get(wid)
        if not queue:
            return
        kept = deque(
            item
            for item in queue
            if str((item.get("payload") or {}).get("expected_session_id") or "") not in ("", sid)
        )
        if kept:
            self._queues[wid] = kept
        else:
            self._queues.pop(wid, None)
            self._draining.pop(wid, None)

    def rebase_expected_session(self, window_id: str, old_session_id: str, new_session_id: str) -> int:
        """把队列中尚未执行的 expected_session_id 从 old 改为 new（交接链路用）。

        交接三连（interrupt → new → send）的每个动作入队时都按发起会话填
        expected_session_id。new 执行后当前会话已换成新会话，剩余 send 若仍按
        源会话定向，统一会话下会被派发回仍在窗口内的源会话（后台继续跑），
        新会话空转。此处只改 expected 等于源会话的后续动作，不影响后台会话
        专属动作。返回重写条数。
        """
        wid = str(window_id or "")
        old = str(old_session_id or "")
        new = str(new_session_id or "")
        if not (wid and old and new) or old == new:
            return 0
        queue = self._queues.get(wid)
        if not queue:
            return 0
        changed = 0
        for item in queue:
            payload = item.get("payload")
            if not isinstance(payload, dict):
                continue
            if str(payload.get("expected_session_id") or "") == old:
                payload["expected_session_id"] = new
                changed += 1
        return changed

    def drain(self, window_id: str, handlers: Dict[str, Callable[[dict], None]]) -> int:
        """按登记顺序执行并清空，返回成功执行的动作数

        单个动作失败即中止后续并清空队列：交接链路是强顺序（停流→新建→发消息），
        中途失败继续执行会得到「没切会话却发了消息」这类错位状态。
        """
        wid = str(window_id or "").strip()
        queue = self._queues.get(wid)
        if not queue:
            return 0
        self._draining[wid] = True
        done = 0
        try:
            while queue:
                item = queue.popleft()
                action, payload = item["action"], item["payload"]
                handler = handlers.get(action)
                if handler is None:
                    logger.warning(f"[ActionQueue] 无处理器，中止：{action}")
                    queue.clear()
                    break
                try:
                    handler(payload)
                    done += 1
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[ActionQueue] 动作 {action} 执行失败，中止后续：{e}")
                    queue.clear()
                    break
        finally:
            # 队列空 → 清掉窗口字典项（否则 _queues/_draining 随窗口数无界增长）
            if not queue:
                self._queues.pop(wid, None)
                self._draining.pop(wid, None)
            else:
                self._draining[wid] = False
        return done


_QUEUE: Optional[WindowActionQueue] = None


def get_action_queue() -> WindowActionQueue:
    """进程内单例（队列自身按 window_id 隔离）"""
    global _QUEUE
    if _QUEUE is None:
        _QUEUE = WindowActionQueue()
    return _QUEUE
