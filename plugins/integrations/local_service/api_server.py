# -*- coding: utf-8 -*-
"""
Gateway 本地微服务 - HTTP API 服务

提供远程调用接口，复用 UI 对话逻辑

接口列表：
- GET  /health                      - 健康检查
- GET  /docs                        - 打开 API 文档页面
- GET  /sessions                    - 获取所有会话列表
- POST /sessions                    - 创建新会话
- GET  /sessions/{id}               - 获取指定会话详情
- DELETE /sessions/{id}             - 删除会话
- POST /sessions/{id}/chat/stream   - 在指定会话中对话（流式 SSE）
- POST /chat/stop                   - 停止当前流式请求
"""

import threading
from typing import Any, Dict, Optional

import orjson as json

# 注册 QProcess::ExitStatus 元类型，解决跨线程信号连接问题
try:
    qRegisterMetaType("QProcess::ExitStatus")
except NameError:
    pass

from loguru import logger

# 全局服务实例
_llm_api_service: Optional["LLMAPIService"] = None
_last_shutdown: threading.Event | None = None
_api_start_lock = threading.RLock()


def get_llm_api_service() -> "LLMAPIService":
    """获取 LLM API 服务实例（单例）"""
    global _llm_api_service
    with _api_start_lock:
        if _llm_api_service is None:
            _llm_api_service = LLMAPIService()
            _llm_api_service._last_run = _last_shutdown
        return _llm_api_service


def ensure_service_running() -> "LLMAPIService":
    """确保服务正在运行，自动启动"""
    with _api_start_lock:
        service = get_llm_api_service()
        service.start(background=True)
        return service


class LLMAPIService:
    """LLM API 服务（单例）
    
    复用 UI 对话逻辑的完整实现，包括：
    - ChatEngine（对话引擎）
    - SessionManager（会话管理）
    - ToolResources（工具执行）
    - AgentManager（Agent 管理）
    """

    # 会话处理器引用
    _session_handler: Optional[Any] = None

    @classmethod
    def set_session_handler(cls, handler):
        """设置会话处理器；替换时释放旧处理器的活跃会话流。"""
        previous = cls._session_handler
        cls._session_handler = handler
        if previous is not None and previous is not handler:
            close = getattr(previous, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:  # noqa: BLE001 - 旧处理器清理失败不拦新装配
                    logger.debug(f"[GatewayLocal] 旧会话处理器关闭失败: {exc}")

    @classmethod
    def get_session_handler(cls):
        """获取会话处理器"""
        return cls._session_handler

    def __init__(self, host: str = "0.0.0.0", port: int = 8765):
        from fastapi import FastAPI

        self.host = host
        self.port = port
        self.app = FastAPI(
            title="DriFox Gateway Local Service",
            description="复用 UI 对话逻辑的远程 API 接口",
            version="2.0.0",
        )
        self._state_lock = threading.Lock()
        self._last_run: threading.Event | None = None
        self.server = None
        self._running = False
        self._setup_routes()

    def _setup_routes(self):
        """设置所有路由"""
        from fastapi import HTTPException
        from fastapi.responses import StreamingResponse

        # ==================== 健康检查 ====================
        @self.app.get("/health")
        async def health_check():
            """健康检查"""
            handler = self.get_session_handler()
            return {
                "status": "ok" if self._running else "stopped",
                "service": "drifox_gateway_local",
                "version": "2.0.0",
                "running": self._running,
                "address": f"http://{self.host}:{self.port}" if self._running else None,
                "ui_linked": handler is not None,
            }

        # ==================== 会话管理 ====================
        @self.app.get("/sessions", response_model=Dict[str, Any])
        async def list_sessions():
            """获取所有会话列表"""
            handler = self.get_session_handler()
            if not handler:
                raise HTTPException(
                    status_code=503,
                    detail="会话处理器未初始化，请确保 LLMChatter 窗口已打开"
                )

            sessions = handler.list_sessions()
            return {"success": True, "sessions": sessions}

        @self.app.post("/sessions", response_model=Dict[str, Any])
        async def create_session(request: Optional[Dict[str, Any]] = None):
            """创建新会话"""
            handler = self.get_session_handler()
            if not handler:
                raise HTTPException(
                    status_code=503,
                    detail="会话处理器未初始化"
                )

            title = ""
            if request:
                title = request.get("title", "")

            session = handler.create_session(title=title)
            if not session:
                raise HTTPException(status_code=500, detail="创建会话失败")

            return {"success": True, "session": session}

        @self.app.get("/sessions/{session_id}", response_model=Dict[str, Any])
        async def get_session(session_id: str):
            """获取指定会话详情"""
            handler = self.get_session_handler()
            if not handler:
                raise HTTPException(status_code=503, detail="会话处理器未初始化")

            session = handler.get_session(session_id)
            if not session:
                raise HTTPException(status_code=404, detail=f"会话 {session_id} 不存在")

            return {"success": True, "session": session}

        @self.app.delete("/sessions/{session_id}", response_model=Dict[str, Any])
        async def delete_session(session_id: str):
            """删除会话"""
            handler = self.get_session_handler()
            if not handler:
                raise HTTPException(status_code=503, detail="会话处理器未初始化")

            if handler.delete_session(session_id):
                return {"success": True, "message": f"会话 {session_id} 已删除"}
            else:
                raise HTTPException(status_code=500, detail="删除会话失败")

        # ==================== 对话接口（核心，支持并发） ====================
        @self.app.post("/sessions/{session_id}/chat/stream")
        async def chat_stream(session_id: str, request: Dict[str, Any]):
            """在指定会话中对话（流式 SSE，支持并发）"""
            handler = self.get_session_handler()
            if not handler:
                raise HTTPException(
                    status_code=503,
                    detail="会话处理器未初始化"
                )

            message = request.get("message", "")
            if not message:
                raise HTTPException(status_code=400, detail="message 是必填项")

            context_params = request.get("context", {})

            async def event_generator():
                try:
                    async for event in handler.chat_stream(
                        session_id=session_id,
                        message=message,
                        context_params=context_params,
                    ):
                        yield event
                except Exception as e:
                    logger.exception(f"[GatewayLocal] chat_stream 错误: {e}")
                    yield f"data: {json.dumps({'error': str(e)})}\n\n"

            return StreamingResponse(
                event_generator(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

        @self.app.post("/chat/stop")
        async def stop_chat(request: Optional[Dict[str, Any]] = None):
            """停止当前流式请求"""
            handler = self.get_session_handler()
            if not handler:
                raise HTTPException(status_code=503, detail="会话处理器未初始化")

            stream_id = request.get("stream_id") if request else None
            if not handler.stop_stream(stream_id):
                raise HTTPException(status_code=409, detail="未确认流式请求已停止")

            return {"success": True, "message": "已停止流式请求"}

        @self.app.get("/config")
        async def get_config():
            """获取当前 LLM 配置"""
            widget = None
            if handler is not None:
                current = getattr(handler, "_current_widget", None)
                if callable(current):
                    try:
                        widget = current()
                    except Exception:  # noqa: BLE001
                        widget = None
            if widget is not None:
                try:
                    config = widget._get_current_model_config()
                    if config:
                        safe_config = {**config}
                        if safe_config.get("API_KEY"):
                            safe_config["API_KEY"] = "***" + safe_config["API_KEY"][-4:]
                        return {"config": safe_config}
                except Exception as e:
                    logger.error(f"[GatewayLocal] get_config 失败: {e}")

            raise HTTPException(status_code=503, detail="配置不可用")

        # ==================== 锁屏远程 ====================
        @self.app.post("/system/lock-remote/enable")
        async def lock_remote_enable(request: Optional[Dict[str, Any]] = None):
            """开启锁屏远程：保持系统 / 屏幕唤醒，可选立即锁屏"""
            try:
                from ..system.lock_screen_remote import get_lock_screen_remote_manager
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"模块不可用: {e}")

            lock_now = False
            keep_display_on = True
            if request:
                lock_now = bool(request.get("lock_now", False))
                keep_display_on = bool(request.get("keep_display_on", True))

            result = get_lock_screen_remote_manager().enable(
                lock_now=lock_now, keep_display_on=keep_display_on
            )
            return {"success": True, "status": result}

        @self.app.post("/system/lock-remote/disable")
        async def lock_remote_disable():
            """关闭锁屏远程，恢复系统正常休眠策略"""
            try:
                from ..system.lock_screen_remote import get_lock_screen_remote_manager
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"模块不可用: {e}")

            result = get_lock_screen_remote_manager().disable()
            return {"success": True, "status": result}

        @self.app.get("/system/lock-remote/status")
        async def lock_remote_status():
            """查询锁屏远程状态"""
            try:
                from ..system.lock_screen_remote import get_lock_screen_remote_manager
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"模块不可用: {e}")

            return {"success": True, "status": get_lock_screen_remote_manager().status()}

    def start(self, background: bool = True):
        """启动服务"""
        with self._state_lock:
            if self._running:
                return
            previous = self._last_run
            done = threading.Event()
            self._last_run = done
            self._running = True
            args = previous, done, self.host, self.port

        if background:
            try:
                threading.Thread(target=self._run_server, args=args, daemon=True, name="local-api").start()
            except RuntimeError:
                with self._state_lock:
                    if self._last_run is done:
                        self._running = False
                        self._last_run = previous
                done.set()
                raise
        else:
            self._run_server(*args)

    def _run_server(self, previous, done, host, port):
        """同端口重启在服务线程中等上一次退出，设置窗口仍可响应。"""
        try:
            if previous is not None:
                previous.wait()
            import asyncio

            import uvicorn

            config = uvicorn.Config(
                self.app,
                host=host,
                port=port,
                log_level="info",
                workers=1,
                loop="asyncio",
                lifespan="off",
                use_colors=False,
            )
            with self._state_lock:
                if not self._running or self._last_run is not done:
                    return
                self.server = server = uvicorn.Server(config)
            asyncio.run(server.serve())
        except (Exception, SystemExit) as exc:
            logger.error(f"[GatewayLocal] Server error: {exc}")
        finally:
            with self._state_lock:
                if self._last_run is done:
                    self.server = None
                    self._running = False
            done.set()

    def stop(self):
        """通知 uvicorn 关闭监听并清理连接，调用方无需阻塞等待。"""
        with self._state_lock:
            self._running = False
            if self.server is not None:
                self.server.should_exit = True


def start_llm_api_service(host: str = "0.0.0.0", port: int = 8765):
    """启动 LLM API 服务（确保单例）"""
    with _api_start_lock:
        service = get_llm_api_service()
        service.host = host
        service.port = port
        service.start(background=True)
        return service


def stop_llm_api_service():
    """停止 LLM API 服务"""
    global _llm_api_service, _last_shutdown
    with _api_start_lock:
        if _llm_api_service:
            _llm_api_service.stop()
            _last_shutdown = _llm_api_service._last_run
            _llm_api_service = None


def is_service_running() -> bool:
    """检查服务是否在运行"""
    global _llm_api_service
    return _llm_api_service is not None and _llm_api_service._running


def _wait_local_port_ready(port: int, timeout: float = 3.0, interval: float = 0.1) -> bool:
    """等待本地 HTTP 服务端口就绪（替代固定 sleep(1)，就绪即返回）

    Args:
        port: 本地端口
        timeout: 总超时（秒），主线程最坏阻塞上限
        interval: 轮询间隔（秒）

    Returns:
        True = 端口已就绪；False = 超时（调用方仍打开浏览器，加载时可能已就绪）
    """
    import socket
    import time as _time

    deadline = _time.monotonic() + timeout
    while _time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=interval):
                return True
        except OSError:
            _time.sleep(interval)
    return False


def open_docs():
    """打开 API 文档页面"""
    if _llm_api_service and _llm_api_service._running:
        import webbrowser
        webbrowser.open(f"http://localhost:{_llm_api_service.port}/docs")
    else:
        start_llm_api_service()
        # 🛡️ T4-TOP11：固定 sleep(1) → 轮询端口就绪（0.1s 间隔，就绪即打开）。
        # 服务通常 <1s 就绪，平均等待远小于固定 1s 空等；3s 超时兜底（超时也
        # 打开浏览器，加载时服务可能已就绪，与原先行为一致）。
        _wait_local_port_ready(_llm_api_service.port)
        import webbrowser
        webbrowser.open(f"http://localhost:{_llm_api_service.port}/docs")
