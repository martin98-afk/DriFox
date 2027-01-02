# -*- coding: utf-8 -*-
"""DeferredTaskQueue — per-window 延迟任务队列（批4：事件循环削峰）。

把 OpenAIChatToolWindow / ChatBackend 分散在各处的 QTimer.singleShot 延迟
初始化统一收敛到单一队列调度：

- priority="critical"：关键路径（会话创建/引擎创建/workdir 同步等），依赖
  满足后**连续执行**（同一事件循环批次内背靠背完成，不给其他事件插队）。
- priority="idle"：非关键预热（模型配置/网络预热/命令注册等），每任务执行后
  **yield 一次事件循环**，避免连续忙段冻结 UI。
- add_order_constraint(before, after)：保序对。违序注册（after 先于 before
  注册）同样生效——约束独立于注册顺序。
- set_barrier(name)：屏障任务（如 initialization_complete 解除初始化保护），
  等 critical 全部完成 + idle 已获得一轮执行机会后才执行。
- stop()：窗口销毁时调用；未执行的 critical 丢弃并 warning。

调度为 QTimer.singleShot 自泵：start() 后单发泵循环推进，全部任务完成后
自动休眠。追加任务时沿用首次启动时间恢复调度，直到显式调用 stop()。
"""

import math
import threading
import time

from loguru import logger

from . import dispatch


class _Task:
    __slots__ = ("name", "fn", "priority", "delay_ms", "once", "ran", "started", "async_run", "submit_run")

    def __init__(self, name, fn, priority, delay_ms, once, async_run=False, submit_run=False):
        self.name = name
        self.fn = fn
        self.priority = priority
        self.delay_ms = delay_ms
        self.once = once
        self.ran = False
        # started：异步任务已投递到后台线程但尚未回填 ran（防重复启动）
        self.started = False
        self.async_run = async_run
        self.submit_run = submit_run


class DeferredTaskQueue:
    """per-window 延迟任务队列（host 销毁后由窗口侧调用 stop()）"""

    # 后台线程任务完成回填（跨线程 emit 自动排队到本对象线程 = 主线程）
    _async_task_done = dispatch.Event()

    def __init__(self):
        super().__init__()
        self._tasks: dict = {}  # name -> _Task（保注册序，dict 有序）
        self._constraints: dict = {}  # after_name -> set(before_names)
        self._barriers: set = set()
        self._started = False
        self._stopped = False
        self._finished = False
        self._start_monotonic = 0.0
        self._pump_scheduled = None
        self._delay_ms = 0
        self._pumping = False
        self._idle_started = False
        self._paused = False
        self._held: set = set()  # 被点名挂起的任务（_ready 恒 False，依赖它们的任务也不会放行）
        self._async_task_done.connect(self._on_async_task_done)

    # ── 注册接口 ──

    def register(self, name: str, fn, *, priority: str = "idle", delay_ms: int = 0, once: bool = True):
        """注册任务。同名重复注册覆盖（once 幂等）。

        Args:
            name: 任务名（约束/屏障引用键）
            fn: 任务体（无参调用）
            priority: "critical"（依赖满足后连续执行）或 "idle"（每任务 yield 一轮事件循环）
            delay_ms: 相对 start() 的最早执行延迟（对齐原 QTimer.singleShot 语义）
            once: 任务只执行一次
        """
        if priority not in ("critical", "idle"):
            raise ValueError(f"不支持的延迟任务优先级 {priority!r}")
        return self._register_task(_Task(name, fn, priority, int(delay_ms), once))

    def register_async(self, name: str, fn, *, delay_ms: int = 0) -> "DeferredTaskQueue":
        """注册后台线程任务：fn 在守护线程执行，完成后回主线程标记 ran。

        用于「同步执行会冻结 UI、但必须在后续任务前完成」的预热（运行时组件
        warmup / 网络栈预热）。队列的保序约束与屏障语义照旧：before 未回填 ran
        时 after 不会执行，所以主线程只会等待，不会被任务体阻塞。

        fn 必须不碰 Qt widget（后台线程），且自身幂等。
        """
        return self._register_task(_Task(name, fn, "idle", int(delay_ms), True, async_run=True))

    def register_submission(self, name, submit, *, priority="critical", delay_ms=0):
        """Submit on the owner loop, but unblock dependencies only on the receipt."""
        if priority not in ("critical", "idle"):
            raise ValueError(f"不支持的延迟任务优先级 {priority!r}")
        return self._register_task(_Task(name, submit, priority, int(delay_ms), True, submit_run=True))

    def _register_task(self, task: _Task) -> "DeferredTaskQueue":
        name = task.name
        if self._stopped:
            logger.warning(f"[DeferredTaskQueue] stop 后注册 {name}，忽略")
            return self
        previous = self._tasks.get(name)
        if previous is not None and previous.ran and previous.once:
            logger.debug(f"[DeferredTaskQueue] 任务 {name} 已执行过，忽略重复注册")
            return self
        self._tasks[name] = task
        # 启动动画可能让首窗 showEvent 在预热队列清空后才注册模型加载等任务。
        self._finished = False
        self._schedule_pump()
        return self

    def add_order_constraint(self, before: str, after: str):
        """保序对：after 执行前 before 必须已完成。违序注册同样生效。"""
        self._constraints.setdefault(after, set()).add(before)
        return self

    def set_barrier(self, name: str):
        """标记屏障任务：等 critical 全完成 + idle 已有一轮机会后执行"""
        self._barriers.add(name)
        self._schedule_pump()
        return self

    def cancel(self, name: str):
        """取消未执行任务"""
        self._tasks.pop(name, None)
        self._barriers.discard(name)
        self._schedule_pump()
        return self

    def pause(self, reason: str = "", only=None) -> None:
        """挂起调度（幂等）。

        Args:
            only: 只挂起这些任务名（其余任务照常调度）。传 None 则全部挂起。

        用途：与另一段「会 import 插件模块 / 会拉起插件扫描」的主线程工作错峰。
        Python 的 import 锁是进程级的，后台线程导入模块时主线程再导同一模块会
        整段阻塞（实测 UI 插件装载被拖住 3.3s，且恢复时刻精确等于后台 warmup 结束）。
        但挂起范围过宽会把本应跑完的预热推到装载之后，反而被读路径在主线程
        同步拉起（provider 扫描就踩过这个：脱离队列后由 GiraCard 读配置触发，
        1.5s 落在装载中间）。所以只挂起真正会争 import 锁的那几项。
        """
        if self._stopped:
            return
        if only is not None:
            self._held.update(only)
            logger.debug(f"[DeferredTaskQueue] hold {sorted(self._held)} ({reason or 'manual'})")
            return
        if self._paused:
            return
        self._paused = True
        self._cancel_pump()
        logger.debug(f"[DeferredTaskQueue] paused ({reason or 'manual'})")

    def resume(self, reason: str = "") -> None:
        """恢复调度（幂等；暂停期间未执行的任务照常按 delay/约束执行）"""
        if self._stopped or not (self._paused or self._held):
            return
        self._held.clear()
        self._paused = False
        logger.debug(f"[DeferredTaskQueue] resumed ({reason or 'manual'})")
        self._schedule_pump()

    # ── 生命周期 ──

    def start(self):
        """启动调度（幂等）。注册可在 start 后动态追加（运行中注册照常调度）。"""
        if self._started or self._stopped:
            return
        self._started = True
        self._start_monotonic = time.monotonic()
        self._schedule_pump()

    def stop(self, reason: str = ""):
        """停止调度。未执行的 critical 丢弃并 warning。"""
        if self._stopped:
            return
        self._stopped = True
        self._cancel_pump()
        pending_critical = [t.name for t in self._tasks.values() if not t.ran and t.priority == "critical"]
        self._tasks.clear()
        if pending_critical:
            logger.warning(
                f"[DeferredTaskQueue] stop({reason or 'manual'})：未执行的 critical 任务丢弃 {pending_critical}"
            )
        logger.debug(f"[DeferredTaskQueue] stopped ({reason or 'manual'})")

    # ── 调度内核 ──

    def _cancel_pump(self):
        if self._pump_scheduled:
            self._pump_scheduled.cancel()
            self._pump_scheduled = None

    def _schedule_pump(self, delay_ms=0):
        if not self._started or self._pumping or self._stopped or self._finished or self._paused:
            return
        if self._pump_scheduled:
            if self._delay_ms <= delay_ms:
                return
            # 新任务、取消依赖或后台任务完成，都可能提前唤醒队列。
            self._cancel_pump()
        self._delay_ms = delay_ms
        self._pump_scheduled = dispatch.call_later(delay_ms, self._pump)

    def _elapsed_ms(self) -> float:
        return (time.monotonic() - self._start_monotonic) * 1000

    def _unblocked(self, task: _Task) -> bool:
        if task.ran or task.started or task.name in self._held:
            return False
        for before in self._constraints.get(task.name, ()):
            dependency = self._tasks.get(before)
            if dependency is not None and not dependency.ran:
                return False
        return task.name not in self._barriers or self._all_critical_done()

    def _ready(self, task: _Task) -> bool:
        if not self._unblocked(task) or self._elapsed_ms() < task.delay_ms:
            return False
        if task.name in self._barriers and not getattr(self, "_idle_started", False):
            # 先给已到期、无依赖阻塞的普通 idle 一轮。未到期或依赖屏障本身的任务不延迟启动。
            if any(
                other.priority == "idle" and other.name not in self._barriers and self._ready(other)
                for other in self._tasks.values()
            ):
                return False
        return True

    def _next_runnable(self, want_priority: str):
        for task in self._tasks.values():
            if task.priority == want_priority and self._ready(task):
                return task
        return None

    def _all_critical_done(self) -> bool:
        """非屏障的 critical 是否全部完成。

        屏障任务自身不计入（否则屏障注册为 critical 时永远无法放行——自锁）。
        语义：屏障等待的是「工作项」，而不是其他屏障门。
        """
        return all(t.ran for t in self._tasks.values() if t.priority == "critical" and t.name not in self._barriers)

    def _pump(self):
        self._pump_scheduled = None
        if self._stopped or self._paused:
            return
        self._pumping = True
        try:
            delay = self._drain()
        finally:
            self._pumping = False
        if delay is not None:
            self._schedule_pump(delay)

    def _drain(self):
        # critical 连续执行，允许任务体中途暂停或停止队列。
        while task := self._next_runnable("critical"):
            self._run_task(task)
            if self._stopped or self._paused:
                return

        if self._barriers and self._all_critical_done():
            for task in self._tasks.values():
                if task.name in self._barriers and self._ready(task):
                    self._run_task(task)
                    if self._stopped or self._paused:
                        return
                    if task.priority == "idle":
                        return 0
                    break

        if task := self._next_runnable("idle"):
            self._idle_started = True
            self._run_task(task)
            return 0  # idle 每个任务让出一轮事件循环

        # 只为未到期的任务设置定时器。异步完成、解挂、取消依赖均会主动唤醒。
        self._finished = all(t.ran for t in self._tasks.values())
        if not self._finished:
            due = min((t.delay_ms for t in self._tasks.values() if self._unblocked(t)), default=None)
            if due is not None:
                return min(2**31 - 1, max(0, math.ceil(due - self._elapsed_ms())))

    def _run_task(self, task: _Task):
        fn, task.fn = task.fn, None  # 保留已执行标记，及时释放捕获窗口或历史消息的闭包
        if task.submit_run:
            task.started = True

            def done(_result=None, error=None):
                if error is not None:
                    logger.warning(f"[DeferredTaskQueue] 提交任务 {task.name} 失败: {error}")
                self._on_async_task_done(task)

            try:
                fn(done)
            except Exception as error:
                done(None, error)
            return
        if task.async_run:
            task.started = True
            try:
                threading.Thread(
                    target=self._async_runner, args=(task, fn), daemon=True, name=f"dtq-{task.name}"
                ).start()
            except RuntimeError:
                logger.exception(f"[DeferredTaskQueue] 后台任务 {task.name} 启动失败（继续后续任务）")
                self._on_async_task_done(task)
            return

        task.ran = True
        try:
            fn()
        except Exception:  # noqa: BLE001
            logger.exception(f"[DeferredTaskQueue] 任务 {task.name} 执行异常（继续后续任务）")
        if self._tasks.get(task.name) is task:
            self._barriers.discard(task.name)

    def _async_runner(self, task: _Task, fn):
        """后台线程体：执行任务后经信号回主线程回填 ran"""
        t0 = time.perf_counter()
        try:
            fn()
        except Exception:  # noqa: BLE001
            logger.exception(f"[DeferredTaskQueue] 后台任务 {task.name} 执行异常（继续后续任务）")
        finally:
            logger.debug(f"[DeferredTaskQueue] 后台任务 {task.name} 耗时 {(time.perf_counter() - t0) * 1000:.0f}ms")
            self._async_task_done.emit(task)

    def _on_async_task_done(self, task: _Task):
        """任务可能已取消并重新注册，旧回执不能放行新任务的依赖。"""
        if self._stopped or self._tasks.get(task.name) is not task or task.ran:
            return
        task.ran = True
        if task.once:
            self._barriers.discard(task.name)
        self._schedule_pump()
