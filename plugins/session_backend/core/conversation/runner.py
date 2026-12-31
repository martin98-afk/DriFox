# plugins/session_backend/core/conversation/runner.py
"""会话级运行器（SessionRunner）：把一个会话的引擎接入 ConversationService。

P2b：ChatBackend 的会话级能力（每会话引擎 / worker / 流状态）收进
``SessionRuntime.runner``：
  - ``start(PendingRequest)``：把请求送进本会话的引擎（每会话独立引擎，互不阻塞）。
  - ``stop(request_id)``：中止本会话当前 run。
  - ``cleanup()``：会话运行时被服务释放（冷却/驱逐/遗忘）时清理引擎重资源。

事件出口由创建方（ChatBackend）按本会话 ``session_id`` 装到引擎回调上，
经 ``ConversationService.publish`` 走订阅分发（活动表 + 会话订阅者）。
"""
from __future__ import annotations

import time
from typing import Any

from loguru import logger


class SessionRunner:
    """一个会话的运行句柄（挂在 ``SessionRuntime.runner`` 上）。"""

    __slots__ = (
        "session_id",
        "session",
        "_engine",
        "_service",
        "_run_started_at",
        "exclusive_request_id",
        "interjections",
        "queue_drop_sink",
        "bind_callbacks",
    )

    def __init__(self, session_id: str, session: Any, engine: Any, service: Any = None) -> None:
        self.session_id = str(session_id or "")
        self.session = session
        self._engine = engine
        self._service = service
        self.queue_drop_sink = None
        self.bind_callbacks = None
        # 本地 API 单轮运行期间禁止其他前端接管；终态由服务释放。
        self.exclusive_request_id = ""
        self.interjections = None
        # 本轮 run 的墙钟起点：切走后无头收尾按它写整轮 elapsed（与 UI 的
        # _response_start_time 同口径，切换时不能断）。
        self._run_started_at: float | None = None

    @property
    def engine(self) -> Any:
        return self._engine

    @property
    def busy(self) -> bool:
        try:
            return bool(getattr(self._engine, "is_streaming", False))
        except Exception:  # noqa: BLE001 - 状态读取失败按空闲处理
            return False

    def replace_session(self, session: Any) -> bool:
        """Rebind an idle engine to a newly loaded session object.

        A running worker owns its original session snapshot, so callers must
        resolve to ``runner.session`` while the runner is busy.
        """
        if session is None or self.busy:
            return False
        self.session = session
        engine = self._engine
        manager = getattr(engine, "_session_manager", None)
        bind = getattr(manager, "bind", None)
        if callable(bind):
            bind(session)
        else:
            set_manager = getattr(engine, "set_session_manager", None)
            if callable(set_manager):
                from .chat_session import BoundSessionManager

                set_manager(BoundSessionManager(session))
                manager = getattr(engine, "_session_manager", None)
        core = getattr(engine, "_conversation_core", None)
        if core is not None and manager is not None:
            core.session_manager = manager
        return True

    def start(self, req: Any) -> bool:
        """把一条 PendingRequest 送进本会话引擎；引擎忙或失败返回 False。"""
        if self.busy:
            logger.warning(
                f"[SessionRunner] 会话 {self.session_id[:8]} 引擎正忙，拒绝派发 "
                f"{str(getattr(req, 'request_id', '') or '')[:8]}"
            )
            return False
        from .interjection import InterjectionGate

        if self.interjections:
            self.interjections.close()
        self.interjections = InterjectionGate(getattr(req, "request_id", ""))
        extra = dict(getattr(req, "extra", None) or {})
        content = getattr(req, "content", "")
        self._run_started_at = time.time()
        try:
            if self.bind_callbacks is not None:
                self.bind_callbacks(self.session_id, self._engine)
            ok = self._engine.send_message(content, **extra)
        except Exception:  # noqa: BLE001 - 引擎异常交由服务收口为 error/run_finished
            self._run_started_at = None
            self.interjections.close()
            logger.exception(f"[SessionRunner] 会话 {self.session_id[:8]} 启动 run 失败")
            return False
        if not ok:
            self.interjections.close()
            self._run_started_at = None
        return bool(ok)

    def stop(self, request_id: str = "", *, timeout_ms: int = 500) -> bool:
        """中止本会话当前 run（默认 500ms 预算，适配主线程停止路径）。"""
        if self.interjections:
            if request_id and self.interjections.request_id != request_id:
                return False
            self.interjections.close()
        engine = self._engine
        stop = getattr(engine, "stop", None) or getattr(engine, "stop_streaming", None)
        if not callable(stop):
            return False
        try:
            stop(timeout_ms=timeout_ms)
        except TypeError:
            try:
                stop()
            except Exception:  # noqa: BLE001 - 停止失败不影响服务收口
                logger.exception(f"[SessionRunner] 会话 {self.session_id[:8]} 停止 run 失败")
                return False
        except Exception:  # noqa: BLE001 - 停止失败不影响服务收口
            logger.exception(f"[SessionRunner] 会话 {self.session_id[:8]} 停止 run 失败")
            return False
        return True

    def cleanup(self) -> None:
        """释放引擎重资源（worker / 回调引用）。"""
        if self.interjections:
            self.interjections.close()
        engine = self._engine
        try:
            clear = getattr(engine, "clear_callbacks", None)
            if callable(clear):
                clear()
        except Exception:  # noqa: BLE001 - 清理失败不得打断释放流程
            logger.debug(f"[SessionRunner] 会话 {self.session_id[:8]} 清回调失败")
        try:
            cleanup = getattr(engine, "cleanup", None)
            if callable(cleanup):
                cleanup()
                return
            cleanup_worker = getattr(engine, "cleanup_worker", None)
            if callable(cleanup_worker):
                cleanup_worker()
        except Exception:  # noqa: BLE001 - 清理失败不得打断释放流程
            logger.warning(f"[SessionRunner] 会话 {self.session_id[:8]} 清理引擎失败")
