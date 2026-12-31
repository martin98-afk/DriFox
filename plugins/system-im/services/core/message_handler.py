# -*- coding: utf-8 -*-
"""
Gateway 消息处理器

处理来自企业微信/钉钉的消息。
将所有消息（包括命令）委托给 process_message 回调。
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from typing import Any, Callable

from loguru import logger

from drifox_zero.sdk import (
    MessageEvent,
    SendResult,
)
from .session_manager import GatewaySessionManager


# 在整个异步回复链中固定入站连接，换绑后不允许旧任务从新连接发送。
active_source = ContextVar("im_active_source", default=None)


def account_of(adapter):
    value = getattr(adapter, "account_key", "")
    return value if isinstance(value, str) else ""


def uncertain(result):
    if result is None:
        return True
    error = str(getattr(result, "error", "") or "").lower()
    return any(word in error for word in ("timeout", "timed out", "超时", "未确认", "connection reset"))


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
        self._session_manager = session_manager
        self._process_message = process_message_callback
        self._send_message = send_message_callback

    async def handle(self, event: MessageEvent, *, source=None, restored=None) -> None:
        """只去重，不阻塞同聊天的提问答案、命令和后续排队消息。"""
        # 同源代码更新等平台完成最终发送，避免模型结束和网络回执之间被重载截断。
        account = account_of(source)
        event.metadata["account_key"] = account
        token = active_source.set((source, account) if source is not None else None)
        release = None
        try:
            if self._hold_reload:
                release = self._hold_reload()
            await self._dispatch(event, source, restored)
        finally:
            active_source.reset(token)
            if release:
                release()

    async def _dispatch(self, event: MessageEvent, source, restored) -> None:
        receipt = None
        session = None
        processed = False
        try:
            if restored:
                session, receipt = restored
            else:
                accepted = event.metadata.pop("on_accepted", None)
                try:
                    session, receipt = self._session_manager.accept(event)
                except Exception:
                    if callable(accepted):
                        accepted(False)
                    raise
                if callable(accepted):
                    try:
                        accepted(True)
                    except Exception as exc:
                        # 确认回调出错不能丢弃已提交的收件。再次投递时仍由消息 ID 去重。
                        logger.warning("[Gateway] {} 入站确认异常 {}", event.platform, type(exc).__name__)
                if session is None:
                    logger.debug("[Gateway] {} 忽略重复入站消息", event.platform)
                    return
            receipt.source = source
            response = await self._process_message(
                session_id=session.session_id,
                text=event.text,
                platform=event.platform,
                chat_id=event.chat_id,
                user_id=event.user_id,
                chat_type=event.chat_type,
                message_id=event.message_id,
                receipt=receipt,
                media_urls=event.media_urls,
                media_types=event.media_types,
            )
            processed = True
        except asyncio.CancelledError:
            # 断开时尚未被主线程认领的收件仍属于原账号；允许重连恢复，
            # 已认领的操作不会重复执行（defer 仅接受 received）。
            if receipt and session:
                try:
                    receipt.defer(session)
                except ValueError:
                    logger.warning("[Gateway] 无法推迟收件，重启后将检查持久收件")
            raise
        except asyncio.TimeoutError:
            logger.error("[MessageHandler] AI processing timeout")
            response = "抱歉，AI 处理超时了。请先核对会话状态。"
        except Exception as exc:
            logger.error("[MessageHandler] 处理消息失败 {}", type(exc).__name__)
            response = "处理消息时出错，请检查网关与会话存储。"

        if receipt:
            try:
                receipt.complete_dispatch()
            except ValueError:
                logger.warning("[Gateway] 无法清理已处理的收件")
        if receipt and not processed:
            # 附件处理等步骤可能在正文登记后抛错，错误提示的回执不能当作正文回执。
            receipt.finish(False)
            receipt.end_without_body("execution_failed")
            receipt = None
        if not response:
            return
        result = None
        try:
            result = await self._send_message(platform=event.platform, chat_id=event.chat_id, content=response)
            success = bool(result and result.success)
        except Exception as exc:
            # 平台可能已接受消息。不要再发送一条误导性的模型超时提示。
            logger.warning("[Gateway] {} 投递异常 {}", event.platform, type(exc).__name__)
            success = False
        if receipt:
            partial = not success and bool(getattr(result, "message_id", None))
            receipt.finish(success, partial=partial, unknown=not partial and uncertain(result))
        if success:
            logger.info("[Gateway] {} 已提交回复，{} 字符", event.platform, len(response))
        else:
            logger.warning("[Gateway] {} 回复投递失败", event.platform)
