# -*- coding: utf-8 -*-
"""
Gateway 基础模块 - 抽象基类和数据结构
"""
from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar

from loguru import logger

from ..dependencies import base_paths

T = TypeVar("T")


class MessageType(Enum):
    """消息类型"""
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    FILE = "file"
    COMMAND = "command"  # /command 样式命令


@dataclass
class MessageEvent:
    """
    标准化的消息事件
    
    所有平台适配器接收的消息都会被转换为这个统一格式。
    """
    # 消息内容
    text: str = ""
    message_type: MessageType = MessageType.TEXT

    # 来源信息
    message_id: str = ""
    chat_id: str = ""
    user_id: str = ""
    user_name: str = ""
    platform: str = ""  # 平台 id（GatewayPlatformRegistry 键）
    chat_type: str = "dm"  # dm / group

    # 媒体附件
    media_urls: List[str] = field(default_factory=list)
    media_types: List[str] = field(default_factory=list)

    # 时间戳
    timestamp: datetime = field(default_factory=datetime.now)

    # 额外数据
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_command(self) -> bool:
        """检查是否为命令消息"""
        return self.text.startswith("/")

    @property
    def command_name(self) -> Optional[str]:
        """获取命令名称"""
        if not self.is_command:
            return None
        parts = self.text.split(maxsplit=1)
        raw = parts[0][1:].lower() if parts else None
        if raw and "@" in raw:
            raw = raw.split("@", 1)[0]
        return raw



@dataclass
class SendResult:
    """发送结果"""
    success: bool
    message_id: Optional[str] = None
    error: Optional[str] = None
    retryable: bool = False  # 是否可重试


@dataclass
class ChatInfo:
    """聊天信息"""
    name: str = ""
    type: str = "dm"  # dm / group
    chat_id: str = ""
    user_id: str = ""
    user_name: str = ""
    avatar: Optional[str] = None


# 消息处理器类型
MessageHandler = Callable[[MessageEvent], Any]


class BasePlatformAdapter(ABC):
    """
    平台适配器抽象基类
    
    所有平台适配器必须继承此类并实现抽象方法。
    平台适配器负责：
    1. 连接到通讯平台
    2. 接收消息
    3. 发送消息/媒体
    4. 管理连接状态
    """

    # 子类必须声明 platform_id（GatewayPlatformRegistry 的键）；name 供日志展示
    platform_id: str = ""
    name: str = "Base Platform"

    # 最大消息长度（子平台可覆盖）
    MAX_MESSAGE_LENGTH: int = 4096

    async def send_voice(self, chat_id: str, audio_path: str, **kwargs) -> SendResult:
        """
        发送语音
        
        默认实现为发送音频路径作为文本。子平台可覆盖实现原生发送。
        """
        return SendResult(
            success=False,
            error="Platform does not support native voice sending"
        )
    def __init__(self) -> None:
        """初始化适配器。

        配置由平台插件自己读（`PluginConfigStore` / config_schema），宿主契约
        不承载任何平台字段；平台标识由子类类属性 ``platform_id`` 声明。
        """
        self._running = False
        self._connected = False
        self._last_error: Optional[str] = None
        self._message_handler: Optional[MessageHandler] = None
        # start/stop 串行化锁（懒建：首次在事件循环内使用时创建）
        self._lifecycle_lock_obj: Optional[asyncio.Lock] = None

    @property
    def platform(self) -> str:
        """平台 id（兼容旧读法：adapter.platform）"""
        return type(self).platform_id

    @property
    def is_connected(self) -> bool:
        """检查是否已连接"""
        return self._connected

    @property
    def last_error(self) -> Optional[str]:
        """获取最后的错误信息"""
        return self._last_error

    def set_message_handler(self, handler: MessageHandler) -> None:
        """设置消息处理器"""
        self._message_handler = handler

    @abstractmethod
    async def connect(self) -> bool:
        """
        连接到平台
        
        Returns:
            True 如果连接成功
        """
        pass

    @abstractmethod
    async def disconnect(self) -> None:
        """断开与平台的连接"""
        pass

    @abstractmethod
    async def send(self, chat_id: str, content: str, **kwargs) -> SendResult:
        """
        发送文本消息
        
        Args:
            chat_id: 聊天ID
            content: 消息内容
            **kwargs: 额外参数
            
        Returns:
            SendResult
        """
        pass

    async def send_image(self, chat_id: str, image_path: str, **kwargs) -> SendResult:
        """
        发送图片
        
        默认实现为发送图片路径作为文本。子平台可覆盖实现原生发送。
        """
        return SendResult(
            success=False,
            error="Platform does not support native image sending"
        )

    async def send_question(
        self, chat_id: str, question: dict, index: int, total: int
    ) -> SendResult:
        """发送交互提问（可选能力）。

        平台有按钮/卡片能力时覆盖本方法，把 options 渲染成可点选项；
        返回 success=False 时宿主退回纯文本选项消息（send_question_text 的默认路径）。
        question 结构：{question, header?, detail?, options:[{label,description}], multiple?}
        """
        return SendResult(success=False, error="Platform does not support question card")

    async def send_file(self, chat_id: str, file_path: str, **kwargs) -> SendResult:
        """
        发送文件
        
        默认实现为发送文件路径作为文本。子平台可覆盖实现原生发送。
        """
        return SendResult(
            success=False,
            error="Platform does not support native file sending"
        )




    @abstractmethod
    async def get_chat_info(self, chat_id: str) -> ChatInfo:
        """
        获取聊天信息
        
        Args:
            chat_id: 聊天ID
            ChatInfo
        """
        pass

    async def handle_message(self, event: MessageEvent) -> None:
        """
        处理接收到的消息
        
        模板方法：处理消息并调用注册的 handler。
        子平台应该在消息接收时调用此方法。
        """
        if not self._message_handler:
            logger.warning(f"[{self.name}] No message handler configured")
            return

        await self._message_handler(event)

    # ── 可选流式回复钩子（平台支持打字机式输出时覆写） ──

    def supports_streaming(self, chat_id: str) -> bool:
        """该会话是否支持流式回复（默认不支持，适配器按需覆写）"""
        return False

    async def start_stream(self, chat_id: str) -> Optional[str]:
        """开始流式回复，返回流句柄 stream_key；不支持返回 None。

        默认实现返回 None；支持流式的适配器覆写（应保持幂等、不发网络请求）。
        """
        return None

    async def update_stream(self, stream_key: str, snapshot: str) -> bool:
        """推送全量内容快照（打字机增量更新）。返回是否继续接受后续更新。"""
        return False

    async def finish_stream(self, stream_key: str, final: str) -> SendResult:
        """结束流式回复，发送最终全量内容。"""
        return SendResult(success=False, error="streaming not supported", retryable=False)


    @staticmethod
    def track_disconnect(platform: str, future) -> None:
        """登记旧实例的断开任务，供同平台的新实例等待。"""
        from .disconnects import track

        track(platform, future)

    @staticmethod
    async def wait_for_disconnects(platform: str) -> None:
        """只等待同平台，取消新握手不能连带取消旧连接的清理。"""
        from .disconnects import pending

        for future in pending(platform):
            await asyncio.shield(asyncio.wrap_future(future))

    def _lifecycle_lock(self) -> asyncio.Lock:
        """start/stop 串行化锁（懒建，含 await 的 connect 期间防重入）。"""
        if self._lifecycle_lock_obj is None:
            self._lifecycle_lock_obj = asyncio.Lock()
        return self._lifecycle_lock_obj

    async def start(self) -> bool:
        """
        启动适配器
        
        Returns:
            True 如果启动成功
        """
        if self._running:
            return True

        async with self._lifecycle_lock():
            # 锁内二次检查：并发 start 时后到者等前者 connect 完成后直接返回。
            # 否则 connect 会执行两次（如两个 poll 任务并存 → 同一消息处理/回复两遍）
            if self._running:
                return True
            success = await self.connect()
            if success:
                self._running = True
                self._connected = True
                logger.info(f"[{self.name}] Started")
            return success

    async def stop(self) -> None:
        """
        停止适配器
        """
        async with self._lifecycle_lock():
            if not self._running:
                return

            self._running = False
            await self.disconnect()
            self._connected = False
            logger.info(f"[{self.name}] Stopped")


def get_gateway_data_dir() -> Path:
    """网关数据目录（``<app_data>/gateway``）。

    契约层提供：插件与平台适配器都要落会话映射/群消息留档，直接 import
    ``plugins.foundation.utils.utils`` 属宿主内部依赖；路径在此固定，存量数据零迁移。
    """
    data_dir = base_paths.get_app_data_dir() / "gateway"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_cache_dir(name: str) -> Path:
    """获取缓存目录"""
    cache_dir = base_paths.get_app_data_dir() / "gateway" / "cache"
    cache_dir = cache_dir / name
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir



