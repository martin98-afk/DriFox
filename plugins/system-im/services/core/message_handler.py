# -*- coding: utf-8 -*-
"""
Gateway 消息处理器

处理来自企业微信/钉钉的消息。
将所有消息（包括命令）委托给 process_message 回调。
"""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from loguru import logger

from drifox_zero.sdk import (
    MessageEvent,
    SendResult,
)
from .session_manager import GatewaySessionManager


class MessageHandler:
    """
    Gateway 消息处理器

    负责：
    1. 接收平台消息
    2. 获取/创建 Gateway 会话
    3. 委托给 process_message 回调处理（含命令和 AI 对话）
    4. 发送响应
    """

    def __init__(
        self,
        session_manager: GatewaySessionManager,
        process_message_callback: Callable,
        send_message_callback: Callable[[str, str, str, Any], SendResult],
        hold_reload: Callable | None = None,
    ):
        """
        初始化消息处理器

        Args:
            session_manager: Gateway 会话管理器（管理 WeCom/钉钉用户映射）
            process_message_callback: 处理消息的回调（含命令），签名为：
                async def process(session_id: str, text: str, ...) -> str
            send_message_callback: 发送消息的回调
        """
        self._hold_reload = hold_reload
        self._inflight = set()
        self._session_manager = session_manager
        self._process_message = process_message_callback
        self._send_message = send_message_callback

    async def handle(self, event: MessageEvent) -> None:
        """只去重，不阻塞同聊天的提问答案、命令和后续排队消息。"""
        key = (event.platform, event.chat_id, event.message_id)
        if event.message_id:
            if key in self._inflight:
                return
            self._inflight.add(key)
        # 同源代码更新等平台完成最终发送，避免模型结束和网络回执之间被重载截断。
        release = None
        try:
            if self._hold_reload:
                release = self._hold_reload()
            await self._dispatch(event)
        finally:
            self._inflight.discard(key)
            if release:
                release()

    async def _dispatch(self, event: MessageEvent) -> None:
        try:
            session = self._session_manager.get_or_create_session(event)
            response = await self._process_message(
                session_id=session.session_id,
                text=event.text,
                platform=event.platform,
                chat_id=event.chat_id,
                user_id=event.user_id,
                chat_type=event.chat_type,
                message_id=event.message_id,
                media_urls=event.media_urls,
                media_types=event.media_types,
            )

            if response:
                # 发送响应
                result = await self._send_message(
                    platform=event.platform,
                    chat_id=event.chat_id,
                    content=response,
                )

                if result.success:
                    logger.info("[Gateway] {} 已提交回复，{} 字符", event.platform, len(response))
                else:
                    logger.warning("[Gateway] {} 回复投递失败: {}", event.platform, result.error)

        except asyncio.TimeoutError:
            logger.error("[MessageHandler] AI processing timeout")
            await self._send_message(
                platform=event.platform,
                chat_id=event.chat_id,
                content="抱歉，AI 处理超时了。请稍后重试。",
            )
        except Exception as e:
            logger.error(f"[MessageHandler] Processing error: {e}", exc_info=True)
            await self._send_message(
                platform=event.platform,
                chat_id=event.chat_id,
                content=f"处理消息时出错: {str(e)[:200]}",
            )
