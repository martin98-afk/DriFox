# plugins/conversation_engine/core/conversation/executor.py
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from weakref import ref

from loguru import logger

from .agent import PermissionResolver
from .config import ConversationConfig, PermissionStrategy
from .core import ConversationCore


def _worker_reference(worker):
    # 当前任务、停止快照或延迟队列负责保活。排队中的通知不应再反向持有工作线程。
    try:
        return ref(worker)
    except TypeError:
        # 自定义工厂可能返回没有 __weakref__ 的槽类，保留原来的强引用语义。
        return lambda: worker


def _default_worker():
    # 保留运行期替换入口，构造执行器时不加载网络工作线程。
    if "OpenAIChatWorker" in globals():
        return globals()["OpenAIChatWorker"]
    from ..workers.chat_worker import OpenAIChatWorker

    return OpenAIChatWorker


def __getattr__(name: str):
    if name == "OpenAIChatWorker":
        return _default_worker()
    raise AttributeError(name)


class ConversationExecutor:
    """统一对话执行器

    职责：
    1. 根据 ConversationConfig 的权限策略生成权限检查闭包
    2. 根据可注入的 worker_factory 创建 Worker 并连接回调
    3. 管理 Worker 生命周期（启动/停止/清理）
    """

    def __init__(
        self,
        core: ConversationCore,
        config: ConversationConfig,
        tool_executor: Any,
        agent_manager: Any,
        worker_factory: Optional[Callable[..., Any]] = None,
    ):
        self._core = core
        self._config = config
        self._tool_executor = tool_executor
        self._agent_manager = agent_manager
        self._worker_factory = worker_factory

        self._current_worker: Optional[Any] = None  # 不再硬编码 OpenAIChatWorker
        self._is_streaming = False
        self._finalize_worker: Optional[Any] = None  # 两阶段停止：保存 worker 供 finalize_stop() 使用
        self._stop_lock = threading.Lock()  # 🛡️ 防止 cancel_worker/finalize_stop 多线程并发
        # B6：清理锁——防止 cleanup()/finalize_stop()/_on_worker_finished() 并发清理同一 worker
        self._cleanup_lock = threading.Lock()
        # B6：超时未退出 worker 的延迟清理队列（线程退出后由 finished 信号触发清理）
        self._pending_cleanup_workers: list = []
        # [并发] 延迟清理队列跨线程（调用线程 / finished 信号线程 / watchdog Timer 线程）
        self._pending_cleanup_lock = threading.Lock()
        self._watchdog_timer: Optional[threading.Timer] = None  # M10: 延迟清理看门狗

    @property
    def is_streaming(self) -> bool:
        return self._is_streaming

    def get_current_worker(self):
        """获取当前 Worker 实例（供外部直接连接信号）"""
        return self._current_worker

    def execute(
        self,
        messages: List[Dict],
        llm_config: Dict,
        tools: List[Dict],
        callbacks: Optional[Dict[str, Callable]] = None,
        direct_signals: bool = False,
        session_ticket=None,
    ) -> bool:
        """创建 Worker 并启动

        Args:
            messages: 发送给 LLM 的消息列表
            llm_config: LLM 配置
            tools: 工具 schema 列表
            callbacks: 回调字典 {
                "content_received": fn(chunk),
                "reasoning_content_received": fn(piece),
                "thinking_started": fn(),
                "tool_call_started": fn(id, name, args, round),
                "tool_args_updated": fn(id, name, partial),
                "tool_result_received": fn(id, name, args, result),
                "question_asked": fn(id, question, options, multiple),
                "permission_approval_requested": fn(id, name, args),
                "finished": fn(response),
                "messages_updated": fn(messages),
                "error": fn(error),
                "retry_status": fn(error_type, attempt, max_retries, wait_time),
                "stream_started": fn(),
            }

        Returns:
            True 如果 Worker 已启动
        """
        if self._is_streaming:
            logger.warning(f"[ConversationExecutor] Already streaming (current_worker={type(self._current_worker).__name__ if self._current_worker else None}, is_alive={self._current_worker.isRunning() if self._current_worker else False})")
            return False

        callbacks = callbacks or {}
        session = self._core.session_manager.get_current_session()

        # 清理旧 Worker
        self.cleanup()

        session_id = session.session_id if session else ""

        # 创建 Worker（通过 factory 注入，支持替换为 MockWorker 等）
        worker_kwargs = {
            "messages": messages,
            "session_messages": session.get_context_messages() if session else [],
            "llm_config": llm_config,
            "tools": tools,
            "tool_executor": self._tool_executor,
            "tool_start_callback": callbacks.get("tool_call_sync_requested"),
            "permission_check_callback": self._make_permission_checker(),
            "permission_cache": self._core.permission_cache,
            "initial_compaction_cache": getattr(session, "compaction_cache", None),
            "session_id": session_id,
            # Hook 参与级别：引擎经 ConversationConfig 声明，消息级 hook 拦截 +
            # 工具级 per-call 传参都由 worker 消费（未声明时默认 ALL 保持兼容）
            "hook_policy": getattr(self._config, "hook_policy", None),
            # 可选：HookPolicy 插件 id（优先级高于 hook_policy 枚举）
            "hook_policy_id": getattr(self._config, "hook_policy_id", None),
            # 可选：LoopPolicy 插件 id（引擎级声明，不改全局激活槽）
            "loop_policy_id": getattr(self._config, "loop_policy_id", None),
        }
        factory = self._worker_factory or _default_worker()
        worker = factory(**worker_kwargs)
        # 分批更新时仍可能拿到旧版工作线程。只给支持运行时的内置线程绑定本轮选择。
        if (
            getattr(self._config, "primary_runtime", False)
            and hasattr(worker, "agent_runtime")
            and factory is _default_worker()
        ):
            from ...registries.agent_runtime_registry import resolve_runtime

            selected = getattr(self._config, "agent_runtime", "")
            try:
                worker.agent_runtime = resolve_runtime(session, override=selected) if selected else resolve_runtime(session)
            except RuntimeError as exc:
                # 让工作线程走正常的错误终态，避免在创建 worker 时中断会话的清理流程。
                worker._runtime_start_error = str(exc)
            worker.runtime_isolated = bool(getattr(self._config, "isolated_runtime", False))
            worker.runtime_temporary = worker.runtime_isolated or bool(getattr(session, "is_temp", False))
        self._current_worker = worker
        owner = _worker_reference(worker)
        if session_ticket:
            worker._session_ticket = session_ticket

        # 始终绑定启动时捕获的会话。后台标签页结束时不能改写当前选中的会话。
        install = getattr(session, "install_context_checkpoint", None)
        if callable(install):
            checkpoint_callback = callbacks.get("context_checkpoint")

            def install_if_current(checkpoint):
                # 取消订阅时，已排入主线程队列的回调可能仍会执行。
                if (active := owner()) is not None and self._current_worker is active:
                    install(checkpoint)
                    if checkpoint_callback is not None:
                        checkpoint_callback(checkpoint)

            callbacks = {**callbacks, "context_checkpoint": install_if_current}
        self._connect_callbacks(callbacks, direct_signals=direct_signals)

        # Worker 完成后重置流式状态（start 前连接，避免竞态）
        # 传入 worker 引用用于身份检查，防止旧 worker 的 finished 信号擦除新 worker
        def on_finished():
            if (finished := owner()) is not None:
                self._on_worker_finished(finished)

        worker.finished.connect(on_finished)

        # 启动
        self._is_streaming = True
        worker.start()

        # 通知 stream 开始
        cb = callbacks.get("stream_started")
        if cb:
            cb()

        return True

    def _on_worker_finished(self, worker):
        """Worker 线程结束，重置流式状态

        Args:
            worker: 触发回调的 worker 实例。用于身份检查，
                    防止旧 worker 的 finished 信号擦除新 worker（竞态条件 RC1）。
        """
        logger.debug(f"[ConversationExecutor] _on_worker_finished called: worker={type(worker).__name__}, current_worker={type(self._current_worker).__name__ if self._current_worker else None}, is_match={worker is self._current_worker}")
        if worker is not self._current_worker:
            if getattr(worker, "_executor_finalizing", False) is True:
                # 停止线程拥有该 worker；必须先取中断快照，再清空消息。
                return
            # 已替换的任务仍需释放自己的资源，不得改写新一轮的状态。
            self._finalize_worker_cleanup(worker)
            return
        self._is_streaming = False
        self._current_worker = None
        self._finalize_worker_cleanup(worker)

    def _finalize_worker_cleanup(self, worker):
        """线程退出后只清理一次。仍在运行的任务等待 finished 通知。"""
        if worker is None or getattr(worker, "_executor_cleaned", False) is True:
            return
        # 线程必须已退出才安全（避免与 worker 线程访问 _event_bus/消息等数据竞争）
        if worker.isRunning():
            logger.debug(f"[ConversationExecutor] worker 仍在运行，转入延迟清理: {type(worker).__name__}")
            self._schedule_deferred_cleanup(worker)
            return

        with self._cleanup_lock:
            # 状态守卫：已清理过的 worker 跳过，防止重复释放
            if getattr(worker, "_executor_cleaned", False):
                return
            try:
                worker.cleanup()
            except Exception as e:
                logger.warning(f"[ConversationExecutor] Failed to cleanup worker: {e}")
            worker._executor_cleaned = True

    def _schedule_deferred_cleanup(self, worker):
        """B6: 将超时未退出的 worker 转入延迟清理（线程退出后由 finished 信号触发收尾）

        M10: 队列元素改为 (worker, 入队时间戳) 元组，供看门狗判断超时。
        """
        if worker is None:
            return
        with self._pending_cleanup_lock:
            for w, _ in self._pending_cleanup_workers:
                if w is worker:
                    return
            self._pending_cleanup_workers.append((worker, time.monotonic()))
        owner = _worker_reference(worker)

        def on_finished():
            if (finished := owner()) is not None:
                self._on_deferred_worker_finished(finished)

        try:
            worker.finished.connect(on_finished)
        except (TypeError, RuntimeError):
            pass
        # 竞态兜底：连接 finished 时线程恰好已退出（信号已发出不会再触发），
        # 立即收尾（调用方此时不持有 _cleanup_lock，无重入风险）
        if not worker.isRunning():
            self._on_deferred_worker_finished(worker)
        # M10: 启动看门狗，兜底回收 finished 信号迟迟不触发的卡死 worker
        self._start_cleanup_watchdog()

    def _on_deferred_worker_finished(self, worker):
        """完成通知和看门狗可能同时到达，只有取出队列项的一方负责收尾。"""
        with self._pending_cleanup_lock:
            for i, (w, _) in enumerate(self._pending_cleanup_workers):
                if w is worker:
                    del self._pending_cleanup_workers[i]
                    break
            else:
                return
            if not self._pending_cleanup_workers and self._watchdog_timer is not None:
                self._watchdog_timer.cancel()
                self._watchdog_timer = None
        self._finalize_worker_cleanup(worker)

    def _start_cleanup_watchdog(self):
        """队列非空时只允许一只定时器。安装和撤销与队列变化共用锁。"""
        with self._pending_cleanup_lock:
            if not self._pending_cleanup_workers or self._watchdog_timer is not None:
                return
            timer = threading.Timer(30.0, self._cleanup_watchdog_scan)
            timer.daemon = True
            self._watchdog_timer = timer
        try:
            timer.start()
        except RuntimeError:
            with self._pending_cleanup_lock:
                if self._watchdog_timer is timer:
                    self._watchdog_timer = None
            logger.warning("[ConversationExecutor] 无法启动延迟清理定时器")

    def _cleanup_watchdog_scan(self):
        """补收漏发 finished 的任务。超时只请求协作式中断，运行中的资源不能提前释放。"""
        with self._pending_cleanup_lock:
            # Timer 在回调返回前始终 is_alive()，先释放本轮名额。已撤销的回调不能覆盖新定时器。
            if self._watchdog_timer is not threading.current_thread():
                return
            self._watchdog_timer = None
            snapshot = tuple(self._pending_cleanup_workers)
        now = time.monotonic()
        try:
            for worker, since in snapshot:
                try:
                    if not worker.isRunning():
                        self._on_deferred_worker_finished(worker)
                    elif since is not None and now - since >= 60.0:
                        with self._pending_cleanup_lock:
                            for i, (w, stamp) in enumerate(self._pending_cleanup_workers):
                                if w is worker and stamp == since:
                                    # 每个任务只发一次中断，继续检查退出状态以防结束通知丢失。
                                    self._pending_cleanup_workers[i] = (worker, None)
                                    break
                            else:
                                continue
                        if not getattr(worker, "_executor_cleaned", False):
                            worker.requestInterruption()
                except Exception as exc:
                    logger.debug(f"[ConversationExecutor] watchdog cleanup error: {exc}")
        finally:
            self._start_cleanup_watchdog()

    def _make_permission_checker(self) -> Optional[Callable[[str, dict], str]]:
        """根据权限策略生成权限检查器"""
        strategy = self._config.permission_strategy

        if strategy == PermissionStrategy.INTERACTIVE:
            cb = self._config.interactive_check_callback
            if cb:
                return cb
            logger.warning("[ConversationExecutor] INTERACTIVE strategy without callback, defaulting to allow")
            return lambda tool_name, args: "allow"

        if strategy == PermissionStrategy.AUTO_ALLOW:
            return lambda tool_name, args: "allow"

        if strategy == PermissionStrategy.AUTO_DENY:
            return lambda tool_name, args: "deny"

        if strategy == PermissionStrategy.AGENT_CONFIG:
            return self._make_agent_config_checker()

        logger.warning(f"[ConversationExecutor] Unknown strategy: {strategy}, defaulting to allow")
        return lambda tool_name, args: "allow"

    def _make_agent_config_checker(self) -> Callable[[str, dict], str]:
        """按 Agent 配置检查，ask 视为 deny"""
        resolver = PermissionResolver(
            self._config.agent_permission_config, {}, {}
        )

        def check(tool_name: str, arguments: dict) -> str:
            # 团队工具：无条件放行（schema 层已按团队身份过滤，执行层不再拦截）
            from ...dependencies import tools_registry

            if tool_name in tools_registry().team_only_tools():
                return "allow"
            # 权限参数适配（与 UI 引擎同口径）：bash 用 command、read 用 filePath...
            try:
                mode, arg = tools_registry().permission_resolve_args(tool_name, arguments or {})
            except Exception:
                mode, arg = "plain", ""
            if mode == "task":
                result = resolver.resolve_task(arg)
            elif arg:
                result = resolver.resolve(tool_name, arg)
            else:
                result = resolver.resolve(tool_name)
            if result == "ask":
                return "deny"
            return result

        return check

    def cancel_worker(self):
        """非阻塞取消当前 Worker

        仅执行非阻塞操作：
        1. 标记流式已停止
        2. 断开所有信号连接
        3. 调用 worker.cancel() 设置取消标志
        4. 保存 worker 引用供 finalize_stop() 使用

        不等待 worker 线程结束，不获取中断消息，不清理资源。
        调用后需在适当时机调用 finalize_stop() 完成后续操作。
        """
        with self._stop_lock:
            self._is_streaming = False
            worker = self._current_worker
            self._current_worker = None

            if worker:
                # 停止业务事件，保留 finished 及带结果的终态通知。
                # 同步适配器依靠这些回调唤醒等待中的线程。
                for signal_name in (
                    "retry_status",
                    "error_occurred",
                    "content_received",
                    "reasoning_content_received",
                    "tool_call_started",
                    "tool_args_updated",
                    "tool_result_received",
                    "question_asked",
                    "permission_approval_requested",
                    "thinking_started",
                    "output_phase_finished",
                    "retry_resolved",
                    "compaction_status_changed",
                    "context_activity",
                    "context_checkpoint",
                ):
                    try:
                        signal = getattr(worker, signal_name, None)
                        if signal is not None:
                            signal.disconnect()
                    except (TypeError, RuntimeError):
                        pass

                # 设置取消标志（非阻塞，worker 线程会在下次检查时主动退出）
                worker.cancel()
                # 保存 worker 引用供 finalize_stop() 使用
                self._finalize_worker = worker

    def finalize_stop(self, timeout_ms: Optional[int] = None) -> List[Dict]:
        """完成停止流程（阻塞操作）

        在 cancel_worker() 调用后执行，等待 worker 线程结束并收集结果。
        此方法是阻塞的，应在 UI 更新后（或在后台线程中）调用。

        Args:
            timeout_ms: 等待 worker 退出的**总预算**（ms）。None = 用默认
                （3000 + 1000 兜底），适合后台/关闭场景；主线程热路径
                （如切会话）应传 300~500，避免同步等待拖死 UI
                （实测切历史会话时主线程阻塞可达 4s）。

        线程安全：_stop_lock 防止多线程（daemon 线程 + closeEvent）同时
        调用 finalize_stop 导致 worker 双重重释放。

        Returns:
            被中断的消息列表
        """
        return self.finalize_stopped_worker(self.take_stopped_worker(), timeout_ms)

    def take_stopped_worker(self):
        """在取消操作的调用线程领取 worker，避免后台任务拿到下一轮的 worker。"""
        with self._stop_lock:
            worker = getattr(self, '_finalize_worker', None)
            self._finalize_worker = None
            if worker is not None:
                worker._executor_finalizing = True
            return worker

    def finalize_stopped_worker(self, worker, timeout_ms: Optional[int]) -> List[Dict]:
        interrupted: List[Dict] = []
        if not worker:
            return interrupted

        # 总预算拆分：主等 timeout_ms 的 ~75%，余下留给 interruption 兜底。
        # 缺省（None）保持历史行为 3000 + 1000，不改变既有语义。
        if timeout_ms is None:
            wait_ms, tail_ms = 3000, 1000
        else:
            timeout_ms = max(0, int(timeout_ms))
            wait_ms = int(timeout_ms * 0.75)
            tail_ms = max(0, timeout_ms - wait_ms)

        # 等待 worker 线程结束
        if worker.isRunning():
            if not worker.wait(wait_ms):
                logger.warning(
                    f"[ConversationExecutor] Worker did not finish within {wait_ms}ms, requesting interruption"
                )
                worker.requestInterruption()
                if tail_ms and not worker.wait(tail_ms):
                    logger.warning("[ConversationExecutor] Worker still running after interruption request, proceeding with cleanup")

        # worker 已停止，状态已稳定，安全获取中断消息
        try:
            interrupted = worker.get_interrupted_messages()
        except Exception as e:
            logger.warning(f"[ConversationExecutor] Failed to get interrupted messages: {e}")

        # B6/T6-A: 统一收尾（cleanup）。若 worker 经 wait(3000)+wait(1000)
        # 仍超时未退出，_finalize_worker_cleanup 自动转入延迟清理队列，不在此阻塞。
        self._finalize_worker_cleanup(worker)

        return interrupted

    def _connect_callbacks(self, callbacks: Dict[str, Callable], direct_signals: bool = False):
        """绑定工作线程事件。同步等待的客户端直接在工作线程接收线程安全的回调。"""
        if not self._current_worker:
            return

        worker = self._current_worker

        def safe_connect(signal_name: str, callback_key: str):
            cb = callbacks.get(callback_key)
            if not cb:
                return
            signal = getattr(worker, signal_name, None)
            if signal is not None:
                if direct_signals:
                    signal.connect(cb, mode="direct")
                else:
                    signal.connect(cb)

        safe_connect("content_received", "content_received")
        safe_connect("reasoning_content_received", "reasoning_content_received")
        safe_connect("thinking_started", "thinking_started")
        safe_connect("output_phase_finished", "output_phase_finished")
        safe_connect("tool_call_started", "tool_call_started")
        safe_connect("tool_args_updated", "tool_args_updated")
        safe_connect("tool_result_received", "tool_result_received")
        safe_connect("error_occurred", "error")
        safe_connect("finished_with_content", "finished")
        safe_connect("finished_with_messages", "messages_updated")
        safe_connect("queued_user_injected", "queued_user_injected")
        safe_connect("question_asked", "question_asked")
        safe_connect("permission_approval_requested", "permission_approval_requested")
        safe_connect("retry_status", "retry_status")
        safe_connect("retry_resolved", "retry_resolved")
        safe_connect("context_updated", "context_updated")
        safe_connect("context_checkpoint", "context_checkpoint")
        safe_connect("context_activity", "context_activity")

    def stop(self, timeout_ms: Optional[int] = None) -> List[Dict]:
        """停止当前 Worker，返回中断的消息（同步方式，可能阻塞 UI 线程）

        内部使用两阶段停止：
        1. cancel_worker() - 非阻塞操作
        2. finalize_stop(timeout_ms) - 阻塞操作（wait + 获取消息 + 清理）

        Args:
            timeout_ms: 等待 worker 退出的总预算（ms），None = 默认 3000+1000。
                UI 主线程路径（切会话/点停止）应传 300~500，避免同步等待拖死 UI
                （实测切历史会话时主线程阻塞可达 4s）。

        如果需要在 UI 线程中快速响应，建议分别调用：
          executor.cancel_worker()        # 立即返回
          # 再在后台线程调用 executor.finalize_stop()
        """
        self.cancel_worker()
        return self.finalize_stop(timeout_ms=timeout_ms)

    def cleanup(self):
        """清理当前 Worker（B6: 超时转后台延迟清理，不阻塞线程安全收尾）"""
        with self._stop_lock:
            worker = self._current_worker
            self._current_worker = None
            self._is_streaming = False

        if worker is None:
            return

        try:
            # 其他消费者可能仍在等待任务结束，保留 finished 订阅。
            worker.cancel()
            worker.requestInterruption()
            if worker.isRunning():
                # 交互窗口已作废本轮回调，不在主线程 join 网络任务。显式 stop 的快照等待仍走原路径。
                if (
                    threading.current_thread() is threading.main_thread()
                    and getattr(self._config, "permission_strategy", None) == PermissionStrategy.INTERACTIVE
                ):
                    self._schedule_deferred_cleanup(worker)
                    return
                # 后台清理和非交互消费者仍保留原来的同步等待预算。
                if not worker.wait(1500):
                    logger.warning(
                        "[ConversationExecutor] Worker did not stop within 1.5s, "
                        "deferring cleanup until thread exits"
                    )
                    self._schedule_deferred_cleanup(worker)
                    return
            # 线程已退出：统一收尾（cleanup，T6-A）
            self._finalize_worker_cleanup(worker)
        except Exception as e:
            logger.warning(f"[ConversationExecutor] Cleanup error: {e}")
