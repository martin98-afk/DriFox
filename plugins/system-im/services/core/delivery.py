"""平台事件循环消费单轮输出。命令和非流式正文由 MessageHandler 统一发送。"""

import asyncio
from collections import deque
from io import StringIO
from threading import Lock
from time import monotonic

from loguru import logger

from .attachments import split_reply
from .message_handler import account_of, active_source


# 非流式平台没有可原地更新的卡片。短请求只发一次思考提示，长任务按时间汇报。
_FIRST_PROGRESS = 20
_PROGRESS_INTERVAL = 60


class DeliveryEvents:
    """宿主线程写入，平台线程消费。合并相邻正文，保留工具和提问的先后顺序。"""

    def __init__(self):
        self._loop = asyncio.get_running_loop()
        self._ready = asyncio.Event()
        self._lock = Lock()
        self._pending = deque()
        self._closed = False

    def post(self, event):
        with self._lock:
            if self._closed:
                return
            wake = not self._pending
            if event["type"] == "stream_chunk":
                if wake or not isinstance(self._pending[-1], StringIO):
                    self._pending.append(StringIO())
                self._pending[-1].write(event["text"])
            else:
                # 平台只展示工具名称。慢连接不能持有宿主的工具参数或结果。
                self._pending.append({"type": event["type"], "name": event.get("name")})
            if wake:
                self._loop.call_soon_threadsafe(self._ready.set)

    def finish(self, future):
        with self._lock:
            self._closed = True
            if future.cancelled():
                self._pending.clear()
            if not self._pending:
                self._loop.call_soon_threadsafe(self._ready.set)

    async def get(self):
        while True:
            with self._lock:
                if self._pending:
                    event = self._pending.popleft()
                    break
                if self._closed:
                    return None
                self._ready.clear()
            await self._ready.wait()
        if isinstance(event, StringIO):
            return {"type": "stream_chunk", "text": event.getvalue()}
        return event


async def deliver(service, platform, chat_id, queue, future, receipt=None):
    manager = service._manager
    adapter = manager.get_adapter(platform) if manager else None
    account = account_of(adapter)
    source_bound = active_source.get() is not None
    lost_connection = False
    stream_attempted = False

    def live():
        # 每次直接调用前重新校验连接与账号。曾失效的回复不能重新启用，
        # 即使同一实例稍后又切回旧账号，也不能继续操作先前的流。
        nonlocal lost_connection
        if not lost_connection and (
            not adapter or service._manager is not manager
            or manager.get_adapter(platform) is not adapter or account_of(adapter) != account
        ):
            lost_connection = True
        return not lost_connection
    stream_key = None
    chunks = []
    visible = []
    last_push = 0.0
    updating = True
    completed = 0
    started = None
    notices = None

    async def notify(text):
        if (source_bound or stream_attempted) and not live():
            return
        try:
            async with asyncio.timeout(20):
                sent = await service._send_message(platform, chat_id, text)
            if not sent.success:
                logger.warning("[Gateway] {} 进度提示投递失败", platform)
        except Exception as exc:
            logger.warning("[Gateway] {} 进度提示投递异常: {}", platform, type(exc).__name__)

    async def report(*, initial):
        # 同一轮提示串行发送。平台网络慢时仍可消费结束事件，立即让出正文发送通道。
        deadline = monotonic() + _FIRST_PROGRESS
        if initial:
            await notify("🤔 正在思考，请稍候...")
        while not future.done():
            await asyncio.sleep(max(0, deadline - monotonic()))
            if future.done():
                return
            elapsed = int(monotonic() - started)
            detail = f"已完成 {completed} 次工具调用" if completed else "还在处理"
            await notify(f"⏳ 已用 {elapsed} 秒，{detail}。可发送 /status 查看状态，或 /stop 停止。")
            deadline = monotonic() + _PROGRESS_INTERVAL

    async def stop_notices():
        if notices is not None:
            notices.cancel()
            await asyncio.gather(notices, return_exceptions=True)

    try:
        while (event := await queue.get()) is not None:
            kind = event["type"]
            if kind == "question_requested":
                await stop_notices()
                notices = None
                continue
            if kind == "question_answered":
                if started is not None and notices is None:
                    notices = asyncio.create_task(report(initial=False))
                continue
            if kind == "run_started":
                if stream_key or started is not None:
                    continue
                try:
                    if adapter and live() and adapter.supports_streaming(chat_id) and live():
                        stream_attempted = True
                        # 不另建任务：校验后在同一事件循环立即进入 adapter。
                        async with asyncio.timeout(10):
                            stream_key = await adapter.start_stream(chat_id)
                except Exception as exc:
                    logger.warning(f"[Gateway] 开启流式回复失败: {exc}")
                if not stream_key:
                    started = monotonic()
                    notices = asyncio.create_task(report(initial=True), eager_start=True)
                continue
            if kind == "tool_finished":
                completed += 1
            if kind == "stream_chunk":
                chunks.append(event["text"])
            if not stream_key or not updating:
                continue
            if kind == "stream_chunk":
                visible.append(event["text"])
                if monotonic() - last_push < 0.3:
                    continue
            elif kind == "tool_started":
                visible.append(f"\n\n🔧 {event['name']}…")
            elif kind == "tool_finished":
                visible.append(f"\n\n✅ {event['name']} 完成")
            last_push = monotonic()
            if not live():
                updating = False
                visible.clear()
                continue
            try:
                async with asyncio.timeout(10):
                    updating = await adapter.update_stream(stream_key, "".join(visible))
                if not updating:
                    visible.clear()
            except Exception as exc:
                logger.debug(f"[Gateway] 跳过流式更新: {exc}")

    finally:
        await stop_notices()

    result = future.result()
    if isinstance(result, str):
        if receipt and receipt.sid:
            receipt.end_without_body("execution_failed" if result else "stopped")
        if not stream_key:
            return "" if (source_bound or stream_attempted) and not live() else result
        final = result or "已停止本次回复。"
    elif result["type"] == "run_stopped":
        if receipt:
            receipt.end_without_body("stopped")
        final = "已停止本次回复。"
    elif not result.get("ok"):
        error = result.get("error") or "会话执行失败"
        timed_out = error.strip().lower().rstrip(".") == "request timed out"
        if receipt:
            receipt.end_without_body("timeout" if timed_out else "execution_failed")
        if timed_out:
            logger.warning("[Gateway] {} 模型请求超时，已返回 {} 次工具结果", platform, completed)
            detail = f"已完成 {completed} 次工具调用，请先核对执行结果，避免重复操作。" if completed else ""
            final = f"❌ 模型请求超时，未生成最终回复。{detail}可发送 /status 查看当前模型，或用 /model 切换模型。"
        else:
            final = "❌ " + error
    else:
        original = result.get("response") or "".join(chunks)
        final, images, files = split_reply(original)
        if receipt:
            if final.strip():
                receipt.prepare(original, final)
            else:
                receipt.end_without_body("attachments" if images or files else "empty")
        if not final.strip() and not (images or files):
            final = "抱歉，我没有生成有效回复，请重试。"
        if images or files:
            sent_count = (
                await service._deliver_attachments(platform, chat_id, images, files)
                if not (source_bound or stream_attempted) or live() else 0
            )
            total = len(images) + len(files)
            if receipt:
                try:
                    receipt.record_attachments(sent_count, total)
                except ValueError:
                    logger.warning("[Gateway] 无法记录附件投递结果")
            final = final.strip()
            if not final and stream_key:
                final = (
                    "附件已发送。" if sent_count == total else f"附件已确认 {sent_count}/{total}，请核对未送达的文件。"
                )

    if (source_bound or stream_attempted) and not live():
        # 流可能已产生可见内容，不允许退回新连接重发；保留待核对回执。
        if receipt:
            receipt.finish(False, unknown=stream_attempted)
        return ""

    if stream_key:
        try:
            async with asyncio.timeout(15):
                sent = await adapter.finish_stream(stream_key, final)
        except Exception as exc:
            logger.warning("[Gateway] {} 流式收尾结果未知 {}", platform, type(exc).__name__)
            sent = None
        success = bool(sent and sent.success)
        partial = not success and bool(getattr(sent, "message_id", None))
        # 仅明确未提交时允许普通发送。网络异常、空回执或部分接受都可能已产生可见消息。
        error = str(getattr(sent, "error", "") or "").strip().lower()
        if not success and not partial and error in {"streaming not supported", "rejected", "unsupported stream"} and live():
            return final
        if receipt:
            receipt.finish(success, partial=partial, unknown=not success and not partial)
        if not success:
            logger.warning("[Gateway] {} 流式正文未完整确认，请核对后补发", platform)
        return ""
    return final
