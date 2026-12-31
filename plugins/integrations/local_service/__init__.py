# -*- coding: utf-8 -*-
"""
Gateway 本地微服务模块 - 提供 HTTP API 接口
复用 UI 对话逻辑的远程 API 接口，支持：
- FastAPI HTTP 服务
- SSE 流式对话
- 经会话服务（session.command/state/events）驱动 ChatBackend
"""
from .api_server import (
    LLMAPIService,
    ensure_service_running,
    get_llm_api_service,
    is_service_running,
    open_docs,
    start_llm_api_service,
    stop_llm_api_service,
)
from .session_handler import (
    APIHistoryManager,
    APISessionHandler,
)
__all__ = [
    # API Server
    "LLMAPIService",
    "get_llm_api_service",
    "ensure_service_running",
    "start_llm_api_service",
    "stop_llm_api_service",
    "is_service_running",
    "open_docs",
    # Session Handler
    "APISessionHandler",
    "APIHistoryManager",
]
