# -*- coding: utf-8 -*-
"""回归测试：同一适配器的并发 start() 只能 connect 一次。

历史 bug（2026-12-24）：wechat 平台被重复触发 start（wechat_login 重建 +
手动启用/保存配置），两次 start 同时进入 connect()（探活长轮询期间
_running 仍为 False）→ 两个轮询任务并存 → 同一条消息被消费/处理两次
→ 回复发两遍。
"""

import asyncio

from plugins.integrations.gateway.base import BasePlatformAdapter, ChatInfo, SendResult


class _SlowConnectAdapter(BasePlatformAdapter):
    platform_id = "dupstart"
    name = "DupStart"

    def __init__(self) -> None:
        super().__init__()
        self.connect_calls = 0
        self.disconnect_calls = 0

    async def connect(self) -> bool:
        self.connect_calls += 1
        await asyncio.sleep(0.05)  # 模拟探活长轮询期间的重入窗口
        self._connected = True
        return True

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self._connected = False

    async def send(self, chat_id, content, **kwargs) -> SendResult:
        return SendResult(success=True)

    async def get_chat_info(self, chat_id: str) -> ChatInfo:
        return ChatInfo(chat_id=chat_id)


def test_concurrent_start_connects_once():
    """并发 start（两次调度撞在 connect 的 await 窗口）只应连接一次。"""
    adapter = _SlowConnectAdapter()

    async def _run():
        return await asyncio.gather(adapter.start(), adapter.start())

    assert asyncio.run(_run()) == [True, True]
    assert adapter.connect_calls == 1


def test_sequential_start_is_idempotent():
    adapter = _SlowConnectAdapter()

    assert asyncio.run(adapter.start()) is True
    assert asyncio.run(adapter.start()) is True
    assert adapter.connect_calls == 1


def test_concurrent_start_stop_waits_for_connect():
    """connect 进行中并发 stop：stop 等 connect 完成后仍能停掉，不泄漏连接。"""
    adapter = _SlowConnectAdapter()

    async def _run():
        start_task = asyncio.create_task(adapter.start())
        await asyncio.sleep(0.01)
        await adapter.stop()
        return await start_task

    assert asyncio.run(_run()) is True
    assert adapter.connect_calls == 1
    assert adapter.disconnect_calls == 1
    assert adapter.is_connected is False
